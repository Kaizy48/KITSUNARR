import asyncio
import httpx
import re
import uuid
from functools import partial as bind
from fastapi import APIRouter, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field as PydanticField, StrictInt, StrictStr
from typing import Annotated, Optional
from sqlmodel import Session, select, desc, or_
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from core.database.engine import engine
from core.database.models import SystemConfig, TorrentCache, IndexerConfig
from core.app.logger import logger
from core.app.background import wake_worker
from core.app.encrypt import decrypt_secret
from core.app.indexers.manager import indexer_manager
from core.app.indexers.availability import TrackerUnavailable
from core.app.indexers.pacing import WEBUI, priority, wait_turn
from core.app.indexers.snapshots import merge_tracker_metadata_json
from services.metadata.changes import inputs as identity_inputs, invalidate_inputs
from services.metadata.presentation import torrent_projection, series_projection, attach_season_spans
from services.metadata.season_resolution import audio_only_snapshot
from services.metadata.publication import compose_publication_title, sonarr_parser_title
from services.metadata.identity_store import manual_identity, prepare_identity, input_fingerprint
from services.metadata.catalog_store import store_staged_series
from services.arr.sonarr_client import SonarrError, request_id
from services.metadata.contracts import EpisodeNumber, NormalizationDecision
from services.metadata.normalization import clean_release_text
from services.metadata.ingestion import upsert_search_snapshot
from services.metadata.catalog import CatalogError, database_call
from services.metadata.search_jobs import SearchJobs, SearchBusy, search_key, WORK_SECONDS
from services.metadata.search import (
    SearchError, parse_search, resolve_search,
    matches_search, search_context_indexer,
)
from core.database.catalog import apply_normalization_decision
from core.app.catalog_io import catalog_session
from core.database.models import Episode, Series, TorrentSeriesCandidate, TorrentCandidatePool
from sqlalchemy.orm import object_session
from sqlalchemy import delete
from services.torrent.qbittorrent import (
    QBittorrentError,
    add_torrent,
    get_all_unionfansub_torrents,
    get_torrent_telemetry,
    get_tracker_failure,
)
from services.torrent.metainfo import calculate_metainfo_hash

router = APIRouter(prefix="/api/ui", tags=["UI Torrents"])
REHYDRATE_SCRAPE_REVISION = max(
    1,
    int(getattr(indexer_manager.get_indexer("unionfansub"), "SCRAPE_REVISION", 1)),
)
REHYDRATE_TERMINAL_STATES = frozenset({"completed", "failed", "cancelled"})
REHYDRATE_TRACKER_FIELDS = (
    "source_guid",
    "tracker_title",
    "fansub_name",
    "original_title",
    "enriched_title",
    "description",
    "poster_url",
    "forum_url",
    "screenshots_json",
    "tracker_metadata_json",
    "file_entries_json",
    "size_bytes",
    "published_at",
    "tracker_freeleech",
    "freeleech_until",
    "raw_filenames",
    "tags",
    "tracker_seeders",
    "tracker_leechers",
)
_rehydrate_jobs_lock = asyncio.Lock()
_rehydrate_active_job: Optional[dict] = None
_rehydrate_last_terminal_job: Optional[dict] = None
_rehydrate_active_task: Optional[asyncio.Task] = None

DEFAULT_POSTER_PATH = "static/img/Kitsunarr-logo-512x512.png"
IMAGE_PROXY_UNION_HOSTS = frozenset({
    "torrent.unionfansub.com",
    "foro.unionfansub.com",
    "galeria.unionfansub.com",
})
IMAGE_PROXY_ALLOWED_MEDIA_TYPES = frozenset({
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/gif",
    "image/avif",
})
IMAGE_PROXY_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
IMAGE_PROXY_MAX_REDIRECTS = 3
IMAGE_PROXY_MAX_DECODED_BYTES = 12 * 1024 * 1024
IMAGE_PROXY_STREAM_CHUNK_BYTES = 64 * 1024
IMAGE_PROXY_MAX_URL_LENGTH = 4096
IMAGE_PROXY_TOTAL_TIMEOUT_SECONDS = 20.0
IMAGE_PROXY_TIMEOUT = httpx.Timeout(
    connect=5.0,
    read=10.0,
    write=5.0,
    pool=5.0,
)
IMAGE_PROXY_LIMITS = httpx.Limits(
    max_connections=4,
    max_keepalive_connections=2,
    keepalive_expiry=5.0,
)
PLACEHOLDER_POSTER_PATTERNS = (
    "noimage",
    "no-image",
    "no_image",
    "noimg",
    "nopic",
    "no-pic",
    "placeholder",
    "default",
    "sinimagen",
    "sin-imagen",
    "sin_imagen",
    "sinportada",
    "sin-portada",
    "sin_portada",
    "nocover",
    "no-cover",
    "no_cover",
    "noposter",
    "no-poster",
    "no_poster",
    "missing",
    "images/smilies/smile.png",
)

# ------------------------------------------------------------
# Devuelve el instante UTC actual como datetime naive, que es la convención de
# las columnas SQLite de este módulo. No recibe entradas ni produce efectos,
# no lanza errores esperados y usa datetime aware para evitar utcnow deprecado.
# ------------------------------------------------------------
def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ------------------------------------------------------------
# Serializa un modelo SQLModel a dict sin warnings de Pydantic 2 y conserva
# compatibilidad con runtimes antiguos. Recibe un modelo, devuelve una copia,
# no muta estado ni hace I/O y propaga errores del serializador disponible.
# ------------------------------------------------------------
def _model_dump(model) -> dict:
    modern_dump = getattr(model, "model_dump", None)
    if callable(modern_dump):
        return modern_dump()
    return model.dict()


# ------------------------------------------------------------
# Construye la respuesta local de reserva del proxy de imágenes. No recibe
# entradas, devuelve el PNG de Kitsunarr con nosniff y abre el fichero al enviar
# la respuesta; FileResponse puede propagar errores si el asset local no existe.
# Depende de DEFAULT_POSTER_PATH y se usa ante URL, red, MIME o tamaño inválidos.
# ------------------------------------------------------------
def _poster_fallback_response() -> FileResponse:
    return FileResponse(
        DEFAULT_POSTER_PATH,
        media_type="image/png",
        headers={"X-Content-Type-Options": "nosniff"},
    )

# ------------------------------------------------------------
# Recibe URL de portada opcional y devuelve si está vacía o coincide con patrones
# de marcador Union Fansub. Para otros orígenes devuelve False; es una heurística
# pura sobre texto, no valida seguridad/MIME ni realiza HTTP. Depende de
# PLACEHOLDER_POSTER_PATTERNS.
# ------------------------------------------------------------
def _is_placeholder_poster_url(url: str) -> bool:
    if not url:
        return True
    lowered = url.lower()
    if "unionfansub" not in lowered:
        return False
    return any(pattern in lowered for pattern in PLACEHOLDER_POSTER_PATTERNS)


# ------------------------------------------------------------
# Valida y clasifica un destino remoto del proxy. Recibe una URL absoluta y
# devuelve (URL normalizada, origen unionfansub|thetvdb) solo para HTTPS sin
# credenciales, puerto, fragmento, controles ni hosts fuera de las allowlists;
# no hace I/O ni DNS y convierte errores de parseo en None. Depende de urlsplit
# y httpx.URL, y debe ejecutarse tanto para la URL inicial como para redirects.
# ------------------------------------------------------------
def _validate_image_proxy_url(url: str) -> Optional[tuple[str, str]]:
    if not isinstance(url, str) or not url or len(url) > IMAGE_PROXY_MAX_URL_LENGTH:
        return None
    if (
        "\\" in url
        or "#" in url
        or any(ord(char) < 32 or ord(char) == 127 for char in url)
    ):
        return None

    try:
        parsed = urlsplit(url)
        explicit_host_port = parsed.netloc.rsplit("@", 1)[-1]
        if (
            parsed.scheme.lower() != "https"
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
            or ":" in explicit_host_port
            or parsed.port is not None
            or parsed.fragment
        ):
            return None
        host = (parsed.hostname or "").lower()
        normalized_url = str(httpx.URL(url))
    except (TypeError, ValueError, httpx.InvalidURL):
        return None

    if host in IMAGE_PROXY_UNION_HOSTS:
        return normalized_url, "unionfansub"
    if host == "thetvdb.com" or host.endswith(".thetvdb.com"):
        return normalized_url, "thetvdb"
    return None


# ------------------------------------------------------------
# Lee la cookie cifrada de Union Fansub para una petición de imagen permitida.
# No recibe entradas y devuelve cadena vacía si no hay configuración; abre y
# cierra una Session SQLite corta, descifra el valor y no lo registra. Errores de
# DB/descifrado se propagan al handler para producir fallback. Depende de engine,
# IndexerConfig, select y decrypt_secret y nunca debe llamarse para TheTVDB.
# ------------------------------------------------------------
def _load_unionfansub_image_proxy_cookie() -> str:
    with Session(engine) as session:
        indexer = session.exec(
            select(IndexerConfig).where(IndexerConfig.identifier == "unionfansub")
        ).first()
        if not indexer or not indexer.cookie_string:
            return ""
        return decrypt_secret(indexer.cookie_string)


# ------------------------------------------------------------
# Construye las cabeceras de una descarga de imagen. Recibe el origen validado y
# una cookie Union opcional, devuelve un dict nuevo y no hace I/O ni conserva
# estado; solo añade Cookie para hosts Union, sin Referer, y descarta valores con CR/LF. Un
# origen desconocido se trata como TheTVDB sin credenciales. Depende del validador
# que clasifica cada salto antes de llamar a esta función.
# ------------------------------------------------------------
def _build_image_proxy_headers(source: str, union_cookie: str = "") -> dict[str, str]:
    headers = {
        "User-Agent": "KITSUNARR image proxy",
        "Accept": "image/avif,image/webp,image/png,image/jpeg,image/gif",
        "Accept-Language": "en-US,en;q=0.5",
        "Accept-Encoding": "identity",
    }
    if source == "unionfansub":
        if union_cookie and "\r" not in union_cookie and "\n" not in union_cookie:
            headers["Cookie"] = union_cookie
    else:
        headers["Referer"] = "https://thetvdb.com/"
    return headers


# ------------------------------------------------------------
# Consume de forma incremental una respuesta HTTP de imagen ya abierta. Recibe
# httpx.Response, exige cuerpo sin Content-Encoding, valida MIME/Content-Length y
# devuelve (bytes, MIME) solo si el stream crudo no está vacío ni supera 12 MiB;
# mantiene como efecto únicamente el consumo acotado. Errores de transporte se
# propagan al handler y depende de aiter_raw para no descomprimir antes del límite.
# ------------------------------------------------------------
async def _read_image_proxy_response(
    response: httpx.Response,
) -> Optional[tuple[bytes, str]]:
    content_type = response.headers.get("Content-Type", "")
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type not in IMAGE_PROXY_ALLOWED_MEDIA_TYPES:
        return None
    content_encoding = response.headers.get("Content-Encoding", "").strip().lower()
    if content_encoding not in {"", "identity"}:
        return None

    declared_length = response.headers.get("Content-Length")
    if declared_length is not None:
        try:
            declared_bytes = int(declared_length)
        except (TypeError, ValueError, OverflowError):
            return None
        if declared_bytes < 0 or declared_bytes > IMAGE_PROXY_MAX_DECODED_BYTES:
            return None

    body = bytearray()
    async for chunk in response.aiter_raw(chunk_size=IMAGE_PROXY_STREAM_CHUNK_BYTES):
        if len(body) + len(chunk) > IMAGE_PROXY_MAX_DECODED_BYTES:
            return None
        body.extend(chunk)
    if not body:
        return None
    return bytes(body), media_type

