"""Importación supervisada: restauración atómica, rehydrate y checker de fichas."""

import asyncio
from copy import deepcopy
import hashlib
from datetime import datetime, timezone

from sqlmodel import select

from core.app.catalog_io import catalog_session, import_catalog, prepare_import
from core.app.logger import logger
from core.database.models import AIConfig, IndexerConfig, TorrentCache, Series
from services.ai.runtime import load_config, config_token
from services.metadata.catalog import CatalogError, database_call, connection_token
from services.metadata.catalog_store import credentials
from services.metadata.identity_store import prepare_identity, input_fingerprint


# ------------------------------------------------------------
# Preflight local antes de restaurar: Sonarr y trackers del archivo. IA OFF usa
# checker determinista; IA ON exige configuración completa y revisión aunque el
# automático esté OFF. No red, escrituras ni secretos en errores.
# ------------------------------------------------------------
def preflight(engine, package):
    if not package.torrents:
        return
    with catalog_session(engine) as session:
        credentials(session)
        available = set(session.exec(select(IndexerConfig.identifier).where(IndexerConfig.is_enabled == True)).all())
    config = load_config(engine, manual=True)
    if config is not None and (not config.model_name or not (config.base_url if config.provider == 'ollama' else config.api_key)):
        raise ValueError('Completa la configuración de IA o desactívala para usar la revisión determinista.')
    if any(row.indexer not in available for row in package.torrents):
        raise ValueError('Configura y habilita los indexadores de las fichas antes de importar.')


# ------------------------------------------------------------
# Lee propiedad y estado tras checker sin dejar sesión abierta. None si borrada;
# conserva identificaciones manuales y permite distinguir revisión de inferencia.
# ------------------------------------------------------------
def torrent_state(engine, guid):
    with catalog_session(engine) as session:
        row = session.get(TorrentCache, guid)
        return None if row is None else (row.identity_source, row.identification_status)


# ------------------------------------------------------------
# Acredita solo la MISMA decisión manual cuando checker coincide y maestro ya
# verificado por Sonarr. Contrasta inputs/config/revisión tras HTTP; no cambia
# vínculo, título ni temporada. Desacuerdo/edición concurrente exige revisión.
# ------------------------------------------------------------
def confirm_manual_review(engine, snapshot, preview):
    with catalog_session(engine, write=True) as session:
        row = session.get(TorrentCache, snapshot.guid)
        if (row is None or row.identity_source != 'manual' or input_fingerprint(row) != snapshot.fingerprint
                or connection_token(credentials(session)) != snapshot.connection
                or config_token(session.get(AIConfig, 1)) != snapshot.ai_configuration):
            return False
        master = session.get(Series, row.series_id) if row.series_id else None
        selected = preview['result']['tvdb_id']
        if master is not None:
            if master.tvdb_id != selected or master.origin == 'imported' or master.identity_verified_at is None:
                return False
        elif selected is not None:
            return False
        if row.normalization_source == 'manual' and row.parsed_season != preview['preview']['parsed_season']:
            return False
        row.identification_status = 'ready' if master else 'not_found'
        row.identity_updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
        row.identification_next_retry_at = None
        row.identification_attempt_count = 0
        session.add(row)
        return True


