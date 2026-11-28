"""Ritmo compartido del raspado Union Fansub, un proceso/event loop."""

import asyncio
import time

import httpx


class ScrapePacer:
    # ------------------------------------------------------------
    # Un lock y un reloj por tracker; no abre red ni crea tareas. Reloj/espera
    # inyectables permiten comprobar concurrencia sin pausas reales en tests.
    # Máximo32 peticiones esperando; el cliente conserva propiedad de HTTP.
    # ------------------------------------------------------------
    def __init__(self, interval=0.75, *, clock=time.monotonic, sleep=asyncio.sleep):
        self.interval, self.clock, self.sleep = interval, clock, sleep
        self.lock = asyncio.Lock()
        self.next_at = 0.0
        self.pending = 0

    # ------------------------------------------------------------
    # Serializa GET y deja0,75s tras terminar (también fallo/cancelación). La
    # espera entra en el deadline del caller y no mantiene sesiones SQLite.
    # 429 comparte cooldown1..60s, sin retry inmediato. Cola llena falla cerrado
    # con HTTPError local; finally libera contador/lock, no cliente del caller.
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
                    if response.status_code == 429:
                        try:
                            cooldown = max(self.interval, min(60, max(1, int(response.headers.get('retry-after', '30')))))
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
