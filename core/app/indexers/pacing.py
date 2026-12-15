"""Ritmo compartido del raspado Union Fansub, un proceso/event loop."""

import asyncio
import time

import httpx

# Pausa entre peticiones al tracker, en segundos tras terminar la anterior. Es una
# constante del código, no un ajuste de configuración.
DEFAULT_INTERVAL = 0.5


class ScrapePacer:
    # ------------------------------------------------------------
    # Un lock y un reloj por tracker; no abre red ni crea tareas. Reloj/espera
    # inyectables permiten comprobar concurrencia sin pausas reales en tests.
    # Máximo 32 peticiones esperando; el cliente conserva propiedad de HTTP.
    # ------------------------------------------------------------
    def __init__(self, interval=DEFAULT_INTERVAL, *, clock=time.monotonic, sleep=asyncio.sleep):
        self.interval, self.clock, self.sleep = interval, clock, sleep
        self.lock = asyncio.Lock()
        self.next_at = 0.0
        self.pending = 0

    # ------------------------------------------------------------
    # Serializa GET y deja `interval` tras terminar (también fallo/cancelación).
    # La espera entra en el deadline del caller y no mantiene sesiones SQLite.
    # 429, o 503 con Retry-After, imponen a todos un cooldown de 1..60 s sin
    # reintentar la petición. Cola llena falla cerrado con HTTPError local;
    # finally libera contador/lock, no cliente del caller.
    # ------------------------------------------------------------
    async def get(self, client, url, **kwargs):
        if self.pending >= 32:
            raise httpx.PoolTimeout('Raspado ocupado; reintenta más tarde.')
        self.pending += 1
        try:
            async with self.lock:
                delay = self.next_at - self.clock()
                if delay > 0:
                    await self.sleep(delay)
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
            self.pending -= 1


_loop = None
_pacer = None


# ------------------------------------------------------------
# Única puerta de páginas para todos los clientes/instancias del adaptador.
# Memoria O(1), sin tabla por URL/credencial. Al cerrar un event loop se puede
# crear otro (tests/lifespan); dos loops concurrentes no están soportados.
# No captura cancelación ni crea tasks fuera del lifecycle de la petición.
# ------------------------------------------------------------
async def paced_get(client, url, **kwargs):
    global _loop, _pacer
    loop = asyncio.get_running_loop()
    if loop is not _loop:
        if _loop is not None and _loop.is_running():
            raise RuntimeError('El raspado requiere un único event loop.')
        _loop, _pacer = loop, ScrapePacer()
    return await _pacer.get(client, url, **kwargs)
