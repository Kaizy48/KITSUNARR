"""Trazabilidad por clave primaria, sin payloads, configuración ni secretos."""

from core.app.catalog_io import catalog_session
from core.app.logger import logger
from core.database.models import TorrentCache, Series


# ------------------------------------------------------------
# Lee estado ya confirmado de una ficha y emite un evento correlacionado por
# GUID (PK real). Sesión breve sin red; no revela sinopsis, prompts ni claves.
# Caller ejecuta en database_call después del commit, nunca anuncia staging
# como persistido. Ausencia concurrente se registra como retirada.
# ------------------------------------------------------------
def log_torrent_state(engine, guid):
    with catalog_session(engine) as session:
        row = session.get(TorrentCache, guid)
        if row is None:
            logger.info('Ficha retirada | guid=%s', guid, extra={'category': 'METADATA'})
            return
        series = session.get(Series, row.series_id) if row.series_id else None
        logger.info('Estado persistido | guid=%s | revisión=%s | identidad=%s | origen=%s | tvdb=%s | normalización=%s | temporada=%s | reintentos=%s | próxima_prueba=%s',
            row.guid, row.identity_input_revision, row.identification_status,
            row.identity_source, series.tvdb_id if series else 'sin asignar',
            row.normalization_status, row.parsed_season, row.identification_attempt_count,
            row.identification_next_retry_at or 'sin programar', extra={'category': 'METADATA'})
