import os
import asyncio
import functools
from contextlib import asynccontextmanager
import jwt
from fastapi.responses import RedirectResponse

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
from dotenv import load_dotenv
from sqlmodel import Session, select

from core.database.engine import engine, create_db_and_tables
from core.app.logger import logger
from core.database.models import SystemConfig
from core.app.encrypt import SECRETS_FILE, MASTER_KEY, decrypt_secret, session_matches
from core.app.background import worker_loop, configure_worker
from services.metadata.catalog import SonarrCatalog
from services.metadata.tasks import CatalogTasks
from services.metadata.search_jobs import SearchJobs
from services.metadata.identity_runner import IdentityRunner
from services.ai.runtime import IdentityAI
from services.artwork.resolver import ArtworkResolver

from api.torznab.torznab import complete_recent_series, router as torznab_router
from api.ui.router import router as ui_router
from api.ui.torrents import cancel_active_rehydrate_task

load_dotenv()

PORT = int(os.getenv("KITSUNARR_PORT", 4080))
HOST = os.getenv("KITSUNARR_HOST", "0.0.0.0")

# ------------------------------------------------------------
# Arranca Kitsunarr preparando DB/configuración y activando el worker. Recibe la
# app FastAPI y cede control durante su vida; conserva referencia fuerte a la task
# y al apagar la cancela/espera antes de drenar rehidratación y catálogo.
# Errores de arranque se propagan y CancelledError de shutdown se considera normal;
# depende de create_db_and_tables, worker_loop, cancel_active_rehydrate_task y
# los supervisores del catálogo. Crea catálogo/supervisor sin consultas al
# arrancar; cierra su cola y threads SQLite antes de descartar las referencias.
# Compone IA/runner compartidos por worker/rutas y drena operaciones manuales
# antes de descartar instancias. No arranca un worker TVDB paralelo. El servicio de arte posee
# caché/resolvedor sin tasks propias; requests se drenan por ASGI, RAM se libera
# al apagar y no se inicia descarga masiva al arrancar.
# SearchJobs posee búsquedas admitidas tras responder HTTP: al apagar se cierra
# primero, drenando escrituras antes de detener worker/catálogo. No persiste cola.
# ForumDiscovery posee una cola acotada y consumidor único: solo OtrosFansubs, con
# plazo/pacing/dedupe y evidencia local invalidable. Se cierra antes del worker.
# RecentUploads consulta las últimas subidas según su calendario guardado; usa el
# runner compartido, así que se cierra el primero.
# ------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("🗄️ Inicializando Base de Datos SQLite...")
    create_db_and_tables()
    
    if not os.path.exists(SECRETS_FILE):
        logger.info("🔑 Generando nueva llave maestra en 'secrets.xml'...")
    else:
        logger.info("🔑 Clave de cifrado maestra detectada y cargada exitosamente.")
    
    with Session(engine) as session:
        config = session.exec(select(SystemConfig)).first()
        if not config:
            logger.info("⚙️ Generando configuración inicial del sistema...")
            import secrets
            session.add(SystemConfig(api_key=secrets.token_hex(16)))
            session.commit()
            
        if not config or not config.admin_password_hash:
            logger.warning("⚠️ No hay usuario administrador. Entrando en modo 'Setup'.")
        else:
            logger.info(f"🛡️ Sistema securizado: Administrador '{config.admin_user}' verificado.")
            
    logger.info("🚀 Arrancando trabajadores de fondo (Workers)...")
    app.state.sonarr_catalog = SonarrCatalog(engine)
    app.state.catalog_tasks = CatalogTasks()
    app.state.search_jobs = SearchJobs()
    app.state.identity_ai = IdentityAI(engine)
    app.state.identity_runner = IdentityRunner(app.state.sonarr_catalog, ai=app.state.identity_ai)
    app.state.identity_tasks = CatalogTasks(capacity=1)
    app.state.artwork_resolver = ArtworkResolver(engine, os.getenv('KITSUNARR_DATA_DIR', 'data'))
    from services.health import HealthState
    app.state.health_state = HealthState(engine)
    from services.catalog_import import CatalogImportJobs
    from api.ui import torrents as torrent_routes
    app.state.catalog_imports = CatalogImportJobs(engine, app.state.identity_runner, torrent_routes)
    from services.connection_checks import run_checks
    health_task = asyncio.create_task(run_checks(engine, app.state.health_state, app.state.identity_ai), name='kitsunarr-connection-checks')
    configure_worker(app.state.identity_runner)
    from services.metadata.forum_discovery import ForumDiscovery
    from core.app.background import wake_worker, is_worker_paused
    app.state.forum_discovery = ForumDiscovery(engine, changed=wake_worker, paused=is_worker_paused)
    app.state.identity_runner.forum_jobs = app.state.forum_discovery
    app.state.forum_discovery.start()
    from services.recent_uploads import RecentUploads
    app.state.recent_uploads = RecentUploads(engine, app.state.identity_runner, changed=wake_worker,
        paused=is_worker_paused, complete=functools.partial(complete_recent_series, app, {}))
    app.state.recent_uploads.start()
    worker_task = asyncio.create_task(worker_loop(), name="kitsunarr-worker")
    logger.info("✅ Kitsunarr Core iniciado correctamente. Listo para recibir peticiones.")
    try:
        yield
    finally:
        logger.info("🛑 Deteniendo trabajadores de fondo de Kitsunarr...")
        try:
            try:
                await app.state.recent_uploads.close()
                await app.state.search_jobs.close()
            finally:
                await app.state.forum_discovery.close()
        finally:
            app.state.recent_uploads = None
            app.state.search_jobs = None
            app.state.forum_discovery = None
            await app.state.catalog_imports.close()
            app.state.catalog_imports = None
            health_task.cancel()
            try:
                await health_task
            except asyncio.CancelledError:
                pass
            app.state.health_state = None
            try:
                worker_task.cancel()
                try:
                    await worker_task
                except asyncio.CancelledError:
                    pass
                cancelled_rehydrate = await cancel_active_rehydrate_task()
            finally:
                try:
                    try:
                        await app.state.identity_tasks.close()
                    finally:
                        await app.state.catalog_tasks.close()
                finally:
                    configure_worker(None)
                    app.state.identity_ai = None
                    app.state.identity_runner = None
                    app.state.identity_tasks = None
                    app.state.sonarr_catalog = None
                    app.state.catalog_tasks = None
                    app.state.artwork_resolver.cache.clear()
                    app.state.artwork_resolver = None
            logger.info(
                "✅ Trabajadores detenidos | rehidratacion_cancelada=%s",
                "sí" if cancelled_rehydrate else "no",
                extra={"category": "SYSTEM"},
            )

