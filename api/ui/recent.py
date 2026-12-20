"""Últimas subidas del tracker para la WebUI: listado, páginas anteriores, vista previa y alta."""

from urllib.parse import quote

from fastapi import APIRouter, Path, Request, Response
import httpx
from sqlmodel import select

from api.ui.torrents import _enrich_torrent_for_ui
from core.app.background import is_worker_paused, wake_worker
from core.app.catalog_io import catalog_session
from core.app.indexers.availability import TrackerUnavailable
from core.app.indexers.base import IndexerSearchError
from core.app.indexers.manager import indexer_manager
from core.app.logger import logger
from core.database.engine import engine
from core.database.models import RecentUpload, TorrentCache
from services.metadata.catalog import database_call
from services.metadata.ingestion import upsert_search_snapshot
from services.metadata.publication import sonarr_parser_title
from services.recent_uploads import MAX_PAGE, RECENT_LIMIT, feed_status, keep_upload

router = APIRouter(prefix='/api/ui/recent', tags=['UI recent uploads'])


# ------------------------------------------------------------
# Sesión sin base de datos: no encuentra filas y descarta lo que se añade. Permite usar el
# escritor de la biblioteca para construir una ficha sin guardarla. La usa _preview.
# ------------------------------------------------------------
class _NoDatabase:
    # Recibe modelo y clave como Session.get y devuelve None: ninguna fila existe.
    # Sin efectos. La llama upsert_search_snapshot desde _preview.
    def get(self, *args):
        return None

    # Recibe la fila que construye el escritor y la descarta; no devuelve nada.
    # La llama upsert_search_snapshot desde _preview.
    def add(self, row):
        pass

    # Recibe una sentencia de borrado o actualización y no la ejecuta: no hay filas.
    # La llama upsert_search_snapshot desde _preview.
    def execute(self, query):
        pass

    # Sin entradas ni salida: no hay cambios pendientes que enviar. La llama
    # upsert_search_snapshot desde _preview.
    def flush(self):
        pass


# ------------------------------------------------------------
# DTO de una ficha que no está en la biblioteca, con los mismos campos que las
# guardadas. No lee ni escribe en la base de datos. Recibe indexador, guid y ficha leída;
# `viewed` indica una ficha que solo está en memoria: su portada se pide por el proxy,
# porque la ruta por guid no la conoce. Depende de upsert_search_snapshot y
# _enrich_torrent_for_ui. La usan _card y recent_detail.
# ------------------------------------------------------------
def _preview(identifier, guid, snapshot, viewed=False):
    row, _, _ = upsert_search_snapshot(_NoDatabase(), dict(snapshot, guid=guid, scraped_from_tracker=True),
        identifier, indexer_manager.get_indexer(identifier).name, '')
    item = {**_enrich_torrent_for_ui(row), 'in_library': False}
    item['torznab_title'] = sonarr_parser_title(item['publication_title'],
        tracker_metadata=row.tracker_metadata_json, tags=item['tags'], has_tags_override=False)
    if viewed and row.poster_url:
        item['artwork_url'] = '/api/ui/poster?url=' + quote(row.poster_url, safe='')
    return item


# ------------------------------------------------------------
# Tarjeta de una fila del listado: la ficha de la biblioteca si existe, la vista previa
# si hay snapshot o, si aún no se ha leído, solo lo que da el listado. Recibe la sesión
# de lectura y los datos de la fila (`viewed` como en _preview). Depende de _preview y
# _enrich_torrent_for_ui. La usan _recent y _older.
# ------------------------------------------------------------
def _card(session, indexer, guid, title, fansub=None, snapshot=None, viewed=False):
    saved = session.get(TorrentCache, guid)
    if saved is not None:
        return {**_enrich_torrent_for_ui(saved), 'in_library': True}
    if snapshot:
        return _preview(indexer, guid, snapshot, viewed)
    return dict(guid=guid, indexer=indexer, original_title=title, fansub_name=fansub, tags=None,
                in_library=False, unread=True)


# ------------------------------------------------------------
# Estado de las consultas y las RECENT_LIMIT últimas fichas de cada indexador activo, de
# la más nueva a la más antigua. Solo SQL. La usa recent_uploads con database_call.
# ------------------------------------------------------------
def _recent():
    with catalog_session(engine) as session:
        feeds, rows = feed_status(session), []
        for feed in feeds:
            rows += session.exec(select(RecentUpload).where(RecentUpload.identifier == feed['identifier'])
                                 .order_by(RecentUpload.source_id.desc()).limit(RECENT_LIMIT)).all()
        return feeds, [_card(session, row.identifier, row.guid, row.title, snapshot=row.snapshot) for row in rows]


# ------------------------------------------------------------
# Tarjetas de una página anterior, sin las que ya salen entre las últimas. Recibe las
# filas y las fichas ya abiertas ({guid: (indexador, snapshot)}). Solo SQL. La usa
# older_uploads con database_call.
# ------------------------------------------------------------
def _older(rows, viewed):
    with catalog_session(engine) as session:
        latest = set()
        for identifier in {row['indexer'] for row in rows}:
            latest.update(session.exec(select(RecentUpload.guid).where(RecentUpload.identifier == identifier)
                                       .order_by(RecentUpload.source_id.desc()).limit(RECENT_LIMIT)).all())
        return [_card(session, row['indexer'], row['guid'], row['title'], row['fansub'],
                      viewed.get(row['guid'], (None, None))[1], viewed=True)
                for row in rows if row['guid'] not in latest]


