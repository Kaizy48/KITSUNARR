"""Hipótesis aditivas por ficha: nunca atribuyen identidad ni crean maestros."""

from sqlmodel import select
from core.app.catalog_io import catalog_session
from core.app.logger import logger
from core.database.models import Series, TorrentCandidatePool
from services.arr.sonarr_client import SonarrError
from services.metadata.catalog import connection_token
from services.metadata.catalog_store import credentials
from services.metadata.identity import CandidateSet, CandidateEvidence, IdentityCandidate

MAX_POOL = 100


# ------------------------------------------------------------
# Proyecta maestros ya acreditados para consumidores manuales/compatibilidad.
# No consulta proveedores ni crea filas. La evidencia protege el commit posterior.
# ------------------------------------------------------------
def candidate_set(rows, token, obvious=None):
    return CandidateSet(tuple(IdentityCandidate(tvdb_id=row.tvdb_id, title=row.title,
        aliases=row.aliases, year=row.first_aired.year if row.first_aired else None) for row in rows),
        tuple(CandidateEvidence(row.id, row.tvdb_id, row.identity_verified_at, row.metadata_synced_at)
              for row in rows), obvious, False, token)


# ------------------------------------------------------------
# Consulta local opcional de un ID ya acreditado; no crea ficha de biblioteca.
# La búsqueda de red usa SonarrCatalog.query_hypothesis sin pasar por este helper.
# ------------------------------------------------------------
def query_candidate(engine, tvdb_id):
    with catalog_session(engine) as session:
        try:
            token = connection_token(credentials(session))
        except SonarrError:
            return None
        row = session.exec(select(Series).where(Series.tvdb_id == tvdb_id)).first()
        return candidate_set([row], token, tvdb_id) if row and row.origin != 'imported' else None


# ------------------------------------------------------------
# Fusiona hipótesis solo en la misma revisión/conexión. Hasta 100 IDs distintos;
# no elimina candidatos al añadir otros ni crea Series. Desborde falla cerrado.
# Datos importados sin conexión son pistas, nunca evidencia de autoridad.
# Conserva recomendaciones Arr, incluso de descartados, como memoria acotada
# para no reabrir indefinidamente una misma consulta. seeded_candidates los oculta.
# ------------------------------------------------------------
def merge_pool(session, row, found):
    pool = session.get(TorrentCandidatePool, row.guid)
    if pool is None:
        pool = TorrentCandidatePool(torrent_guid=row.guid)
    if pool.input_revision != row.identity_input_revision or pool.connection != found.connection.hex():
        pool.candidates, pool.rejected = [], []
    merged = {item['tvdb_id']: item for item in pool.candidates}
    for candidate in found.candidates:
        if candidate.tvdb_id not in pool.rejected:
            previous = merged.get(candidate.tvdb_id, {})
            merged[candidate.tvdb_id] = {'tvdb_id': candidate.tvdb_id, 'title': candidate.title,
                'query_recommended': candidate.query_recommended or previous.get('query_recommended', False)}
    if len(merged) > MAX_POOL:
        raise ValueError('Demasiadas hipótesis de identidad; revisar la ficha.')
    pool.candidates = list(merged.values())
    pool.input_revision, pool.connection = row.identity_input_revision, found.connection.hex()
    session.add(pool)
    return pool


