"""Supervisor efímero M4: una operación activa y hasta quince en espera."""

import asyncio
from collections.abc import Callable, Awaitable

from core.app.logger import logger
from services.arr.sonarr_client import SonarrError
from services.metadata.catalog import CatalogError


class CatalogTasks:
    # ------------------------------------------------------------
    # Crea registro acotado de tareas y un semáforo; no lanza trabajo ni abre
    # recursos. El dueño (lifespan) debe llamar close antes de descartar servicio.
    # ------------------------------------------------------------
    def __init__(self, *, capacity=16):
        if type(capacity) is not int or not 1 <= capacity <= 32:
            raise ValueError("Capacidad de catálogo inválida.")
        self.capacity = capacity
        self._tasks = {}
        self._slot = asyncio.Semaphore(1)
        self._closed = False

    # ------------------------------------------------------------
    # Reserva clave sin await: deduplica o rechaza saturación con busy recuperable.
    # Conserva referencia fuerte solo hasta fin. Caller espera con shield: perder
    # HTTP no abandona commit; close cancela/drena. Factory no se invoca si lleno.
    # ------------------------------------------------------------
    async def run(self, key: tuple, factory: Callable[[], Awaitable]):
        if self._closed:
            raise CatalogError("busy")
        task = self._tasks.get(key)
        if task is None:
            if len(self._tasks) >= self.capacity:
                raise CatalogError("busy")
            task = asyncio.create_task(self._execute(factory), name="kitsunarr-catalog")
            self._tasks[key] = task
            task.add_done_callback(self._finished)
        return await asyncio.shield(task)

    # ------------------------------------------------------------
    # Ejecuta una factory bajo semáforo global, incluyendo esperas y red del
    # servicio. Registra solo resultado/código cerrado en SONARR/METADATA, sin payloads ni
    # secretos. Propaga errores/cancelación al task supervisado; libera slot siempre.
    # ------------------------------------------------------------
    async def _execute(self, factory):
        async with self._slot:
            try:
                result = await factory()
                if isinstance(result, dict) and not result.get("success", True):
                    logger.warning("Catálogo Sonarr: consulta sin actualización confirmada; se conserva la copia local.", extra={"category": "SONARR"})
                return result
            except (CatalogError, SonarrError) as error:
                logger.warning("Catálogo Sonarr: operación no confirmada (%s).", error.code, extra={"category": "SONARR"})
                raise
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.error("Catálogo Sonarr: error interno; revisar diagnóstico local.", extra={"category": "SONARR"})
                raise CatalogError("internal") from None

    # ------------------------------------------------------------
    # Callback retira referencia y consume excepción si HTTP dejó de esperar.
    # Itera como máximo capacity entradas; no conserva historial ni secretos.
    # ------------------------------------------------------------
    def _finished(self, task):
        for key, active in tuple(self._tasks.items()):
            if active is task:
                del self._tasks[key]
                break
        if not task.cancelled():
            task.exception()

    # ------------------------------------------------------------
    # Devuelve solo contadores O(1) para diagnóstico, sin claves ni payloads.
    # No abre recursos; las operaciones completadas no permanecen como historial.
    # ------------------------------------------------------------
    def status(self):
        count = len(self._tasks)
        return {"active": min(count, 1), "pending": max(count - 1, 0), "capacity": self.capacity, "closed": self._closed}

    # ------------------------------------------------------------
    # Impide nuevas reservas, cancela activas/pendientes y espera cierre incluso
    # ante cancelaciones repetidas del shutdown. database_call drena escrituras
    # iniciadas; no borra catálogo ni conserva jobs para reanudación automática.
    # ------------------------------------------------------------
    async def close(self):
        self._closed = True
        tasks = tuple(self._tasks.values())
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
        self._tasks.clear()
        if interrupted:
            raise asyncio.CancelledError
