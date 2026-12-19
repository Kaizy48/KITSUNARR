"""Consulta periódica de las últimas subidas del tracker y alta de las que son de la biblioteca."""

import asyncio
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
import random
import time
from types import SimpleNamespace

import httpx
from sqlmodel import select

from core.app.catalog_io import catalog_session
from core.app.encrypt import decrypt_secret
from core.app.indexers.availability import TrackerUnavailable
from core.app.indexers.base import IndexerSearchError
from core.app.indexers.deduplication import ficha_guard
from core.app.indexers.manager import indexer_manager
from core.app.indexers.pacing import WEBUI, priority, wait_turn
from core.app.logger import logger
from core.database.models import IndexerConfig, IndexerFeed, RecentUpload, TorrentCache
from services.arr.sonarr_client import SonarrError
from services.metadata.catalog import CatalogError, database_call
from services.metadata.identity_store import forum_original_title
from services.metadata.season_resolution import forum_single_work
from services.metadata.ingestion import snapshot_datetime, upsert_search_snapshot

# Fichas que se conservan por indexador: las de una página del listado.
RECENT_LIMIT = 25
# Páginas que se leen como mucho para alcanzar la última ficha conocida.
MAX_PAGES = 10
# Intentos de leer una ficha antes de abandonarla.
MAX_ATTEMPTS = 5
# Segundos hasta la primera revisión tras arrancar, y entre revisiones del calendario.
STARTUP_SECONDS, TICK_SECONDS = 60, 600
# Intentos y pausa cuando el catálogo está ocupado con otra operación.
BUSY_RETRIES, BUSY_SECONDS = 3, 5
# Espera tras una consulta fallida; se duplica en cada fallo hasta el intervalo normal.
RETRY_MINUTES = 15
# Adelanto aleatorio máximo de cada consulta, en minutos. Nunca la retrasa.
JITTER_MINUTES = 5
# Páginas anteriores del listado y fichas abiertas desde la WebUI: solo en memoria.
PAGE_SECONDS, MAX_PAGE, MAX_VIEWED = 600, 200, 100
# Campos del snapshot que se guardan: los que consumen la ingestión y la WebUI.
_SNAPSHOT_FIELDS = ('source_guid', 'tracker_title', 'original_title', 'title', 'fansub', 'description',
    'poster_url', 'forum_url', 'screenshots_json', 'file_entries_json', 'raw_filenames', 'tags', 'size_bytes',
    'published_at', 'last_scraped_at', 'tracker_seeders', 'tracker_leechers', 'tracker_freeleech',
    'freeleech_until', 'tracker_metadata_json')


# ------------------------------------------------------------
# Hora UTC sin zona, como la guardan las columnas SQLite. Sin entradas. La usan
# las funciones de este módulo.
# ------------------------------------------------------------
def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ------------------------------------------------------------
# Indexadores activos que admiten la consulta, con su estado. Crea el estado que
# falte con el intervalo por defecto. Devuelve copias sin ORM; la cookie sale
# cifrada. Transacción corta, sin red. La usa RecentUploads.tick.
# ------------------------------------------------------------
def load_feeds(engine):
    feeds = []
    with catalog_session(engine, write=True) as session:
        for config in session.exec(select(IndexerConfig).where(IndexerConfig.is_enabled != False)
                                   .order_by(IndexerConfig.identifier)).all():
            if not config.cookie_string or not hasattr(indexer_manager.get_indexer(config.identifier), 'recent_page'):
                continue
            feed = session.get(IndexerFeed, config.identifier)
            if feed is None:
                feed = IndexerFeed(identifier=config.identifier)
                session.add(feed)
                session.flush()
            feeds.append(SimpleNamespace(**feed.model_dump(), name=config.name, cookie=config.cookie_string))
    return feeds