# ------------------------------------------------------------
# Ejecuta una lectura del tracker pedida por la WebUI y traduce sus fallos a un mensaje.
# Recibe una corrutina; devuelve (resultado, error) con uno de los dos a None. Sin textos
# remotos en la respuesta. La usan older_uploads y _read.
# ------------------------------------------------------------
async def _tracker(call):
    try:
        return await call, None
    except TrackerUnavailable:
        return None, 'El tracker no responde (caída o mantenimiento). Inténtalo más tarde.'
    except (httpx.HTTPError, IndexerSearchError, ValueError) as error:
        logger.warning('Lectura de subidas fallida | motivo=%s', type(error).__name__, extra={'category': 'INDEXER'})
        return None, 'No se pudo leer el tracker. Comprueba el indexador e inténtalo de nuevo.'


# ------------------------------------------------------------
# Lee una ficha con el servicio de últimas subidas. Devuelve (indexador, snapshot) y
# mensaje de error; uno de los dos es None. La usan recent_detail y save_recent.
# ------------------------------------------------------------
async def _read(request, guid):
    found, error = await _tracker(request.app.state.recent_uploads.view(guid))
    return found, error or (None if found else 'No se encontró esa ficha en el tracker.')


# ------------------------------------------------------------
# GET de la WebUI: últimas subidas guardadas y estado de su consulta, sin ninguna
# petición al tracker. Devuelve {success, feeds, torrents} sin caché del navegador.
# Depende de _recent (feed_status y _card) por database_call. La usa recent.js.
# ------------------------------------------------------------
@router.get('')
async def recent_uploads(response: Response):
    response.headers['Cache-Control'] = 'no-store'
    feeds, torrents = await database_call(_recent)
    return {'success': True, 'feeds': feeds, 'torrents': torrents}


# ------------------------------------------------------------
# GET de una página anterior del listado (1 es la siguiente a las últimas subidas):
# una petición al tracker, solo cuando la WebUI la pide. Devuelve {success, torrents,
# more} o {success: False, error}. Las fichas sin leer salen con su título. Depende
# de RecentUploads.older (con _tracker) y _older. La usa recent.js con el botón
# «Cargar subidas anteriores».
# ------------------------------------------------------------
@router.get('/page/{number}')
async def older_uploads(request: Request, response: Response, number: int = Path(ge=1, le=MAX_PAGE)):
    response.headers['Cache-Control'] = 'no-store'
    found, error = await _tracker(request.app.state.recent_uploads.older(number))
    if error:
        return {'success': False, 'error': error}
    rows, more = found
    return {'success': True, 'torrents': await database_call(_older, rows, dict(request.app.state.recent_uploads.viewed)),
            'more': more}


# ------------------------------------------------------------
# GET de la ficha completa para la vista previa. Si ya está en la biblioteca devuelve
# solo `in_library` para que la página abra la ficha guardada; si no, la ficha
# proyectada o {success: False, error}. Puede leer el tracker una vez. Depende de
# _in_library, _read y _preview. La usa tracker_torrent.js en modo vista previa.
# ------------------------------------------------------------
@router.get('/torrent/{guid}')
async def recent_detail(request: Request, response: Response, guid: str = Path(min_length=1, max_length=200)):
    response.headers['Cache-Control'] = 'no-store'
    if await database_call(_in_library, guid):
        return {'success': True, 'in_library': True}
    found, error = await _read(request, guid)
    if error:
        return {'success': False, 'error': error}
    return {'success': True, 'in_library': False, 'torrent': _preview(
        found[0], guid, found[1], viewed=guid in request.app.state.recent_uploads.viewed)}


# ------------------------------------------------------------
# Indica si la ficha está en la biblioteca. Solo lectura; la usa recent_detail.
# ------------------------------------------------------------
def _in_library(guid):
    with catalog_session(engine) as session:
        return session.get(TorrentCache, guid) is not None


# ------------------------------------------------------------
# Añade a la biblioteca la ficha de una vista previa y avisa al worker para que la
# identifique. No descarga nada ni contacta con Sonarr. Depende de _read y keep_upload.
# ------------------------------------------------------------
@router.post('/torrent/{guid}/save')
async def save_recent(request: Request, guid: str = Path(min_length=1, max_length=200)):
    if is_worker_paused():
        return {'success': False, 'error': 'Hay una importación o mantenimiento en curso. Inténtalo al terminar.'}
    found, error = await _read(request, guid)
    if error:
        return {'success': False, 'error': error}
    await database_call(keep_upload, engine, found[0], guid, found[1])
    wake_worker('ficha guardada desde las últimas subidas')
    logger.info('Subida guardada por el usuario | guid=%s', guid, extra={'category': 'CACHE'})
    return {'success': True}
