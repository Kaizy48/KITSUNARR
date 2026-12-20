"""Búsquedas efímeras supervisadas, independientes de la espera HTTP."""

import asyncio
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
import hashlib
import json
import math

from core.app.logger import logger

WORK_SECONDS = 900.0


class SearchBusy(RuntimeError):
    """No hay capacidad para admitir otra búsqueda; no contiene datos remotos."""


@dataclass(frozen=True)
class SearchSnapshot:
    guids: tuple[str, ...] = ()
    partial: bool = False
    failed: bool = False


@dataclass
class _Job:
    interactive: bool = False
    guids: dict[str, None] = field(default_factory=dict)
    task: asyncio.Task | None = None
    partial: bool = False
    failed: bool = False


# ------------------------------------------------------------
# Identifica trabajo equivalente sin guardar secretos en las claves. Recibe
# contexto resuelto, configuración copiada, ámbito DB/URL y token Sonarr; omite
# numeración/página porque no alteran las consultas de packs. Hipótesis, aliases,
# credenciales y modo interactivo sí separan trabajos. Hash local, sin I/O/logs.
# ------------------------------------------------------------
def search_key(context, indexers, scope, connection):
    hypotheses = context.query_candidates
    payload = (scope, connection, indexers, context.interactive, context.tvdb_id,
        context.tracker_query, context.tracker_aliases, context.filter_aliases,
        repr(hypotheses), hypotheses.connection.hex() if hypotheses else None)
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).digest()


# ------------------------------------------------------------
# Separa las ventanas de paginación por filtro/limit, conservando offset fuera
# de la clave. Solo hashes en memoria; no red, ORM ni cambios del contexto.
# ------------------------------------------------------------
def page_key(key, context):
    return hashlib.sha256(key + repr(replace(context, offset=0)).encode()).digest()


