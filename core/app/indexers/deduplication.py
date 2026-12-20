"""Exclusión acotada de obtención/persistencia por ficha, un proceso/event loop."""

import asyncio
from contextlib import asynccontextmanager
import hashlib
from core.app.indexers.base import IndexerSearchError


_loop = None
_locks = ()
_pending = 0


# ------------------------------------------------------------
# Serializa lectura de caché, raspado y callback de guardado del mismo GUID/DB.
# Treinta y dos locks fijos evitan un historial por torrent; colisiones solo
# serializan fichas distintas. No crea tasks ni posee clientes/sesiones. La
# cancelación libera el lock y un nuevo caller vuelve a comprobar SQLite.
# Comparte exclusión entre instancias del adaptador en el mismo event loop;
# loops concurrentes no están soportados. No cambia límites/cadencia HTTP.
# Admite 64 callers activos/esperando; exceso falla sin reservar memoria por GUID.
# ------------------------------------------------------------
@asynccontextmanager
async def ficha_guard(database, guid):
    global _loop, _locks, _pending
    loop = asyncio.get_running_loop()
    if loop is not _loop:
        if _loop is not None and _loop.is_running():
            raise RuntimeError('La obtención de fichas requiere un único event loop.')
        _loop, _locks, _pending = loop, tuple(asyncio.Lock() for _ in range(32)), 0
    if _pending >= 64:
        raise IndexerSearchError('Obtención de fichas ocupada; reintenta más tarde.')
    scope = f'{database.url}\0{guid}'.encode()
    slot = int.from_bytes(hashlib.blake2s(scope, digest_size=2).digest(), 'big') % len(_locks)
    _pending += 1
    try:
        async with _locks[slot]:
            yield
    finally:
        _pending -= 1
