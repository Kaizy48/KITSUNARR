import asyncio
import re
import json
import uuid
from functools import partial as bind
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime, parsedate_to_datetime
from html import escape
from fastapi import APIRouter, Request, Response
from sqlmodel import Session, select, or_
from typing import Optional

from core.database.engine import engine
from core.database.models import SystemConfig, IndexerConfig, Series, SeriesSearch, TorrentCache
from core.app.logger import logger
from core.app.background import wake_worker, is_worker_paused, _configured
from core.app.encrypt import decrypt_secret
from core.app.indexers.manager import indexer_manager
from core.app.indexers.availability import TrackerUnavailable, availability
from core.app.indexers.pacing import BACKGROUND, priority, sonarr_work
from core.app.catalog_io import catalog_session
from services.metadata.ingestion import upsert_search_snapshot
from services.metadata.catalog import database_call
from services.metadata.presentation import torrent_projection
from services.metadata.publication import (
    compose_publication_title, filter_xml10_chars, parse_tracker_metadata, sonarr_parser_title, technical_blocks,
)
from services.metadata.season_resolution import audio_only_snapshot
from services.metadata.search_jobs import SearchJobs, SearchBusy, WORK_SECONDS, search_key, page_key
from services.metadata.search import (
    SearchError, SEARCH_SECONDS, SearchContext, parse_search, resolve_search, episode_request,
    matches_search, search_context_indexer, release_numbers, effective_season_range, covered_episode_range,
)

router = APIRouter(prefix="/api", tags=["Torznab"])
# Fichas que ofrece el RSS: el máximo de una página Torznab (caps).
RSS_ITEMS = 100
# Días durante los que una ficha publicada es novedad. Lo anterior se obtiene con las
# búsquedas de Sonarr.
RSS_DAYS = 30
# Espera máxima del RSS a que se identifiquen las fichas recién guardadas.
RSS_SETTLE = timedelta(hours=1)
# Tiempo durante el que el RSS ofrece lo que Sonarr pidió y recibió incompleto.
RSS_OWED = timedelta(days=1)
# Espera antes de repetir la búsqueda completa de una serie que no pudo terminar.
COMPLETE_RETRY_SECONDS = 3600.0
# Búsquedas de episodio: una por serie lanza en segundo plano la búsqueda de
# la serie completa como mucho cada SERIES_REFRESH_SECONDS; mientras trabaja, cada
# respuesta desde la caché espera hasta EPISODE_HOLD_SECONDS para darle margen.
SERIES_REFRESH_SECONDS = 6 * 3600.0
EPISODE_HOLD_SECONDS = 5.0
# Reintentos para reconocer la serie de un episodio con el catálogo ocupado, y pausa.
CATALOG_RETRIES, CATALOG_RETRY_SECONDS = 5, 1.0
_series_refresh = {}

# ------------------------------------------------------------
# Devuelve el instante UTC actual sin tzinfo para compararlo/persistirlo según
# la convención SQLite del proyecto. No recibe entradas ni tiene efectos/I/O,
# no lanza errores esperados y evita datetime.utcnow(), deprecado en Python 3.12.
# ------------------------------------------------------------
def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ------------------------------------------------------------
# Proyecta evidencia explícita como atributos XML. No interpreta S2016 como
# S20 ni expande rangos gigantes; un rango >64 queda sin atributo, conserva título.
# Puro y tolerante a títulos desconocidos mediante release_numbers.
# ------------------------------------------------------------
def _extract_seasons(title: str) -> list[int]:
    seasons, _ = release_numbers(title)
    if seasons and seasons[1] - seasons[0] < 64:
        return list(range(seasons[0], seasons[1] + 1))
    return []


# ------------------------------------------------------------
# Proyecta intervalos explícitos como atributos XML, máximo 64 valores. No
# confunde codecs con episodios ni expande rangos gigantes; sin efectos/I/O.
# ------------------------------------------------------------
def _extract_episodes(title: str) -> list[int]:
    _, ranges = release_numbers(title)
    if sum(end - start + 1 for start, end in ranges) > 64:
        return []
    return sorted({value for start, end in ranges for value in range(start, end + 1)})


# ------------------------------------------------------------
# Episodios anunciados en los atributos Torznab de un resultado: el rango acreditado
# de una parte de temporada (covered_episodes) si existe y es razonable (<=64);
# si no, los que _extract_episodes lee del título original. Puro.
# Usa: _extract_episodes, search.covered_episode_range. La usa: generate_torznab_xml.
# ------------------------------------------------------------
def _published_episodes(item) -> list[int]:
    covered = covered_episode_range(item)
    if covered is not None:
        return list(range(covered[0], covered[1] + 1)) if covered[1] - covered[0] < 64 else []
    return _extract_episodes(item.get('original_title') or item.get('title', ''))


# ------------------------------------------------------------
# Especial S00 sin episodio acreditado: `S00` suelto lo mapea Sonarr a TODOS los especiales,
# así que la ficha se omite del XML (queda en caché y en la WebUI para revisión o IA). Solo vale
# el episodio acreditado por el resolvedor (rango start=end) o un rango manual.
# Usa: search.covered_episode_range. La usa: generate_torznab_xml.
# ------------------------------------------------------------
def _special_without_episode(item) -> bool:
    try:
        season = int(item.get('parsed_season'))
    except (TypeError, ValueError):
        return False
    return season == 0 and covered_episode_range(item) is None


# ------------------------------------------------------------
# Detecta bloques técnicos relevantes del título para conservar
# calidad, codec, formato, audio y subtítulos en la respuesta final. El prefijo
# tracker/fansub nunca es técnico aunque su nombre contenga AAC/DV/etc.
# ------------------------------------------------------------
def _extract_technical_blocks(title: str) -> list[str]:
    return technical_blocks(title)

# ------------------------------------------------------------
# Publicación pura compartida con WebUI: identidad acreditada usa título principal
# Sonarr, sin identidad conserva tracker. Etiqueta/técnica y marcadores TVDB/S
# independientes, sin escribir snapshot ni nombre manual/IA. Wrapper conserva
# firma anterior; canonical opcional solo lo aporta proyección acreditada vigente.
# ------------------------------------------------------------
def _compose_sonarr_title(original_title: str, enriched_title: str, tvdb_id: str = None, season=None, *, canonical=None) -> str:
    return compose_publication_title(original_title, enriched_title, tvdb_id, season, canonical=canonical)


# ------------------------------------------------------------
# Recibe valor opcional compatible y devuelve int tras limpiar espacios o None si
# falta/no se convierte. Es un helper puro y tolerante de proyección; no
# sustituye la validación estricta de parse_search y no hace I/O ni propaga
# errores de conversión.
# ------------------------------------------------------------
def _safe_int(value: Optional[str]) -> Optional[int]:
    if value in [None, "", "null", "None"]:
        return None
    try:
        return int(str(value).strip())
    except Exception:
        return None