# ------------------------------------------------------------
# Valida los datos editables de una ficha. Pydantic recibe JSON y produce un DTO
# sin I/O; parsed_season exige entero -1..Int32 para distinguir desconocida, S00 y
# temporadas normales antes de que update_cache_entry persista los cambios.
# ------------------------------------------------------------
class CacheEditForm(BaseModel):
    ai_translated_title: Optional[str] = PydanticField(default=None, max_length=500)
    description: Optional[str] = None
    reset_description_override: bool = False
    tvdb_id: Optional[str] = PydanticField(default=None, pattern=r'^[0-9]{1,10}$')
    parsed_season: Annotated[StrictInt, PydanticField(ge=-1, le=2**31 - 1)] = -1
    covered_episodes: Optional[tuple[EpisodeNumber, EpisodeNumber]] = None
    is_batch: bool = False
    tags: Optional[str] = None
    reset_tags_override: bool = False
    rename_mapping: Optional[str] = None

# ------------------------------------------------------------
# Prepara una fila TorrentCache para la WebUI y devuelve un dict serializable con
# overrides manuales y freeleech efectivo, excluyendo download_url porque puede
# contener una API key. No modifica la fila ni hace I/O; deja propagar errores de
# serialización de _model_dump. Depende de _model_dump, _as_utc_naive_datetime,
# _utcnow_naive y del ownership de campos TorrentCache, y mantiene compatibilidad
# con filas que solo tengan fecha freeleech legacy. Lee maestro neutral si hay
# Session asociada; proyecta campos sin doble escritura ni red.
# Añade título publicable compartido con Torznab y nombres canónicos calculados,
# conservando original/enriched/normalizado manual. Legacy no acredita canónico.
# audio_only marca el audio externo (insignia en la WebUI, nunca publicado).
# ------------------------------------------------------------
def _enrich_torrent_for_ui(t: TorrentCache) -> dict:
    item = _model_dump(t)
    item.pop("download_url", None)
    item.update(torrent_projection(t, object_session(t)))
    item.setdefault('canonical_title', None)
    item.setdefault('display_title', None)
    item.setdefault('audio_only', audio_only_snapshot(t.file_entries_json))
    if 'publication_title' not in item:
        item['publication_title'] = compose_publication_title(t.original_title,
            t.enriched_title, season=item.get('parsed_season'), episodes=item.get('covered_episodes'))
    item["tracker_description"] = t.description
    item["tracker_tags"] = t.tags
    item["has_description_override"] = t.description_override is not None
    item["has_tags_override"] = t.tags_override is not None
    item["description"] = t.description_override if t.description_override is not None else t.description
    item["tags"] = t.tags_override if t.tags_override is not None else t.tags
    freeleech_until = _as_utc_naive_datetime(t.freeleech_until)
    now_utc = _utcnow_naive()
    if t.tracker_freeleech is None:
        item["is_freeleech"] = bool(freeleech_until and freeleech_until > now_utc)
    else:
        item["is_freeleech"] = bool(t.tracker_freeleech) and bool(
            freeleech_until is None or freeleech_until > now_utc
        )
    return item


# ------------------------------------------------------------
# Normaliza tamaños remotos antes de persistirlos. Recibe valores legacy o
# tipados, devuelve bytes enteros solo si son mayores que uno y descarta
# None/booleanos/0/1/formato inválido; no hace I/O ni altera la entrada.
# ------------------------------------------------------------
def _normalize_tracker_size_bytes(value) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        normalized = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return normalized if normalized > 1 else None


# ------------------------------------------------------------
# Convierte una entrada datetime o ISO del scraper al datetime UTC-naive usado
# por SQLite. Devuelve None ante ausencia/tipo/formato inválido, no hace I/O ni
# muta la entrada y no propaga esos errores de parseo; depende de datetime y
# timezone, no interpreta fechas RFC legacy y evita comparar aware con naive.
# ------------------------------------------------------------
def _as_utc_naive_datetime(value) -> Optional[datetime]:
    parsed = value
    if isinstance(value, str):
        normalized = value.strip()
        if not normalized:
            return None
        if normalized.endswith("Z"):
            normalized = f"{normalized[:-1]}+00:00"
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            return None
    if not isinstance(parsed, datetime):
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


# ------------------------------------------------------------
# Lee la conexión qBittorrent desde una Session ya abierta y devuelve config,
# password descifrada y error lógico. No hace red ni confirma/muta la DB; permite
# cerrar SQLite antes del await WebAPI. Depende de decrypt_secret y SystemConfig;
# datos incompletos se comunican como error sin exponer secretos.
# ------------------------------------------------------------
def _load_qbittorrent_access(
    session: Session,
) -> tuple[Optional[SystemConfig], Optional[str], Optional[str]]:
    config = session.exec(select(SystemConfig)).first()
    if not config or not config.qbittorrent_url:
        return config, None, "qBittorrent no esta configurado."
    if not config.qbittorrent_user or not config.qbittorrent_password:
        return config, None, "Faltan usuario o contrasena de qBittorrent."

    password = decrypt_secret(config.qbittorrent_password)
    return config, password, None


# ------------------------------------------------------------
# Copia una respuesta opcional de qBittorrent sobre los campos locales de
# telemetría de una ficha y no toca tracker_seeders/tracker_leechers.
# Recibe la fila mutable y el DTO del cliente; no confirma la Session y
# deja al caller decidir la transacción. Un valor None marca no encontrado.
# ------------------------------------------------------------
def _apply_telemetry_to_torrent(torrent: TorrentCache, telemetry: dict | None) -> None:
    if telemetry:
        torrent.exists_in_client = True
        torrent.client_status = telemetry.get("client_status", "unknown")
        torrent.progress = float(telemetry.get("progress") or 0.0)
        torrent.peers_seeds = int(telemetry.get("peers_seeds") or 0)
        torrent.peers_leechs = int(telemetry.get("peers_leechs") or 0)
        torrent.download_speed = int(telemetry.get("download_speed") or 0)
        torrent.upload_speed = int(telemetry.get("upload_speed") or 0)
        torrent.eta = int(telemetry.get("eta") or 0)
    else:
        torrent.exists_in_client = False
        torrent.client_status = "not_found"
        torrent.progress = 0.0
        torrent.download_speed = 0
        torrent.upload_speed = 0
        torrent.eta = 8640000

# ------------------------------------------------------------
# Lee hasta 2000 fichas y proyecta identidad neutral sin doble escritura. Agrupa
# maestros visibles y conserva fallback legacy solo si no existe decisión.
# Sin red ni mutaciones; la paginación la aplica la interfaz.
# ------------------------------------------------------------
@router.get("/cache")
async def get_torrent_cache():
    with Session(engine) as session:
        rows = session.exec(select(TorrentCache).order_by(desc(TorrentCache.published_at)).limit(2000)).all()
        all_torrents = [_enrich_torrent_for_ui(row) for row in rows]
        counts = {}
        for item in all_torrents:
            if item.get("tvdb_id") and item.get("tvdb_status") == "Listo":
                key = (item.get("metadata_source"), item["tvdb_id"])
                counts[key] = counts.get(key, 0) + 1
        linked_series = []
        for (source, external), count in counts.items():
            if source == "sonarr":
                master = session.exec(select(Series).where(Series.tvdb_id == int(external))).first()
                item = series_projection(session, master) if master else None
            else:
                item = None
            if item:
                item["linked_torrents_count"] = count
                linked_series.append(item)
        return {"success": True,
                "unlinked_torrents": [item for item in all_torrents if not item.get("tvdb_id") or item.get("tvdb_status") != "Listo"][:1000],
                "linked_series": linked_series, "torrents": all_torrents}

# ------------------------------------------------------------
# Devuelve la vista de una serie TVDB y sus torrents locales validados.
# Recibe el tvdb_id de ruta, consulta Series/TorrentCache en una Session,
# ordena por published_at y serializa overrides; responde error lógico si la
# serie no existe y no produce escrituras ni llamadas remotas.
# Prioriza catálogo neutral y proyecta compatibilidad sin copiar tablas TVDB.
# Los torrents de varias temporadas llevan season_spans (attach_season_spans).
# ------------------------------------------------------------
@router.get("/cache/series/{tvdb_id}")
async def get_series_shelf(tvdb_id: str):
    with Session(engine) as session:
        neutral = session.exec(select(Series).where(Series.tvdb_id == int(tvdb_id))).first() if tvdb_id.isdecimal() else None
        if neutral:
            rows = session.exec(select(TorrentCache).where(TorrentCache.series_id == neutral.id,
                or_(TorrentCache.identification_status == "ready", TorrentCache.identity_source == "manual"))
                .order_by(desc(TorrentCache.published_at))).all()
            items = [_enrich_torrent_for_ui(row) for row in rows]
            attach_season_spans(session, zip(rows, items))
            return {"success": True, "series": series_projection(session, neutral), "torrents": items}
        return {"success": False, "error": "Serie no encontrada"}

# ------------------------------------------------------------
# Devuelve la ficha técnica por GUID, los cinco metadatos públicos seguros de su
# serie Sonarr asociada y telemetría qB actualizada cuando hay hash. Recibe el GUID,
# separa lectura/config, await remoto y escritura corta; una respuesta válida
# vacía marca not_found, mientras un fallo qB conserva la última observación. No
# expone download_url ni el resto de la fila TVDB, puede escribir telemetría y
# devuelve error lógico si desaparece la ficha. Depende de _enrich_torrent_for_ui,
# _load_qbittorrent_access/get_torrent_telemetry/_apply_telemetry_to_torrent.
# Añade el título exacto del RSS calculado con sonarr_parser_title y tags efectivos, y las
# temporadas de un torrent que cruza varias (attach_season_spans).
# ------------------------------------------------------------
@router.get("/cache/torrent/{guid}")
async def get_torrent_detail(guid: str):
    with Session(engine) as session:
        t = session.exec(select(TorrentCache).where(TorrentCache.guid == guid)).first()
        if not t:
            return {"success": False, "error": "Torrent no encontrado"}
        info_hash = t.info_hash
        qb_config, qb_password, qb_error = (
            _load_qbittorrent_access(session) if info_hash else (None, None, None)
        )

    telemetry = None
    telemetry_observed = False
    if info_hash and qb_config and qb_password is not None and not qb_error:
        try:
            telemetry = await get_torrent_telemetry(
                qb_config.qbittorrent_url,
                qb_config.qbittorrent_user,
                qb_password,
                info_hash,
            )
            telemetry_observed = True
        except QBittorrentError as exc:
            logger.warning(f"⚠️ qBittorrent no actualizó la ficha {guid}: {exc}")

    with Session(engine) as session:
        t = session.exec(select(TorrentCache).where(TorrentCache.guid == guid)).first()
        if not t:
            return {"success": False, "error": "Torrent no encontrado"}
        if telemetry_observed:
            _apply_telemetry_to_torrent(t, telemetry)
            session.add(t)
            session.commit()
            session.refresh(t)

        item = _enrich_torrent_for_ui(t)
        item["torznab_title"] = sonarr_parser_title(item["publication_title"],
            tracker_metadata=t.tracker_metadata_json, tags=item["tags"],
            has_tags_override=item["has_tags_override"])
        item["ratio"] = telemetry.get("ratio") if telemetry else None
        attach_season_spans(session, [(t, item)])
        return {"success": True, "torrent": item}

