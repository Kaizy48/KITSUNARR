"""Invalidación explícita M5 dentro de transacciones de escritores existentes."""

from sqlalchemy import delete, update
from core.app.catalog_io import catalog_session
from core.database.models import TorrentCache, TorrentSeriesCandidate
from services.metadata.catalog_store import invalidate_binding


# ------------------------------------------------------------
# Captura solo inputs efectivos de identidad, no timestamps/swarm/telemetría.
# None identifica alta nueva; no SQL/red, el caller conserva esta tupla breve.
# ------------------------------------------------------------
def inputs(row):
    if row is None:
        return None
    return (row.original_title, row.tracker_title,
            row.description_override if row.description_override is not None else row.description)


# ------------------------------------------------------------
# Invalida una decisión solo si cambió su entrada efectiva. Preserva propiedades
# manuales y datos previos; pendientes dejan de publicarse como acreditados.
# Caller aporta sesión/tupla anterior, controla commit y despierta worker después.
# Elimina candidatos obsoletos en la misma transacción sin llamadas remotas.
# ------------------------------------------------------------
def invalidate_inputs(session, row, before):
    if before is None or before == inputs(row):
        return False
    row.identity_input_revision += 1
    if row.identity_source != "manual":
        row.identification_status = "pending"
        row.identification_attempt_count = 0
        row.identification_next_retry_at = None
    if row.normalization_source != "manual":
        row.normalization_status = "pending"
        row.normalization_attempt_count = 0
        row.normalization_next_retry_at = None
    session.add(row)
    session.execute(delete(TorrentSeriesCandidate).where(TorrentSeriesCandidate.torrent_guid == row.guid))
    return True


# ------------------------------------------------------------
# Reabre identidades automáticas tras un cambio de configuración. Un cambio
# Sonarr retira además la acreditación de la conexión anterior, en la misma
# transacción del guardado. Respeta las decisiones manuales y no hace red ni commit.
# ------------------------------------------------------------
def reset_identity_for_configuration(session, *, connection_changed=False):
    query = update(TorrentCache).where(TorrentCache.identity_source != "manual")
    if connection_changed:
        invalidate_binding(session)
    else:
        query = query.where(TorrentCache.identification_status.in_(("blocked", "not_found", "transient_error")))
    session.execute(query.values(identification_status="pending", identification_attempt_count=0,
        identification_next_retry_at=None, identity_input_revision=TorrentCache.identity_input_revision + 1))


# ------------------------------------------------------------
# Ejecuta reset_identity_for_configuration cuando el caller ya cerró su sesión.
# Usa una transacción propia y deja propagar el error para que no se anuncie éxito.
# ------------------------------------------------------------
def retry_configuration(engine, *, connection_changed=False):
    with catalog_session(engine, write=True) as session:
        reset_identity_for_configuration(session, connection_changed=connection_changed)
