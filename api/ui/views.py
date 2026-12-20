import os
from pathlib import Path
from fastapi import APIRouter, Request, Query
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlmodel import Session, select

from core.database.engine import engine
from core.database.models import (AIConfig, FEED_DEFAULT_HOURS, FEED_MAX_HOURS, FEED_MIN_HOURS, IndexerConfig,
                                  IndexerFeed, SystemConfig)
from core.app.encrypt import decrypt_secret
from core.app.web_assets import asset_version

router = APIRouter(tags=["UI Views"])

BASE_DIR = Path(__file__).resolve().parent.parent.parent
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")

templates = Jinja2Templates(directory=TEMPLATES_DIR)
templates.env.globals['asset_version'] = asset_version

# ------------------------------------------------------------
# Renderiza el asistente inicial para crear el administrador de Kitsunarr cuando
# todavía no existe una instalación protegida. Recibe Request y devuelve
# TemplateResponse de views/setup.html. Solo prepara HTML/contexto para el
# navegador; las acciones y lecturas de datos pertenecen a los endpoints de la
# vista.
# ------------------------------------------------------------
@router.get("/setup")
async def render_setup(request: Request):
    return templates.TemplateResponse(request=request, name="views/setup.html")

# ------------------------------------------------------------
# Renderiza la pantalla de acceso al panel de Kitsunarr. Recibe Request y
# devuelve TemplateResponse de views/login.html. Solo prepara HTML/contexto para
# el navegador; las acciones y lecturas de datos pertenecen a los endpoints de la
# vista.
# ------------------------------------------------------------
@router.get("/login")
async def render_login(request: Request):
    return templates.TemplateResponse(request=request, name="views/login.html")

# ------------------------------------------------------------
# Renderiza la vista principal de indexadores con las conexiones configuradas por
# el usuario. Recibe Request y devuelve TemplateResponse de views/indexers.html.
# Lee IndexerConfig y el intervalo de sus últimas subidas con Session y la cierra
# antes del render; no consulta trackers.
# ------------------------------------------------------------
@router.get("/")
@router.get("/indexers")
async def render_indexers(request: Request):
    with Session(engine) as session:
        indexers = session.exec(select(IndexerConfig)).all()
        intervals = dict(session.exec(select(IndexerFeed.identifier, IndexerFeed.interval_hours)).all())
    return templates.TemplateResponse(
        request=request,
        name="views/indexers.html",
        context={"indexers": indexers, "intervals": intervals, "min_hours": FEED_MIN_HOURS,
                 "max_hours": FEED_MAX_HOURS, "default_hours": FEED_DEFAULT_HOURS}
    )

# ------------------------------------------------------------
# Renderiza la caché local de torrents que Kitsunarr ha descubierto desde los
# trackers. Recibe Request y devuelve TemplateResponse de views/cache.html. Solo
# prepara HTML/contexto para el navegador; las acciones y lecturas de datos
# pertenecen a los endpoints de la vista.
# ------------------------------------------------------------
@router.get("/cache")
async def render_cache(request: Request):
    return templates.TemplateResponse(request=request, name="views/cache.html")

# ------------------------------------------------------------
# Renderiza la consola de eventos para revisar la actividad reciente del sistema.
# Recibe Request y devuelve TemplateResponse de views/events.html. Solo prepara
# HTML/contexto para el navegador; las acciones y lecturas de datos pertenecen a
# los endpoints de la vista.
# ------------------------------------------------------------
@router.get("/events")
async def render_events(request: Request):
    return templates.TemplateResponse(request=request, name="views/events.html")

# ------------------------------------------------------------
# Renderiza la ficha técnica detallada de un torrent de la caché. Recibe Request
# y devuelve TemplateResponse de views/tracker_torrent.html. Solo prepara
# HTML/contexto para el navegador; las acciones y lecturas de datos pertenecen a
# los endpoints de la vista.
# ------------------------------------------------------------
@router.get("/cache/torrent/{guid}")
async def render_torrent_detail(request: Request, guid: str):
    return templates.TemplateResponse(
        request=request,
        name="views/tracker_torrent.html",
        context={"guid": guid, "preview": False}
    )

# ------------------------------------------------------------
# Renderiza las últimas subidas del tracker. Recibe Request y devuelve
# TemplateResponse de views/recent.html; los datos los pide recent.js.
# ------------------------------------------------------------
@router.get("/recent")
async def render_recent(request: Request):
    return templates.TemplateResponse(request=request, name="views/recent.html")

# ------------------------------------------------------------
# Muestra una ficha que no está en la biblioteca con la misma página de ficha en modo
# vista previa: sin editar, borrar ni mandar al cliente. Recibe Request y guid y
# devuelve TemplateResponse; tracker_torrent.js pide los datos.
# ------------------------------------------------------------
@router.get("/recent/torrent/{guid}")
async def render_recent_detail(request: Request, guid: str):
    return templates.TemplateResponse(
        request=request,
        name="views/tracker_torrent.html",
        context={"guid": guid, "preview": True}
    )

