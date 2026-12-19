"""Persistencia de decisiones: transacciones cortas, sin llamadas de red.

IdentityRunner posee el slot de lote y llama mediante database_call.
No escribe las tablas legacy ni ejecuta migraciones.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json

from sqlalchemy import delete, or_, and_, func, case
from sqlmodel import select

from core.app.catalog_io import catalog_session
from core.database.catalog import apply_identity_decision, apply_normalization_decision
from core.database.models import AIConfig, Episode, Season, Series, SeriesSeasonAlias, TorrentCache, TorrentSeriesCandidate, TorrentCandidatePool
from core.app.logger import logger
from services.metadata.catalog import connection_token
from services.metadata.catalog_store import credentials, store_staged_series
from services.metadata.contracts import IdentityDecision, NormalizationDecision
from services.metadata.normalization import normalize_release, release_title
from services.ai.runtime import config_token
from services.arr.sonarr_client import SonarrError


@dataclass(frozen=True)
class IdentitySnapshot:
    guid: str
    revision: int
    fingerprint: bytes = field(repr=False)
    connection: bytes = field(repr=False)
    title: str = field(repr=False, default="")
    description: str = field(repr=False, default="")
    manual: bool = False
    ai_configuration: bytes = field(repr=False, default=b"")
    fansub: str | None = None
    files_json: str | None = field(repr=False, default=None)
    forum_title: str | None = field(repr=False, default=None)
    single_work: tuple | None = field(repr=False, default=None)


# ------------------------------------------------------------
# Huella RAM de entradas y decisión actual, no de telemetría/frescura de raspado.
# Detecta ediciones incluso si un writer legacy aún no incrementó la revisión.
# Incluye la lista de archivos: el título común de los vídeos es evidencia de identidad.
# No persiste/loguea textos; evita sobrescribir manuales o resultados concurrentes.
# La usa: prepare_identity (y _current para detectar cambios).
# ------------------------------------------------------------
def input_fingerprint(row):
    fields = ("original_title", "tracker_title", "enriched_title", "description",
              "description_override", "fansub_name", "normalized_title", "parsed_season",
              "normalization_source", "normalization_updated_at", "series_id",
              "identity_source", "identity_updated_at", "identity_input_revision",
              "identification_status", "identification_attempt_count", "identification_next_retry_at",
              "file_entries_json")
    payload = {name: getattr(row, name) for name in fields}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str, ensure_ascii=True).encode()).digest()


# ------------------------------------------------------------
# Captura revisión/huellas antes de HTTP. Devuelve None si falta torrent y propaga
# error seguro de configuración Sonarr; sesión cerrada al retornar. No claim ni
# transiciones: el runner decidirá elegibilidad, terminales y trabajo automático.
# Captura configuración IA para descartar respuestas tras cambios de proveedor/prompt.
# Copia el JSON de archivos (sin abrirlos) para la evidencia de título de vídeos
# y el «Título original» del foro (forum_original_title) como nombre alternativo, además del
# año y la duración de un hilo de una sola obra (forum_single_work).
# Usa: input_fingerprint, forum_original_title, forum_single_work. La usa: IdentityRunner._one.
# ------------------------------------------------------------
def prepare_identity(engine, guid):
    from services.metadata.season_resolution import forum_single_work
    with catalog_session(engine) as session:
        row = session.get(TorrentCache, guid)
        if row is None:
            return None
        return IdentitySnapshot(guid, row.identity_input_revision, input_fingerprint(row),
                                connection_token(credentials(session)),
                                row.original_title or row.tracker_title or "",
                                row.description_override if row.description_override is not None else (row.description or ""),
                                row.identity_source == "manual", config_token(session.get(AIConfig, 1)), row.fansub_name,
                                row.file_entries_json, forum_original_title(row.tracker_metadata_json),
                                forum_single_work(row.tracker_metadata_json))


# ------------------------------------------------------------
# «Título original» de un hilo del foro verificado (tracker_metadata_json.forum.
# original_title), o None si falta, el hilo no está verificado o el JSON no se
# puede leer. Sin I/O; mismo límite de tamaño que forum_work_year. La usa
# prepare_identity; lo consume IdentityRunner._identity_from_name.
# ------------------------------------------------------------
def forum_original_title(raw):
    if not isinstance(raw, str) or len(raw) > 1024 * 1024:
        return None
    try:
        forum = json.loads(raw).get('forum') or {}
    except (ValueError, AttributeError):
        return None
    if not isinstance(forum, dict) or forum.get('verified') is not True:
        return None
    title = forum.get('original_title')
    return title if isinstance(title, str) and title.strip() else None


# ------------------------------------------------------------
# Revalida snapshot bajo BEGIN IMMEDIATE. Manuales nunca reciben escrituras
# automáticas; cambio de conexión/entrada/decisión o borrado descarta staging.
# También exige configuración IA idéntica. No red ni commit propio; solo usado
# dentro de transacción caller.
# ------------------------------------------------------------
def _current(session, snapshot):
    row = session.get(TorrentCache, snapshot.guid)
    if (row is None or row.identity_source == "manual"
            or row.identity_input_revision != snapshot.revision
            or input_fingerprint(row) != snapshot.fingerprint):
        return None
    if config_token(session.get(AIConfig, 1)) != snapshot.ai_configuration:
        return None
    try:
        connection = connection_token(credentials(session))
    except SonarrError:
        return None
    if connection != snapshot.connection:
        return None
    return row


# ------------------------------------------------------------
# Sustituye candidatos y decisión automática en una transacción FK. Recibe IDs
# LOCALES ya acreditados por el catálogo, hasta ocho, y selección de ese conjunto o None.
# Sin selección queda blocked terminal. No toca tracker/qB/
# tablas legacy. Normalización opcional se confirma en la misma transacción,
# preservando su propiedad manual; fase local de temporada usa episodios/archivos
# actuales dentro del mismo commit, sin nueva cola ni petición remota.
# Error valida antes de borrar y revierte todo.
# Un maestro preparado se guarda solo tras comprobar la vigencia del torrent y
# queda enlazado en este mismo commit. evidence valida referencias ya existentes.
# ------------------------------------------------------------
def commit_identity(engine, snapshot, candidate_ids=(), selected_id=None, *, evidence=None,
                    translated_title=None, staged=None, invalidate_catalog=False):
    if (not isinstance(candidate_ids, (list, tuple)) or len(candidate_ids) > 8
            or any(type(value) is not int or value <= 0 for value in candidate_ids)
            or len(set(candidate_ids)) != len(candidate_ids)
            or (selected_id is not None and (type(selected_id) is not int or selected_id not in candidate_ids))):
        raise ValueError("Selección de identidad inválida.")
    with catalog_session(engine, write=True) as session:
        row = _current(session, snapshot)
        if row is None:
            return False
        for identifier in candidate_ids:
            candidate = session.get(Series, identifier)
            if candidate is None or candidate.origin == "imported" or candidate.identity_verified_at is None:
                raise ValueError("Candidato sin acreditación Sonarr.")
            if evidence is not None:
                expected = next((item for item in evidence if item.local_id == identifier), None)
                if expected is None or (candidate.tvdb_id, candidate.identity_verified_at, candidate.metadata_synced_at) != (
                        expected.tvdb_id, expected.verified_at, expected.metadata_at):
                    return False
        if staged is not None:
            if staged.connection != snapshot.connection:
                return False
            selected_id = store_staged_series(session, staged, invalidate_catalog=invalidate_catalog)
            candidate_ids = (selected_id,)
        from core.database.models import TorrentForumEvidence
        session.execute(delete(TorrentForumEvidence).where(TorrentForumEvidence.torrent_guid == snapshot.guid))
        session.execute(delete(TorrentSeriesCandidate).where(TorrentSeriesCandidate.torrent_guid == snapshot.guid))
        for identifier in sorted(candidate_ids):
            session.add(TorrentSeriesCandidate(torrent_guid=snapshot.guid, series_id=identifier,
                                              input_revision=snapshot.revision))
        if not apply_identity_decision(session, snapshot.guid, IdentityDecision(
                series_id=selected_id, source="automatic", input_revision=snapshot.revision)):
            raise ValueError("Cambió la decisión de identidad.")
        # Toda falta de elección del pipeline necesita revisión; no iniciar
        # búsquedas/inferencias especulativas tras una respuesta sin candidato.
        session.refresh(row)
        if selected_id is None:
            row.identification_status = "blocked"
            session.add(row)
        if row.normalization_source != "manual":
            decision, review = normalized_decision(session, snapshot.title, snapshot.description,
                                                    selected_id, translated_title, torrent=row)
            apply_normalization_decision(session, snapshot.guid, decision)
            session.refresh(row)
            if review:
                row.normalization_status = "blocked"
                session.add(row)
        return True


# ------------------------------------------------------------
# Proyección común para un maestro guardado o un snapshot remoto temporal.
# Puede leer temporadas SQLite, sin red/commit. Contradicciones exigen revisión;
# nombre canónico viene de Sonarr, jamás de IA. Manuales se protegen en el caller.
# Sin identidad todavía, conserva temporada explícita tracker: son dos datos
# independientes. Catálogo acreditado resuelve temporada con episodios/scopes y
# archivos del torrent opcional; snapshots JSON limitados, sin red. No interpreta
# maestros importados como autoridad. Diagnóstico por GUID sin títulos/rutas/secretos.
# Temporada derivada del foro se reutiliza solo mientras su procedencia siga
# vigente y pasa otra vez por el mismo contraste de cobertura. La fecha de
# publicación de la ficha acota qué temporadas ya se habían emitido, y el año
# de la obra del foro puede señalar la única temporada estrenada ese año, y un hilo
# raíz del árbol del foro (_forum_root) permite S1 sin otra evidencia.
# Una parte de temporada viaja como rango covered_episode_start/end en la decisión.
# Usa: season_resolution.resolve_season, forum_work_year y forum_single_work,
# catalog_store.with_special_minutes, _forum_hint, _forum_root. La usan: commit_identity, commit_manual_link, preview_decision y normalization_store.
# ------------------------------------------------------------
def normalized_decision(session, title, description, selected_id, translated=None, *, torrent=None, staged=None):
    normalized = normalize_release(title, description)
    number, review = normalized.decision.parsed_season, normalized.needs_review
    start = end = None
    series = staged.item.series if staged else session.get(Series, selected_id) if selected_id is not None else None
    if series is not None and series.origin != 'imported' and series.identity_verified_at is not None:
        from services.metadata.season_resolution import resolve_season, forum_work_year, forum_single_work
        from services.metadata.catalog_store import with_special_minutes
        if staged:
            episodes = staged.episodes or ()
            seasons = {row.season_number for row in (*staged.item.seasons, *episodes)}
            aliases = staged.item.season_aliases
        else:
            seasons = session.exec(select(Season.season_number).where(Season.series_id == selected_id)).all()
            episodes = session.exec(select(Episode).where(Episode.series_id == selected_id).limit(20001)).all()
            aliases = session.exec(select(SeriesSeasonAlias).where(SeriesSeasonAlias.series_id == selected_id).limit(201)).all()
        if len(episodes) > 20000 or len(aliases) > 200:
            raise ValueError('Catálogo fuera de límites.')
        episodes = [row.model_dump() for row in episodes]
        if not staged:
            with_special_minutes(session, selected_id, episodes)
        files = None
        if torrent is not None and torrent.file_entries_json is not None:
            if len(torrent.file_entries_json) > 2 * 1024 * 1024:
                raise ValueError('Archivos fuera de límites.')
            from core.app.catalog_format import strict_loads
            files = strict_loads(torrent.file_entries_json.encode('utf-8'))
        resolved = resolve_season(title, description, seasons=seasons,
            episodes=episodes, aliases=[row.model_dump() for row in aliases], files=files,
            hint=_forum_hint(session, torrent), published=torrent.published_at if torrent is not None else None,
            work_year=forum_work_year(torrent), names=[series.title, *(series.aliases or ())],
            forum_root=_forum_root(torrent),
            single_work=forum_single_work(torrent.tracker_metadata_json) if torrent is not None else None)
        number, review = resolved.number, resolved.review
        start, end = (resolved.start, resolved.end) if number >= 0 else (None, None)
        logger.info('Resolución de temporada | guid=%s | tvdb=%s | temporada=%s | motivo=%s | videos=%s | extras=%s | revision=%s | episodios=%s',
            torrent.guid if torrent is not None else 'preview', series.tvdb_id, number, resolved.reason,
            resolved.videos, resolved.extras, 'necesaria' if review else 'no',
            f'{start}-{end}' if start is not None else 'completa', extra={'category': 'METADATA'})
    elif number >= 0 and series is not None and session.get(Season, (selected_id, number)) is None:
        number, review = -1, True
    text = release_title(title, canonical=series.title if series else None, translated=translated, season=number)
    return NormalizationDecision(normalized_title=text, parsed_season=number, source="automatic",
                                 covered_episode_start=start, covered_episode_end=end), review


# ------------------------------------------------------------
# True si el hilo verificado del foro de la ficha es la raíz del árbol de su serie: no
# tiene ninguna relación «precuela» (secuelas, otros fansubs, versiones alternativas,
# historias paralelas u OVAs sí se admiten). Hilo ausente, no verificado o ajeno a la
# ficha devuelve False. Sin I/O. Usa: forum_resolution.observation. La usa: normalized_decision.
# ------------------------------------------------------------
def _forum_root(torrent):
    if torrent is None:
        return False
    from services.metadata.forum_resolution import observation
    observed = observation(torrent)
    if not observed:
        return False
    return not any(isinstance(edge, dict) and edge.get('kind') == 'precuela' for edge in observed['relations'])


# ------------------------------------------------------------
# Mantiene temporada derivada solo si su ancla/catálogo/inputs siguen vigentes.
# No crea evidencia ni hace HTTP; la normalización vuelve a contrastar archivos.
# ------------------------------------------------------------
def _forum_hint(session, torrent):
    if torrent is None:
        return None
    from services.metadata.forum_resolution import valid_evidence
    from core.database.models import TorrentForumEvidence
    evidence = session.get(TorrentForumEvidence, torrent.guid)
    return evidence.season_number if evidence and valid_evidence(session, torrent) else None


# ------------------------------------------------------------
# Wrapper de solo lectura para preview con SQLite cerrada al devolver DTOs.
# No escribe torrent/candidatos ni altera cuotas; usa la misma proyección final.
# Con guid lee la ficha para resolver con sus archivos, foro y fecha igual que el
# worker; sin ella la temporada de la vista previa podría diferir de la real.
# ------------------------------------------------------------
def preview_decision(engine, title, description, selected_id, translated=None, *, staged=None, guid=None):
    with catalog_session(engine) as session:
        torrent = session.get(TorrentCache, guid) if guid is not None else None
        return normalized_decision(session, title, description, selected_id, translated,
                                   torrent=torrent, staged=staged)


# ------------------------------------------------------------
# Elección manual por ID externo sobre maestro Sonarr ya acreditado, o None
# para desvínculo deliberado. Caller controla transacción FK/commit; no red.
# Incrementa revisión, elimina candidatos y protege normalización manual aparte.
# Maestro ausente/importado genera ValueError local antes de escribir.
# ------------------------------------------------------------
def manual_identity(session, row, tvdb_id):
    series = None
    if tvdb_id is not None:
        if isinstance(tvdb_id, str) and tvdb_id.isascii() and tvdb_id.isdecimal():
            tvdb_id = int(tvdb_id)
        if type(tvdb_id) is not int or not 1 <= tvdb_id <= 2**31 - 1:
            raise ValueError("El ID externo de la serie no es válido.")
        series = session.exec(select(Series).where(Series.tvdb_id == tvdb_id)).first()
        if series is None or series.origin == "imported" or series.identity_verified_at is None:
            raise ValueError("Busca y confirma primero la serie mediante Sonarr; no hay un maestro acreditado.")
    from core.database.models import TorrentForumEvidence
    session.execute(delete(TorrentForumEvidence).where(TorrentForumEvidence.torrent_guid == row.guid))
    row.identity_input_revision += 1
    session.add(row)
    session.flush()
    apply_identity_decision(session, row.guid, IdentityDecision(series_id=series.id if series else None,
        source="manual", input_revision=row.identity_input_revision))
    session.refresh(row)
    session.execute(delete(TorrentSeriesCandidate).where(TorrentSeriesCandidate.torrent_guid == row.guid))
    if row.normalization_source != "manual":
        decision, review = normalized_decision(session, row.original_title or row.tracker_title or "",
            row.description_override if row.description_override is not None else row.description or "",
            series.id if series else None, torrent=row)
        apply_normalization_decision(session, row.guid, decision)
        session.refresh(row)
        if review:
            row.normalization_status = "blocked"
            session.add(row)


# ------------------------------------------------------------
# Liberación explícita e independiente de ownership; no hace red ni normaliza.
# Revisión invalida trabajo en vuelo; título/vínculo anteriores no se publican
# mientras estén pending. Devuelve False si falta ficha y confirma atómicamente.
# ------------------------------------------------------------
def release_manual_decisions(engine, guid, *, identity=False, normalization=False):
    with catalog_session(engine, write=True) as session:
        row = session.get(TorrentCache, guid)
        if row is None:
            return False
        if identity:
            row.identity_source = "automatic"
            row.identification_status = "pending"
            row.identification_attempt_count = 0
            row.identification_next_retry_at = None
            session.execute(delete(TorrentSeriesCandidate).where(TorrentSeriesCandidate.torrent_guid == guid))
        if normalization:
            row.normalization_source = "automatic"
            row.normalization_status = "pending"
            row.normalization_attempt_count = 0
            row.normalization_next_retry_at = None
        if identity or normalization:
            row.identity_input_revision += 1
            session.add(row)
        return True


# ------------------------------------------------------------
# Confirma selección manual con datos preparados de Sonarr. Snapshot previo evita
# pisar edición/borrado mientras hubo red y huella impide cruzar conexiones.
# Una transacción, sin I/O remoto; False si cambió la ficha/configuración.
# manual_identity valida maestro y conserva normalización manual.
# ------------------------------------------------------------
def commit_manual_link(engine, snapshot, tvdb_id, *, staged=None, invalidate_catalog=False):
    with catalog_session(engine, write=True) as session:
        row = session.get(TorrentCache, snapshot.guid)
        if row is None or input_fingerprint(row) != snapshot.fingerprint:
            return False
        if connection_token(credentials(session)) != snapshot.connection:
            return False
        if staged is not None:
            if staged.item.series.tvdb_id != tvdb_id or staged.connection != snapshot.connection:
                return False
            store_staged_series(session, staged, invalidate_catalog=invalidate_catalog)
        manual_identity(session, row, tvdb_id)
        return True


# ------------------------------------------------------------
# Registra fallo temporal con backoff exponencial acotado (30 s a 1 h) y máximo
# cinco intentos; después blocked sin bucle. Configuración inválida usa blocked
# inmediato. Conserva vínculo/candidatos/normalización y respeta la misma guarda.
# retry_after permite respetar cuota local/remota hasta un día. No programa
# timers. Un reproceso voluntario conserva la publicación previa si un fallo
# de transporte/configuración no aporta una nueva decisión.
# ------------------------------------------------------------
def fail_identity(engine, snapshot, *, configuration=False, now=None, retry_after=None, keep_published=False):
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is not None:
        now = now.astimezone(timezone.utc).replace(tzinfo=None)
    with catalog_session(engine, write=True) as session:
        row = _current(session, snapshot)
        if row is None:
            return False
        if keep_published and row.identification_status == 'ready' and row.series_id is not None:
            return True
        attempt = row.identification_attempt_count + 1
        blocked = configuration or attempt >= 5
        row.identification_attempt_count = attempt
        row.identification_status = "blocked" if blocked else "transient_error"
        delay = max(30 * 2**min(attempt - 1, 7), min(86401, max(0, retry_after or 0)))
        row.identification_next_retry_at = None if blocked else now + timedelta(seconds=delay)
        session.add(row)
        return True


# ------------------------------------------------------------
# Acción explícita de reintento o liberación de propiedad manual. Incrementa
# revisión y elimina candidatos obsoletos. Sin release_manual preserva manuales;
# con él desliga decisión previa. keep_published retiene el vínculo ready durante
# un reproceso voluntario, sin legitimar estados que ya se hubiesen invalidado.
# Sin red. False si falta la ficha o está protegida.
# ------------------------------------------------------------
def reset_identity(engine, guid, *, release_manual=False, keep_published=False):
    with catalog_session(engine, write=True) as session:
        row = session.get(TorrentCache, guid)
        if row is None or (row.identity_source == "manual" and not release_manual):
            return False
        pool = session.get(TorrentCandidatePool, guid)
        if pool and pool.input_revision == row.identity_input_revision:
            pool.input_revision += 1
            pool.rejected = []
            session.add(pool)
        row.identity_input_revision += 1
        if not keep_published or release_manual or row.identification_status != 'ready':
            row.identification_status = "pending"
        row.identification_attempt_count = 0
        row.identification_next_retry_at = None
        if release_manual:
            row.identity_source = "automatic"
            row.series_id = None
            row.identity_updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        session.add(row)
        session.execute(delete(TorrentSeriesCandidate).where(TorrentSeriesCandidate.torrent_guid == guid))
        return True


# ------------------------------------------------------------
# Selector automático finito: pendientes o errores cuyo backoff ha vencido,
# excluyendo manuales y terminales. Orden por intento/GUID evita que un error
# monopolice el lote. Retorna como máximo 50 GUIDs, nunca textos ni secretos;
# sin red ni mutación. preferred prioriza solo elegibles; exclude evita repetir
# fichas dentro del mismo lote, sin resetear revisiones/backoff/manuales.
# ------------------------------------------------------------
def pending_identities(engine, *, now=None, preferred=(), exclude=()):
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    with catalog_session(engine) as session:
        return list(session.exec(select(TorrentCache.guid).where(
            TorrentCache.identity_source != "manual", TorrentCache.guid.not_in(tuple(exclude)),
            or_(TorrentCache.identification_status == "pending", and_(
                TorrentCache.identification_status == "transient_error",
                TorrentCache.identification_next_retry_at <= now)))
            .order_by(case((TorrentCache.guid.in_(tuple(preferred)[:500]), 0), else_=1),
                      TorrentCache.identification_attempt_count, TorrentCache.guid).limit(50)))


# ------------------------------------------------------------
# Próximo vencimiento del trabajo automático sin cargar cola ni dormir. Solo
# errores con fecha y no manuales; None significa esperar un evento externo.
# El worker futuro consulta esto después de consumir pendientes, sin polling.
# ------------------------------------------------------------
def next_identity_retry(engine):
    with catalog_session(engine) as session:
        return session.exec(select(func.min(TorrentCache.identification_next_retry_at)).where(
            TorrentCache.identity_source != "manual",
            TorrentCache.identification_status == "transient_error")).one()


# ------------------------------------------------------------
# Revalida elegibilidad justo antes de red, incluso si cambió desde el selector.
# Una acción explícita admite ready, sin exponer resultados provisionales.
# Manuales/terminales no se seleccionan; errores solo tras vencimiento UTC.
# ------------------------------------------------------------
def identity_is_pending(engine, guid, *, include_ready=False):
    with catalog_session(engine) as session:
        row = session.get(TorrentCache, guid)
        return bool(row and row.identity_source != "manual" and (
            row.identification_status == "pending" or (include_ready and row.identification_status == "ready") or (
                row.identification_status == "transient_error" and row.identification_next_retry_at
                <= datetime.now(timezone.utc).replace(tzinfo=None))))