# ------------------------------------------------------------
# Solo consultas Torznab aportan semillas; interactive se rechaza aun si recibe
# contexto manipulado. Añade, nunca confirma identidad ni cambia normalización.
# Nueva evidencia invalida workers en vuelo y despierta una ficha no manual.
# Solo el ID solicitado/resuelto inequívocamente en contexto obtiene recomendación;
# ninguna consulta interactiva o prefijo del título crea esa marca. Una primera
# recomendación explícita recupera un descartado; repetirla no reinicia intentos.
# Preserva rechazos ajenos, manuales y ready; no hace HTTP ni wake desde el thread.
# ------------------------------------------------------------
def seed_query_identity(session, row, context):
    found = getattr(context, 'query_candidates', None)
    if (getattr(context, 'interactive', False) or not found or not found.candidates
            or row.identity_source == 'manual'):
        return
    try:
        if connection_token(credentials(session)) != found.connection:
            return
    except SonarrError:
        return
    recommended = getattr(context, 'tvdb_id', None) or found.obvious_id
    found = CandidateSet(tuple(candidate.model_copy(update={
        'query_recommended': candidate.tvdb_id == recommended}) for candidate in found.candidates),
        found.evidence, found.obvious_id, found.overflow, found.connection)
    pool = session.get(TorrentCandidatePool, row.guid)
    valid_pool = bool(pool and pool.input_revision == row.identity_input_revision
                      and pool.connection == found.connection.hex())
    previous = {item['tvdb_id']: item for item in pool.candidates} if valid_pool else {}
    current = set(previous) | set(pool.rejected) if valid_pool else set()
    added = {item.tvdb_id for item in found.candidates} - current
    promoted = any(item.query_recommended and not previous.get(item.tvdb_id, {}).get('query_recommended', False)
                   for item in found.candidates)
    if promoted and valid_pool:
        pool.rejected = [identifier for identifier in pool.rejected if identifier != recommended]
    pool = merge_pool(session, row, found)
    if added or promoted:
        row.identity_input_revision += 1
        pool.input_revision = row.identity_input_revision
        if row.identification_status != 'ready':
            row.identification_status = 'pending'
            row.identification_attempt_count = 0
            row.identification_next_retry_at = None
        session.add(row)
        session.add(pool)
    logger.debug('Hipótesis de consulta | guid=%s | recomendado=%s | evidencia_nueva=%s | estado=%s | revision=%s',
        row.guid, recommended or 'ninguno', bool(added or promoted), row.identification_status,
        row.identity_input_revision, extra={'category': 'METADATA'})
    session.flush()


# ------------------------------------------------------------
# Recupera hipótesis vigentes sin tocar biblioteca. Solo misma configuración y
# revisión; la importación requiere nueva acreditación de Sonarr antes del uso.
# Preview sin revisión no reutiliza semillas. Por defecto excluye rechazados;
# rejected=True devuelve su memoria para veto numérico y exclusión del ranking.
# Conserva recomendación histórica en DB; no HTTP ni escritura.
# ------------------------------------------------------------
def seeded_candidates(engine, snapshot, *, rejected=False):
    with catalog_session(engine) as session:
        pool = session.get(TorrentCandidatePool, snapshot.guid)
        if (pool is None or pool.input_revision != getattr(snapshot, 'revision', None)
                or pool.connection != snapshot.connection.hex()):
            return None
        return CandidateSet(tuple(IdentityCandidate.model_validate(item) for item in pool.candidates
                                  if (item['tvdb_id'] in pool.rejected) == rejected),
            (), None, False, snapshot.connection)


# ------------------------------------------------------------
# Persiste staging/rechazos bajo las guardas originales del worker, sin alterar
# su fingerprint. Un rechazado sale del conjunto elegible, pero conserva su DTO
# y recomendación para reconocer nueva evidencia. Retorna False ante edición o
# borrado concurrente; nunca pisa manuales ni hace HTTP. Hasta 100 DTOs/rechazos.
# replace_additional retira extras anteriores no recomendados/no rechazados antes
# de reunir la ventana actual de 5; recomendaciones y memoria de rechazo quedan.
# ------------------------------------------------------------
def save_hypotheses(engine, snapshot, found, rejected=None, *, replace_additional=False):
    from services.metadata.identity_store import _current
    with catalog_session(engine, write=True) as session:
        row = _current(session, snapshot)
        if row is None:
            return False
        if replace_additional:
            pool = session.get(TorrentCandidatePool, row.guid)
            if pool and pool.input_revision == row.identity_input_revision and pool.connection == found.connection.hex():
                current_ids = {item.tvdb_id for item in found.candidates}
                pool.candidates = [item for item in pool.candidates if item.get('query_recommended')
                    or item['tvdb_id'] in pool.rejected or item['tvdb_id'] in current_ids]
                session.add(pool)
        pool = merge_pool(session, row, found)
        if rejected is not None:
            pool.rejected = list(dict.fromkeys([*pool.rejected, rejected]))[:MAX_POOL]
            session.add(pool)
        return True