class SearchJobs:
    # ------------------------------------------------------------
    # Reserva registros y semáforo por instancia/app. Máximo 8 trabajos (2 activos
    # por defecto para Sonarr y otros 2 para la WebUI, que así no ocupa los de
    # Sonarr) y 16 ventanas de GUIDs/120s; valida límites, sin tareas propias.
    # El lifespan debe llamar close antes de cerrar worker/servicios/SQLite.
    # ------------------------------------------------------------
    def __init__(self, *, capacity=8, concurrency=2, work_seconds=WORK_SECONDS,
                 window_capacity=16, window_seconds=120.0):
        if (type(capacity) is not int or not 1 <= capacity <= 32
                or type(concurrency) is not int or not 1 <= concurrency <= capacity
                or type(window_capacity) is not int or not 1 <= window_capacity <= 32
                or not math.isfinite(work_seconds) or not 0 < work_seconds <= WORK_SECONDS
                or not math.isfinite(window_seconds) or not 0 < window_seconds <= 300):
            raise ValueError('Límites de búsqueda no válidos.')
        self.capacity = capacity
        self.work_seconds = work_seconds
        self.window_capacity = window_capacity
        self.window_seconds = window_seconds
        self._jobs = {}
        self._windows = OrderedDict()
        self._slot = asyncio.Semaphore(concurrency)
        self._interactive_slot = asyncio.Semaphore(concurrency)
        self._closed = False
        self._deleting = False

    # ------------------------------------------------------------
    # Reserva el breve commit destructivo entre productores. Rechaza borrado
    # si una búsqueda aún podría guardar fichas. Libera la admisión aunque falle o se
    # cancele SQLite.
    # ------------------------------------------------------------
    @contextmanager
    def deletion_slot(self):
        if self._deleting or any(not job.task.done() for job in self._jobs.values()):
            raise SearchBusy('Hay búsquedas guardando fichas. Reintenta al terminar.')
        self._deleting = True
        try:
            yield
        finally:
            self._deleting = False

    # ------------------------------------------------------------
    # Deduplica una búsqueda activa y espera solo hasta reply_deadline con
    # shield: timeout/desconexión no cancela el productor. Factory recibe emisor
    # síncrono de GUID confirmado y deadline propio; devuelve (partial,failed).
    # Una repetición con progreso responde enseguida. offset>0 reutiliza ventana
    # de GUIDs (no snapshots/secretos) para no paginar una lista en crecimiento.
    # Busy rechaza sin crear tasks. CancelledError HTTP sigue propagándose.
    # interactive marca las búsquedas de la WebUI: usan sus propios huecos y, como
    # mucho, la mitad de la capacidad, para que siempre quepan las de Sonarr.
    # ------------------------------------------------------------
    async def collect(self, key, factory, reply_deadline, *, window_key=None, offset=0, interactive=False):
        if self._closed:
            raise SearchBusy('El servicio de búsqueda se está deteniendo.')
        if self._deleting:
            raise SearchBusy('Se están eliminando series de la biblioteca.')
        now = asyncio.get_running_loop().time()
        for saved, (expires, _) in tuple(self._windows.items()):
            if expires <= now:
                del self._windows[saved]
        if offset and window_key in self._windows:
            return self._windows[window_key][1]
        job = self._jobs.get(key)
        existing = job is not None
        if job is None:
            if len(self._jobs) >= self.capacity:
                raise SearchBusy('Hay demasiadas búsquedas en curso. Reinténtalo más tarde.')
            if interactive and sum(other.interactive for other in self._jobs.values()) >= max(1, self.capacity // 2):
                raise SearchBusy('Hay demasiadas búsquedas en curso. Reinténtalo más tarde.')
            job = _Job(interactive=interactive)
            job.task = asyncio.create_task(self._execute(job, factory, now + self.work_seconds),
                name='kitsunarr-search')
            self._jobs[key] = job
            job.task.add_done_callback(self._finished)
            logger.info('Búsqueda supervisada admitida | en_curso=%s', len(self._jobs),
                extra={'category': 'SEARCH'})
        if not (existing and job.guids):
            try:
                async with asyncio.timeout_at(reply_deadline):
                    await asyncio.shield(job.task)
            except TimeoutError:
                logger.info('Plazo de respuesta agotado | fichas=%s | búsqueda_continúa=%s',
                    len(job.guids), not job.task.done(), extra={'category': 'SEARCH'})
        snapshot = SearchSnapshot(tuple(job.guids), job.partial or not job.task.done(), job.failed)
        if window_key is not None:
            self._windows[window_key] = (asyncio.get_running_loop().time() + self.window_seconds, snapshot)
            self._windows.move_to_end(window_key)
            while len(self._windows) > self.window_capacity:
                self._windows.popitem(last=False)
        return snapshot

    # ------------------------------------------------------------
    # Posee el productor, la espera de slot y su presupuesto total independiente
    # de HTTP. Solo registra GUIDs ya persistidos; consume errores tardíos con
    # motivo cerrado, conserva parciales y libera recursos mediante cancelación
    # cooperativa. El callback de escritura depende de database_call para drenar.
    # Los consumidores cancelados nunca son propietarios del productor.
    # ------------------------------------------------------------
    async def _execute(self, job, factory, deadline):
        # Registra un GUID confirmado, sin I/O ni await.
        def emit(guid):
            if isinstance(guid, str) and 0 < len(guid) <= 500:
                job.guids[guid] = None

        try:
            async with asyncio.timeout_at(deadline):
                async with self._interactive_slot if job.interactive else self._slot:
                    partial, job.failed = await factory(emit, deadline)
                    job.partial = job.partial or partial
        except asyncio.CancelledError:
            job.partial = True
            logger.info('Búsqueda supervisada cancelada al detener el servicio | fichas=%s',
                len(job.guids), extra={'category': 'SEARCH'})
            raise
        except Exception as error:
            job.partial = True
            job.failed = not job.guids
            logger.warning('Búsqueda supervisada interrumpida | motivo=%s | fichas=%s',
                type(error).__name__, len(job.guids), extra={'category': 'SEARCH'})
        finally:
            logger.info('Búsqueda supervisada terminada | fichas=%s | parcial=%s | fallo=%s',
                len(job.guids), job.partial, job.failed, extra={'category': 'SEARCH'})

    # ------------------------------------------------------------
    # Retira inmediatamente tareas terminadas y consume excepciones incluso sin
    # cliente HTTP. No conserva historial, factory, configuración ni cuerpos.
    # ------------------------------------------------------------
    def _finished(self, task):
        for key, job in tuple(self._jobs.items()):
            if job.task is task:
                del self._jobs[key]
                break
        if not task.cancelled():
            task.exception()

    # ------------------------------------------------------------
    # Bloquea nuevas admisiones, cancela productores/cola y drena sus escrituras
    # antes de descartar referencias; soporta cancelación repetida del shutdown.
    # No borra SQL ni reanuda búsquedas tras reiniciar el proceso.
    # ------------------------------------------------------------
    async def close(self):
        self._closed = True
        tasks = tuple(job.task for job in self._jobs.values())
        for task in tasks:
            task.cancel()
        waiter = asyncio.gather(*tasks, return_exceptions=True)
        interrupted = False
        while not waiter.done():
            try:
                await asyncio.shield(waiter)
            except asyncio.CancelledError:
                interrupted = True
        waiter.result()
        self._jobs.clear()
        self._windows.clear()
        if interrupted:
            raise asyncio.CancelledError