class CatalogImportJobs:
    # ------------------------------------------------------------
    # Un job y último resultado por proceso; callbacks de rehydrate inyectados
    # por API. Sin I/O al construir ni payload persistido; close drena la tarea.
    # ------------------------------------------------------------
    def __init__(self, engine, runner, rehydrate):
        self.engine, self.runner, self.rehydrate = engine, runner, rehydrate
        self.task = None
        self.job = None
        self.digest = None
        self.guids = ()

    # ------------------------------------------------------------
    # Valida/preflight antes de reservar rehydrate o escribir. Una subida idéntica
    # activa se reengancha; otra devuelve busy. Terminal permite reintento explícito.
    # El caller serializa uploads; task fuerte sigue aunque se cierre navegador.
    # ------------------------------------------------------------
    async def start(self, raw):
        digest = hashlib.sha256(raw).digest()
        if self.task is not None and not self.task.done():
            if digest == self.digest:
                return deepcopy(self.job)
            raise CatalogError('busy')
        package, _ = await database_call(prepare_import, raw)
        await database_call(preflight, self.engine, package)
        guids = [row.guid for row in package.torrents]
        job_id, created = await self.rehydrate._create_rehydrate_job('selected', 'complete', 1)
        if not created:
            raise CatalogError('busy')
        self.digest = digest
        self.guids = tuple(guids)
        self.job = dict(job_id=job_id, status='running', phase='restore', total=len(guids), processed=0,
                        failed=0, manual_reviewed=0, message='Restaurando catálogo', restored=False)
        self.runner.import_review_guids.update(guids)
        self.task = asyncio.create_task(self._run(raw, guids), name='kitsunarr-catalog-import')
        await self.rehydrate._register_rehydrate_task(job_id, self.task)
        return deepcopy(self.job)

    # ------------------------------------------------------------
    # Polling solo escalar; durante rehydrate adjunta sus contadores compartidos.
    # No almacena historial ni GUIDs en respuesta. Fuera de tarea devuelve último.
    # ------------------------------------------------------------
    async def read(self):
        result = deepcopy(self.job)
        if result and result['phase'] == 'rehydrate':
            status = await self.rehydrate.get_rehydrate_job_status(result['job_id'])
            result['rehydrate'] = status.get('job')
        return result

    # ------------------------------------------------------------
    # Espera ocupación hasta20min sin lanzar dos inferencias. Automáticas pasan
    # runner force_ai; manuales preview sin aplicar. Configuración/overflow/error
    # dejan el job incompleto; ninguna excepción remota se publica en mensajes.
    # IA desactivada no consume cuota: preview/process usan comparación local y
    # Sonarr; la revisión sigue siendo obligatoria y protege decisiones manuales.
    # ------------------------------------------------------------
    async def _check(self, guid):
        async with asyncio.timeout(1200):
            while True:
                try:
                    state = await database_call(torrent_state, self.engine, guid)
                    if state is None:
                        return False
                    if state[0] == 'manual':
                        snapshot = await database_call(prepare_identity, self.engine, guid)
                        if snapshot is None:
                            return False
                        config = await database_call(load_config, self.engine, manual=True)
                        preview = await self.runner.preview(guid, config)
                        if preview['preview']['tvdb_resolution']['rejection_reason']:
                            return False
                        confirmed = await database_call(confirm_manual_review, self.engine, snapshot, preview)
                        if not confirmed:
                            logger.warning('Checker importación | guid=%s | discrepancia o cambio concurrente; se conserva decisión manual',
                                guid, extra={'category': 'METADATA'})
                            return False
                        self.job['manual_reviewed'] += 1
                        logger.info('Checker importación | guid=%s | decisión manual conservada | tvdb_propuesto=%s',
                            guid, preview['result']['tvdb_id'], extra={'category': 'METADATA'})
                        return True
                    config = await database_call(load_config, self.engine, manual=True)
                    result = await self.runner.process([guid], force_ai=config is not None)
                    return result['processed'] == 1 and result['failed'] == 0
                except Exception as error:
                    if getattr(error, 'code', None) != 'busy':
                        raise
                    await asyncio.sleep(2)

    # ------------------------------------------------------------
    # Tres fases ordenadas sin transacción durante HTTP. Rehydrate completo solo
    # GUIDs del archivo (también existentes conservados); parcial/omitido/error no
    # es éxito. Checker después para usar datos recién raspados; revisa TODOS.
    # Fallo conserva restauración confirmada, nunca la anuncia como finalizada.
    # Cancelar drena DB, libera reserva y deja terminal; reinicio requiere reimportar.
    # ------------------------------------------------------------
    async def _run(self, raw, guids):
        job_id = self.job['job_id']
        try:
            self.job['report'] = await database_call(import_catalog, self.engine, raw, merge_newer=True)
            raw = None
            self.job.update(restored=True, phase='rehydrate', message='Rehidratación completa obligatoria')
            logger.info('Importación restaurada | job=%s | fichas=%s | actualizadas=%s', job_id,
                len(guids), self.job['report']['updated_torrents'], extra={'category': 'IMPORT_EXPORT'})
            await self.rehydrate._run_rehydrate_job(job_id, guids)
            result = await self.rehydrate.get_rehydrate_job_status(job_id)
            snapshot = result.get('job') or {}
            if snapshot.get('status') == 'cancelled':
                self.job.update(status='incomplete', phase='finished', message='Rehidratación detenida: importación incompleta. Vuelve a importar para completar las fases obligatorias.')
                return
            hydrate_ok = (snapshot.get('status') == 'completed' and snapshot.get('refreshed', 0) == len(guids)
                          and not any(snapshot.get(key, 0) for key in ('failed', 'skipped', 'partial')))
            self.job['rehydrate'] = snapshot
            self.job.update(phase='checker', message='Revisión obligatoria de identidad con Sonarr')
            for guid in guids:
                try:
                    ok = await self._check(guid)
                except Exception as error:
                    ok = False
                    logger.warning('Checker interrumpido | guid=%s | tipo=%s', guid,
                        type(error).__name__, extra={'category': 'METADATA'})
                self.job['processed'] += 1
                if not ok:
                    self.job['failed'] += 1
                logger.info('Checker importación | guid=%s | resultado=%s | progreso=%s/%s', guid,
                    'revisado' if ok else 'pendiente de revisión', self.job['processed'], len(guids), extra={'category': 'METADATA'})
            success = hydrate_ok and not self.job['failed']
            self.job.update(status='completed' if success else 'incomplete', phase='finished',
                message='Importación completada: restauración, rehidratación y checker correctos.' if success else
                'Importación incompleta. Los datos restaurados se conservan; revisa tracker, Sonarr, IA y eventos y vuelve a importar para reintentar.')
        except asyncio.CancelledError:
            self.job.update(status='incomplete', phase='finished', message='Proceso interrumpido. Los datos confirmados se conservan; vuelve a importar para completar la revisión.')
            raise
        except Exception:
            self.job.update(status='incomplete', phase='finished', message='No se pudo completar la importación. Revisa configuración y eventos antes de reintentar.')
        finally:
            self.runner.import_review_guids.difference_update(guids)
            self.guids = ()
            await self.rehydrate._finish_rehydrate_job(job_id, 'failed')
            await self.rehydrate._release_rehydrate_task(asyncio.current_task())
            logger.info('Importación finalizada | job=%s | estado=%s | restaurada=%s', job_id,
                self.job['status'], self.job['restored'], extra={'category': 'IMPORT_EXPORT'})
            from core.app.background import wake_worker
            wake_worker('fin de importación')

    # ------------------------------------------------------------
    # Cancela y drena la única tarea al apagar; no borra commits ni lanza red.
    # No propaga errores de la tarea para permitir cerrar el resto de servicios.
    # ------------------------------------------------------------
    async def close(self):
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.runner.import_review_guids.difference_update(self.guids)
        self.guids = ()
        if self.job and self.job['status'] == 'running':
            self.job.update(status='incomplete', phase='finished', message='Importación interrumpida por apagado.')
            await self.rehydrate._finish_rehydrate_job(self.job['job_id'], 'cancelled')
            await self.rehydrate._release_rehydrate_task(self.task)
        self.task = None
