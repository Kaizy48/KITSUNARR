"""Worker M5 de un proceso: señales/vencimientos, sin sondeo ni tareas TVDB."""

import asyncio
from datetime import datetime, timedelta, timezone

from core.app.logger import logger
from core.app.catalog_io import catalog_session
from services.arr.sonarr_client import SonarrError
from services.metadata.catalog import CatalogError, database_call
from services.metadata.catalog_store import credentials
from services.metadata.identity_store import next_identity_retry

_worker_wake_event = asyncio.Event()
_worker_pause_reason = None
_runner = None
_BINDING_RECOVERY_RETRY = timedelta(minutes=1)


# ------------------------------------------------------------
# El lifespan instala/retira la única instancia del runner, sin crear tareas ni
# recursos. Reinicia evento/pausa entre lifespans para no conservar otro loop.
# Los handlers reciben esa misma instancia mediante app.state.
# ------------------------------------------------------------
def configure_worker(runner):
    global _runner, _worker_wake_event, _worker_pause_reason
    _runner = runner
    _worker_wake_event = asyncio.Event()
    _worker_pause_reason = None


# ------------------------------------------------------------
# Señal coalescente del event loop para nuevas entradas/configuración. No hace
# SQL/red ni guarda motivos históricos. Despierta consumidores de metadatos
# para revisar pausas/configuración. Solo callers dentro del loop async.
# ------------------------------------------------------------
def wake_worker(reason="evento externo"):
    _worker_wake_event.set()
    if _runner is not None:
        _runner.progress.notify()


# ------------------------------------------------------------
# Pausa cooperativa entre fichas; no abandona I/O/commit ya iniciado. Sin polling,
# SQL o red; la señal interrumpe la espera actual y fuerza revisar la pausa.
# ------------------------------------------------------------
def pause_worker(reason="mantenimiento"):
    global _worker_pause_reason
    _worker_pause_reason = reason
    wake_worker()


# ------------------------------------------------------------
# Recibe un motivo de diagnóstico, borra la razón global de pausa y llama a
# wake_worker. No devuelve valor ni cambia estados SQLite. Reanuda la
# planificación, sin reiniciar trabajos terminales.
# ------------------------------------------------------------
def resume_worker(reason="mantenimiento completado"):
    global _worker_pause_reason
    _worker_pause_reason = None
    wake_worker(reason)


# ------------------------------------------------------------
# Devuelve bool a partir de la razón de pausa global, sin entradas ni I/O.
# Torznab y el runner la consultan entre fichas; no sustituye ficha_guard ni una
# transacción de base de datos.
# ------------------------------------------------------------
def is_worker_paused():
    return bool(_worker_pause_reason)


# ------------------------------------------------------------
# Verifica configuración sin red. False ante campos ausentes/inválidos permite
# normalización offline y evita reintentar conexión hasta una señal posterior.
# ------------------------------------------------------------
def _configured(engine):
    with catalog_session(engine) as session:
        try:
            credentials(session)
            return True
        except SonarrError:
            return False


# ------------------------------------------------------------
# Espera evento o fecha UTC de backoff; None espera sin temporizador. Cancelación
# se propaga; no tasks auxiliares, historial ni esperas de sondeo periódico.
# ------------------------------------------------------------
async def _wait(until=None):
    delay = None if until is None else max(0, (until - datetime.now(timezone.utc).replace(tzinfo=None)).total_seconds())
    try:
        await asyncio.wait_for(_worker_wake_event.wait(), timeout=delay)
    except TimeoutError:
        pass


# ------------------------------------------------------------
# Consume lotes finitos con runner único; manuales comparten su lock. Normaliza
# sin Sonarr, identifica cuando está configurado y espera señales/vencimientos.
# No llama TVDB ni proveedor opcional si está apagado. Pausa entre fichas y
# cancelación se drenan en runner/database_call. Fallos inesperados esperan señal
# para no repetir SQL/red indefinidamente; se registran sin payloads/credenciales.
# Revalida procedencias foro antes del lote: cambios de ancla reabren trabajo
# automático, sin depender de una nueva consulta ni alterar decisiones manuales.
# Recupera acreditaciones perdidas en el primer pase con Sonarr configurado;
# ante fallo programa un reintento en el mismo ciclo, sin bloquear otros GUIDs.
# ------------------------------------------------------------
async def worker_loop():
    if _runner is None:
        raise RuntimeError("Worker sin runner configurado.")
    runner = _runner
    recovery_due = datetime.min
    logger.info("Worker de identidad Sonarr iniciado.", extra={"category": "WORKER"})
    while True:
        _worker_wake_event.clear()
        try:
            if is_worker_paused():
                await _wait()
                continue
            configured = await database_call(_configured, runner.engine)
            if configured and recovery_due is not None and recovery_due <= datetime.now(timezone.utc).replace(tzinfo=None):
                try:
                    await runner.catalog.recover_bindings()
                    recovery_due = None
                except (CatalogError, SonarrError) as error:
                    recovery_due = datetime.now(timezone.utc).replace(tzinfo=None) + _BINDING_RECOVERY_RETRY
                    logger.warning('Revalidación de vínculos Sonarr aplazada | motivo=%s', error.code,
                        extra={'category': 'METADATA'})
            from services.metadata.forum_resolution import revalidate_derived
            await database_call(revalidate_derived, runner.engine)
            result = await runner.process(identify=configured, should_stop=is_worker_paused)
            if result["processed"] or result["failed"] or _worker_wake_event.is_set():
                await asyncio.sleep(0)
                continue
            due = await database_call(next_identity_retry, runner.engine) if configured else None
            if configured and recovery_due is not None and (due is None or recovery_due < due):
                due = recovery_due
            await _wait(due)
        except asyncio.CancelledError:
            logger.info("Worker Sonarr detenido; trabajo iniciado drenado.", extra={"category": "WORKER"})
            raise
        except (CatalogError, SonarrError) as error:
            logger.warning("Worker en espera: %s.", error.code, extra={"category": "WORKER"})
            await _wait()
        except Exception:
            logger.error("Worker detenido hasta nuevo evento por fallo interno.", extra={"category": "WORKER"})
            await _wait()