# ------------------------------------------------------------
# Comprueba si el selector ya dispone de un maestro acreditado. Lee SQLite
# sin red; un ID nuevo o importado requiere preparar datos Sonarr al guardar.
# ------------------------------------------------------------
def _needs_series_for_edit(db_engine, external):
    with catalog_session(db_engine) as session:
        return session.exec(select(Series.id).where(Series.tvdb_id == external, Series.origin != 'imported',
            Series.identity_verified_at.is_not(None))).first() is None


# ------------------------------------------------------------
# Guarda valores manuales y vínculo en una transacción. Si hubo red, comprueba
# que el torrent sigue en la revisión inicial antes de materializar el maestro.
# No abre HTTP; los resets mantienen propiedad tracker y un fallo revierte todo.
# El rango de episodios acompaña a la temporada enviada: sin él, es la temporada completa.
# ------------------------------------------------------------
def _save_cache_edit(db_engine, guid, data, *, snapshot=None, staged=None, invalidate_catalog=False):
    with catalog_session(db_engine, write=True) as session:
        t = session.get(TorrentCache, guid)
        if t is None:
            return False
        if staged is not None:
            if input_fingerprint(t) != snapshot.fingerprint or staged.connection != snapshot.connection:
                raise CatalogError('changed')
            store_staged_series(session, staged, invalidate_catalog=invalidate_catalog)
        before = identity_inputs(t)
        provided = data.model_fields_set
        effective = t.description_override if t.description_override is not None else t.description
        if data.reset_description_override:
            t.description_override = None
        elif "description" in provided and data.description != effective:
            t.description_override = data.description
        effective_tags = t.tags_override if t.tags_override is not None else t.tags
        if data.reset_tags_override:
            t.tags_override = None
        elif "tags" in provided and data.tags != effective_tags:
            t.tags_override = data.tags
        if "is_batch" in provided:
            t.is_batch = data.is_batch
        if data.rename_mapping is not None:
            t.rename_mapping = data.rename_mapping
        invalidate_inputs(session, t, before)
        session.add(t)
        session.flush()
        covered = ((data.covered_episodes or (None, None)) if "parsed_season" in provided
                   else (t.covered_episode_start, t.covered_episode_end))
        if covered[0] is not None and (covered[0] > covered[1] or "parsed_season" in provided and data.parsed_season < 0):
            raise ValueError("Los episodios necesitan una temporada y un orden de menor a mayor.")
        if "ai_translated_title" in provided or "parsed_season" in provided:
            apply_normalization_decision(session, guid, NormalizationDecision(
                normalized_title=(clean_release_text(data.ai_translated_title) if data.ai_translated_title is not None else None) if "ai_translated_title" in provided else t.normalized_title,
                parsed_season=data.parsed_season if "parsed_season" in provided else t.parsed_season,
                # La temporada enviada lleva su propio rango; sin él se descarta el anterior.
                covered_episode_start=covered[0],
                covered_episode_end=covered[1],
                source="manual"))
            session.refresh(t)
        if "tvdb_id" in provided:
            current = session.get(Series, t.series_id) if t.series_id else None
            selected = str(current.tvdb_id) if current else None
            if data.tvdb_id != selected or t.identity_source != "manual" or staged is not None:
                manual_identity(session, t, data.tvdb_id)
        if data.covered_episodes and t.series_id:
            known = set(session.exec(select(Episode.episode_number).where(
                Episode.series_id == t.series_id, Episode.season_number == data.parsed_season)).all())
            if known and not set(data.covered_episodes) <= known:
                raise ValueError("Ese episodio no existe en la temporada elegida de Sonarr.")
    return True


# ------------------------------------------------------------
# Confirma edición manual. Solo el guardado de un candidato nuevo consulta a
# Sonarr; se prepara sin sesión viva. ValueError/error tipado conserva la ficha
# previa. Wake tras commit y respuesta segura de éxito o ausencia.
# ------------------------------------------------------------
@router.put("/cache/{guid}")
async def update_cache_entry(guid: str, data: CacheEditForm, request: Request = None):
    try:
        external = request_id(int(data.tvdb_id)) if data.tvdb_id else None
        if external and await database_call(_needs_series_for_edit, engine, external):
            catalog = getattr(request.app.state, 'sonarr_catalog', None) if request else None
            if catalog is None:
                return {"success": False, "error": "El catálogo Sonarr todavía no está disponible."}
            snapshot = await database_call(prepare_identity, engine, guid)
            if snapshot is None:
                return {"success": False, "error": "Ficha no encontrada."}
            staged = await catalog.prepare_series(external)
            if staged is None:
                raise SonarrError('not_found')
            saved = await catalog.commit_staged(staged, _save_cache_edit, guid, data, snapshot=snapshot)
        else:
            saved = await database_call(_save_cache_edit, engine, guid, data)
    except (ValueError, SonarrError, CatalogError) as error:
        return {"success": False, "error": str(error)}
    if not saved:
        return {"success": False, "error": "Ficha no encontrada."}
    wake_worker("edición de ficha")
    return {"success": True}

# ------------------------------------------------------------
# Elimina ficha, pool de hipótesis y candidatos legacy/neutrales incluso con
# FKs legacy desactivadas, en una transacción sin red. No
# modifica qB ni metainfo; devuelve False si falta y propaga fallo SQL con rollback.
# ------------------------------------------------------------
@router.delete("/cache/{guid}")
async def delete_cache_entry(guid: str):
    with Session(engine) as session:
        t = session.exec(select(TorrentCache).where(TorrentCache.guid == guid)).first()
        if t:
            logger.info(
                f"🗑️ [CACHE] Eliminando ficha torrent: ID={t.guid} | Título='{(t.original_title or 'Sin título').strip()}' | TVDB={t.tvdb_id or 'Sin vincular'}"
            )
            session.execute(delete(TorrentSeriesCandidate).where(TorrentSeriesCandidate.torrent_guid == guid))
            session.execute(delete(TorrentCandidatePool).where(TorrentCandidatePool.torrent_guid == guid))
            session.delete(t)
            session.commit()
            logger.info(f"✅ [CACHE] Ficha torrent eliminada: ID={guid}")
            return {"success": True}
    logger.warning(f"⚠️ [CACHE] Intento de borrar ficha torrent inexistente: ID={guid}")
    return {"success": False}

# ------------------------------------------------------------
# Adapta snapshots al mismo writer que Torznab dentro de una transacción corta.
# Recibe lote acotado, indexador y URL; devuelve DTOs sin ORM/secretos. Sin HTTP;
# BEGIN IMMEDIATE serializa altas concurrentes y error revierte el lote. La
# proyección se calcula dentro de Session y preserva maestro/ownership neutral.
# Interactiva nunca siembra identidad desde consulta: solo persiste el raspado.
# ------------------------------------------------------------
def _persist_interactive_search_results(
    results: list[dict],
    indexer_identifier: str,
    indexer_name: str,
    base_url: str,
    search_context=None,
) -> list[dict]:
    rendered_results = []
    with catalog_session(engine, write=True) as session:
        for result in results:
            if not result.get("guid"):
                continue
            row, created, updated = upsert_search_snapshot(
                session, result, indexer_identifier, indexer_name, base_url)
            logger.debug("[CACHE] [UI] Snapshot | guid=%s | creado=%s | actualizado=%s",
                        row.guid, created, updated)
            item = _enrich_torrent_for_ui(row)
            rendered_results.append(item)
    return rendered_results


# ------------------------------------------------------------
# Relee solo GUIDs de esta búsqueda para presentar decisiones confirmadas por
# el worker durante el raspado. SELECT/DTOs, sin red ni cambios de frescura o
# identidad. Omite borrados concurrentes; database_call posee el thread/sesión.
# ------------------------------------------------------------
def _refresh_interactive_search_results(guids):
    refreshed = []
    with catalog_session(engine) as session:
        for guid in guids:
            row = session.get(TorrentCache, guid)
            if row is None:
                continue
            item = _enrich_torrent_for_ui(row)
            refreshed.append(item)
    return refreshed


class CachedSearchForm(BaseModel):
    guids: list[Annotated[StrictStr, PydanticField(min_length=1, max_length=500)]] = PydanticField(max_length=200)


