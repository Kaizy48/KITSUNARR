"""Transacciones del catálogo Sonarr: sin HTTP ni engine global."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json

from sqlalchemy import delete, update, func, or_
from sqlmodel import select

from core.app.catalog_io import catalog_session
from core.app.encrypt import decrypt_secret
from core.database.catalog import add_catalog_record
from core.database.models import (Episode, Season, Series, SeriesSeasonAlias, SpecialRuntime, SystemConfig,
                                  TorrentCache)
from services.arr.sonarr_client import normalize_sonarr_url, validate_api_key, SonarrError
from services.arr.sonarr_contracts import SonarrEpisode, SonarrSeries
from services.metadata.contracts import EpisodeBatch, SeriesData


@dataclass(frozen=True)
class StagedSeries:
    item: SonarrSeries
    episodes: tuple[SonarrEpisode, ...] | None
    baseline: tuple | None
    connection: bytes = field(repr=False)


# ------------------------------------------------------------
# Lee credenciales del singleton en sesión del caller; devuelve escalares solo
# para backend. No hace red ni commit; valida configuración con contrato.
# ------------------------------------------------------------
def credentials(session):
    config = session.get(SystemConfig, 1)
    if not config or not config.sonarr_url or not config.sonarr_url.strip():
        raise SonarrError("sonarr_url_missing")
    if not config.sonarr_key:
        raise SonarrError("sonarr_key_missing")
    return normalize_sonarr_url(config.sonarr_url), validate_api_key(decrypt_secret(config.sonarr_key))


# ------------------------------------------------------------
# Copia fila/datos y opcionalmente episodios en una lectura consistente; salida
# sin configuración ni secretos. No hace red; el caller decide frescura/autoridad.
# Paginación de biblioteca limita memoria; ninguna sesión escapa del contexto.
# El detalle añade ámbitos de aliases y recuento de fichas vinculadas listas
# mediante índice series_id, sin cargar torrents completos ni datos de conexión.
# ------------------------------------------------------------
def read_catalog(engine, tvdb_id=None, *, offset=0, limit=100, episodes=False):
    with catalog_session(engine) as session:
        if tvdb_id is None:
            return [row.model_dump() for row in session.exec(select(Series).order_by(Series.tvdb_id).offset(offset).limit(limit))]
        row = session.exec(select(Series).where(Series.tvdb_id == tvdb_id)).first()
        if row is None:
            return None
        result = row.model_dump()
        result['linked_torrents_count'] = session.exec(select(func.count()).select_from(TorrentCache).where(
            TorrentCache.series_id == row.id, TorrentCache.identification_status == 'ready')).one()
        result['season_aliases'] = [dict(title=item.title, season_number=item.season_number,
            scene_season_number=item.scene_season_number) for item in session.exec(
                select(SeriesSeasonAlias).where(SeriesSeasonAlias.series_id == row.id)
                .order_by(SeriesSeasonAlias.position))]
        result["seasons"] = [item.model_dump() for item in session.exec(select(Season).where(Season.series_id == row.id).order_by(Season.season_number))]
        if episodes:
            records = session.exec(select(Episode).where(Episode.series_id == row.id).order_by(Episode.season_number, Episode.episode_number).limit(20001)).all()
            if len(records) > 20000:
                raise SonarrError("too_large")
            result["episodes"] = [item.model_dump() for item in records]
        return result


# ------------------------------------------------------------
# Biblioteca WebUI: página y total consistentes en lectura local, título/alias/ID
# filtrados con parámetros y comodines escapados. No hace red ni importa series;
# proyecta solo metadatos ligeros, sin URLs remotas ni credenciales. Máximo 200.
# Una tarjeta por maestro acreditado con vínculo listo. Dos agregados acotados
# por página añaden temporadas/vínculos sin N+1 ni datos sensibles.
# ------------------------------------------------------------
def browse_catalog(engine, query='', offset=0, limit=48):
    if not isinstance(query, str) or len(query) > 200 or type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError('Paginación inválida.')
    query = query.strip()
    aliases = func.json_each(Series.aliases).table_valued('value').alias('series_alias')
    alias_match = select(1).select_from(aliases).where(aliases.c.value.icontains(query, autoescape=True)).correlate(Series).exists()
    predicate = or_(Series.title.icontains(query, autoescape=True), alias_match)
    if query.isascii() and query.isdecimal() and len(query) <= 10:
        predicate = or_(predicate, Series.tvdb_id == int(query))
    linked = select(TorrentCache.guid).where(
        TorrentCache.series_id == Series.id, TorrentCache.identification_status == 'ready'
    ).correlate(Series).exists()
    filters = (predicate, Series.in_sonarr_library.is_(True), Series.origin == 'sonarr_library',
               Series.identity_verified_at.is_not(None), linked)
    with catalog_session(engine) as session:
        total = session.exec(select(func.count()).select_from(Series).where(*filters)).one()
        rows = session.exec(select(Series).where(*filters).order_by(Series.title, Series.tvdb_id).offset(offset).limit(limit)).all()
        identifiers = [row.id for row in rows]
        seasons = dict(session.exec(select(Season.series_id, func.count()).where(
            Season.series_id.in_(identifiers), Season.season_number > 0).group_by(Season.series_id)).all()) if identifiers else {}
        torrents = dict(session.exec(select(TorrentCache.series_id, func.count()).where(
            TorrentCache.series_id.in_(identifiers), TorrentCache.identification_status == 'ready').group_by(TorrentCache.series_id)).all()) if identifiers else {}
        fields = ('tvdb_id', 'title', 'first_aired', 'status', 'origin', 'in_sonarr_library',
                  'identity_verified_at', 'metadata_synced_at', 'episodes_synced_at')
        return {'success': True, 'series': [{**{key: getattr(row, key) for key in fields},
                'season_count': seasons.get(row.id, 0), 'linked_torrents_count': torrents.get(row.id, 0)} for row in rows],
                'total': total, 'offset': offset, 'limit': limit}


# ------------------------------------------------------------
# Invalida acreditación de instancia sin borrar catálogo ni decisiones torrent.
# Conserva texto, temporadas y episodios; borra IDs locales Sonarr y frescura
# ligada a esa instancia. Se usa al cambiar conexión o colisionar un ID reutilizado.
# Solo SQL en transacción del caller; errores exigen rollback completo.
# ------------------------------------------------------------
def invalidate_binding(session, series_id=None):
    series_query = update(Series)
    episode_query = update(Episode)
    if series_id is not None:
        series_query = series_query.where(Series.id == series_id)
        episode_query = episode_query.where(Episode.series_id == series_id)
    session.execute(episode_query.values(sonarr_episode_id=None))
    session.execute(series_query.values(
        sonarr_series_id=None, origin="imported", in_sonarr_library=None,
        identity_verified_at=None, metadata_synced_at=None, episodes_synced_at=None,
    ))
    session.expire_all()


# ------------------------------------------------------------
# Upsert por ID externo validado. Conserva PK, enriquecimiento y episodios; una
# ficha lookup nunca pisa una biblioteca confirmada salvo ausencia explícita.
# Reasignaciones de ID interno invalidan IDs de episodios, no sus datos. Temporadas
# ausentes se conservan para no borrar episodios/arte manual por cascada. Sustituye
# scopes del mismo snapshot Sonarr en transacción, sin conservar ámbitos viejos.
# Un cambio de catálogo/episodios reabre solo normalización automática de vinculados.
# Sin commit ni red; cualquier error revierte maestro y scopes juntos.
# ------------------------------------------------------------
def store_series(session, item, *, library_absent=False):
    data = SeriesData.model_validate(item.series.model_dump())
    row = session.exec(select(Series).where(Series.tvdb_id == data.tvdb_id)).first()
    if row and row.origin == "sonarr_library" and data.origin == "sonarr_lookup" and not library_absent:
        return row.id
    if data.sonarr_series_id is not None:
        owner = session.exec(select(Series).where(Series.sonarr_series_id == data.sonarr_series_id, Series.tvdb_id != data.tvdb_id)).first()
        if owner:
            invalidate_binding(session, owner.id)
    if row is None:
        row = add_catalog_record(session, data)
    else:
        old_id = row.sonarr_series_id
        values = data.model_dump(exclude={"episodes_synced_at"})
        if old_id != data.sonarr_series_id:
            session.execute(update(Episode).where(Episode.series_id == row.id).values(sonarr_episode_id=None))
            row.episodes_synced_at = None
        for field, value in values.items():
            setattr(row, field, value)
        session.add(row)
        session.flush()
    for remote in item.seasons:
        season = session.get(Season, (row.id, remote.season_number))
        if season is None:
            add_catalog_record(session, remote.to_local(row.id))
        elif remote.poster_url is not None:
            season.poster_url = remote.poster_url
            session.add(season)
    prior_scopes = [dict(title=alias.title, season_number=alias.season_number, scene_season_number=alias.scene_season_number)
        for alias in session.exec(select(SeriesSeasonAlias).where(SeriesSeasonAlias.series_id == row.id)
                                  .order_by(SeriesSeasonAlias.position))]
    if prior_scopes != [scope.model_dump() for scope in item.season_aliases]:
        requeue_seasons(session, row.id)
    session.execute(delete(SeriesSeasonAlias).where(SeriesSeasonAlias.series_id == row.id))
    session.add_all([SeriesSeasonAlias(series_id=row.id, position=i, **scope.model_dump())
                     for i, scope in enumerate(item.season_aliases)])
    session.flush()
    return row.id


# ------------------------------------------------------------
# Materializa una serie preparada únicamente dentro del guard de escritura
# del caller. Revalida instancia y fila previa; recauda episodios en la misma
# transacción que el vínculo. No consulta Sonarr ni confirma por su cuenta.
# ------------------------------------------------------------
def store_staged_series(session, staged, *, invalidate_catalog=False):
    from services.metadata.catalog import CatalogError, connection_token
    external = staged.item.series.tvdb_id
    current = session.exec(select(Series).where(Series.tvdb_id == external)).first()
    baseline = (current.id, current.metadata_synced_at, current.origin, current.sonarr_series_id) if current else None
    if connection_token(credentials(session)) != staged.connection or baseline != staged.baseline:
        raise CatalogError('changed')
    if invalidate_catalog:
        invalidate_binding(session)
    series_id = store_series(session, staged.item, library_absent=not staged.item.series.in_sonarr_library)
    if staged.episodes is not None:
        replace_episodes(session, session.get(Series, series_id), staged.episodes)
    return series_id


# ------------------------------------------------------------
# Añade a los episodios de una serie, ya copiados como diccionarios, la duración guardada de
# sus especiales en la clave `runtime` (None si falta). Devuelve la misma lista. Solo lectura
# en la sesión del caller. La usan: identity_store.normalized_decision y
# forum_resolution.catalog_evidence.
# ------------------------------------------------------------
def with_special_minutes(session, series_id, episodes):
    minutes = special_minutes(session, series_id)
    for row in episodes:
        row['runtime'] = minutes.get(row['episode_number']) if row['season_number'] == 0 else None
    return episodes


# ------------------------------------------------------------
# Minutos guardados de los especiales de una serie por número de episodio S00. Solo lectura.
# La usan: with_special_minutes y replace_episodes.
# ------------------------------------------------------------
def special_minutes(session, series_id):
    return dict(session.exec(select(SpecialRuntime.episode_number, SpecialRuntime.minutes)
                             .where(SpecialRuntime.series_id == series_id)).all())


# ------------------------------------------------------------
# Reemplaza episodios de una única serie solo con staging completo validado por
# de cliente y EpisodeBatch. Asegura temporadas (incluye S00); DELETE/inserts/timestamp
# comparten transacción. Colisión de IDs/SQL revierte todo en catalog_session.
# El caller debe acreditar existencia Sonarr antes y después incluso si [] válido.
# Marca normalización automática pendiente tras cambiar su catálogo, sin tocar
# identidad/manuales: el worker consume esa señal una vez, usando episodios locales.
# Datos idénticos (independiente de timestamp de sync) no reabren normalización.
# La duración de los especiales se sustituye en la misma transacción (SpecialRuntime) y
# también cuenta como cambio de catálogo.
# ------------------------------------------------------------
def replace_episodes(session, row, remote_episodes):
    batch = EpisodeBatch(series_id=row.id, episodes=[item.to_local(row.id) for item in remote_episodes])
    prior = [episode.model_dump(exclude={'id'}) for episode in session.exec(select(Episode)
        .where(Episode.series_id == row.id).order_by(Episode.season_number, Episode.episode_number).limit(20001))]
    if len(prior) > 20000:
        raise ValueError('Catálogo de episodios fuera de límites.')
    incoming = [episode.model_dump() for episode in sorted(batch.episodes, key=(
        # ------------------------------------------------------------
        # Clave pura de sorted: recibe un episodio de la respuesta y devuelve
        # temporada/número para comparar lotes en orden estable antes del
        # reemplazo atómico. No escribe ni consulta Sonarr.
        # ------------------------------------------------------------
        lambda entry: (entry.season_number, entry.episode_number)
    ))]
    minutes = {item.episode_number: item.runtime for item in remote_episodes
               if item.season_number == 0 and item.runtime is not None}
    changed = prior != incoming or minutes != special_minutes(session, row.id)
    for number in {item.season_number for item in batch.episodes}:
        if session.get(Season, (row.id, number)) is None:
            session.add(Season(series_id=row.id, season_number=number))
    session.flush()
    session.execute(delete(Episode).where(Episode.series_id == row.id))
    session.add_all([Episode(**item.model_dump()) for item in batch.episodes])
    session.execute(delete(SpecialRuntime).where(SpecialRuntime.series_id == row.id))
    session.add_all([SpecialRuntime(series_id=row.id, episode_number=number, minutes=value)
                     for number, value in minutes.items()])
    session.flush()
    row.episodes_synced_at = datetime.now(timezone.utc).replace(tzinfo=None)
    session.add(row)
    if changed:
        requeue_seasons(session, row.id)


# ------------------------------------------------------------
# Señala solo normalización automática vinculada tras cambiar catálogo/scopes.
# SQL transaccional del caller, sin reidentificar ni despertar desde el thread.
# Datos idénticos no llaman este helper: evita un pase extra por cada ficha nueva.
# ------------------------------------------------------------
def requeue_seasons(session, series_id):
    session.execute(update(TorrentCache).where(TorrentCache.series_id == series_id,
        TorrentCache.identification_status == 'ready', TorrentCache.normalization_source != 'manual')
        .values(normalization_status='pending', normalization_next_retry_at=None))


# ------------------------------------------------------------
# Prepara la confirmación de una selección local. Lee el conjunto completo de
# vínculos directos, incluso pendientes, sin cargar snapshots. Huella acotada
# por lectura incremental y determinista; no autoriza por sí sola ni escribe.
# ------------------------------------------------------------
def series_deletion_impact(session, tvdb_ids):
    from services.metadata.catalog import CatalogError
    masters = session.exec(select(Series.id, Series.tvdb_id, Series.title, Series.metadata_synced_at)
        .where(Series.tvdb_id.in_(tvdb_ids)).order_by(Series.tvdb_id)).all()
    if len(masters) != len(tvdb_ids):
        raise CatalogError('changed')
    summary = {row.id: dict(tvdb_id=row.tvdb_id, title=row.title, torrents=0) for row in masters}
    digest = hashlib.sha256(json.dumps([tuple(row) for row in masters], default=str).encode())
    links = session.exec(select(TorrentCache.series_id, TorrentCache.guid)
        .where(TorrentCache.series_id.in_(tuple(summary))).order_by(TorrentCache.series_id, TorrentCache.guid))
    for series_id, guid in links:
        summary[series_id]['torrents'] += 1
        digest.update(json.dumps([series_id, guid]).encode())
    return {'success': True, 'series': list(summary.values()), 'revision': digest.hexdigest()}


# ------------------------------------------------------------
# Confirma y borra el conjunto completo bajo BEGIN IMMEDIATE del caller. Un
# cambio de selección/vínculos provoca conflicto antes de tocar filas. FKs
# limpian hijos y candidatos sin borrar torrents ajenos ni acceder a Sonarr.
# ------------------------------------------------------------
def delete_series_group(session, tvdb_ids, revision):
    from services.metadata.catalog import CatalogError
    impact = series_deletion_impact(session, tvdb_ids)
    if impact['revision'] != revision:
        raise CatalogError('changed')
    local_ids = select(Series.id).where(Series.tvdb_id.in_(tvdb_ids))
    session.execute(delete(TorrentCache).where(TorrentCache.series_id.in_(local_ids)))
    session.execute(delete(Series).where(Series.tvdb_id.in_(tvdb_ids)))
    return {'success': True, 'series': len(tvdb_ids), 'torrents': sum(row['torrents'] for row in impact['series'])}