# ------------------------------------------------------------
# Renderiza el editor manual de una ficha de torrent cacheada. Recibe Request y
# devuelve TemplateResponse de views/edit_torrent.html. Solo prepara
# HTML/contexto para el navegador; las acciones y lecturas de datos pertenecen a
# los endpoints de la vista.
# ------------------------------------------------------------
@router.get("/cache/edit/{guid}")
async def render_torrent_edit(request: Request, guid: str):
    return templates.TemplateResponse(
        request=request,
        name="views/edit_torrent.html",
        context={"guid": guid}
    )

# ------------------------------------------------------------
# Renderiza estantería, ficha guardada o vista previa de Sonarr como páginas.
# Solo HTML, las lecturas y acciones corresponden al modo de catalog_detail.js.
# Selecciona por ruta registrada, también tras un root_path de proxy, sin
# inspeccionar prefijos de URL externa ni leer/modificar datos del catálogo.
# ------------------------------------------------------------
@router.get("/cache/series/{tvdb_id}")
@router.get("/library/{tvdb_id}")
@router.get("/series_search/{tvdb_id}")
async def render_series_shelf(request: Request, tvdb_id: str):
    route = request.scope['route'].path
    return templates.TemplateResponse(
        request=request,
        name="views/series.html" if route == '/cache/series/{tvdb_id}' else "views/catalog_series.html",
        context={"tvdb_id": tvdb_id, "preview": route == '/series_search/{tvdb_id}'}
    )

# ------------------------------------------------------------
# Renderiza la búsqueda interactiva contra los trackers configurados. Recibe
# Request y devuelve TemplateResponse de views/search.html. Solo prepara
# HTML/contexto para el navegador; las acciones y lecturas de datos pertenecen a
# los endpoints de la vista.
# ------------------------------------------------------------
@router.get("/search")
async def render_search(request: Request):
    return templates.TemplateResponse(request=request, name="views/search.html")

# ------------------------------------------------------------
# Biblioteca neutral consultable sin red. El alias histórico redirige a la
# ruta canónica; no carga plantillas/scripts ni consulta API TVDB legacy.
# ------------------------------------------------------------
@router.get('/library')
@router.get("/tvdb_cache")
async def render_tvdb_cache(request: Request):
    if request.url.path == '/tvdb_cache':
        return RedirectResponse('/library', status_code=307)
    return templates.TemplateResponse(request=request, name='views/library.html', context={'remote_search': False})





# ------------------------------------------------------------
# Búsqueda explícita mediante Sonarr. Alias histórico conservado como redirect;
# cargar la página no llama proveedores ni añade series en Sonarr.
# ------------------------------------------------------------
@router.get('/series_search')
@router.get("/tvdb_search")
async def render_tvdb_search(request: Request):
    if request.url.path == '/tvdb_search':
        return RedirectResponse('/series_search', status_code=307)
    return templates.TemplateResponse(request=request, name='views/library.html', context={'remote_search': True})

# ------------------------------------------------------------
# Conserva enlaces antiguos al laboratorio retirado mediante redirect local.
# No carga su UI ni modifica datos/hash; el pairing API permanece compatible.
# ------------------------------------------------------------
@router.get("/torrent_lab")
async def render_torrent_lab(request: Request):
    return RedirectResponse('/cache', status_code=307)

# ------------------------------------------------------------
# Renderiza el laboratorio de IA con la configuración actual del proveedor
# ocultando credenciales sensibles. Recibe Request y devuelve TemplateResponse de
# views/ai_lab.html. Solo prepara HTML/contexto para el navegador; las acciones y
# lecturas de datos pertenecen a los endpoints de la vista.
# ------------------------------------------------------------
@router.get("/ai")
async def render_ai_lab(request: Request):
    with Session(engine) as session:
        ai_config = session.exec(select(AIConfig)).first()
    if ai_config and ai_config.api_key:
        ai_config.api_key = "********"
    return templates.TemplateResponse(
        request=request,
        name="views/ai_lab.html",
        context={"ai_config": ai_config}
    )

# ------------------------------------------------------------
# Renderiza la configuración general de Kitsunarr con claves
# sensibles enmascaradas y la API key propia disponible para copiar.
# Sin fila IA utiliza defaults desacoplados, sin escribir DB, para que los
# controles de cuotas siempre tengan enteros válidos en instalaciones nuevas.
# ------------------------------------------------------------
@router.get("/config")
async def render_config(request: Request):
    with Session(engine) as session:
        sys_config = session.exec(select(SystemConfig)).first()
        ai_config = session.exec(select(AIConfig)).first() or AIConfig()

    api_key_plain = ""
    if sys_config and sys_config.api_key:
        api_key_plain = decrypt_secret(sys_config.api_key)

    if sys_config:
        if sys_config.sonarr_key: sys_config.sonarr_key = "********"
        if sys_config.radarr_key: sys_config.radarr_key = "********"

    if ai_config and ai_config.api_key:
        ai_config.api_key = "********"

    return templates.TemplateResponse(
        request=request,
        name="views/config.html",
        context={
            "sys_config": sys_config,
            "ai_config": ai_config,
            "api_key": api_key_plain,
        }
    )