# ------------------------------------------------------------
# Relee hasta 200 GUIDs al restaurar una búsqueda guardada en navegador. Solo SQL
# mediante lector compartido, sin tracker/qB/IA ni nuevos jobs. Omite borrados,
# deduplica IDs y devuelve DTOs actuales sin enlaces secretos; no guarda estado.
# Body validado por CachedSearchForm; errores SQL siguen al handler global.
# ------------------------------------------------------------
@router.post('/search/cached')
async def refresh_cached_search(data: CachedSearchForm, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    rows = await database_call(_refresh_interactive_search_results, tuple(dict.fromkeys(data.guids)))
    return {'success': True, 'results': rows}


# ------------------------------------------------------------
# Produce fichas interactivas sin retener Request/ORM. Recibe contexto literal,
# configuración copiada y plazo operativo. Writer confirma y despierta worker;
# emite/retiene solo GUIDs tras commit, sin cortar por cantidad. Conserva
# parciales y drena SQL si se cancela; plazo operativo limita la vida del trabajo.
# ------------------------------------------------------------
async def _collect_interactive_search(context, active_indexers, base_url, deadline, emit=None):
    q = context.tracker_query
    all_results: list[dict] = []
    seen_guids = set()
    completed_indexers = 0
    partial = False
    for indexer_config in active_indexers:
        if asyncio.get_running_loop().time() >= deadline:
            partial = True
            break
        indexer = indexer_manager.get_indexer(indexer_config['identifier'])
        if not indexer:
            partial = True
            continue

        cookie = (
            decrypt_secret(indexer_config['cookie_string'])
            if indexer_config['cookie_string']
            else ""
        )
        try:
            # ------------------------------------------------
            # Guarda UNA ficha del proveedor actual y avisa tras commit/drenaje.
            # Dedupe por GUID de la petición; no crea tasks ni atribuye identidad
            # por texto interactivo. Fallos propagan al adaptador/contexto.
            # ------------------------------------------------
            async def consume(result):
                guid = result.get('guid')
                if not guid or guid in seen_guids:
                    return
                try:
                    rendered = await database_call(_persist_interactive_search_results,
                        [result], indexer_config['identifier'], indexer_config['name'], base_url,
                        search_context=context)
                finally:
                    wake_worker('ficha confirmada o escritura drenada desde búsqueda interactiva')
                if rendered:
                    logger.info('Ficha confirmada y worker avisado | guid=%s | origen=interactiva',
                        guid, extra={'category': 'CACHE'})
                    seen_guids.add(guid)
                    all_results.append({'guid': guid})
                    if emit is not None:
                        emit(guid)

            # Aliases acreditados comparten deadline y se deduplican antes de SQL.
            remote_results = await search_context_indexer(indexer, context, cookie, deadline, on_result=consume)
            partial = partial or remote_results.partial
            for result in remote_results:
                await consume(result)
            completed_indexers += 1
        except asyncio.CancelledError:
            wake_worker("búsqueda interactiva cancelada tras posible persistencia")
            raise
        except Exception as error:
            partial = True
            logger.error(
                "Error en búsqueda interactiva | indexador=%s | motivo=%s",
                indexer_config['name'],
                type(error).__name__,
                extra={"category": "SEARCH"},
            )

    wake_worker(f"búsqueda interactiva '{q}'")
    return all_results, partial, bool(partial and not completed_indexers and not all_results)


# ------------------------------------------------------------
# Adapta búsqueda interactiva al supervisor; valores copiados sin Request ni
# credenciales en URLs. Retorna flags, emite GUIDs y libera DTOs al terminar. Sus
# peticiones al tracker llevan la prioridad más baja (pacing.WEBUI).
# ------------------------------------------------------------
async def _run_interactive_search(context, active_indexers, base_url, emit, deadline):
    with priority(WEBUI):
        _, partial, failed = await _collect_interactive_search(
            context, active_indexers, base_url, deadline, emit)
    return partial, failed


# ------------------------------------------------------------
# Ejecuta una búsqueda interactiva en los indexadores activos y devuelve los
# DTOs persistidos para la WebUI. Recibe consulta + Request, hace I/O remoto sin
# retener conexiones SQLite y usa transacciones cortas por ficha obtenida;
# aísla errores de red/parser/DB por proveedor en logs, despierta el worker y
# depende del manager, credenciales cifradas y _persist_interactive_search_results.
# Comparte prefiltro con Torznab, pero permite hasta 15 min para trabajo interactivo;
# no está sujeta al presupuesto 90s de Arr. No pagina la vista legacy pero
# recorre todas las páginas/aliases permitidas por el plazo operativo. Informa
# fallos/parcial sin exponer cuerpos; DTOs completos solo en lectura de respuesta.
# SearchJobs conserva trabajo tras desconexión/plazo HTTP; lifespan cancela y
# drena SQL antes de cerrar worker. No reanuda tras reiniciar la aplicación.
# Cada commit despierta worker antes de avanzar de página. Relectura final
# refleja decisiones recientes sin esperar identificación ni sembrar candidatos.
# ------------------------------------------------------------
@router.get("/search/interactive")
@router.get("/search")
async def interactive_ui_search(q: str, request: Request):
    deadline = asyncio.get_running_loop().time() + WORK_SECONDS
    try:
        context = parse_search(getattr(request, "query_params", {"q": q}), interactive=True)
        catalog = getattr(getattr(getattr(request, "app", None), "state", None), "sonarr_catalog", None)
        context = await resolve_search(context, engine, catalog)
    except SearchError as exc:
        return {"success": False, "error": str(exc), "code": exc.code}
    logger.info("🔎 [SEARCH] Búsqueda interactiva | origen=%s", context.source)

    with Session(engine) as session:
        active_indexers = session.exec(
            select(IndexerConfig).where(
                or_(IndexerConfig.is_enabled == True, IndexerConfig.is_enabled == None)
            )
        ).all()
        has_configured_indexers = bool(session.exec(select(IndexerConfig)).first())
        active_indexers = [dict(identifier=row.identifier, name=row.name,
            cookie_string=row.cookie_string) for row in active_indexers]

    if not active_indexers:
        if has_configured_indexers:
            return {
                "success": False,
                "error": (
                    "Hay indexadores configurados, pero están deshabilitados. "
                    "Actívalos en la vista de Indexadores."
                ),
            }
        return {"success": False, "error": "No hay indexadores configurados todavía."}

    base_url = str(request.base_url).rstrip("/")
    supervisor = getattr(getattr(getattr(request, 'app', None), 'state', None), 'search_jobs', None)
    try:
        if isinstance(supervisor, SearchJobs):
            key = search_key(context, active_indexers, (str(engine.url), base_url), None)
            snapshot = await supervisor.collect(key,
                bind(_run_interactive_search, context, active_indexers, base_url), deadline, interactive=True)
            guids, partial, failed = snapshot.guids, snapshot.partial, snapshot.failed
        else:
            all_results, partial, failed = await _collect_interactive_search(
                context, active_indexers, base_url, deadline)
            guids = [row['guid'] for row in all_results]
    except SearchBusy as error:
        return {'success': False, 'error': str(error), 'partial': True, 'code': 'busy'}
    if failed and not guids:
        return {'success': False, 'error': 'Los indexadores no pudieron completar la búsqueda.', 'partial': True}
    all_results = await database_call(_refresh_interactive_search_results, guids)
    filtered = []
    for row in all_results:
        checked = dict(row)
        if row.get('metadata_source') == 'sonarr' and row.get('tvdb_id'):
            checked['confirmed_tvdb_id'] = int(row['tvdb_id'])
        if matches_search(checked, context):
            filtered.append(row)
    return {"success": True, "results": filtered, "partial": partial}

# ------------------------------------------------------------
# Proxifica una imagen remota para la WebUI. Recibe la query url y devuelve bytes
# solo desde HTTPS allowlisted de Union Fansub/TheTVDB, o el PNG local ante URL,
# redirect, HTTP, MIME, tamaño o stream inválido. Abre un AsyncClient acotado,
# sigue manualmente hasta tres redirects validando cada salto, lee un máximo
# descodificado de 12 MiB bajo un deadline total de 20 s y carga la cookie solo
# para peticiones Union; nunca conserva clientes/cuerpos ni reenvía esa credencial
# a TVDB. Depende de asyncio.timeout y de los helpers de validación, cabeceras,
# lectura incremental y fallback anteriores.
# ------------------------------------------------------------
@router.get("/poster")
async def proxy_poster(url: str):
    validated = _validate_image_proxy_url(url)
    if not validated:
        return _poster_fallback_response()

    current_url, current_source = validated
    if current_source == "unionfansub" and _is_placeholder_poster_url(current_url):
        return _poster_fallback_response()

    union_cookie = ""
    union_cookie_loaded = False
    redirects_followed = 0

    try:
        async with httpx.AsyncClient(
            follow_redirects=False,
            timeout=IMAGE_PROXY_TIMEOUT,
            limits=IMAGE_PROXY_LIMITS,
        ) as client:
            async with asyncio.timeout(IMAGE_PROXY_TOTAL_TIMEOUT_SECONDS):
                while True:
                    if current_source == "unionfansub" and not union_cookie_loaded:
                        union_cookie = _load_unionfansub_image_proxy_cookie()
                        union_cookie_loaded = True

                    client.cookies.clear()
                    headers = _build_image_proxy_headers(current_source, union_cookie)
                    async with client.stream("GET", current_url, headers=headers) as response:
                        if response.status_code in IMAGE_PROXY_REDIRECT_STATUSES:
                            location = response.headers.get("Location")
                            if not location or redirects_followed >= IMAGE_PROXY_MAX_REDIRECTS:
                                return _poster_fallback_response()

                            redirect_url = str(response.url.join(location))
                            validated_redirect = _validate_image_proxy_url(redirect_url)
                            if not validated_redirect:
                                return _poster_fallback_response()

                            current_url, current_source = validated_redirect
                            if (
                                current_source == "unionfansub"
                                and _is_placeholder_poster_url(current_url)
                            ):
                                return _poster_fallback_response()
                            redirects_followed += 1
                            continue

                        response.raise_for_status()
                        proxied_image = await _read_image_proxy_response(response)
                        if not proxied_image:
                            return _poster_fallback_response()

                        body, media_type = proxied_image
                        return Response(
                            content=body,
                            media_type=media_type,
                            headers={"X-Content-Type-Options": "nosniff"},
                        )
    except Exception as error:
        logger.warning(
            "⚠️ Proxy de imagen devolvió fallback tras un error %s.",
            type(error).__name__,
        )
        return _poster_fallback_response()

# ------------------------------------------------------------
# Devuelve los torrents visibles para emparejamiento manual. Lee y descifra config
# en una Session corta, la cierra y consulta la WebAPI con sesión reutilizable.
# Retorna success=false ante configuración/auth/red/protocolo, sin disfrazar el
# fallo como lista vacía. Depende de _load_qbittorrent_access y del cliente qB.
# ------------------------------------------------------------
@router.get("/qbittorrent/list")
async def get_qbittorrent_list():
    with Session(engine) as session:
        sys_config, password, qb_error = _load_qbittorrent_access(session)
        if qb_error:
            return {"success": False, "error": qb_error, "torrents": []}

    try:
        torrents = await get_all_unionfansub_torrents(
            sys_config.qbittorrent_url,
            sys_config.qbittorrent_user,
            password,
        )
        return {"success": True, "torrents": torrents}
    except QBittorrentError as exc:
        logger.error(f"❌ Error obteniendo lista de qBittorrent: {exc}")
        return {"success": False, "error": str(exc), "torrents": []}

# ------------------------------------------------------------
# Datos para vincular manualmente una ficha de Kitsunarr con un
# torrent existente en qBittorrent mediante su info hash.
# ------------------------------------------------------------
class PairTorrentForm(BaseModel):
    guid: str
    info_hash: str

# ------------------------------------------------------------
# Valida la petición de rehydrate separando ámbito y política de frescura.
# La ausencia de refresh_policy conserva el comportamiento completo del
# cliente antiguo; StrictInt impide aceptar días fraccionarios o booleanos.
# ------------------------------------------------------------
class RehydrateForm(BaseModel):
    mode: str
    guids: Optional[list[str]] = None
    refresh_policy: Optional[str] = None
    older_than_days: Optional[StrictInt] = None
    request_id: Optional[str] = None

# ------------------------------------------------------------
# Recibe un mapping de job ya protegido por _rehydrate_jobs_lock y devuelve una
# copia dict pública/escalar para polling. No muta estado ni hace I/O y conserva
# cancel_requested; dict() propaga TypeError si el caller rompe el contrato.
# ------------------------------------------------------------
def _public_rehydrate_job(job: dict) -> dict:
    return dict(job)

# ------------------------------------------------------------
# Recibe job_id y cambios escalares y devuelve si se aplicaron al único activo.
# Muta status/progreso bajo _rehydrate_jobs_lock sin tocar last_terminal; UUID
# ajeno es False y errores excepcionales del lock/update se propagan al caller.
# ------------------------------------------------------------
async def _update_rehydrate_job(job_id: str, updates: dict) -> bool:
    global _rehydrate_active_job
    async with _rehydrate_jobs_lock:
        if not _rehydrate_active_job or _rehydrate_active_job.get("job_id") != job_id:
            return False
        _rehydrate_active_job.update(updates)
        return True

# ------------------------------------------------------------
# Recibe ámbito, política, días y request_id opcional y devuelve
# (job_id, created). Bajo _rehydrate_jobs_lock reserva/muta el estado O(1) sin
# GUIDs o reutiliza activo/último terminal idempotente; no hace I/O. Depende de
# uuid.uuid4 y _utcnow_naive, y propaga fallos excepcionales del lock/reloj.
# ------------------------------------------------------------
async def _create_rehydrate_job(
    mode: str,
    refresh_policy: str,
    older_than_days: int,
    request_id: Optional[str] = None,
) -> tuple[str, bool]:
    global _rehydrate_active_job, _rehydrate_last_terminal_job
    job_id = uuid.uuid4().hex
    now_iso = _utcnow_naive().isoformat()
    async with _rehydrate_jobs_lock:
        if (
            request_id
            and _rehydrate_last_terminal_job
            and _rehydrate_last_terminal_job.get("request_id") == request_id
        ):
            return str(_rehydrate_last_terminal_job["job_id"]), False
        if _rehydrate_active_job and _rehydrate_active_job.get("status") in {"queued", "running"}:
            return str(_rehydrate_active_job["job_id"]), False

        _rehydrate_active_job = {
            "job_id": job_id,
            "request_id": request_id,
            "status": "queued",
            "mode": mode,
            "refresh_policy": refresh_policy,
            "older_than_days": older_than_days,
            "created_at": now_iso,
            "started_at": None,
            "finished_at": None,
            "scope_total": 0,
            "total": 0,
            "remaining_count": 0,
            "processed": 0,
            "refreshed": 0,
            "updated": 0,
            "unchanged": 0,
            "partial": 0,
            "skipped": 0,
            "failed": 0,
            "skipped_fresh": 0,
            "percent_total": 0,
            "message": "En cola",
            "error": None,
            "cancel_requested": False,
        }
    return job_id, True

# ------------------------------------------------------------
# Conserva la task recibida para job_id y devuelve None mientras ese UUID siga
# activo. Muta solo _rehydrate_active_task bajo _rehydrate_jobs_lock, no cancela
# ni espera la task y hace no-op si perdió ownership; no hay errores lógicos
# esperados y los fallos del lock se propagan.
# ------------------------------------------------------------
async def _register_rehydrate_task(job_id: str, task: asyncio.Task) -> None:
    global _rehydrate_active_task
    async with _rehydrate_jobs_lock:
        if _rehydrate_active_job and _rehydrate_active_job.get("job_id") == job_id:
            _rehydrate_active_task = task

# ------------------------------------------------------------
# Recibe una task opcional, libera su referencia fuerte y devuelve None si sigue
# siendo la activa. Muta _rehydrate_active_task bajo _rehydrate_jobs_lock, hace
# no-op ante otra identidad, no altera snapshots ni cancela tareas; solo podría
# propagar un fallo excepcional del lock.
# ------------------------------------------------------------
async def _release_rehydrate_task(task: Optional[asyncio.Task]) -> None:
    global _rehydrate_active_task
    async with _rehydrate_jobs_lock:
        if _rehydrate_active_task is task:
            _rehydrate_active_task = None


# ------------------------------------------------------------
# Cancela y espera la rehidratación activa durante el apagado. No recibe datos y
# devuelve si encontró trabajo; marca la solicitud bajo lock, cancela la Task para
# no prolongar el shutdown y deja que _run_rehydrate_job publique el terminal
# cancelled antes de liberar su referencia. Si solo existe un slot queued sin Task,
# lo finaliza directamente. No hace red nueva ni borra progreso confirmado.
# ------------------------------------------------------------
async def cancel_active_rehydrate_task() -> bool:
    async with _rehydrate_jobs_lock:
        task = _rehydrate_active_task
        job_id = (
            str(_rehydrate_active_job.get("job_id"))
            if _rehydrate_active_job and _rehydrate_active_job.get("job_id")
            else None
        )
        if _rehydrate_active_job:
            _rehydrate_active_job["cancel_requested"] = True
            _rehydrate_active_job["message"] = "Deteniendo por apagado de Kitsunarr"

    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    elif job_id:
        await _finish_rehydrate_job(
            job_id,
            "cancelled",
            {"message": "Rehidratación detenida por apagado de Kitsunarr"},
        )
    return bool(task is not None or job_id)

# ------------------------------------------------------------
# Mueve el job activo a su único slot terminal y libera active. Recibe un
# estado terminal y métricas finales, da precedencia a una cancelación bajo el
# lock y devuelve el estado realmente publicado o None si perdió ownership.
# Muta los dos slots globales, no hace I/O y lanza ValueError si el caller pasa
# un estado no terminal; depende de REHYDRATE_TERMINAL_STATES y del lock global.
# ------------------------------------------------------------
async def _finish_rehydrate_job(job_id: str, status: str, updates: Optional[dict] = None) -> Optional[str]:
    global _rehydrate_active_job, _rehydrate_last_terminal_job
    if status not in REHYDRATE_TERMINAL_STATES:
        raise ValueError(f"Estado terminal de rehydrate inválido: {status}")

    async with _rehydrate_jobs_lock:
        if not _rehydrate_active_job or _rehydrate_active_job.get("job_id") != job_id:
            return None

        final_status = "cancelled" if _rehydrate_active_job.get("cancel_requested") else status
        if updates:
            _rehydrate_active_job.update(updates)
        _rehydrate_active_job["status"] = final_status
        _rehydrate_active_job["finished_at"] = _utcnow_naive().isoformat()
        if final_status == "cancelled":
            _rehydrate_active_job["message"] = "Rehidratación detenida por el usuario"
            _rehydrate_active_job["error"] = None

        _rehydrate_last_terminal_job = dict(_rehydrate_active_job)
        _rehydrate_active_job = None
        return final_status

# ------------------------------------------------------------
# Reclama el job_id queued y devuelve su configuración escalar o None si perdió
# ownership/fue cancelado. Bajo _rehydrate_jobs_lock muta active y timestamps; una
# cancelación previa mueve el snapshot a last_terminal. No hace I/O ni restablece
# solicitudes; depende de _utcnow_naive y solo propaga fallos excepcionales del lock.
# ------------------------------------------------------------
async def _begin_rehydrate_job(job_id: str) -> Optional[dict]:
    global _rehydrate_active_job, _rehydrate_last_terminal_job
    async with _rehydrate_jobs_lock:
        if not _rehydrate_active_job or _rehydrate_active_job.get("job_id") != job_id:
            return None
        if _rehydrate_active_job.get("cancel_requested"):
            _rehydrate_active_job.update({
                "status": "cancelled",
                "finished_at": _utcnow_naive().isoformat(),
                "message": "Rehidratación detenida antes de comenzar",
            })
            _rehydrate_last_terminal_job = dict(_rehydrate_active_job)
            _rehydrate_active_job = None
            return None

        _rehydrate_active_job.update({
            "status": "running",
            "started_at": _utcnow_naive().isoformat(),
            "message": "Seleccionando fichas",
        })
        return {
            "mode": _rehydrate_active_job["mode"],
            "refresh_policy": _rehydrate_active_job["refresh_policy"],
            "older_than_days": _rehydrate_active_job["older_than_days"],
        }

# ------------------------------------------------------------
# Comprueba job_id entre fichas y devuelve True si desapareció, perdió ownership
# o debe detenerse; False permite continuar. Bajo _rehydrate_jobs_lock, una
# cancelación muta active/last_terminal y el timestamp de _utcnow_naive; no hace
# I/O ni revierte commits y solo propaga fallos excepcionales del lock/reloj.
# ------------------------------------------------------------
async def _stop_rehydrate_if_requested(job_id: str) -> bool:
    global _rehydrate_active_job, _rehydrate_last_terminal_job
    async with _rehydrate_jobs_lock:
        if not _rehydrate_active_job or _rehydrate_active_job.get("job_id") != job_id:
            return True
        if not _rehydrate_active_job.get("cancel_requested"):
            return False

        _rehydrate_active_job.update({
            "status": "cancelled",
            "finished_at": _utcnow_naive().isoformat(),
            "message": "Rehidratación detenida por el usuario",
        })
        _rehydrate_last_terminal_job = dict(_rehydrate_active_job)
        _rehydrate_active_job = None
        return True

# ------------------------------------------------------------
# Normaliza el source_guid real de una ficha de caché para que el
# indexador vaya a la URL de detalles. Recibe una fila ya cargada, no hace
# I/O ni mutaciones y usa el GUID namespaced como fallback legacy.
# ------------------------------------------------------------
def _resolve_source_guid_for_rehydrate(torrent: TorrentCache) -> str:
    if torrent.source_guid:
        return str(torrent.source_guid).strip()
    guid = str(torrent.guid or "").strip()
    if "-" in guid:
        return guid.split("-", 1)[1].strip()
    return guid

# ------------------------------------------------------------
# Selecciona solo GUIDs escalares dentro de una Session corta y aplica el
# filtro stale en SQLite usando fecha y revisión del scraper. Recibe ámbito,
# selección efímera y umbral; devuelve scope_total, cola y skipped_fresh.
# Los errores DB se propagan al runner para marcar el job failed.
# ------------------------------------------------------------
def _select_rehydrate_guids(
    mode: str,
    wanted_guids: list[str],
    refresh_policy: str,
    older_than_days: int,
) -> tuple[int, list[str], int]:
    cutoff = _utcnow_naive() - timedelta(days=older_than_days)
    with Session(engine) as session:
        scope_query = select(TorrentCache.guid)
        if mode == "selected":
            scope_query = scope_query.where(TorrentCache.guid.in_(wanted_guids))
        else:
            scope_query = scope_query.order_by(desc(TorrentCache.published_at))
        scope_rows = [str(guid) for guid in session.exec(scope_query).all()]

        eligible_query = select(TorrentCache.guid)
        if mode == "selected":
            eligible_query = eligible_query.where(TorrentCache.guid.in_(wanted_guids))
        else:
            eligible_query = eligible_query.order_by(desc(TorrentCache.published_at))

        if refresh_policy == "stale":
            eligible_query = eligible_query.where(or_(
                TorrentCache.last_scraped_at == None,
                TorrentCache.last_scraped_at <= cutoff,
                TorrentCache.scrape_revision == None,
                TorrentCache.scrape_revision < REHYDRATE_SCRAPE_REVISION,
            ))
        eligible_rows = [str(guid) for guid in session.exec(eligible_query).all()]

    if mode == "selected":
        scope_set = set(scope_rows)
        eligible_set = set(eligible_rows)
        scope_rows = [guid for guid in wanted_guids if guid in scope_set]
        eligible_rows = [guid for guid in wanted_guids if guid in eligible_set]

    scope_total = len(scope_rows)
    return scope_total, eligible_rows, max(0, scope_total - len(eligible_rows))

# ------------------------------------------------------------
# Recibe un GUID y lee en una Session corta ficha/config/credencial, cerrando DB
# antes del await remoto. Devuelve (contexto, None) o (None, motivo), sin escribir
# ni registrar la cookie. Ausencias son errores lógicos; fallos DB/descifrado se
# propagan. Depende de _resolve_source_guid_for_rehydrate y decrypt_secret.
# ------------------------------------------------------------
def _load_rehydrate_context(guid: str) -> tuple[Optional[dict], Optional[str]]:
    with Session(engine) as session:
        torrent = session.exec(select(TorrentCache).where(TorrentCache.guid == guid)).first()
        if not torrent:
            return None, "La ficha ya no existe"

        indexer_id = (torrent.indexer or "").strip()
        if not indexer_id:
            return None, "La ficha no tiene indexador"

        indexer_config = session.exec(
            select(IndexerConfig).where(IndexerConfig.identifier == indexer_id)
        ).first()
        if not indexer_config:
            return None, f"El indexador '{indexer_id}' no está configurado"

        source_guid = _resolve_source_guid_for_rehydrate(torrent)
        if not source_guid:
            return None, "No se pudo resolver source_guid"

        tracker_cookie = decrypt_secret(indexer_config.cookie_string) if indexer_config.cookie_string else ""
        base_title = (torrent.tracker_title or torrent.enriched_title or torrent.original_title or "").strip()
        return {
            "guid": torrent.guid,
            "source_guid": source_guid,
            "indexer_id": indexer_id,
            "cookie_string": tracker_cookie,
            "base_title": base_title,
            "current_original_title": torrent.original_title or "",
        }, None

# ------------------------------------------------------------
# Persiste para GUID un payload tracker válido con scraped_at y devuelve
# (aceptado, modificado). Escribe/commit frescura y campos observados en SQLite,
# preservando decisiones manuales/qB y valores previos. Invalida estados/candidatos
# automáticos si cambia contenido efectivo, no solo frescura; rechaza evidencia, identidad,
# fecha o tamaño inválidos y propaga errores DB. Depende de los normalizadores,
# _resolve_source_guid_for_rehydrate, invalidate_inputs y merge_tracker_metadata_json.
# Rehydrate explícito reabre normalización automática aun con archivos idénticos
# para aplicar reglas nuevas sin reidentificar ready; ausencia observada de hilo limpia
# URL legacy incorrecta sin borrar campos opcionales que no se pudieron observar.
# ------------------------------------------------------------
def _merge_rehydrate_payload(guid: str, payload: dict, scraped_at: datetime) -> tuple[bool, bool]:
    is_structurally_valid = payload.get(
        "structurally_valid",
        payload.get("is_valid", payload.get("valid")),
    )
    scraped_from_tracker = payload.get("scraped_from_tracker")
    if is_structurally_valid is not True or scraped_from_tracker is not True:
        return False, False

    aliases = {
        "fansub_name": "fansub",
        "enriched_title": "title",
        "tracker_seeders": "seeders",
        "tracker_leechers": "leechers",
        "tracker_freeleech": "freeleech_present",
    }
    observed_aliases = {
        "fansub_name": {"fansub", "fansub_name"},
        "original_title": {"tracker_title", "original_title"},
        "enriched_title": {"tracker_title", "enriched_title", "title"},
        "screenshots_json": {"screenshots", "screenshots_json"},
        "tracker_metadata_json": {"tracker_metadata", "tracker_metadata_json"},
        "file_entries_json": {"file_entries", "file_entries_json"},
        "tracker_freeleech": {"freeleech_present", "tracker_freeleech"},
        "freeleech_until": {"freeleech_present", "freeleech_until"},
        "raw_filenames": {"file_entries", "raw_filenames"},
    }
    raw_observed_fields = payload.get("observed_fields")
    if raw_observed_fields is not None and not isinstance(
        raw_observed_fields,
        (list, tuple, set, frozenset),
    ):
        return False, False
    observed_fields = (
        {str(field_name) for field_name in raw_observed_fields}
        if isinstance(raw_observed_fields, (list, tuple, set, frozenset))
        else None
    )
    if observed_fields is not None and not {"source_guid", "tracker_title"}.issubset(observed_fields):
        return False, False

    with Session(engine) as session:
        torrent = session.exec(select(TorrentCache).where(TorrentCache.guid == guid)).first()
        if not torrent:
            return False, False

        expected_source_guid = _resolve_source_guid_for_rehydrate(torrent)
        previous_inputs = identity_inputs(torrent)
        incoming_source_guid = str(payload.get("source_guid") or "").strip()
        incoming_tracker_title = str(payload.get("tracker_title") or payload.get("title") or "").strip()
        incoming_size_bytes = _normalize_tracker_size_bytes(payload.get("size_bytes"))
        if not incoming_source_guid or not incoming_tracker_title or incoming_size_bytes is None:
            return False, False
        if incoming_source_guid and expected_source_guid and incoming_source_guid != expected_source_guid:
            return False, False

        changed = False
        for field_name in REHYDRATE_TRACKER_FIELDS:
            required_observations = observed_aliases.get(field_name, {field_name})
            if observed_fields is not None and observed_fields.isdisjoint(required_observations):
                continue
            payload_key = field_name if field_name in payload else aliases.get(field_name)
            if not payload_key or payload_key not in payload:
                continue
            incoming_value = payload.get(payload_key)
            clears_observed_freeleech_expiry = (
                field_name == "freeleech_until"
                and isinstance(payload.get("freeleech_present"), bool)
            )
            clears_observed_forum = field_name == 'forum_url' and observed_fields is not None and 'forum_url' in observed_fields
            if incoming_value is None and not (clears_observed_freeleech_expiry or clears_observed_forum):
                continue
            if field_name == "size_bytes":
                incoming_value = incoming_size_bytes
            if field_name == "tracker_metadata_json":
                incoming_metadata = payload.get("tracker_metadata")
                if not isinstance(incoming_metadata, dict):
                    continue
                incoming_value = merge_tracker_metadata_json(
                    torrent.tracker_metadata_json,
                    incoming_metadata,
                )
                if incoming_value is None:
                    continue
            if field_name == "source_guid":
                incoming_value = incoming_source_guid
            if field_name in {"published_at", "freeleech_until"} and incoming_value is not None:
                incoming_value = _as_utc_naive_datetime(incoming_value)
                if incoming_value is None:
                    continue
            if getattr(torrent, field_name) != incoming_value:
                setattr(torrent, field_name, incoming_value)
                changed = True

        incoming_revision = payload.get("scrape_revision", REHYDRATE_SCRAPE_REVISION)
        try:
            normalized_revision = max(REHYDRATE_SCRAPE_REVISION, int(incoming_revision))
        except (TypeError, ValueError):
            normalized_revision = REHYDRATE_SCRAPE_REVISION
        if torrent.scrape_revision != normalized_revision:
            torrent.scrape_revision = normalized_revision
            changed = True

        normalized_scraped_at = _as_utc_naive_datetime(scraped_at)
        if normalized_scraped_at is None:
            return False, False
        torrent.last_scraped_at = normalized_scraped_at
        invalidate_inputs(session, torrent, previous_inputs)
        if torrent.normalization_source != 'manual':
            torrent.normalization_status = 'pending'
            torrent.normalization_next_retry_at = None
        session.add(torrent)
        session.commit()
        return True, changed

# ------------------------------------------------------------
# Publica para job_id los contadores, processed y total y devuelve None. Calcula
# progreso total y muta solo el job propietario mediante _update_rehydrate_job;
# perder ownership es un no-op y los errores excepcionales del lock se propagan.
# No conserva lotes ni cola duplicada porque la WebUI solo consume el total.
# ------------------------------------------------------------
async def _record_rehydrate_progress(job_id: str, counters: dict, processed: int, total: int) -> None:
    percent_total = int((processed / total) * 100) if total else 100
    await _update_rehydrate_job(job_id, {
        **counters,
        "processed": processed,
        "remaining_count": max(0, total - processed),
        "percent_total": percent_total,
        "message": f"Procesando ficha {processed}/{total}",
    })

# ------------------------------------------------------------
# Pide al tracker la ficha guid por su id del indexador y fusiona lo raspado.
# Devuelve "updated", "unchanged", "partial", "failed" o "skipped" y registra
# el resultado sin secretos. Sesiones DB cortas alrededor del I/O y commit propio.
# TrackerUnavailable se propaga para que el llamador detenga su trabajo. La usan
# _run_rehydrate_job (en sus dos pasadas) y el checker de CatalogImportJobs;
# depende de _load_rehydrate_context, rehydrate_torrent del indexador y
# _merge_rehydrate_payload.
# ------------------------------------------------------------
async def _rehydrate_guid(guid: str, client) -> str:
    try:
        context, skip_reason = _load_rehydrate_context(guid)
    except Exception as exc:
        logger.error(f"❌ [CACHE] [REHYDRATE] Error preparando ficha {guid}: {exc}")
        return "failed"
    if not context:
        logger.warning(f"⚠️ [CACHE] [REHYDRATE] SKIP | ID={guid} | Motivo='{skip_reason}'.")
        return "skipped"
    indexer = indexer_manager.get_indexer(context["indexer_id"])
    if not indexer or not hasattr(indexer, "rehydrate_torrent"):
        logger.warning(
            f"⚠️ [CACHE] [REHYDRATE] SKIP | ID={guid} | "
            f"Motivo='Indexador sin soporte de rehidratación: {context['indexer_id']}'."
        )
        return "skipped"
    try:
        payload = await indexer.rehydrate_torrent(
            source_guid=context["source_guid"],
            cookie_string=context["cookie_string"],
            base_title=context["base_title"],
            current_original_title=context["current_original_title"],
            client=client,
        )
        await asyncio.sleep(0.5)
        if not isinstance(payload, dict) or not payload:
            logger.error(f"❌ [CACHE] [REHYDRATE] MISS | ID={guid} | source_guid={context['source_guid']}")
            return "failed"
        persisted, changed = _merge_rehydrate_payload(guid, payload, _utcnow_naive())
        if not persisted:
            logger.error(
                f"❌ [CACHE] [REHYDRATE] INVALID | ID={guid} | "
                "La ficha no superó la validación estructural o desapareció antes del commit."
            )
            return "failed"
        is_partial = bool(payload.get("partial")) or bool(payload.get("warnings") or [])
        logger.info(
            f"♻️ [CACHE] [REHYDRATE] HIT | ID={guid} | "
            f"cambios={'sí' if changed else 'no'} | parcial={'sí' if is_partial else 'no'}"
        )
        return "partial" if is_partial else ("updated" if changed else "unchanged")
    except TrackerUnavailable:
        raise
    except Exception as exc:
        logger.error(f"❌ [CACHE] [REHYDRATE] Error en ficha {guid}: {exc}")
        return "failed"

# ------------------------------------------------------------
# Ejecuta secuencialmente un job con un AsyncClient compartido, sesiones DB
# cortas alrededor del I/O y commit independiente por ficha. Recibe UUID y
# selección efímera y no devuelve datos; realiza red/DB, actualiza progreso y
# cancelación, aísla fallos por ficha y convierte fallo global o cancelación de
# shutdown en terminal failed/cancelled. Depende del indexer y helpers de
# lifecycle/merge; siempre cierra el cliente y libera la referencia de su Task.
# TrackerUnavailable detiene el job entero (terminal failed con motivo propio)
# en vez de marcar cada ficha restante como fallida. Antes de cada ficha cede el
# tracker a Sonarr (wait_turn) y, mientras espera, atiende la orden de detenerse.
# Una segunda pasada repite una vez, por su id del tracker, las fichas fallidas
# o parciales; el raspado de cada ficha lo hace _rehydrate_guid.
# ------------------------------------------------------------
async def _run_rehydrate_job(job_id: str, wanted_guids: list[str]) -> None:
    current_task = asyncio.current_task()
    try:
        job_config = await _begin_rehydrate_job(job_id)
        if not job_config:
            return

        mode = job_config["mode"]
        refresh_policy = job_config["refresh_policy"]
        older_than_days = job_config["older_than_days"]
        scope_total, guid_queue, skipped_fresh = _select_rehydrate_guids(
            mode,
            wanted_guids,
            refresh_policy,
            older_than_days,
        )
        total = len(guid_queue)
        await _update_rehydrate_job(job_id, {
            "scope_total": scope_total,
            "total": total,
            "remaining_count": total,
            "skipped_fresh": skipped_fresh,
            "message": "Procesando fichas" if total else "No hay fichas elegibles",
        })

        if total == 0:
            await _finish_rehydrate_job(job_id, "completed", {
                "message": "No hay fichas antiguas que actualizar" if refresh_policy == "stale" else "No hay fichas que actualizar",
                "percent_total": 100,
                "remaining_count": 0,
            })
            return

        counters = {
            "refreshed": 0,
            "updated": 0,
            "unchanged": 0,
            "partial": 0,
            "skipped": 0,
            "failed": 0,
        }
        outcomes = {}

        async with httpx.AsyncClient(follow_redirects=False, timeout=30.0) as shared_client:
            for position, guid in enumerate(guid_queue, start=1):
                if await _stop_rehydrate_if_requested(job_id):
                    logger.warning(
                        f"⏹️ [CACHE] [REHYDRATE] Detenido por usuario | "
                        f"procesadas={position - 1} | restantes={total - position + 1}"
                    )
                    return
                while not await wait_turn(2.0):
                    if await _stop_rehydrate_if_requested(job_id):
                        return
                outcomes[guid] = await _rehydrate_guid(guid, shared_client)
                counters[outcomes[guid]] += 1
                if outcomes[guid] in ("updated", "unchanged", "partial"):
                    counters["refreshed"] += 1
                await _record_rehydrate_progress(job_id, counters, position, total)

            # Segunda pasada: cada ficha fallida o parcial se pide otra vez al tracker
            # por su id; si ahora sale completa sustituye al resultado de la primera.
            for guid in [guid for guid, outcome in outcomes.items() if outcome in ("failed", "partial")]:
                if await _stop_rehydrate_if_requested(job_id):
                    return
                while not await wait_turn(2.0):
                    if await _stop_rehydrate_if_requested(job_id):
                        return
                outcome = await _rehydrate_guid(guid, shared_client)
                if outcome in ("updated", "unchanged") or (outcome == "partial" and outcomes[guid] == "failed"):
                    counters[outcomes[guid]] -= 1
                    counters[outcome] += 1
                    if outcomes[guid] == "failed":
                        counters["refreshed"] += 1
                    logger.info(f"♻️ [CACHE] [REHYDRATE] Reintento correcto | ID={guid} | antes={outcomes[guid]} | ahora={outcome}")
                    outcomes[guid] = outcome
            await _update_rehydrate_job(job_id, counters)

        final_status = await _finish_rehydrate_job(job_id, "completed", {
            **counters,
            "processed": total,
            "message": "Rehidratación completada",
            "percent_total": 100,
            "remaining_count": 0,
        })
        logger.info(
            f"✅ [CACHE] [REHYDRATE] Proceso {final_status or 'finalizado'} | modo={mode} | "
            f"procesadas={total} | refrescadas={counters['refreshed']} | "
            f"actualizadas={counters['updated']} | sin_cambios={counters['unchanged']} | "
            f"parciales={counters['partial']} | omitidas={counters['skipped']} | "
            f"fallidas={counters['failed']}"
        )
    except asyncio.CancelledError:
        await _finish_rehydrate_job(job_id, "cancelled", {
            "message": "Rehidratación detenida por apagado de Kitsunarr",
            "error": None,
        })
        logger.info(
            "Rehidratación cancelada durante el apagado | job_id=%s",
            job_id,
            extra={"category": "REHYDRATE"},
        )
        raise
    except TrackerUnavailable:
        await _finish_rehydrate_job(job_id, "failed", {
            "error": "El tracker no responde; rehidratación detenida.",
            "message": "Tracker no disponible",
        })
        logger.warning('Rehidratación detenida: tracker no disponible | job_id=%s', job_id,
            extra={'category': 'REHYDRATE'})
    except Exception as exc:
        await _finish_rehydrate_job(job_id, "failed", {
            "error": "Error interno durante la rehidratación.",
            "message": "Error durante la rehidratación",
        })
        logger.error(f"❌ [CACHE] [REHYDRATE] Error crítico en job {job_id}: {exc}")
    finally:
        await _release_rehydrate_task(current_task)
        wake_worker("fin de rehidratación")

# ------------------------------------------------------------
# Valida RehydrateForm y devuelve {success, job_id, created} o error lógico. Puede
# reservar el slot global, crear el runner con asyncio.create_task y registrarlo;
# la selección solo vive en la task. Depende de _create_rehydrate_job,
# _run_rehydrate_job y _register_rehydrate_task; request_id deduplica respuestas
# perdidas, entradas inválidas no mutan estado y errores internos se propagan.
# ------------------------------------------------------------
@router.post("/cache/rehydrate")
async def start_rehydrate_cache_entries(data: RehydrateForm):
    mode = (data.mode or "").strip().lower()
    if mode not in ["selected", "all"]:
        return {"success": False, "error": "Modo inválido. Usa 'selected' o 'all'."}
    if mode == "selected" and not data.guids:
        return {"success": False, "error": "No se han recibido GUIDs para rehidratar."}

    refresh_policy = (data.refresh_policy or "complete").strip().lower()
    if refresh_policy not in {"stale", "complete"}:
        return {"success": False, "error": "Política inválida. Usa 'stale' o 'complete'."}

    older_than_days = data.older_than_days if data.older_than_days is not None else 1
    if older_than_days < 1 or older_than_days > 3650:
        return {"success": False, "error": "older_than_days debe ser un entero entre 1 y 3650."}

    request_id = (data.request_id or "").strip() or None
    if request_id and not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", request_id):
        return {
            "success": False,
            "error": "request_id debe contener entre 8 y 64 caracteres alfanuméricos, '-' o '_'.",
        }

    if mode == "selected":
        wanted_guids = list(dict.fromkeys(
            str(guid).strip() for guid in (data.guids or []) if str(guid).strip()
        ))
        if not wanted_guids:
            return {"success": False, "error": "No se han recibido GUIDs válidos para rehidratar."}
    else:
        wanted_guids = []

    job_id, created = await _create_rehydrate_job(
        mode,
        refresh_policy,
        older_than_days,
        request_id=request_id,
    )
    if created:
        task = asyncio.create_task(_run_rehydrate_job(job_id, wanted_guids))
        await _register_rehydrate_task(job_id, task)
    return {"success": True, "job_id": job_id, "created": created}

# ------------------------------------------------------------
# Sin entradas, devuelve {success, active, job} para reenganchar la WebUI. Lee el
# slot bajo _rehydrate_jobs_lock sin crear/mutar trabajo ni hacer I/O; active=false
# es normal. Depende de _public_rehydrate_job y propaga fallos excepcionales del lock.
# ------------------------------------------------------------
@router.get("/cache/rehydrate/active")
async def get_active_rehydrate_job():
    async with _rehydrate_jobs_lock:
        snapshot = _public_rehydrate_job(_rehydrate_active_job) if _rehydrate_active_job else None
    return {"success": True, "active": snapshot is not None, "job": snapshot}

# ------------------------------------------------------------
# Recibe job_id y devuelve success+snapshot desde active/last_terminal o un error
# not-found tipado. Lee bajo _rehydrate_jobs_lock sin mutar lifecycle ni hacer I/O;
# depende de _public_rehydrate_job y propaga fallos excepcionales del lock/copia.
# ------------------------------------------------------------
@router.get("/cache/rehydrate/{job_id}/status")
async def get_rehydrate_job_status(job_id: str):
    async with _rehydrate_jobs_lock:
        job = None
        if _rehydrate_active_job and _rehydrate_active_job.get("job_id") == job_id:
            job = _rehydrate_active_job
        elif _rehydrate_last_terminal_job and _rehydrate_last_terminal_job.get("job_id") == job_id:
            job = _rehydrate_last_terminal_job
        if not job:
            return {
                "success": False,
                "code": "rehydrate_job_not_found",
                "error": "Job de rehidratación no encontrado.",
            }
        snapshot = _public_rehydrate_job(job)
    return {"success": True, "job": snapshot}

# ------------------------------------------------------------
# Recibe job_id y devuelve un dict success/error con snapshot cuando corresponde.
# Bajo _rehydrate_jobs_lock muta cancel_requested y, si queued, active/last_terminal
# y timestamps; running conserva el slot hasta el siguiente punto seguro. Repetir
# un terminal cancelled es idempotente, UUID/estado ajenos son errores lógicos,
# y depende de _utcnow_naive, _public_rehydrate_job y logger.
# ------------------------------------------------------------
@router.post("/cache/rehydrate/{job_id}/cancel")
async def cancel_rehydrate_job(job_id: str):
    global _rehydrate_active_job, _rehydrate_last_terminal_job
    async with _rehydrate_jobs_lock:
        if _rehydrate_active_job and _rehydrate_active_job.get("job_id") == job_id:
            status = _rehydrate_active_job.get("status")
            if status == "queued":
                _rehydrate_active_job.update({
                    "status": "cancelled",
                    "cancel_requested": True,
                    "finished_at": _utcnow_naive().isoformat(),
                    "message": "Rehidratación detenida antes de comenzar",
                })
                _rehydrate_last_terminal_job = dict(_rehydrate_active_job)
                _rehydrate_active_job = None
                terminal = True
            elif status == "running":
                already_requested = bool(_rehydrate_active_job.get("cancel_requested"))
                _rehydrate_active_job["cancel_requested"] = True
                _rehydrate_active_job["message"] = "Deteniendo después de la ficha actual"
                terminal = False
            else:
                return {"success": False, "error": "El job ya no admite cancelación."}
        elif (
            _rehydrate_last_terminal_job
            and _rehydrate_last_terminal_job.get("job_id") == job_id
            and _rehydrate_last_terminal_job.get("status") == "cancelled"
        ):
            return {"success": True, "status": "cancelled", "already_cancelled": True}
        else:
            return {"success": False, "error": "Job de rehidratación no encontrado o ya finalizado."}

    logger.warning(f"⏹️ [CACHE] [REHYDRATE] Solicitud de detención recibida | job_id={job_id}")
    return {
        "success": True,
        "status": "cancelled" if terminal else "stopping",
        "already_requested": already_requested if not terminal else False,
    }

# ------------------------------------------------------------
# Empareja una ficha con un hash 40/64 hexadecimal y, si hay configuración qB,
# consulta telemetría fuera de SQLite antes de un commit corto. Devuelve success y
# warning si el vínculo se guardó pero qB falló; solo una respuesta válida vacía
# aplica not_found. Depende de _load_qbittorrent_access, cliente qB y apply helper.
# ------------------------------------------------------------
@router.post("/torrent/pair")
async def pair_torrent(data: PairTorrentForm):
    info_hash = (data.info_hash or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", info_hash):
        return {"success": False, "error": "El info hash debe tener 40 o 64 caracteres hexadecimales."}

    with Session(engine) as session:
        t = session.exec(select(TorrentCache).where(TorrentCache.guid == data.guid)).first()
        if not t:
            return {"success": False, "error": "Torrent no encontrado en la base de datos."}
        sys_config, password, qb_error = _load_qbittorrent_access(session)

    telemetry = None
    telemetry_observed = False
    warning = qb_error
    if sys_config and password is not None and not qb_error:
        try:
            telemetry = await get_torrent_telemetry(
                sys_config.qbittorrent_url,
                sys_config.qbittorrent_user,
                password,
                info_hash,
            )
            telemetry_observed = True
        except QBittorrentError as exc:
            warning = str(exc)
            logger.warning(f"⚠️ qBittorrent no devolvió telemetría al emparejar {data.guid}: {exc}")

    with Session(engine) as session:
        t = session.exec(select(TorrentCache).where(TorrentCache.guid == data.guid)).first()
        if not t:
            return {"success": False, "error": "Torrent no encontrado en la base de datos."}
        t.info_hash = info_hash
        if telemetry_observed:
            _apply_telemetry_to_torrent(t, telemetry)
        session.add(t)
        session.commit()
    logger.info(f"🔗 Torrent {data.guid} emparejado manualmente con hash {info_hash}")
    return {"success": True, "warning": warning}


# ------------------------------------------------------------
# Refresca por GUID la telemetría qB. Lee ficha/config, cierra SQLite durante el
# GET y persiste después una observación válida; None confirmado marca not_found,
# mientras auth/red/HTTP retorna success=false y conserva el último estado. Devuelve
# métricas normalizadas y `tracker_failure` (None sin fallo, o el mensaje del tracker),
# que no se guarda y cuyo error no invalida las métricas. Depende del cliente qB y
# _apply_telemetry_to_torrent.
# ------------------------------------------------------------
@router.get("/torrent/{guid}/telemetry")
async def get_torrent_client_telemetry(guid: str):
    with Session(engine) as session:
        t = session.exec(select(TorrentCache).where(TorrentCache.guid == guid)).first()
        if not t:
            return {"success": False, "error": "Torrent no encontrado."}
        if not t.info_hash:
            return {"success": False, "error": "La ficha no tiene info_hash vinculado."}

        info_hash = t.info_hash
        sys_config, password, qb_error = _load_qbittorrent_access(session)
        if qb_error:
            return {"success": False, "error": qb_error}

    try:
        telemetry = await get_torrent_telemetry(
            sys_config.qbittorrent_url,
            sys_config.qbittorrent_user,
            password,
            info_hash,
        )
    except QBittorrentError as exc:
        logger.warning(f"⚠️ qBittorrent no actualizó telemetría para {guid}: {exc}")
        return {"success": False, "error": str(exc)}

    tracker_failure = None
    if telemetry:
        try:
            tracker_failure = await get_tracker_failure(
                sys_config.qbittorrent_url,
                sys_config.qbittorrent_user,
                password,
                info_hash,
                telemetry["client_status"],
            )
        except QBittorrentError as exc:
            logger.debug(f"qBittorrent no devolvió los trackers de {guid}: {exc}")

    with Session(engine) as session:
        t = session.exec(select(TorrentCache).where(TorrentCache.guid == guid)).first()
        if not t:
            return {"success": False, "error": "Torrent no encontrado."}
        _apply_telemetry_to_torrent(t, telemetry)
        session.add(t)
        session.commit()
        session.refresh(t)

        return {
            "success": True,
            "exists_in_client": t.exists_in_client,
            "telemetry": {
                "info_hash": t.info_hash,
                "progress": t.progress,
                "client_status": t.client_status,
                "download_speed": t.download_speed,
                "upload_speed": t.upload_speed,
                "ratio": telemetry.get("ratio") if telemetry else None,
                "eta": t.eta,
                "peers_seeds": t.peers_seeds,
                "peers_leechs": t.peers_leechs,
                "tracker_failure": tracker_failure,
            }
        }


# ------------------------------------------------------------
# Descarga metainfo y calcula/persiste su info hash para clientes legacy del API.
# Recibe GUID y devuelve hash o error lógico; separa lecturas/escritura SQLite del
# I/O tracker, no altera qBittorrent y conserva compatibilidad aunque la WebUI ya
# no exponga esta acción. Depende del indexer y calculate_metainfo_hash.
# ------------------------------------------------------------
@router.post("/torrent/{guid}/calculate_hash")
async def calculate_torrent_info_hash(guid: str):
    with Session(engine) as session:
        t = session.exec(select(TorrentCache).where(TorrentCache.guid == guid)).first()
        if not t:
            return {"success": False, "error": "Torrent no encontrado."}

        indexer = indexer_manager.get_indexer(t.indexer)
        if not indexer:
            return {"success": False, "error": f"El indexador '{t.indexer}' no esta disponible."}

        idx_config = session.exec(select(IndexerConfig).where(IndexerConfig.identifier == t.indexer)).first()
        tracker_cookie = decrypt_secret(idx_config.cookie_string) if idx_config and idx_config.cookie_string else ""
        source_guid = t.source_guid or (guid.split("-", 1)[1] if "-" in guid else guid)

    try:
        torrent_bytes = await indexer.download_torrent(source_guid, tracker_cookie)
        info_hash = calculate_metainfo_hash(torrent_bytes)
    except Exception as exc:
        logger.error(f"No se pudo calcular Info Hash para {guid}: {type(exc).__name__}")
        return {"success": False, "error": "No se pudo descargar o procesar el .torrent origen."}

    with Session(engine) as session:
        t = session.exec(select(TorrentCache).where(TorrentCache.guid == guid)).first()
        if not t:
            return {"success": False, "error": "Torrent no encontrado."}
        t.info_hash = info_hash
        session.add(t)
        session.commit()

    logger.info(f"Info Hash calculado manualmente para {guid}: {info_hash}")
    return {"success": True, "info_hash": info_hash}


# ------------------------------------------------------------
# Envía el metainfo original de una ficha a qBittorrent. Recibe GUID y devuelve
# hash, telemetría y si ya existía; lee tracker/qB en una Session corta, descarga
# fuera de SQLite, calcula/persiste hash, añade multipart si falta y verifica su
# presencia con reintentos acotados. Muta DB y qB, conserva bytes info intactos y
# devuelve error seguro ante configuración, tracker o WebAPI. Depende del manager,
# add_torrent, get_torrent_telemetry y calculate_metainfo_hash.
# ------------------------------------------------------------
@router.post("/torrent/{guid}/send_to_client")
async def send_torrent_to_client(guid: str):
    with Session(engine) as session:
        torrent = session.exec(
            select(TorrentCache).where(TorrentCache.guid == guid)
        ).first()
        if not torrent:
            return {"success": False, "error": "Torrent no encontrado."}

        indexer = indexer_manager.get_indexer(torrent.indexer)
        if not indexer:
            return {
                "success": False,
                "error": f"El indexador '{torrent.indexer}' no esta disponible.",
            }
        indexer_config = session.exec(
            select(IndexerConfig).where(IndexerConfig.identifier == torrent.indexer)
        ).first()
        tracker_cookie = (
            decrypt_secret(indexer_config.cookie_string)
            if indexer_config and indexer_config.cookie_string
            else ""
        )
        source_guid = torrent.source_guid or (
            guid.split("-", 1)[1] if "-" in guid else guid
        )
        qb_config, qb_password, qb_error = _load_qbittorrent_access(session)
        if qb_error:
            return {"success": False, "error": qb_error}
        qb_url = qb_config.qbittorrent_url
        qb_user = qb_config.qbittorrent_user

    try:
        torrent_bytes = await indexer.download_torrent(source_guid, tracker_cookie)
        info_hash = calculate_metainfo_hash(torrent_bytes)
    except Exception as exc:
        logger.error(
            f"No se pudo preparar el envío a qBittorrent para {guid}: {type(exc).__name__}"
        )
        return {
            "success": False,
            "error": "No se pudo descargar o procesar el .torrent origen.",
        }

    with Session(engine) as session:
        torrent = session.exec(
            select(TorrentCache).where(TorrentCache.guid == guid)
        ).first()
        if not torrent:
            return {"success": False, "error": "Torrent no encontrado."}
        torrent.info_hash = info_hash
        session.add(torrent)
        session.commit()

    try:
        telemetry = await get_torrent_telemetry(
            qb_url,
            qb_user,
            qb_password,
            info_hash,
        )
        already_in_client = telemetry is not None
        if telemetry is None:
            await add_torrent(
                qb_url,
                qb_user,
                qb_password,
                torrent_bytes,
                f"{guid}.torrent",
            )
            for delay in (0.0, 0.1, 0.2, 0.4, 0.8, 1.0):
                if delay:
                    await asyncio.sleep(delay)
                telemetry = await get_torrent_telemetry(
                    qb_url,
                    qb_user,
                    qb_password,
                    info_hash,
                )
                if telemetry is not None:
                    break
    except QBittorrentError as exc:
        logger.warning(f"⚠️ qBittorrent rechazó el envío de {guid}: {exc}")
        return {
            "success": False,
            "error": str(exc),
            "info_hash": info_hash,
        }

    if telemetry is None:
        logger.warning(
            f"⚠️ qBittorrent aceptó la petición de {guid}, pero no publicó el hash esperado."
        )
        return {
            "success": False,
            "error": "qBittorrent aceptó la petición, pero el torrent no apareció en el cliente.",
            "info_hash": info_hash,
        }

    with Session(engine) as session:
        torrent = session.exec(
            select(TorrentCache).where(TorrentCache.guid == guid)
        ).first()
        if not torrent:
            return {"success": False, "error": "Torrent no encontrado."}
        torrent.info_hash = info_hash
        _apply_telemetry_to_torrent(torrent, telemetry)
        session.add(torrent)
        session.commit()

    action_label = (
        "ya estaba presente en" if already_in_client else "fue enviado a"
    )
    logger.info(f"📥 Torrent {guid} {action_label} qBittorrent con hash {info_hash}.")
    return {
        "success": True,
        "info_hash": info_hash,
        "already_in_client": already_in_client,
        "telemetry": telemetry,
    }