# ------------------------------------------------------------
# Normaliza datetime, ISO o RFC 2822 a UTC sin zona para persistir en SQLite.
# Recibe cualquier valor y devuelve datetime UTC-naive o None si no se interpreta;
# no hace I/O ni muta estado, captura errores de formato/rango y depende de los
# parsers estándar ISO/RFC para comparar scraper aware con filas SQLite naive.
# ------------------------------------------------------------
def _as_utc_naive_datetime(value) -> Optional[datetime]:
    if value is None:
        return None
    try:
        if isinstance(value, datetime):
            parsed = value
        else:
            raw_value = str(value).strip()
            try:
                parsed = datetime.fromisoformat(raw_value.replace("Z", "+00:00"))
            except ValueError:
                parsed = parsedate_to_datetime(raw_value)
        if parsed.tzinfo is None:
            return parsed
        return parsed.astimezone(timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError, OverflowError):
        return None


# ------------------------------------------------------------
# Formatea una fecha de la base de datos como RFC 2822 para RSS. Si el dato
# remoto no existe o es inválido devuelve None y Torznab omite pubDate, sin
# fabricar la hora actual. Recibe cualquier valor, no tiene efectos ni propaga
# errores de formato y depende de _as_utc_naive_datetime/format_datetime.
# ------------------------------------------------------------
def _format_torznab_date(value) -> Optional[str]:
    parsed = _as_utc_naive_datetime(value)
    if parsed is None:
        return None
    return format_datetime(parsed.replace(tzinfo=timezone.utc), usegmt=True)


# ------------------------------------------------------------
# Escapa un escalar para atributos XML generados manualmente por Torznab y
# devuelve siempre str. No tiene efectos secundarios ni propaga errores por
# None; primero filtra XML 1.0 mediante filter_xml10_chars y después usa escape.
# ------------------------------------------------------------
def _xml_attr(value) -> str:
    return escape(filter_xml10_chars(value), quote=True)


# ------------------------------------------------------------
# Protege un escalar para contenido CDATA y devuelve siempre str. No tiene
# efectos ni errores relevantes: filtra XML 1.0 con filter_xml10_chars y divide
# el cierre reservado para que el texto remoto no pueda terminar la sección.
# ------------------------------------------------------------
def _xml_cdata(value) -> str:
    return filter_xml10_chars(value).replace("]]>", "]]]]><![CDATA[>")