# ------------------------------------------------------------
# Estado de la consulta de cada indexador activo que la admite, para la WebUI: nombre,
# intervalo, última y próxima consulta y último error (código cerrado). Solo lectura en
# la sesión recibida, sin credenciales. La usan la API de últimas subidas y read_health.
# ------------------------------------------------------------
def feed_status(session):
    status = []
    for config in session.exec(select(IndexerConfig).where(IndexerConfig.is_enabled != False)
                               .order_by(IndexerConfig.identifier)).all():
        if not config.cookie_string or not hasattr(indexer_manager.get_indexer(config.identifier), 'recent_page'):
            continue
        feed = session.get(IndexerFeed, config.identifier) or IndexerFeed(identifier=config.identifier)
        status.append(dict(identifier=config.identifier, name=config.name, interval_hours=feed.interval_hours,
            checked_at=feed.checked_at, next_check_at=feed.next_check_at, error=feed.last_error))
    return status


# ------------------------------------------------------------
# Añade una ficha a la biblioteca por decisión del usuario, aunque la hubiera borrado
# antes, y la marca como guardada si está entre las últimas subidas. Recibe el
# indexador, el guid y la ficha leída. Transacción propia. Depende de
# upsert_search_snapshot. La usa la API de últimas subidas.
# ------------------------------------------------------------
def keep_upload(engine, identifier, guid, snapshot):
    with catalog_session(engine, write=True) as session:
        config = session.get(IndexerConfig, identifier)
        if config is None:
            raise ValueError('El indexador ya no existe.')
        if session.get(TorrentCache, guid) is None:
            upsert_search_snapshot(session, dict(snapshot, guid=guid, scraped_from_tracker=True),
                identifier, config.name, '')
        for row in session.exec(select(RecentUpload).where(RecentUpload.identifier == identifier,
                                                           RecentUpload.guid == guid)).all():
            row.saved = True
            session.add(row)


# ------------------------------------------------------------
# Ficha guardada de una de las últimas subidas, o None si no está o aún no se ha leído.
# Devuelve (indexador, snapshot). Solo lectura. La usa RecentUploads.view.
# ------------------------------------------------------------
def stored_upload(engine, guid):
    with catalog_session(engine) as session:
        row = session.exec(select(RecentUpload).where(RecentUpload.guid == guid)).first()
        return (row.identifier, dict(row.snapshot)) if row and row.snapshot else None


# ------------------------------------------------------------
# Decide qué filas leídas son nuevas. Recibe las filas del listado, los ids ya
# guardados y la marca (id más alto visto, None la primera vez). Nueva es la que
# supera la marca, o la que cabe entre las RECENT_LIMIT más altas y no está
# guardada. Las fijadas más antiguas quedan fuera porque solo cuenta el id.
# Devuelve {id: fila}. Función pura. La usa store_listing.
# ------------------------------------------------------------
def new_rows(rows, known, highest):
    found = {int(row['source_guid']): row for row in rows}
    latest = set(sorted(found.keys() | known, reverse=True)[:RECENT_LIMIT])
    return {number: row for number, row in found.items() if number not in known
            and (number in latest or highest is not None and number > highest)}


# ------------------------------------------------------------
# Guarda en una transacción las filas nuevas (pendientes de leer) y la marca, de
# modo que un corte posterior no pierde ninguna. Devuelve cuántas son nuevas.
# Depende de new_rows. La usa RecentUploads.poll.
# ------------------------------------------------------------
def store_listing(engine, identifier, rows):
    with catalog_session(engine, write=True) as session:
        feed = session.get(IndexerFeed, identifier)
        known = set(session.exec(select(RecentUpload.source_id).where(RecentUpload.identifier == identifier)).all())
        fresh = new_rows(rows, known, feed.highest_id)
        for number, row in fresh.items():
            session.add(RecentUpload(identifier=identifier, source_id=number, guid=row['guid'],
                title=row['original_title'], seen_at=_now()))
        feed.highest_id = max([feed.highest_id or 0, *fresh]) or None
        session.add(feed)
        return len(fresh)


# ------------------------------------------------------------
# Copias de las fichas con trabajo pendiente, de la más nueva a la más antigua:
# las no leídas y las no guardadas en la biblioteca. Estas se vuelven a comparar en
# cada consulta, sin red al tracker, por si la serie se añadió después a Sonarr.
# Sin escrituras. La usa RecentUploads.poll.
# ------------------------------------------------------------
def pending_uploads(engine, identifier):
    with catalog_session(engine) as session:
        rows = session.exec(select(RecentUpload).where(RecentUpload.identifier == identifier)
                            .order_by(RecentUpload.source_id.desc())).all()
        return [SimpleNamespace(**row.model_dump()) for row in rows
                if row.saved is not True and (row.snapshot is not None or row.attempts < MAX_ATTEMPTS)]


