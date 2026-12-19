"""Descubrimiento supervisado de Otros Fansubs; nunca recorre la franquicia."""

import asyncio
from collections import OrderedDict
from contextlib import contextmanager
import httpx
from sqlmodel import select

from core.app.catalog_io import catalog_session
from core.app.encrypt import decrypt_secret
from core.app.indexers.availability import TrackerUnavailable
from core.app.indexers.deduplication import ficha_guard
from core.app.indexers.pacing import wait_turn
from core.app.indexers.unionfansub import UnionFansubIndexer
from core.app.logger import logger
from core.database.models import TorrentCache, IndexerConfig
from services.metadata.catalog import CatalogError, database_call
from services.metadata.forum_resolution import (observation, valid_evidence, apply_forum,
    catalog_evidence, anchor_video_coverage)
from services.metadata.ingestion import upsert_search_snapshot


# ------------------------------------------------------------
# Copia ancla/credencial Union actual solo para fichas identificadas, con temporada
# y evidencia vigente. No entrega ORM vivo ni registra secretos; lectura cerrada
# antes de HTTP. Configuración ausente/desactivada no admite rastreo.
# Audio externo o cobertura no observada no inicia descubrimiento de packs.
# ------------------------------------------------------------
def seed_data(engine, guid):
    with catalog_session(engine) as session:
        row = session.get(TorrentCache, guid)
        config = session.exec(select(IndexerConfig).where(IndexerConfig.identifier == 'unionfansub')).first()
        if (not row or not config or config.is_enabled is False or not config.cookie_string
                or row.identification_status != 'ready' or row.normalization_status != 'ready'
                or row.parsed_season < 0 or not valid_evidence(session, row)):
            return None
        if not anchor_video_coverage(row, catalog_evidence(session, row.series_id)):
            return None
        seen = observation(row)
        return (seen, config.cookie_string, decrypt_secret(config.cookie_string), row.identity_input_revision) if seen else None


# ------------------------------------------------------------
# Reutiliza un primer post observado de un hilo cacheado. Sin red/actualización
# de last_scraped; al faltar deja al job consultar el hilo enlazado.
# ------------------------------------------------------------
def cached_thread(engine, tid):
    with catalog_session(engine) as session:
        for row in session.exec(select(TorrentCache).where(TorrentCache.forum_url ==
                f'https://foro.unionfansub.com/showthread.php?tid={tid}').order_by(TorrentCache.guid).limit(100)):
            found = observation(row)
            if found:
                return found
    return None


# ------------------------------------------------------------
# Recibe engine/GUID y devuelve si TorrentCache aún contiene la ficha. Abre y
# cierra catalog_session dentro de ficha_guard; no consulta tracker ni aplica una
# identificación. Errores SQL se propagan al supervisor.
# ------------------------------------------------------------
def exists(engine, guid):
    with catalog_session(engine) as session:
        return session.get(TorrentCache, guid) is not None


# ------------------------------------------------------------
# Guarda ficha recién validada solo si sigue activado el mismo indexador/cookie
# y su ancla sigue presente e identificada en la revisión leída. Normalwriter
# conserva snapshot y el commit antecede al wake. Rechaza datos sin tamaño/hilo.
# ------------------------------------------------------------
def save_discovered(engine, payload, tid, credential, anchor_guid, anchor_revision):
    with catalog_session(engine, write=True) as session:
        config = session.exec(select(IndexerConfig).where(IndexerConfig.identifier == 'unionfansub')).first()
        if not config or config.is_enabled is False or config.cookie_string != credential:
            return False
        anchor = session.get(TorrentCache, anchor_guid)
        if (not anchor or anchor.identity_input_revision != anchor_revision
                or anchor.identification_status != 'ready' or not valid_evidence(session, anchor)):
            return False
        source = str(payload.get('source_guid', ''))
        if not source.isascii() or not source.isdecimal():
            return False
        payload = dict(payload, guid=f'UNF-{source}', scraped_from_tracker=True)
        row, _, _ = upsert_search_snapshot(session, payload, 'unionfansub', 'Union Fansub', '')
        observed = observation(row)
        if not observed or observed['thread_id'] != tid or (row.size_bytes or 0) <= 1:
            raise ValueError('La ficha no acredita el hilo enlazado.')
        return True


