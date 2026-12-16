"""Ritmo y prioridad del raspado Union Fansub, un proceso/event loop."""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from itertools import count
import time

import httpx

# Pausa entre peticiones al tracker, en segundos tras terminar la anterior. Es una
# constante del código, no un ajuste de configuración.
DEFAULT_INTERVAL = 0.5

# Prioridades, de mayor a menor. Cada trabajo declara la suya con `priority`; lo que
# no declara nada es trabajo de fondo.
SONARR, BACKGROUND, WEBUI = 0, 1, 2
_priority = ContextVar('kitsunarr_tracker_priority', default=BACKGROUND)

# Una petición que lleva este tiempo esperando pasa a competir como las de Sonarr. Así
# termina una ficha ya empezada que otra búsqueda de Sonarr puede estar esperando.
PROMOTE_SECONDS = 10.0

# Peticiones en espera: límite general y ampliado para Sonarr, que no se rechaza porque
# otros hayan llenado la cola.
MAX_PENDING, MAX_PENDING_SONARR = 32, 64


class _Ticket:
    # ------------------------------------------------------------
    # Datos de una petición en la cola: prioridad, orden de llegada, instante de
    # entrada y futuro que la despierta. Sin I/O; lo crea ScrapePacer.get.
    # ------------------------------------------------------------
    def __init__(self, priority, order, since):
        self.priority, self.order, self.since, self.turn = priority, order, since, None


class ScrapePacer:
    # ------------------------------------------------------------
    # Un turno y un reloj por tracker; no abre red ni crea tareas. Reloj/espera
    # inyectables permiten comprobar concurrencia sin pausas reales en tests.
    # MAX_PENDING peticiones esperando; el cliente conserva propiedad de HTTP.
    # `sonarr_jobs` cuenta los trabajos de Sonarr en curso e `idle` avisa a quien
    # cede (wait_turn) cuando llega a cero.
    # ------------------------------------------------------------
    def __init__(self, interval=DEFAULT_INTERVAL, *, clock=time.monotonic, sleep=asyncio.sleep):
        self.interval, self.clock, self.sleep = interval, clock, sleep
        self.busy = False
        self.waiting = []
        self.order = count()
        self.next_at = 0.0
        self.pending = 0
        self.sonarr_jobs = 0
        self.idle = asyncio.Event()
        self.idle.set()

    # ------------------------------------------------------------
    # Clave de orden de un ticket: prioridad efectiva y llegada. Tras
    # PROMOTE_SECONDS en espera equivale a Sonarr. Pura salvo leer el reloj; la
    # usan _acquire, _release y get.
    # ------------------------------------------------------------
    def _rank(self, ticket):
        promoted = self.clock() - ticket.since >= PROMOTE_SECONDS
        return (SONARR if promoted else ticket.priority, ticket.order)

    # ------------------------------------------------------------
    # Toma el turno si está libre o espera a que _release lo entregue. Una
    # cancelación retira el ticket y, si el turno ya era suyo, lo pasa al
    # siguiente. La usa get.
    # ------------------------------------------------------------
    async def _acquire(self, ticket):
        if not self.busy:
            self.busy = True
            return
        ticket.turn = asyncio.get_running_loop().create_future()
        self.waiting.append(ticket)
        try:
            await ticket.turn
        except asyncio.CancelledError:
            if ticket.turn.cancelled():
                if ticket in self.waiting:
                    self.waiting.remove(ticket)
            else:
                self._release()
            raise

    # ------------------------------------------------------------
    # Entrega el turno al ticket en espera con mejor _rank, o lo deja libre. Ignora
    # los cancelados que aún no se han retirado. No duerme ni hace I/O. La usan get
    # y _acquire.
    # ------------------------------------------------------------
    def _release(self):
        self.waiting = [ticket for ticket in self.waiting if not ticket.turn.done()]
        if not self.waiting:
            self.busy = False
            return
        ticket = min(self.waiting, key=self._rank)
        self.waiting.remove(ticket)
        ticket.turn.set_result(None)

    # ------------------------------------------------------------
    # Serializa GET y deja `interval` tras terminar (también fallo/cancelación).
    # El turno se decide al acabar la pausa: si mientras tanto llegó una petición
    # con mejor _rank, se le cede y esta vuelve a la cola sin perder su orden.
    # La espera entra en el deadline del caller y no mantiene sesiones SQLite.
    # 429, o 503 con Retry-After, imponen a todos un cooldown de 1..60 s sin
    # reintentar la petición. Cola llena falla cerrado con HTTPError local;
    # finally libera contador/turno, no cliente del caller. Depende de _acquire,
    # _release, _rank y de la prioridad del contexto (`priority`).
    # ------------------------------------------------------------
    async def get(self, client, url, **kwargs):
        priority = _priority.get()
        if self.pending >= (MAX_PENDING_SONARR if priority == SONARR else MAX_PENDING):
            raise httpx.PoolTimeout('Raspado ocupado; reintenta más tarde.')
        self.pending += 1
        ticket = _Ticket(priority, next(self.order), self.clock())
        try:
            while True:
                await self._acquire(ticket)
                try:
                    delay = self.next_at - self.clock()
                    if delay > 0:
                        await self.sleep(delay)
                    if self.waiting and min(map(self._rank, self.waiting)) < self._rank(ticket):
                        continue
                    cooldown = self.interval
                    try:
                        response = await client.get(url, **kwargs)
                        retry_after = response.headers.get('retry-after')
                        if response.status_code == 429 or (response.status_code == 503 and retry_after):
                            try:
                                cooldown = max(self.interval, min(60, max(1, int(retry_after or '30'))))
                            except (ValueError, TypeError):
                                cooldown = 30
                        return response
                    finally:
                        self.next_at = self.clock() + cooldown
                finally:
                    self._release()
        finally:
            self.pending -= 1