# ------------------------------------------------------------
# Cambia columnas de una subida guardada. Devuelve False si ya no existe.
# Transacción propia. La usan los pasos de RecentUploads.
# ------------------------------------------------------------
def update_upload(engine, identifier, source_id, **values):
    with catalog_session(engine, write=True) as session:
        row = session.get(RecentUpload, (identifier, source_id))
        if row is None:
            return False
        for field, value in values.items():
            setattr(row, field, value)
        session.add(row)
        return True


# ------------------------------------------------------------
# Da de alta en la biblioteca una ficha reconocida y la marca como guardada en la
# misma transacción. Una marca previa impide recrear fichas que el usuario borró.
# Exige que el indexador siga activo con la misma cookie. Devuelve si se guardó.
# Depende de upsert_search_snapshot. La usa RecentUploads.match.
# ------------------------------------------------------------
def save_upload(engine, feed, upload):
    with catalog_session(engine, write=True) as session:
        config = session.get(IndexerConfig, feed.identifier)
        row = session.get(RecentUpload, (feed.identifier, upload.source_id))
        if (config is None or config.is_enabled is False or config.cookie_string != feed.cookie
                or row is None or row.saved is True):
            return False
        if session.get(TorrentCache, upload.guid) is None:
            upsert_search_snapshot(session, dict(upload.snapshot, guid=upload.guid, scraped_from_tracker=True),
                feed.identifier, feed.name, '')
        row.saved = True
        session.add(row)
        return True


# ------------------------------------------------------------
# Intervalo con el adelanto aleatorio de hasta JITTER_MINUTES. Pura salvo el azar. La
# usan finish_poll y set_interval.
# ------------------------------------------------------------
def _wait(hours, jitter):
    return timedelta(hours=hours) - timedelta(minutes=JITTER_MINUTES * jitter())


# ------------------------------------------------------------
# Cambia el intervalo de un indexador en la sesión recibida, sin confirmar ni usar red.
# La próxima consulta se cuenta desde la última correcta, de modo que cambiarlo varias
# veces no añade consultas. Tras un fallo se conserva el reintento ya previsto. La usa
# la API de indexadores al guardar.
# ------------------------------------------------------------
def set_interval(session, identifier, hours, *, jitter=random.random):
    feed = session.get(IndexerFeed, identifier) or IndexerFeed(identifier=identifier)
    if feed.interval_hours != hours:
        feed.interval_hours = hours
        if feed.checked_at is not None and not feed.failures:
            feed.next_check_at = feed.checked_at + _wait(hours, jitter)
    session.add(feed)


# ------------------------------------------------------------
# Cierra una consulta: programa la siguiente y retira las fichas que ya no están
# entre las RECENT_LIMIT más nuevas y no tienen trabajo pendiente. Con error, la
# próxima es antes (RETRY_MINUTES, en aumento). Un adelanto de hasta JITTER_MINUTES
# evita una hora fija sin superar el intervalo elegido. Devuelve la fecha de la próxima. La usa RecentUploads.tick.
# ------------------------------------------------------------
def finish_poll(engine, identifier, error=None, *, jitter=random.random):
    with catalog_session(engine, write=True) as session:
        feed = session.get(IndexerFeed, identifier)
        interval = _wait(feed.interval_hours, jitter)
        now = _now()
        feed.failures = feed.failures + 1 if error else 0
        feed.last_error = error
        if error is None:
            feed.checked_at = now
        else:
            interval = min(interval, timedelta(minutes=RETRY_MINUTES * 2 ** min(feed.failures - 1, 10)))
        feed.next_check_at = now + interval
        session.add(feed)
        rows = session.exec(select(RecentUpload).where(RecentUpload.identifier == identifier)
                            .order_by(RecentUpload.source_id.desc())).all()
        for row in rows[RECENT_LIMIT:]:
            if row.saved is not None or row.snapshot is None and row.attempts >= MAX_ATTEMPTS:
                session.delete(row)
        return feed.next_check_at