# Fichas que pueden esperar a ser exploradas. Cubre una búsqueda larga de Sonarr,
# durante la cual la exploración cede el tracker; solo se guardan sus GUID.
QUEUE_SIZE = 256


class ForumDiscovery:
    # ------------------------------------------------------------
    # Dueño de un único consumidor y cola QUEUE_SIZE, sin tareas por ficha. Constructor
    # no arranca red; start/close pertenecen al lifespan. Límites por grupo evitan
    # rastreo infinito:16 hilos/64 GUIDs/90s, con progreso confirmado por ficha.
    # ------------------------------------------------------------
    def __init__(self, engine, *, changed, paused, indexer=None):
        self.engine, self.changed, self.paused = engine, changed, paused
        self.indexer = indexer or UnionFansubIndexer()
        self.queue = asyncio.Queue(maxsize=QUEUE_SIZE)
        self.pending = set()
        self.task = None
        self.closed = False
        self.recent = OrderedDict()
        self._active = False
        self._can_explore = asyncio.Event()
        self._can_explore.set()

    # ------------------------------------------------------------
    # Protege un borrado contra el grupo que ya se estuviera raspando.
    # La cola espera el commit antes de iniciar otro grupo, sin perder semillas.
    # El cierre del caller reactiva admisión incluso en rollback.
    # ------------------------------------------------------------
    @contextmanager
    def deletion_slot(self):
        if self._active or not self._can_explore.is_set():
            raise CatalogError('busy')
        self._can_explore.clear()
        try:
            yield
        finally:
            self._can_explore.set()

    # ------------------------------------------------------------
    # Sin parámetros adicionales ni resultado. Crea la tarea run solo si la
    # instancia está abierta y aún no tiene task; close conserva la propiedad de
    # cancelarla y drenarla. Debe ejecutarse dentro del event loop.
    # ------------------------------------------------------------
    def start(self):
        if not self.closed and self.task is None:
            self.task = asyncio.create_task(self.run(), name='kitsunarr-forum-discovery')

    # ------------------------------------------------------------
    # Señal no bloqueante y deduplicada, máximo QUEUE_SIZE semillas más la activa.
    # Saturación se registra sin acumular pendientes ni bloquear búsquedas HTTP.
    # ------------------------------------------------------------
    def submit(self, guid):
        if self.closed or guid in self.pending:
            return
        if self.queue.full():
            logger.info('Exploración de fansubs pospuesta: cola ocupada | guid=%s', guid, extra={'category': 'WORKER'})
            return
        self.pending.add(guid)
        self.queue.put_nowait(guid)

    # ------------------------------------------------------------
    # Consume grupos secuencialmente. Fallo/403/plazo conserva altas confirmadas;
    # no reintenta en bucle ni registra cuerpos/URLs/credenciales. Pausa descarta
    # semilla hasta nueva señal. Espera a Sonarr (aún sin marcarse activo, para no
    # impedir borrados) y a los commits de borrado antes de raspar. El
    # cierre cancela y drena SQL/clientes, liberando el estado activo. Un tracker
    # caído (TrackerUnavailable) se trata como exploración incompleta.
    # ------------------------------------------------------------
    async def run(self):
        while True:
            guid = await self.queue.get()
            try:
                await wait_turn()
                await self._can_explore.wait()
                self._active = True
                if not self.paused():
                    async with asyncio.timeout(90) as limit:
                        await self.explore(guid, limit)
            except asyncio.CancelledError:
                raise
            except (httpx.HTTPError, ValueError, TimeoutError, TrackerUnavailable):
                logger.warning('Exploración de fansubs incompleta; altas confirmadas conservadas | guid=%s',
                    guid, extra={'category': 'INDEXER'})
            except Exception as error:
                logger.error('Exploración de fansubs detenida | guid=%s | motivo=%s',
                    guid, type(error).__name__, extra={'category': 'WORKER'})
            finally:
                self._active = False
                self.pending.discard(guid)
                self.queue.task_done()

    # ------------------------------------------------------------
    # Espera a que Sonarr deje libre el tracker (wait_turn) y prorroga el plazo del
    # grupo por el tiempo cedido, para que esperar no lo deje incompleto. Recibe el
    # asyncio.Timeout de run o None. Cancelación propaga. La usa explore.
    # ------------------------------------------------------------
    async def _yield_tracker(self, limit):
        if await wait_turn(0):
            return
        remaining = limit.when() - asyncio.get_running_loop().time() if limit is not None else None
        if limit is not None:
            limit.reschedule(None)
        await wait_turn()
        if limit is not None:
            limit.reschedule(asyncio.get_running_loop().time() + remaining)

    # ------------------------------------------------------------
    # Recorre exclusivamente OtrosFansubs desde un ancla vigente. Usa caché local,
    # visited y pacing global; cada nuevo ID pasa details/filelist/foro antes de
    # persistir y avisar al worker. Dos torrents del hilo reutilizan su GETforo.
    # No altera caché existente ni deriva numeración de secuela/precuela. Cede el
    # tracker a Sonarr antes de cada hilo y ficha (_yield_tracker).
    # ------------------------------------------------------------
    async def explore(self, guid, limit=None):
        seed = await database_call(seed_data, self.engine, guid)
        if not seed:
            return
        source, credential, cookie, revision = seed
        threads, visited, torrents, cache = [source['thread_id']], set(), set(), {}
        count = 0
        async with httpx.AsyncClient(follow_redirects=False, timeout=20, trust_env=False) as client:
            while threads and len(visited) < 16 and len(torrents) < 64 and not self.paused():
                tid = threads.pop(0)
                if tid in visited:
                    continue
                visited.add(tid)
                await self._yield_tracker(limit)
                seen = await database_call(cached_thread, self.engine, tid)
                if seen is None:
                    now = asyncio.get_running_loop().time()
                    if self.recent.get(tid, 0) > now:
                        continue
                    self.recent[tid] = now + 300
                    self.recent.move_to_end(tid)
                    while len(self.recent) > 128:
                        self.recent.popitem(last=False)
                    seen = {}
                    await self.indexer.get_poster(f'https://foro.unionfansub.com/showthread.php?tid={tid}',
                        cookie, client=client, observation=seen, forum_cache=cache)
                if seen.get('verified') is not True:
                    logger.info('Hilo relacionado no verificable; sin inferencia | ancla=%s | hilo=%s',
                        guid, tid, extra={'category': 'INDEXER'})
                    continue
                for source_id in seen['torrent_ids']:
                    if source_id in torrents or len(torrents) >= 64 or self.paused():
                        continue
                    torrents.add(source_id)
                    target = f'UNF-{source_id}'
                    await self._yield_tracker(limit)
                    async with ficha_guard(self.engine, target):
                        if not await database_call(exists, self.engine, target):
                            payload = await self.indexer.rehydrate_torrent(str(source_id), cookie, '',
                                client=client, forum_cache=cache)
                            if not payload or not await database_call(save_discovered, self.engine, payload, tid, credential, guid, revision):
                                continue
                            count += 1
                            logger.info('Ficha descubierta por Otros Fansubs | guid=%s | ancla=%s | hilo=%s',
                                target, guid, tid, extra={'category': 'INDEXER'})
                    await database_call(apply_forum, self.engine, target, anchor_guid=guid)
                    self.changed()
                for edge in seen['relations']:
                    if (isinstance(edge, dict) and edge.get('kind') == 'otros fansubs'
                            and type(edge.get('thread_id')) is int and edge['thread_id'] not in visited
                            and edge['thread_id'] not in threads and len(threads) + len(visited) < 16):
                        threads.append(edge['thread_id'])
        logger.info('Grupo de fansubs revisado | guid=%s | hilos=%s | fichas_nuevas=%s | parcial=%s',
            guid, len(visited), count, bool(threads or len(torrents) >= 64), extra={'category': 'WORKER'})

    # ------------------------------------------------------------
    # Cierra admisión, cancela consumidor y espera su finally/database_call. Limpia
    # cola y referencias; ninguna tarea/credencial de grupo sobrevive al lifespan.
    # ------------------------------------------------------------
    async def close(self):
        self.closed = True
        interrupted = False
        if self.task is not None:
            self.task.cancel()
            waiter = asyncio.gather(self.task, return_exceptions=True)
            while not waiter.done():
                try:
                    await asyncio.shield(waiter)
                except asyncio.CancelledError:
                    interrupted = True
            self.task = None
        while not self.queue.empty():
            self.queue.get_nowait()
            self.queue.task_done()
        self.pending.clear()
        self.recent.clear()
        if interrupted:
            raise asyncio.CancelledError
