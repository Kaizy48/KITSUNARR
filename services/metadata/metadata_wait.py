"""Espera acotada por decisiones automáticas, sin sondeo ni reset de fichas."""

import asyncio
from datetime import datetime, timezone
from sqlmodel import select

from core.app.catalog_io import catalog_session
from core.database.models import TorrentCache
from services.metadata.catalog import database_call


# ------------------------------------------------------------
# Lee fichas solicitadas en grupos 200. Manuales, terminales y backoff futuro
# no justifican esperar; -1 no significa pendiente. Sin HTTP ni escrituras;
# se cierra SQLite antes de volver al loop.
# ------------------------------------------------------------
def eligible_guids(engine, guids):
    from core.database.models import TorrentForumEvidence
    from services.metadata.forum_resolution import valid_evidence
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    eligible = set()
    with catalog_session(engine) as session:
        for offset in range(0, len(guids), 200):
            for row in session.exec(select(TorrentCache).where(TorrentCache.guid.in_(guids[offset:offset + 200]))):
                identity = row.identity_source != 'manual' and (
                    row.identification_status == 'pending' or row.identification_status == 'transient_error'
                    and row.identification_next_retry_at is not None and row.identification_next_retry_at <= now)
                normal = row.normalization_source != 'manual' and row.normalization_status == 'pending'
                derived = session.get(TorrentForumEvidence, row.guid)
                if identity or normal or derived and not valid_evidence(session, row):
                    eligible.add(row.guid)
    return eligible


class MetadataProgress:
    # ------------------------------------------------------------
    # Señal rotatoria O(1) y hasta 8 intereses de 500 GUIDs. No crea tareas/timers;
    # capturar evento antes de leer SQL impide perder un commit concurrente.
    # Su dueño es IdentityRunner, una instancia por lifespan.
    # ------------------------------------------------------------
    def __init__(self):
        self.event = asyncio.Event()
        self.interests = {}

    # ------------------------------------------------------------
    # Sin entradas ni resultado: activa el evento compartido en el event loop
    # tras commit, pausa o cambio de configuración para despertar consumidores.
    # No guarda historial ni crea tareas; el dueño del progreso gestiona esperas
    # y limpieza.
    # ------------------------------------------------------------
    def notify(self):
        previous, self.event = self.event, asyncio.Event()
        previous.set()

    # ------------------------------------------------------------
    # Sin entradas externas: devuelve una tupla de GUIDs de interests,
    # conservando orden y eliminando duplicados. No hace SQL, no reabre
    # terminales ni altera los conjuntos de interés; la usa la prioridad del
    # worker.
    # ------------------------------------------------------------
    def preferred(self):
        return tuple(dict.fromkeys(guid for group in self.interests.values() for guid in group))

    # ------------------------------------------------------------
    # Consume hasta 10s dentro del deadline reservando 5s para publicar. Relee
    # únicamente tras señal de commit; cancelación retira interés, no worker.
    # Sin configuración/pausado/saturación/terminales no espera. Hasta 500 IDs
    # reciben prioridad; resto conserva trabajo ordinario y relectura final.
    # ------------------------------------------------------------
    async def wait(self, engine, guids, deadline, *, paused, configured, maximum=10.0, reserve=5.0):
        selected = tuple(dict.fromkeys(guids))[:500]
        until = min(deadline - reserve, asyncio.get_running_loop().time() + maximum)
        if not selected or len(self.interests) >= 8 or until <= asyncio.get_running_loop().time():
            return 0
        token = object()
        self.interests[token] = selected
        pending = set()
        try:
            async with asyncio.timeout_at(until):
                while True:
                    event = self.event
                    if paused() or not await database_call(configured, engine):
                        break
                    pending = await database_call(eligible_guids, engine, selected)
                    if not pending or paused():
                        break
                    await event.wait()
        except TimeoutError:
            pass
        finally:
            self.interests.pop(token, None)
        return len(pending)