# ------------------------------------------------------------
# Reduce un payload de ficha a los campos que se guardan, con las fechas en texto
# ISO para la columna JSON. Función pura. La usa RecentUploads.read.
# ------------------------------------------------------------
def stored_snapshot(payload):
    return {field: value.isoformat() if isinstance(value, datetime) else value
            for field, value in ((name, payload.get(name)) for name in _SNAPSHOT_FIELDS) if value is not None}


class RecentUploads:
    # ------------------------------------------------------------
    # Dueño de una única tarea de consulta. Recibe engine, IdentityRunner, `changed`
    # (avisa al worker), `paused` (mantenimiento en curso) y `complete` (busca enteras
    # las series con novedades). No abre red al crearse; start y close son del lifespan
    # de main.py, que lo guarda en app.state.recent_uploads para la API de recent.py.
    # ------------------------------------------------------------
    def __init__(self, engine, runner, *, changed, paused, complete):
        self.engine, self.runner, self.changed, self.paused = engine, runner, changed, paused
        self.complete, self.saved = complete, False
        self.task = None
        self.pages, self.viewed, self.browsing = {}, OrderedDict(), asyncio.Lock()

    # ------------------------------------------------------------
    # Crea la tarea de run una sola vez; sin entradas ni salida. Debe llamarse dentro
    # del event loop. La llama el lifespan de main.py al arrancar.
    # ------------------------------------------------------------
    def start(self):
        if self.task is None:
            self.task = asyncio.create_task(self.run(), name='kitsunarr-recent-uploads')

    # ------------------------------------------------------------
    # Cancela la tarea y espera a que cierre clientes y escrituras. La usa el
    # lifespan antes de detener el worker.
    # ------------------------------------------------------------
    async def close(self):
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None

    # ------------------------------------------------------------
    # Revisa el calendario cada TICK_SECONDS, o antes si toca. La fecha de la próxima
    # consulta está en la base de datos: reiniciar no genera peticiones de más. Un
    # fallo inesperado se registra sin detener la tarea. Después de cada revisión busca
    # enteras las series con novedades ya identificadas; si acaba de guardar alguna,
    # vuelve pronto para dar tiempo a identificarla. Depende de tick y complete.
    # ------------------------------------------------------------
    async def run(self):
        delay = STARTUP_SECONDS
        while True:
            await asyncio.sleep(delay)
            try:
                delay = await self.tick()
                if not self.paused():
                    await self.complete()
                if self.saved:
                    self.saved, delay = False, min(delay, STARTUP_SECONDS)
            except Exception as error:
                delay = TICK_SECONDS
                logger.error('Consulta de últimas subidas detenida | motivo=%s', type(error).__name__,
                    extra={'category': 'WORKER'})

    # ------------------------------------------------------------
    # Consulta los indexadores a los que les toca y devuelve los segundos hasta la
    # siguiente revisión. Durante un mantenimiento no hace nada. Cada fallo queda
    # en su indexador como código cerrado. Depende de load_feeds, poll y finish_poll.
    # ------------------------------------------------------------
    async def tick(self):
        if self.paused():
            return STARTUP_SECONDS
        pending = []
        for feed in await database_call(load_feeds, self.engine):
            due = feed.next_check_at
            if due is None or due <= _now():
                error = None
                try:
                    await self.poll(feed)
                except TrackerUnavailable:
                    error = 'unavailable'
                except (httpx.HTTPError, IndexerSearchError, ValueError):
                    error = 'failed'
                due = await database_call(finish_poll, self.engine, feed.identifier, error)
                if error:
                    logger.warning('Últimas subidas no consultadas | indexador=%s | motivo=%s | proxima=%s',
                        feed.identifier, error, due.isoformat(timespec='minutes'), extra={'category': 'INDEXER'})
            pending.append((due - _now()).total_seconds())
        return max(1, min([TICK_SECONDS, *pending]))

    # ------------------------------------------------------------
    # Una consulta completa: listado, lectura de las fichas pendientes y comparación
    # con la biblioteca. Cede el tracker a Sonarr antes de cada ficha. Si Sonarr no
    # responde sigue leyendo fichas y deja la comparación para la próxima vez. Un
    # tracker caído interrumpe; lo ya guardado se conserva. Al terminar avisa al
    # worker, que pudo encontrar el runner ocupado. La usa tick.
    # ------------------------------------------------------------
    async def poll(self, feed):
        indexer, cookie = indexer_manager.get_indexer(feed.identifier), decrypt_secret(feed.cookie)
        saved, sonarr = 0, True
        async with httpx.AsyncClient(follow_redirects=False, timeout=30.0) as client:
            fresh = await database_call(store_listing, self.engine, feed.identifier,
                                        await self.listing(feed, indexer, cookie, client))
            try:
                for upload in await database_call(pending_uploads, self.engine, feed.identifier):
                    if self.paused():
                        break
                    if upload.snapshot is None and not await self.read(feed, upload, indexer, cookie, client):
                        continue
                    if sonarr:
                        try:
                            saved += await self.match(feed, upload)
                        except (SonarrError, CatalogError, TimeoutError) as error:
                            sonarr = False
                            logger.info('Últimas subidas sin comparar con la biblioteca | motivo=%s',
                                getattr(error, 'code', 'timeout'), extra={'category': 'SONARR'})
            finally:
                self.saved = self.saved or saved > 0
                self.changed('consulta de últimas subidas terminada')
        logger.info('Últimas subidas consultadas | indexador=%s | nuevas=%s | guardadas=%s',
            feed.identifier, fresh, saved, extra={'category': 'INDEXER'})

    # ------------------------------------------------------------
    # Lee páginas del listado hasta que la última fila no fijada ya es conocida. La
    # primera vez lee hasta reunir RECENT_LIMIT filas no fijadas. Devuelve las filas,
    # sin las fijadas más antiguas que todo lo leído. Depende de indexer.recent_page
    # y wait_turn. La usa poll.
    # ------------------------------------------------------------
    async def listing(self, feed, indexer, cookie, client):
        rows, regular = [], []
        for page in range(MAX_PAGES):
            await wait_turn()
            found, has_next = await indexer.recent_page(client, cookie, page)
            rows += found
            normal = [int(row['source_guid']) for row in found if not row['pinned']]
            regular += normal
            if not has_next or not found:
                break
            if normal and (min(normal) <= feed.highest_id if feed.highest_id is not None
                           else len(regular) >= RECENT_LIMIT):
                break
        else:
            logger.warning('Últimas subidas: demasiadas páginas desde la última consulta | indexador=%s',
                feed.identifier, extra={'category': 'INDEXER'})
        oldest = min(regular, default=0)
        return [row for row in rows if int(row['source_guid']) >= oldest]

    # ------------------------------------------------------------
    # Obtiene la ficha de una subida y la guarda en `upload.snapshot`. Aprovecha la
    # copia de la biblioteca si existe, y entonces la marca como guardada. Un fallo
    # suma un intento y se repite en otra consulta. Devuelve si queda algo que
    # comparar. Depende de ficha_guard y rehydrate_torrent. La usa poll.
    # ------------------------------------------------------------
    async def read(self, feed, upload, indexer, cookie, client):
        await wait_turn()
        async with ficha_guard(self.engine, upload.guid):
            item = dict(guid=upload.guid, source_guid=str(upload.source_id), original_title=upload.title, fansub=None)
            payload = cached = await database_call(indexer._cached_search_result, item)
            if payload is None:
                payload = await indexer.rehydrate_torrent(str(upload.source_id), cookie, upload.title, client=client)
            if not payload:
                await database_call(update_upload, self.engine, feed.identifier, upload.source_id,
                    attempts=upload.attempts + 1)
                return False
            upload.snapshot = stored_snapshot(payload)
            values = dict(snapshot=upload.snapshot, published_at=snapshot_datetime(upload.snapshot.get('published_at')),
                          title=upload.snapshot.get('original_title') or upload.title)
            if cached is not None:
                values['saved'] = True
            await database_call(update_upload, self.engine, feed.identifier, upload.source_id, **values)
            return cached is None

    # ------------------------------------------------------------
    # Compara una ficha leída con la biblioteca de Sonarr y, si la reconoce, la da de
    # alta y avisa al worker, que la identifica como cualquier otra. Si no, anota el
    # resultado. Devuelve si se guardó. Un catálogo ocupado se reintenta; los demás
    # errores de Sonarr/catálogo se propagan.
    # Depende de IdentityRunner.recognize y save_upload. La usa poll.
    # ------------------------------------------------------------
    async def match(self, feed, upload):
        data = upload.snapshot
        snapshot = SimpleNamespace(guid=upload.guid, title=data.get('original_title') or upload.title,
            fansub=data.get('fansub'), description=data.get('description') or '',
            files_json=data.get('file_entries_json'), forum_title=forum_original_title(
                data.get('tracker_metadata_json')), single_work=forum_single_work(data.get('tracker_metadata_json')))
        for attempt in range(BUSY_RETRIES):
            try:
                tvdb_id = await self.runner.recognize(snapshot)
                break
            except ValueError:
                tvdb_id = None
                break
            except CatalogError as error:
                if error.code != 'busy' or attempt == BUSY_RETRIES - 1:
                    raise
                await asyncio.sleep(BUSY_SECONDS)
        if tvdb_id is None:
            await database_call(update_upload, self.engine, feed.identifier, upload.source_id, saved=False)
            return False
        if not await database_call(save_upload, self.engine, feed, upload):
            return False
        self.changed('ficha nueva de la biblioteca')
        logger.info('Última subida guardada | guid=%s | tvdb=%s', upload.guid, tvdb_id, extra={'category': 'INDEXER'})
        return True

    # ------------------------------------------------------------
    # Lee una página del listado anterior a las últimas subidas, a petición de la WebUI.
    # Es una sola petición por indexador y la repite como mucho cada PAGE_SECONDS; las
    # fichas no se leen. Devuelve (filas, hay_siguiente). Cede el tracker a Sonarr. Un
    # tracker caído o una página no válida se propagan. La usa la API de últimas subidas.
    # ------------------------------------------------------------
    async def older(self, number):
        rows, more = [], False
        async with self.browsing, httpx.AsyncClient(follow_redirects=False, timeout=30.0) as client:
            now = time.monotonic()
            self.pages = {key: value for key, value in self.pages.items() if value[0] > now}
            for feed in await database_call(load_feeds, self.engine):
                key = (feed.identifier, number)
                if key not in self.pages:
                    with priority(WEBUI):
                        await wait_turn()
                        found = await indexer_manager.get_indexer(feed.identifier).recent_page(
                            client, decrypt_secret(feed.cookie), number)
                    self.pages[key] = (time.monotonic() + PAGE_SECONDS, *found)
                _, found, has_next = self.pages[key]
                rows += [dict(guid=row['guid'], title=row['original_title'], fansub=row['fansub'],
                              indexer=feed.identifier) for row in found]
                more = more or has_next
        return rows, more and number < MAX_PAGE

    # ------------------------------------------------------------
    # Ficha que no está en la biblioteca, para verla en la WebUI: la guardada con las
    # últimas subidas, la ya abierta antes o, si no hay ninguna, la lee del tracker.
    # Las leídas aquí quedan solo en memoria (MAX_VIEWED). Devuelve (indexador, snapshot)
    # o None si no existe. Depende de stored_upload, ficha_guard y rehydrate_torrent. La
    # usa la API de últimas subidas.
    # ------------------------------------------------------------
    async def view(self, guid):
        found = await database_call(stored_upload, self.engine, guid) or self.viewed.get(guid)
        if found:
            return found
        async with self.browsing:
            if guid in self.viewed:
                return self.viewed[guid]
            for feed in await database_call(load_feeds, self.engine):
                indexer = indexer_manager.get_indexer(feed.identifier)
                prefix, _, number = guid.partition('-')
                if prefix != indexer.GUID_PREFIX or not (number.isascii() and number.isdecimal()):
                    continue
                with priority(WEBUI):
                    await wait_turn()
                    async with ficha_guard(self.engine, guid):
                        payload = await indexer.rehydrate_torrent(number, decrypt_secret(feed.cookie), '')
                if payload:
                    self.viewed[guid] = (feed.identifier, stored_snapshot(payload))
                    while len(self.viewed) > MAX_VIEWED:
                        self.viewed.popitem(last=False)
                    return self.viewed[guid]
        return None