app = FastAPI(title="Kitsunarr Multi-Indexer", lifespan=lifespan)
app.add_middleware(ProxyHeadersMiddleware, trusted_hosts="*")
app.mount("/static", StaticFiles(directory="static"), name="static")

# ------------------------------------------------------------
# Recibe Request y call_next; devuelve la respuesta del handler o redirect/401
# según configuración y credenciales. Consulta SystemConfig y valida JWT o API
# key según la ruta; una sesión solo vale si su token es del administrador
# actual (session_matches). Setup, login y estáticos son públicos. Las operaciones de
# administración, incluido el reinicio, requieren sesión. Propaga errores del
# handler al tratamiento global y depende de decrypt_secret, MASTER_KEY y PyJWT.
# ------------------------------------------------------------
@app.middleware("http")
async def security_middleware(request: Request, call_next):
    path = request.url.path

    # ------------------------------------------------------------
    # Comprueba una API key recibida contra la clave guardada por
    # Kitsunarr, tanto si esta cifrada como si procede de versiones
    # antiguas en texto plano.
    # ------------------------------------------------------------
    def _api_key_matches(stored_key: str, provided_key: str) -> bool:
        if not stored_key or not provided_key:
            return False
        return provided_key == stored_key or provided_key == decrypt_secret(stored_key)
    
    public_paths = ["/login", "/setup", "/api/ui/auth/login", "/api/ui/auth/setup"]
    if path.startswith("/static") or path in public_paths:
        return await call_next(request)
        
    if path == "/api":
        provided_apikey = request.query_params.get("apikey", "")
        with Session(engine) as session:
            config = session.exec(select(SystemConfig)).first()
            if not config or not _api_key_matches(config.api_key, provided_apikey):
                logger.warning(f"❌ Acceso denegado a {path} (API Key inválida)")
                return Response(content="<?xml version='1.0' encoding='UTF-8'?><error code='100' description='Invalid API Key'/>", media_type="application/xml", status_code=401)
        return await call_next(request)

    if path.startswith("/api/download"):
        provided_apikey = request.query_params.get("apikey", "")
        token = request.cookies.get("kitsunarr_session")

        with Session(engine) as session:
            config = session.exec(select(SystemConfig)).first()
        has_valid_api_key = bool(config and _api_key_matches(config.api_key, provided_apikey))

        has_valid_session = False
        if token:
            try:
                has_valid_session = session_matches(jwt.decode(token, MASTER_KEY, algorithms=["HS256"]), config)
            except Exception:
                has_valid_session = False

        if not has_valid_session and not has_valid_api_key:
            logger.warning(f"❌ Acceso denegado a {path} (sin sesión válida ni API Key válida)")
            return JSONResponse(status_code=401, content={"success": False, "detail": "Acceso denegado"})

        return await call_next(request)

    with Session(engine) as session:
        config = session.exec(select(SystemConfig)).first()
        admin_exists = bool(config and config.admin_password_hash)

    token = request.cookies.get("kitsunarr_session")
    is_authenticated = False
    
    if token:
        try:
            is_authenticated = session_matches(jwt.decode(token, MASTER_KEY, algorithms=["HS256"]), config)
        except Exception:
            pass
            
    if not is_authenticated:
        if not admin_exists:
            if path.startswith("/api/ui"):
                return JSONResponse(status_code=401, content={"success": False, "redirect": "/setup"})
            return RedirectResponse(url="/setup")
        else:
            if path.startswith("/api/ui"):
                return JSONResponse(status_code=401, content={"success": False, "redirect": "/login"})
            return RedirectResponse(url="/login")
            
    return await call_next(request)

# ------------------------------------------------------------
# Captura errores no controlados. Recibe request/excepción y devuelve JSON 500
# genérico; registra método, ruta y tipo junto a una traza saneada centralmente,
# sin devolver detalles internos al navegador. No altera DB y depende del logger
# estructurado y JSONResponse.
# ------------------------------------------------------------
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error(
        "❌ Error no controlado | method=%s | path=%s | motivo=%s",
        request.method,
        request.url.path,
        type(exc).__name__,
        exc_info=True,
        extra={"category": "SYSTEM"},
    )
    return JSONResponse(
        status_code=500,
        content={"success": False, "error": "Error interno del servidor."}
    )

app.include_router(torznab_router)

app.include_router(ui_router)

if __name__ == "__main__":
    uvicorn.run(
        "main:app", 
        host=HOST, 
        port=PORT, 
        reload=True,
        access_log=False,
        proxy_headers=True,
        forwarded_allow_ips="*"
    )