_loop = None
_pacer = None


# ------------------------------------------------------------
# Devuelve el ScrapePacer del event loop actual y lo crea si ha cambiado. Al cerrar
# un event loop se puede crear otro (tests/lifespan); dos loops concurrentes no están
# soportados y lanzan RuntimeError. Memoria O(1). La usan paced_get, sonarr_work y
# wait_turn.
# ------------------------------------------------------------
def _gate():
    global _loop, _pacer
    loop = asyncio.get_running_loop()
    if loop is not _loop:
        if _loop is not None and _loop.is_running():
            raise RuntimeError('El raspado requiere un único event loop.')
        _loop, _pacer = loop, ScrapePacer()
    return _pacer


# ------------------------------------------------------------
# Única puerta de páginas para todos los clientes/instancias del adaptador, sin
# tabla por URL/credencial. No captura cancelación ni crea tasks fuera del
# lifecycle de la petición. Depende de _gate y ScrapePacer.get.
# ------------------------------------------------------------
async def paced_get(client, url, **kwargs):
    return await _gate().get(client, url, **kwargs)


# ------------------------------------------------------------
# Declara la prioridad (SONARR, BACKGROUND o WEBUI) de las peticiones del bloque y de
# las tareas que cree; la restaura al salir. Sin I/O. La usan sonarr_work y la
# búsqueda interactiva de la WebUI.
# ------------------------------------------------------------
@contextmanager
def priority(level):
    token = _priority.set(level)
    try:
        yield
    finally:
        _priority.reset(token)


# ------------------------------------------------------------
# Marca un trabajo de Sonarr en curso: sus peticiones pasan delante y, hasta que
# termina (también con error o cancelación), el resto cede en wait_turn. Admite
# trabajos simultáneos. Depende de _gate y priority; la usa el productor Torznab.
# ------------------------------------------------------------
@contextmanager
def sonarr_work():
    gate = _gate()
    gate.sonarr_jobs += 1
    gate.idle.clear()
    try:
        with priority(SONARR):
            yield
    finally:
        gate.sonarr_jobs -= 1
        if not gate.sonarr_jobs:
            gate.idle.set()


# ------------------------------------------------------------
# Punto donde un trabajo que no es de Sonarr cede el tracker. Espera a que no quede
# trabajo de Sonarr, como máximo `limit` segundos si se indica, y devuelve True si
# puede seguir. Para Sonarr vuelve al momento. Debe llamarse ENTRE fichas y sin
# ficha_guard, para no retener una que Sonarr necesite. Cancelación propaga. La usan
# la búsqueda del adaptador, la rehidratación y la exploración de fansubs.
# ------------------------------------------------------------
async def wait_turn(limit=None):
    gate = _gate()
    if _priority.get() == SONARR or gate.idle.is_set():
        return True
    try:
        async with asyncio.timeout(limit):
            while gate.sonarr_jobs:
                await gate.idle.wait()
    except TimeoutError:
        return False
    return True