# ------------------------------------------------------------
# Construye y devuelve el RSS Torznab para una lista de snapshots y su query. No
# modifica DB; registra cada resultado omitido por tamaño inválido, escapa XML,
# publica bytes exactos, freeleech, swarm y temporadas >=0, omitiendo el sentinel
# -1. Offset/total opcionales describen la página observada por el caller. Usa
# helpers de fechas/metadata/XML y tolera opcionales corruptos.
# La temporada efectiva prevalece frente al texto original; solo snapshots sin
# evaluación permiten fallback a rangos. Una revisión negativa no revive texto.
# Audio-only reconocido no es un release de vídeo: se omite sin borrar la ficha. Un especial
# S00 sin episodio concreto tampoco se publica (Sonarr lo tomaría como todos los especiales).
# No exige TVDB para publicar temporada; episodios explícitos vienen del snapshot.
# El título y los marcadores de subtítulos se calculan con sonarr_parser_title,
# compartido con la ficha, sin alterar el snapshot de la WebUI.
# ------------------------------------------------------------
def generate_torznab_xml(torrents: list, query: str, *, offset=None, total=None) -> str:
    xml_items = ""
    page_xml = (f'<torznab:response offset="{_xml_attr(offset)}" total="{_xml_attr(total)}"/>'
                if offset is not None and total is not None else "")
    for t in torrents:
        if t.get('video_eligible') is False or audio_only_snapshot(t.get('file_entries_json')):
            continue
        if _special_without_episode(t):
            continue
        try:
            size_bytes = int(t.get("size_bytes"))
        except (TypeError, ValueError):
            size_bytes = 0
        if size_bytes <= 1:
            logger.warning(
                "⚠️ [TORZNAB] Resultado omitido por tamaño desconocido o inválido: "
                f"guid={t.get('guid')}"
            )
            continue

        pub_date = _format_torznab_date(t.get("published_at") or t.get("publish_date"))
        pub_date_xml = f"\n            <pubDate>{_xml_attr(pub_date)}</pubDate>" if pub_date else ""

        freeleech_until = _as_utc_naive_datetime(t.get("freeleech_until"))
        tracker_freeleech = t.get("tracker_freeleech")
        now_utc = _utcnow_naive()
        if tracker_freeleech is None:
            is_freeleech = bool(freeleech_until and now_utc < freeleech_until)
        else:
            is_freeleech = bool(tracker_freeleech) and bool(
                freeleech_until is None or now_utc < freeleech_until
            )
        dl_factor = 0 if is_freeleech else 1
            
        extra_attrs = ""
        tvdb_id = t.get('tvdb_id')
        if tvdb_id and str(tvdb_id).lower() not in ["null", "none", ""]:
            extra_attrs += f'\n            <torznab:attr name="tvdbid" value="{_xml_attr(tvdb_id)}" />'

        if is_freeleech:
            extra_attrs += '\n            <torznab:attr name="freeleech" value="1" />'

        info_hash = t.get('info_hash')
        if info_hash:
            extra_attrs += f'\n            <torznab:attr name="infohash" value="{_xml_attr(info_hash)}" />'
            
        season_range = effective_season_range(t)
        seasons = (list(range(season_range[0], season_range[1] + 1))
                   if season_range and season_range[1] - season_range[0] < 64 else [])
        for s in seasons:
            extra_attrs += f'\n            <torznab:attr name="season" value="{_xml_attr(s)}" />'

        for ep in _published_episodes(t):
            extra_attrs += f'\n            <torznab:attr name="episode" value="{_xml_attr(ep)}" />'

        tags = t.get('tags')
        if tags:
            try:
                parsed_tags = json.loads(tags) if isinstance(tags, str) else tags
                if isinstance(parsed_tags, list):
                    for tag in parsed_tags[:12]:
                        extra_attrs += f'\n            <torznab:attr name="tag" value="{_xml_attr(tag)}" />'
            except Exception:
                pass

        metadata = parse_tracker_metadata(t.get("tracker_metadata"))
        stats = metadata.get("stats") if isinstance(metadata.get("stats"), dict) else metadata
        for source_key, torznab_name in (("file_count", "files"), ("grabs", "grabs"), ("uploader", "poster")):
            metadata_value = stats.get(source_key) if isinstance(stats, dict) else None
            if metadata_value not in (None, ""):
                extra_attrs += (
                    f'\n            <torznab:attr name="{torznab_name}" '
                    f'value="{_xml_attr(metadata_value)}" />'
                )

        tracker_seeders = t.get("tracker_seeders", t.get("seeders"))
        tracker_leechers = t.get("tracker_leechers", t.get("leechers"))
        normalized_seeders = None
        normalized_leechers = None
        if tracker_seeders is not None:
            try:
                normalized_seeders = max(0, int(tracker_seeders))
                extra_attrs += f'\n            <torznab:attr name="seeders" value="{normalized_seeders}" />'
            except (TypeError, ValueError):
                pass
        if tracker_leechers is not None:
            try:
                normalized_leechers = max(0, int(tracker_leechers))
                extra_attrs += f'\n            <torznab:attr name="leechers" value="{normalized_leechers}" />'
            except (TypeError, ValueError):
                pass
        if normalized_seeders is not None and normalized_leechers is not None:
            extra_attrs += (
                f'\n            <torznab:attr name="peers" '
                f'value="{normalized_seeders + normalized_leechers}" />'
            )

        download_url = t.get("download_url") or ""
        title = sonarr_parser_title(t.get('title'), tracker_metadata=metadata,
            tags=tags, has_tags_override=t.get('has_tags_override', False))
        
        xml_items += f"""
        <item>
            <title><![CDATA[{_xml_cdata(title)}]]></title>
            <guid isPermaLink="false">{_xml_attr(t.get('guid'))}</guid>
            <link><![CDATA[{_xml_cdata(download_url)}]]></link>{pub_date_xml}
            <description><![CDATA[{_xml_cdata(t.get('description') or 'Torrent')}]]></description>
            <enclosure url="{_xml_attr(download_url)}" length="{size_bytes}" type="application/x-bittorrent" />
            <torznab:attr name="category" value="5070" />
            <torznab:attr name="size" value="{size_bytes}" />
            <torznab:attr name="downloadvolumefactor" value="{dl_factor}" />
            <torznab:attr name="uploadvolumefactor" value="1" />{extra_attrs}
        </item>"""
        
    return f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:torznab="http://torznab.com/schemas/2015/feed">
        <channel>
            <title>Kitsunarr Multi-Indexer</title>
            <description>Resultados para '{_xml_attr(query)}'</description>
            {page_xml}
            <language>es-es</language>
            {xml_items}
        </channel>
    </rss>
    """


# ------------------------------------------------------------
# Adaptador Torznab sobre upsert_search_snapshot: serializa la escritura por
# ficha, proyecta decisiones vigentes y confirma atómicamente. Recibe snapshot,
# indexador y URL; devuelve flags y actualiza result para publicar. Sin HTTP;
# errores revierten la transacción. system_api_key es compatibilidad de firma,
# nunca se persiste: el endpoint incorpora la credencial al enlace de salida.
# seed_query_identity añade solo hipótesis en la misma transacción. La primera
# respuesta y posteriores usan canónico si ya existe identidad acreditada;
# ID/S se insertan independientemente, conservando snapshot y sin esperar al worker.
# Incluye la procedencia de tags que el RSS necesita para respetar los manuales.
# ------------------------------------------------------------
def _upsert_and_enrich_torznab_result(
    result: dict,
    indexer_identifier: str,
    indexer_name: str,
    base_url: str,
    system_api_key: str,
    search_context=None,
) -> tuple[bool, bool]:
    with catalog_session(engine, write=True) as session:
        db_t, created, updated = upsert_search_snapshot(
            session, result, indexer_identifier, indexer_name, base_url)
        from services.metadata.query_identity import seed_query_identity
        seed_query_identity(session, db_t, search_context)
        logger.debug("[CACHE] [TORZNAB] Snapshot | guid=%s | creado=%s | actualizado=%s",
                    db_t.guid, created, updated)
        result["original_title"] = db_t.original_title
        projected = torrent_projection(db_t, session)
        # Un ID legacy no acredita la validación biblioteca+episodios del flujo
        # actual. Solo el vínculo neutral confirmado puede anunciar identidad.
        effective_id = projected.get("tvdb_id")
        effective_season = projected.get("parsed_season", db_t.parsed_season)
        result["title"] = projected.get("publication_title") or _compose_sonarr_title(
            db_t.original_title, db_t.enriched_title, effective_id, effective_season)
        result["tvdb_id"] = effective_id
        # Solo el maestro neutral acreditado permite excluir por identidad.
        result["confirmed_tvdb_id"] = (
            _safe_int(effective_id) if projected.get("metadata_source") == "sonarr" else None
        )
        result["normalization_source"] = db_t.normalization_source
        result['normalization_status'] = db_t.normalization_status
        result['season_evaluated'] = bool(db_t.normalization_updated_at or db_t.normalization_source == 'manual')
        result["freeleech_until"] = db_t.freeleech_until
        result["tracker_freeleech"] = db_t.tracker_freeleech
        result["parsed_season"] = projected.get("parsed_season", db_t.parsed_season)
        result["covered_episodes"] = projected.get("covered_episodes")
        result["info_hash"] = db_t.info_hash
        result["tags"] = db_t.tags_override if db_t.tags_override is not None else db_t.tags
        result["has_tags_override"] = db_t.tags_override is not None
        result["description"] = (
            db_t.description_override
            if db_t.description_override is not None
            else db_t.description
        )
        result["size_bytes"] = db_t.size_bytes
        result["published_at"] = db_t.published_at
        result["tracker_seeders"] = db_t.tracker_seeders
        result["tracker_leechers"] = db_t.tracker_leechers
        result["tracker_metadata"] = db_t.tracker_metadata_json


    return created, updated


# ------------------------------------------------------------
# Relee las fichas de ESTA respuesta tras el raspado para reflejar identidades
# confirmadas por el worker mientras se obtenían otras páginas. Solo SELECT y
# proyección, sin sembrar hipótesis ni cambiar revisiones/frescura. Borrados
# concurrentes se omiten. Reconstruye tamaño/swarm/técnica desde GUIDs sin
# payloads retenidos; database_call cierra sesión fuera del loop.
# Añade elegibilidad de vídeo a partir de archivos observados y procedencia de
# tags para respetar overrides de subtítulos al serializar, sin alterar SQL.
# ------------------------------------------------------------
def _refresh_torznab_results(results):
    refreshed = []
    with catalog_session(engine) as session:
        for result in results:
            row = session.get(TorrentCache, result['guid'])
            if row is None:
                continue
            result = dict(result)
            result.update(original_title=row.original_title, size_bytes=row.size_bytes,
                video_eligible=not audio_only_snapshot(row.file_entries_json),
                published_at=row.published_at, tracker_seeders=row.tracker_seeders,
                tracker_leechers=row.tracker_leechers, tracker_metadata=row.tracker_metadata_json,
                tracker_freeleech=row.tracker_freeleech, freeleech_until=row.freeleech_until,
                info_hash=row.info_hash,
                tags=row.tags_override if row.tags_override is not None else row.tags,
                has_tags_override=row.tags_override is not None,
                description=row.description_override if row.description_override is not None else row.description)
            projected = torrent_projection(row, session)
            identifier = projected.get('tvdb_id')
            result['tvdb_id'] = identifier
            result['confirmed_tvdb_id'] = _safe_int(identifier) if projected.get('metadata_source') == 'sonarr' else None
            result['parsed_season'] = projected.get('parsed_season', row.parsed_season)
            result['covered_episodes'] = projected.get('covered_episodes')
            result['normalization_source'] = row.normalization_source
            result['normalization_status'] = row.normalization_status
            result['season_evaluated'] = bool(row.normalization_updated_at or row.normalization_source == 'manual')
            result['season_source'] = projected.get('season_source', row.normalization_source)
            result['title'] = projected.get('publication_title') or _compose_sonarr_title(
                row.original_title, row.enriched_title, identifier, result['parsed_season'])
            refreshed.append(result)
    return refreshed


# ------------------------------------------------------------
# Indica si dos fichas de la misma serie compiten por los mismos episodios: comparten
# temporada y, en los especiales, también episodio si ambas lo declaran. Función pura.
# Depende de effective_season_range y _published_episodes. La usa _sonarr_feed.
# ------------------------------------------------------------
def _competes(first, second):
    a, b = effective_season_range(first), effective_season_range(second)
    if not a or not b or a[0] > b[1] or b[0] > a[1]:
        return False
    if a == b == (0, 0):
        one, two = _published_episodes(first), _published_episodes(second)
        return not one or not two or bool(set(one) & set(two))
    return True


# ------------------------------------------------------------
# Series de la biblioteca de Sonarr con alguna ficha identificada y publicada en los
# últimos RSS_DAYS días. Recibe sesión e indexadores; devuelve {series_id: tvdb}. Solo
# lectura. La usan _sonarr_feed y complete_recent_series.
# ------------------------------------------------------------
def _recent_series(session, active_indexers):
    return dict(session.exec(select(Series.id, Series.tvdb_id).join(TorrentCache, TorrentCache.series_id == Series.id)
        .where(TorrentCache.indexer.in_(active_indexers), TorrentCache.identification_status == 'ready',
               Series.in_sonarr_library == True, Series.tvdb_id.is_not(None),
               TorrentCache.published_at >= _utcnow_naive() - timedelta(days=RSS_DAYS)).distinct()).all())


# ------------------------------------------------------------
# Series ya buscadas enteras en todos los indexadores recibidos, como conjunto de
# TVDB; `since` exige que terminara después de ese instante. Solo lectura. La usan
# _sonarr_feed, complete_recent_series y _shared_series_search.
# ------------------------------------------------------------
def _searched_series(session, active_indexers, since=None):
    found = {}
    for identifier, tvdb in session.exec(select(SeriesSearch.identifier, SeriesSearch.tvdb_id)
                                         .where(SeriesSearch.identifier.in_(active_indexers),
                                                SeriesSearch.completed_at >= (since or datetime.min))):
        found.setdefault(tvdb, set()).add(identifier)
    return {tvdb for tvdb, identifiers in found.items() if identifiers >= set(active_indexers)}


# ------------------------------------------------------------
# Temporadas que Sonarr pidió y recibió incompletas, aún en plazo: {tvdb: conjunto},
# con -1 si pidió la serie entera. Solo lectura. La usan _sonarr_feed y
# complete_recent_series.
# ------------------------------------------------------------
def _owed_seasons(session, active_indexers):
    owed = {}
    for tvdb, seasons in session.exec(select(SeriesSearch.tvdb_id, SeriesSearch.owed_seasons).where(
            SeriesSearch.identifier.in_(active_indexers), SeriesSearch.owed_until >= _utcnow_naive())):
        owed.setdefault(tvdb, set()).update(seasons or ())
    return owed


# ------------------------------------------------------------
# Anota que Sonarr recibió una respuesta incompleta, para ofrecerle por RSS lo que
# llegue tarde: la temporada pedida o, si no indica ninguna, la serie entera. Sonarr pide
# los episodios de anime por un número que no permite saber su temporada. Recibe el
# contexto, el TVDB y los indexadores. Transacción propia. La usa torznab_endpoint.
# ------------------------------------------------------------
def _owe_to_sonarr(context, tvdb, active_indexers):
    seasons = {-1 if context.season is None else context.season}
    with catalog_session(engine, write=True) as session:
        now = _utcnow_naive()
        for identifier in active_indexers:
            row = session.get(SeriesSearch, (identifier, tvdb)) or SeriesSearch(identifier=identifier, tvdb_id=tvdb)
            known = set(row.owed_seasons or ()) if row.owed_until and row.owed_until >= now else set()
            row.owed_seasons, row.owed_until = sorted(known | seasons), now + RSS_OWED
            session.add(row)


# ------------------------------------------------------------
# Contenido del RSS de Sonarr, sin consultar el tracker. Sonarr solo compara lo que
# recibe junto, así que cada ficha confirmada de los últimos RSS_DAYS días sale con
# todas las que compiten con ella, también las antiguas. Una serie espera a tener su
# búsqueda completa, y todo el RSS a que se identifiquen las fichas recién llegadas
# (como mucho RSS_SETTLE): una versión mejor podría estar entre ellas. Primero van las
# temporadas que una búsqueda de Sonarr recibió incompletas y después las novedades, de
# más nueva a más antigua; los grupos nunca se cortan para caber en RSS_ITEMS.
# Sin novedades devuelve solo una entrada informativa que no es una descarga, porque
# Sonarr rechaza un indexador cuyo RSS llega vacío. Solo lectura. Depende de
# _refresh_torznab_results, _owed_seasons y _competes. La usa torznab_endpoint con
# database_call.
# ------------------------------------------------------------
def _sonarr_feed(active_indexers):
    now = _utcnow_naive()
    oldest = now - timedelta(days=RSS_DAYS)
    with catalog_session(engine) as session:
        settling = session.exec(select(TorrentCache.guid).where(TorrentCache.first_seen_at >= now - RSS_SETTLE,
            or_(TorrentCache.identification_status == 'pending', TorrentCache.normalization_status == 'pending'))
            .limit(1)).first()
        searched = _searched_series(session, active_indexers)
        owed = _owed_seasons(session, active_indexers)
        found = _recent_series(session, active_indexers)
        found.update(session.exec(select(Series.id, Series.tvdb_id).where(
            Series.in_sonarr_library == True, Series.tvdb_id.in_(list(owed)))).all() if owed else [])
        series = [] if settling else [number for number, tvdb in found.items() if tvdb in searched]
        guids = session.exec(select(TorrentCache.guid).where(TorrentCache.series_id.in_(series),
            TorrentCache.indexer.in_(active_indexers), TorrentCache.identification_status == 'ready',
            TorrentCache.normalization_status == 'ready', TorrentCache.parsed_season >= 0)
            .order_by(TorrentCache.published_at.desc().nulls_last(), TorrentCache.guid.desc())).all() if series else []
    rows = [row for row in _refresh_torznab_results([{'guid': guid} for guid in guids])
            if row['confirmed_tvdb_id'] and row['video_eligible'] and (row['size_bytes'] or 0) > 1
            and not _special_without_episode(row)]
    late = [row for row in rows if owed.get(row['confirmed_tvdb_id'], set()) & {-1, row['parsed_season']}]
    feed = {}
    for new in late + [row for row in rows if row['published_at'] and row['published_at'] >= oldest]:
        if new['guid'] in feed:
            continue
        group = {row['guid']: row for row in rows
                 if row['confirmed_tvdb_id'] == new['confirmed_tvdb_id'] and _competes(new, row)}
        if len(feed.keys() | group.keys()) <= RSS_ITEMS:
            feed.update(group)
        else:
            logger.info('Grupo fuera del RSS por tamaño | tvdb=%s | fichas=%s', new['confirmed_tvdb_id'], len(group),
                extra={'category': 'TORZNAB'})
    return list(feed.values()) or [dict(guid='KITSUNARR-RSS', title='KITSUNARR - Sin novedades en la biblioteca',
                                        size_bytes=1024, published_at=oldest)]


# ------------------------------------------------------------
# Añade fichas descubiertas por foro que ya tengan el ID solicitado acreditado,
# incluidas traducciones que el listado del tracker no devolvería por nombre.
# Solo Sonarr por ID inequívoco y trackers activos; no amplía búsquedas de texto
# interactivas/RSS. Relectura posterior revalida procedencia y aplica filtros.
# No raspa, no asigna identidad, no modifica filas ni conserva payloads.
# ------------------------------------------------------------
def _include_forum_results(results, tvdb_id, active_indexers):
    if tvdb_id is None:
        return results
    from core.database.models import TorrentForumEvidence
    merged = {item['guid']: item for item in results}
    with catalog_session(engine) as session:
        for row in session.exec(select(TorrentCache).join(TorrentForumEvidence,
                TorrentForumEvidence.torrent_guid == TorrentCache.guid).join(Series,
                Series.id == TorrentCache.series_id).where(Series.tvdb_id == tvdb_id,
                TorrentCache.identification_status == 'ready', TorrentCache.indexer.in_(active_indexers))):
            if torrent_projection(row, session).get('tvdb_id') == str(tvdb_id):
                merged.setdefault(row.guid, {'guid': row.guid})
    return list(merged.values())

# ------------------------------------------------------------
# Respuesta de reserva con el tracker caído: añade las fichas ya identificadas
# (ready) de la serie pedida por TVDB en los trackers activos. Solo búsquedas
# por ID; texto libre y RSS no tienen una serie inequívoca. Sin red ni
# escrituras; la relectura posterior (_refresh_torznab_results) y
# matches_search aplican temporada, episodio y tamaño como en una búsqueda
# normal. La usa torznab_endpoint cuando availability marca el tracker caído.
# ------------------------------------------------------------
def _include_cached_results(results, tvdb_id, active_indexers):
    if tvdb_id is None:
        return results
    merged = {item['guid']: item for item in results}
    with catalog_session(engine) as session:
        for row in session.exec(select(TorrentCache).join(Series, Series.id == TorrentCache.series_id).where(
                Series.tvdb_id == tvdb_id, TorrentCache.identification_status == 'ready',
                TorrentCache.indexer.in_(active_indexers))):
            if torrent_projection(row, session).get('tvdb_id') == str(tvdb_id):
                merged.setdefault(row.guid, {'guid': row.guid})
    return list(merged.values())

# ------------------------------------------------------------
# Ámbito de una petición de episodio suelto (search.episode_request). Devuelve
# (es_episodio, tvdb para leer la caché o None). Por parámetros (ep, absoluto,
# fecha) usa el TVDB de la petición. Con texto, resuelve la base sin la marca de
# episodio contra la biblioteca de Sonarr (resolve_search, sin tracker): un número
# suelto final solo cuenta como episodio si la base es una serie inequívoca y el
# texto completo no lo es (p. ej. un título que acaba en cifra). Si los dos
# resuelven la MISMA serie (Sonarr pide «Nombre 02» para anime), el número es
# episodio salvo que el texto completo sea un nombre o alias de esa serie
# (un título que acaba en número). Con el catálogo ocupado (p. ej. identificando
# fichas) lo reintenta CATALOG_RETRIES veces; si sigue sin responder, la búsqueda
# queda igual.
# Usa: episode_request, resolve_search, identity.title_key. La usa torznab_endpoint.
# ------------------------------------------------------------
async def _episode_scope(context, catalog):
    episode, base = episode_request(context)
    if episode and base is None:
        return True, context.tvdb_id
    if base is None or context.tvdb_id is not None:
        return episode, context.tvdb_id
    full = context.query_candidates
    full_known = bool(full and full.obvious_id)
    for attempt in range(CATALOG_RETRIES + 1):
        try:
            resolved = await resolve_search(SearchContext(action='search', text=base, tracker_query=base), engine, catalog)
        except SearchError:
            resolved = None
        found = getattr(resolved, 'query_candidates', None)
        if found is not None or catalog is None or attempt == CATALOG_RETRIES:
            break
        await asyncio.sleep(CATALOG_RETRY_SECONDS)
    tvdb = found.obvious_id if found else None
    if full_known and not episode:
        if tvdb is None or tvdb != full.obvious_id:
            return False, None
        from services.metadata.identity import title_key
        names = {title_key(name) for row in full.candidates if row.tvdb_id == tvdb
                 for name in (row.title, *(row.aliases or ()))}
        return (False, None) if title_key(context.text) in names else (True, tvdb)
    return (episode or tvdb is not None), tvdb


# ------------------------------------------------------------
# Indica si la serie se buscó entera hace menos de SERIES_REFRESH_SECONDS. Abre su
# propia sesión. La usa _shared_series_search mediante database_call.
# ------------------------------------------------------------
def _searched_recently(tvdb, active_indexers):
    with catalog_session(engine) as session:
        return tvdb in _searched_series(session, active_indexers,
                                        _utcnow_naive() - timedelta(seconds=SERIES_REFRESH_SECONDS))


# ------------------------------------------------------------
# Búsqueda compartida de la serie para las peticiones de episodio. La primera
# petición de episodio de una serie sin búsqueda reciente lanza en segundo plano la
# búsqueda de la serie completa (equivale a tvsearch con tvdbid y sin temporada) en
# el supervisor: raspa, guarda y despierta al worker una sola vez aunque Sonarr
# pregunte por cada episodio y cada alias. Devuelve la tarea si sigue en curso, o
# None si hay una completa reciente (SERIES_REFRESH_SECONDS, guardada en la base de
# datos), si la anterior falló hace menos de COMPLETE_RETRY_SECONDS o si no se pudo
# resolver/admitir.
# Una búsqueda de temporada real comparte el mismo trabajo (search_key ignora la
# numeración). Un supervisor lleno libera la serie para reintentarlo más tarde.
# Efectos: red del tracker vía supervisor, commits y logs. Usa resolve_search,
# parse_search, search_key, _run_torznab_search. La usa torznab_endpoint.
# ------------------------------------------------------------
async def _shared_series_search(supervisor, tvdb, catalog, active_indexers, base_url, connection):
    loop = asyncio.get_running_loop()
    now = loop.time()
    scope = (str(engine.url), base_url, str(tvdb))
    for saved, (started, task) in tuple(_series_refresh.items()):
        if task.done() and now - started >= COMPLETE_RETRY_SECONDS:
            del _series_refresh[saved]
    started, task = _series_refresh.get(scope, (None, None))
    if task is not None and not task.done():
        return task
    if started is not None or await database_call(_searched_recently, tvdb, [item['identifier'] for item in active_indexers]):
        return None
    try:
        series = await resolve_search(parse_search({'t': 'tvsearch', 'tvdbid': str(tvdb)}), engine, catalog)
    except SearchError:
        return None
    key = search_key(series, active_indexers, (str(engine.url), base_url), connection)

    # Espera el trabajo supervisado completo; si no hay hueco, permite reintentar.
    async def run():
        try:
            await supervisor.collect(key, bind(_run_torznab_search, series, active_indexers, base_url),
                                     loop.time() + WORK_SECONDS)
        except SearchBusy:
            _series_refresh.pop(scope, None)

    task = asyncio.create_task(run(), name='kitsunarr-series-search')
    _series_refresh[scope] = (now, task)
    logger.info('Búsqueda de la serie lanzada por peticiones de episodio | tvdb=%s', tvdb,
        extra={'category': 'TORZNAB'})
    return task


# ------------------------------------------------------------
# Produce fichas sin conservar Request/Response. Recibe contexto/configuración
# copiados y plazo operativo; emite GUID tras commit, avisa al worker y conserva
# parciales. Retiene solo GUIDs, sin cortar fichas por cantidad. Cancelación
# drena SQL; depende de search_context_indexer y writer. Plazo operativo finito.
# ------------------------------------------------------------
async def _collect_torznab_search(context, active_indexers, base_url, system_api_key, deadline, emit=None):
    effective_query, query = context.tracker_query, context.text
    all_results = []
    seen_guids = set()
    cache_inserts = 0
    cache_updates = 0
    failures = 0
    completed_indexers = 0
    partial = False

    for idx_conf in active_indexers:
        if asyncio.get_running_loop().time() >= deadline:
            partial = True
            break
        indexer = indexer_manager.get_indexer(idx_conf["identifier"])
        if not indexer:
            failures += 1
            partial = True
            continue

        cookie = (
            decrypt_secret(idx_conf["cookie_string"])
            if idx_conf["cookie_string"]
            else ""
        )

        try:
            # ------------------------------------------------
            # Confirma una ficha del indexador actual y despierta el worker
            # después del commit/drenaje. Captura valores de esta búsqueda;
            # no crea tareas. Cuenta/retiene solo fichas confirmadas, incluso
            # si una página posterior falla. No filtra identidad hasta releer.
            # ------------------------------------------------
            async def consume(result):
                nonlocal cache_inserts, cache_updates
                guid = result.get('guid')
                if not guid or guid in seen_guids:
                    return
                try:
                    created, updated = await database_call(_upsert_and_enrich_torznab_result,
                        result=result, indexer_identifier=idx_conf['identifier'],
                        indexer_name=idx_conf['name'], base_url=base_url,
                        system_api_key=system_api_key, search_context=context)
                finally:
                    wake_worker('ficha confirmada o escritura drenada desde Sonarr')
                cache_inserts += int(created)
                cache_updates += int(updated)
                logger.debug('Ficha confirmada y worker avisado | guid=%s | creado=%s | actualizado=%s',
                    guid, created, updated, extra={'category': 'CACHE'})
                seen_guids.add(guid)
                if emit is not None and (_safe_int(result.get('size_bytes')) or 0) > 1:
                    emit(guid)
                all_results.append({'guid': guid})

            # Aliases acreditados comparten deadline y se deduplican antes de SQL.
            results = await search_context_indexer(indexer, context, cookie, deadline, on_result=consume)
            partial = partial or results.partial

            logger.info('Indexador terminado | indexador=%s | consulta=%s | fichas=%s | parcial=%s',
                idx_conf['name'], effective_query or query or 'novedades', len(results),
                'sí' if results.partial else 'no', extra={'category': 'TORZNAB'})

            for result in results:
                await consume(result)

            completed_indexers += 1
        except asyncio.CancelledError:
            wake_worker("búsqueda Sonarr cancelada tras posible persistencia")
            raise
        except TrackerUnavailable:
            failures += 1
            partial = True
            logger.warning('Tracker no disponible; se responderá con la caché | indexador=%s',
                idx_conf['name'], extra={'category': 'TORZNAB'})
        except Exception as exc:
            failures += 1
            partial = True
            logger.error(
                f"❌ [INDEXER] Error buscando en el indexador "
                f"'{idx_conf['name']}': {type(exc).__name__}"
            )

    if cache_inserts or cache_updates:
        logger.info('Caché de torrents actualizada | nuevas=%s | actualizadas=%s',
            cache_inserts, cache_updates, extra={'category': 'CACHE'})

    wake_worker(f"búsqueda Sonarr '{effective_query or query or 'vacía'}'")

    return all_results, partial, bool(failures and not completed_indexers and not all_results)


# ------------------------------------------------------------
# Adapta productor a SearchJobs, sin Request/API key. Devuelve flags y emite
# GUIDs confirmados; snapshots se liberan al terminar. Propaga cancelación.
# sonarr_work da prioridad a sus peticiones y hace ceder al resto hasta terminar;
# background=True la deja como trabajo de fondo. Una búsqueda por TVDB recorre toda la
# serie: si acaba sin cortes queda anotada como completa para el RSS.
# ------------------------------------------------------------
async def _run_torznab_search(context, active_indexers, base_url, emit, deadline, *, background=False):
    with priority(BACKGROUND) if background else sonarr_work():
        _, partial, failed = await _collect_torznab_search(
            context, active_indexers, base_url, '', deadline, emit)
    if context.tvdb_id and not partial and not failed:
        await database_call(_mark_series_searched, context.tvdb_id, [item['identifier'] for item in active_indexers])
    return partial, failed


# ------------------------------------------------------------
# Anota que la serie ya se buscó entera en los indexadores recibidos. Transacción
# propia. La usa _run_torznab_search mediante database_call.
# ------------------------------------------------------------
def _mark_series_searched(tvdb, identifiers):
    with catalog_session(engine, write=True) as session:
        for identifier in identifiers:
            row = session.get(SeriesSearch, (identifier, int(tvdb))) or SeriesSearch(identifier=identifier, tvdb_id=int(tvdb))
            row.completed_at = _utcnow_naive()
            session.add(row)


# ------------------------------------------------------------
# Lee de la base de datos la clave de API, la conexión con Sonarr y los indexadores
# activos, con la cookie cifrada. Solo lectura. La usan torznab_endpoint y
# complete_recent_series.
# ------------------------------------------------------------
def _search_settings():
    with Session(engine) as session:
        config = session.exec(select(SystemConfig)).first()
        rows = session.exec(select(IndexerConfig).where(
            or_(IndexerConfig.is_enabled == True, IndexerConfig.is_enabled == None))).all()
        return (config.api_key if config else '', (config.sonarr_url, config.sonarr_key) if config else None,
                [dict(identifier=row.identifier, name=row.name, cookie_string=row.cookie_string) for row in rows])


# ------------------------------------------------------------
# Busca enteras, de una en una y como trabajo de fondo, las series con novedades o con
# una búsqueda de Sonarr incompleta que aún no lo están; hasta entonces el RSS no las
# ofrece. Recibe la app y `tried` ({tvdb: instante}), memoria del llamador que espacia los reintentos. Usa los huecos
# de la WebUI en SearchJobs para no ocupar los de Sonarr. Un catálogo o supervisor
# ocupado se reintenta más tarde. Efectos: red del tracker, fichas guardadas y logs.
# Depende de resolve_search y _run_torznab_search. La usa RecentUploads.run.
# ------------------------------------------------------------
async def complete_recent_series(app, tried):
    _, connection, active_indexers = await database_call(_search_settings)
    identifiers = [item['identifier'] for item in active_indexers]
    # Lee las series pendientes en una sesión corta. La usa solo esta función.
    def pending():
        with catalog_session(engine) as session:
            return sorted((set(_recent_series(session, identifiers).values()) | set(_owed_seasons(session, identifiers)))
                          - _searched_series(session, identifiers))
    loop = asyncio.get_running_loop()
    for tvdb in await database_call(pending) if identifiers else []:
        if is_worker_paused():
            return
        if loop.time() - tried.get(tvdb, -COMPLETE_RETRY_SECONDS) < COMPLETE_RETRY_SECONDS:
            continue
        tried[tvdb] = loop.time()
        logger.info('Búsqueda completa de una serie pendiente | tvdb=%s', tvdb, extra={'category': 'INDEXER'})
        try:
            context = await resolve_search(parse_search({'t': 'tvsearch', 'tvdbid': str(tvdb)}), engine, app.state.sonarr_catalog)
            await app.state.search_jobs.collect(search_key(context, active_indexers, (str(engine.url), ''), connection),
                bind(_run_torznab_search, context, active_indexers, '', background=True),
                loop.time() + WORK_SECONDS, interactive=True)
        except (SearchError, SearchBusy) as error:
            logger.info('Búsqueda completa aplazada | tvdb=%s | motivo=%s', tvdb, type(error).__name__,
                extra={'category': 'INDEXER'})


# ------------------------------------------------------------
# Atiende caps/search/tvsearch a partir del Request y devuelve una Response XML.
# Valida el contexto y resuelve ID mediante catálogo Sonarr, nunca por browse.
# Lee configuración/query en una Session corta, cierra antes de cada await y usa
# _upsert_and_enrich_torznab_result para una transacción breve por resultado. Sus
# efectos son red, commits, logs y wake_worker; aísla fallos por indexador, pero
# deja que errores de la lectura inicial se propaguen al handler global. Tiempo
# compartido entre proveedores; no ejecuta IA ni comandos Sonarr. Paginación
# sobre resultados válidos observados; parcial explícito ante fallos/deadline.
# SearchJobs separa espera HTTP90s y trabajo 15 min; timeout/desconexión no lo
# cancelan. Lifespan cancela/drena; respuesta relee GUIDs confirmados.
# Consume fichas progresivas: commit y wake antes de continuar raspando. No
# espera identificación solo con margen: máximo 10s, reserva 5s dentro del plazo
# normal. RSS queda excluido y mantiene validación rápida; relectura final vigente.
# RSS sin texto/ID responde con _sonarr_feed, sin tracker ni errores: Sonarr dejaría
# de pedirlo durante horas. Con el tracker caído (availability) una búsqueda por
# ID añade las fichas en caché de la serie y responde como parcial; sin caché
# sigue devolviendo el error 503 para que Sonarr sepa que la búsqueda falló. Conserva productor/pacing/raspado y no inventa ítems.
# Consultas resueltas por ID sí son búsquedas deseadas aunque no traigan q.
# ------------------------------------------------------------
@router.get("")
async def torznab_endpoint(request: Request):
    params = request.query_params
    action_type = (params.get("t") or "").lower().strip()
    query = params.get("q", "")
    base_url = str(request.base_url).rstrip("/")
    deadline = asyncio.get_running_loop().time() + SEARCH_SECONDS

    if action_type == "caps":
        logger.info("🤝 [SYSTEM] Sonarr está comprobando las capacidades Torznab.")
        caps_xml = (
            '<?xml version="1.0" encoding="UTF-8"?><caps>'
            '<server version="1.0.0" title="Kitsunarr" />'
            '<limits max="100" default="50" />'
            '<registration available="no" open="no" />'
            '<searching><search available="yes" supportedParams="q" />'
            '<tv-search available="yes" supportedParams="q,season,ep,tvdbid" /></searching>'
            '<categories><category id="5000" name="TV"><subcat id="5070" name="Anime" />'
            '</category></categories></caps>'
        )
        return Response(content=caps_xml, media_type="application/xml")

    try:
        context = parse_search(params)
    except SearchError as exc:
        return Response(content=f'<error code="200" description="{_xml_attr(str(exc))}"/>',
                        media_type="application/xml", status_code=400)

    logger.info("📡 [SEARCH] Búsqueda Torznab | modo=%s | con_id=%s",
                context.action, context.tvdb_id is not None)

    if is_worker_paused():
        logger.warning(
            "⏸️ [SYSTEM] Torznab responde sin resultados: "
            "importación o mantenimiento en curso."
        )
        torznab_xml = generate_torznab_xml([], query)
        return Response(content=torznab_xml, media_type="application/xml")

    system_api_key, sonarr_connection, active_indexers = _search_settings()

    if context.categories and not set(context.categories).intersection((5000, 5070)):
        return Response(content=generate_torznab_xml([], query), media_type="application/xml")

    catalog = getattr(getattr(getattr(request, "app", None), "state", None), "sonarr_catalog", None)
    try:
        context = await resolve_search(context, engine, catalog)
    except SearchError as exc:
        logger.warning("[SEARCH] Consulta por ID no ejecutada | motivo=%s", exc.code)
        return Response(content=f'<error code="900" description="{_xml_attr(str(exc))}"/>',
                        media_type="application/xml", status_code=503)
    episode_only, cache_tvdb = await _episode_scope(context, catalog)
    effective_query = context.tracker_query
    recent_feed = (not context.text.strip() and context.tvdb_id is None
                   and not effective_query.strip())

    if not active_indexers:
        logger.error("❌ [SYSTEM] Búsqueda rechazada: no hay indexadores habilitados.")
        # 503 y no 401: Sonarr lee un 401 como API key incorrecta.
        return Response(
            content=(
                "<?xml version='1.0' encoding='UTF-8'?>"
                "<error code='910' description='No hay indexadores habilitados.'/>"
            ),
            media_type="application/xml",
            status_code=503,
        )

    supervisor = getattr(getattr(getattr(request, 'app', None), 'state', None), 'search_jobs', None)
    try:
        if recent_feed:
            all_results = await database_call(_sonarr_feed, [item['identifier'] for item in active_indexers])
            partial, failed = False, False
            logger.info('RSS respondido desde la caché | fichas=%s', len(all_results), extra={'category': 'TORZNAB'})
        elif episode_only:
            # Episodio suelto: el tracker solo tiene temporadas/partes/especiales.
            # Se responde con lo ya guardado de esa serie; la primera petición lanza una
            # única búsqueda de la serie y, mientras trabaja, cada respuesta espera hasta
            # EPISODE_HOLD_SECONDS. Solo se publican fichas ya identificadas (ready):
            # nunca una versión sin identificar que después cambie con el mismo GUID.
            task = None
            if isinstance(supervisor, SearchJobs) and cache_tvdb is not None:
                task = await _shared_series_search(supervisor, cache_tvdb, catalog, active_indexers,
                                                   base_url, sonarr_connection)
            working = task is not None and not task.done()
            if working:
                hold = max(0.0, min(EPISODE_HOLD_SECONDS, deadline - asyncio.get_running_loop().time() - 1))
                await asyncio.wait({task}, timeout=hold)
            all_results = await database_call(_include_cached_results, [], cache_tvdb,
                [item['identifier'] for item in active_indexers])
            partial, failed = bool(task is not None and not task.done()), False
            logger.info('Búsqueda de episodio respondida desde la caché | tvdb=%s | fichas=%s | serie=%s',
                cache_tvdb or 'sin identificar', len(all_results),
                'en_curso' if partial else ('terminada' if working else 'reciente'), extra={'category': 'TORZNAB'})
        elif isinstance(supervisor, SearchJobs):
            key = search_key(context, active_indexers, (str(engine.url), base_url), sonarr_connection)
            snapshot = await supervisor.collect(key,
                bind(_run_torznab_search, context, active_indexers, base_url), deadline,
                window_key=page_key(key, context), offset=context.offset)
            all_results = [{'guid': guid} for guid in snapshot.guids]
            partial, failed = snapshot.partial, snapshot.failed
        else:
            # Adaptadores directos sin lifespan conservan cancelación del caller.
            with sonarr_work():
                all_results, partial, failed = await _collect_torznab_search(
                    context, active_indexers, base_url, system_api_key, deadline)
    except SearchBusy as error:
        return Response(content=f'<error code="900" description="{_xml_attr(str(error))}"/>',
                        media_type="application/xml", status_code=503)
    down = [item['identifier'] for item in active_indexers if availability.is_down(item['identifier'])]
    if down and not recent_feed:
        all_results = await database_call(_include_cached_results, all_results, context.tvdb_id, down)
        partial = True
        logger.info('Respuesta desde caché con el tracker caído | fichas=%s', len(all_results),
            extra={'category': 'TORZNAB'})
    asked = context.tvdb_id or cache_tvdb
    if partial and asked:
        await database_call(_owe_to_sonarr, context, asked, [item['identifier'] for item in active_indexers])
    if failed and not all_results:
        return Response(content='<error code="900" description="Los indexadores no pudieron completar la búsqueda."/>',
                        media_type="application/xml", status_code=503)
    if not recent_feed:
        all_results = await database_call(_include_forum_results, all_results, context.tvdb_id,
            [item['identifier'] for item in active_indexers])
    runner = getattr(getattr(getattr(request, 'app', None), 'state', None), 'identity_runner', None)
    if not recent_feed and runner is not None and all_results:
        started = asyncio.get_running_loop().time()
        pending = await runner.progress.wait(engine, [row['guid'] for row in all_results], deadline,
            paused=is_worker_paused, configured=_configured)
        logger.info('Espera de metadatos antes de publicar | fichas=%s | segundos=%.3f | pendientes=%s | margen=%.3f',
            len(all_results), asyncio.get_running_loop().time() - started, pending,
            max(0, deadline - asyncio.get_running_loop().time()), extra={'category': 'TORZNAB'})
        all_results = await database_call(_include_forum_results, all_results, context.tvdb_id,
            [item['identifier'] for item in active_indexers])
    if not recent_feed:
        all_results = await database_call(_refresh_torznab_results, all_results)
    for row in all_results:
        row['download_url'] = f"{base_url}/api/download/{row['guid']}_base?apikey={system_api_key}"
    valid_results = [row for row in all_results
        if row.get('video_eligible') is not False
        and (_safe_int(row.get('size_bytes')) or 0) > 1 and matches_search(row, context)]
    # --------------------------------------------------------
    # Orden estable por publicación tracker (no last_scraped_at) y GUID como
    # desempate; fecha desconocida queda al final. Sin I/O ni modificación.
    # --------------------------------------------------------
    def publication_order(row):
        return (_as_utc_naive_datetime(row.get("published_at")) or datetime.min, row["guid"])

    valid_results.sort(key=publication_order, reverse=True)
    page = valid_results[context.offset:context.offset + context.limit]
    response_id = uuid.uuid4().hex[:12]
    for result in page:
        logger.debug('Resultado Torznab emitido | respuesta=%s | guid=%s | tvdb=%s | temporada=%s | fuente=%s',
            response_id, result['guid'], result.get('tvdb_id') or 'sin identificar',
            result.get('parsed_season', -1), result.get('season_source', 'sin evaluar'),
            extra={'category': 'TORZNAB'})
    logger.info('Respuesta Torznab | respuesta=%s | items=%s/%s | con_tvdb=%s | con_temporada=%s | parcial=%s',
        response_id, len(page), len(valid_results), sum(bool(row.get('tvdb_id')) for row in page),
        sum((row.get('parsed_season') if isinstance(row.get('parsed_season'), int) else -1) >= 0 for row in page),
        'sí' if partial else 'no', extra={'category': 'TORZNAB'})
    torznab_xml = generate_torznab_xml(page, effective_query, offset=context.offset, total=len(valid_results))
    return Response(content=torznab_xml, media_type="application/xml",
                    headers={"X-Kitsunarr-Partial": "true" if partial else "false"})
