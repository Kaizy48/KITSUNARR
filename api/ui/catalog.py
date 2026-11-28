"""API privada del catálogo Sonarr y biblioteca neutral WebUI."""

from typing import Annotated
from contextlib import ExitStack

from fastapi import APIRouter, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from services.arr.sonarr_client import SonarrError
from services.metadata.catalog import CatalogError, database_call
from services.metadata.search_jobs import SearchBusy
from services.metadata.catalog_store import browse_catalog
from services.metadata.catalog_store import credentials
from core.app.catalog_io import catalog_session
from services.arr.series_add import SeriesAddClient, AddSeriesForm
import asyncio

router = APIRouter(prefix="/api/ui/catalog/sonarr", tags=["Sonarr catalog"])
TVDBId = Annotated[int, Path(ge=1, le=2**31 - 1)]
ExternalId = Annotated[StrictInt, Field(ge=1, le=2**31 - 1)]


class SaveSeriesForm(BaseModel):
    model_config = ConfigDict(extra='forbid')
    local_only: StrictBool = False


class SeriesSelection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    tvdb_ids: list[ExternalId] = Field(min_length=1, max_length=48)


class ConfirmSeriesDeletion(SeriesSelection):
    revision: str = Field(pattern=r'^[a-f0-9]{64}$')


# ------------------------------------------------------------
# Copia únicamente credenciales en sesión corta para alta explícita; no HTTP
# con SQLite abierta ni serialización de secretos en respuestas/logs.
# ------------------------------------------------------------
def add_credentials(engine):
    with catalog_session(engine) as session:
        return credentials(session)


# ------------------------------------------------------------
# Opciones vivas privadas (carpetas/perfiles), solo lectura. Deadline global,
# cliente cerrado y errores seguros; no persiste ni sondea desde health.
# ------------------------------------------------------------
@router.get('/add-options')
async def add_options(request: Request, response: Response):
    catalog, tasks = runtime(request)
    # ------------------------------------------------------------
    # Lee credenciales con add_credentials y obtiene carpetas/perfiles mediante
    # SeriesAddClient en contexto async. Devuelve opciones sin secretos; cierra
    # el cliente incluso si la API falla y deja a execute traducir el error.
    # ------------------------------------------------------------
    async def operation():
        auth = await database_call(add_credentials, catalog.engine)
        async with SeriesAddClient(*auth) as client:
            return {'success': True, **await client.options()}
    return await execute(tasks, ('add-options',), operation, response)


# ------------------------------------------------------------
# Alta solicitada desde diálogo, no desde búsquedas/worker. Supervisor serializa
# y conserva ejecución si el navegador se desconecta. Un único POST remoto,
# nunca reintento de escritura. Refresh local separado: fallo no niega el alta.
# ------------------------------------------------------------
@router.post('/series/{tvdb_id}/add')
async def add_series(tvdb_id: TVDBId, data: AddSeriesForm, request: Request, response: Response):
    catalog, tasks = runtime(request)
    # ------------------------------------------------------------
    # Añade la serie con los parámetros validados y un plazo de120s, cerrando
    # SeriesAddClient. Después intenta actualizar catálogo/episodios; un fallo de
    # refresh no niega un alta ya completada. Timeout se convierte en
    # SonarrError.
    # ------------------------------------------------------------
    async def operation():
        auth = await database_call(add_credentials, catalog.engine)
        try:
            async with asyncio.timeout(120):
                async with SeriesAddClient(*auth) as client:
                    result = await client.add(tvdb_id, data)
        except TimeoutError:
            raise SonarrError('timeout') from None
        result['catalog_refreshed'] = False
        try:
            refreshed = await catalog.resolve(tvdb_id, force=True, episodes=True, library_only=True)
            result['catalog_refreshed'] = bool(refreshed.get('success'))
        except (SonarrError, CatalogError):
            pass
        return result
    return await execute(tasks, ('add-series', tvdb_id, data.model_dump_json()), operation, response)


# ------------------------------------------------------------
# Biblioteca filtrada/paginada, únicamente SQLite, incluso sin Sonarr. DTO sin
# URLs ni secretos; no-store y límites validados antes de enviar SQL al thread.
# ------------------------------------------------------------
@router.get('/browse')
async def browse(request: Request, response: Response, q: str = Query('', max_length=200),
                 offset: int = Query(0, ge=0), limit: int = Query(48, ge=1, le=200)):
    catalog, _ = runtime(request)
    response.headers['Cache-Control'] = 'no-store'
    try:
        return await database_call(browse_catalog, catalog.engine, q, offset, limit)
    except CatalogError:
        raise HTTPException(503, 'No se pudo leer la biblioteca local.') from None


# ------------------------------------------------------------
# Obtiene servicio/supervisor propiedad del lifespan. No crea singletons ocultos
# ni abre DB/red; 503 explícito si la app no terminó inicialización.
# ------------------------------------------------------------
def runtime(request):
    catalog = getattr(request.app.state, "sonarr_catalog", None)
    tasks = getattr(request.app.state, "catalog_tasks", None)
    if catalog is None or tasks is None:
        raise HTTPException(503, "El catálogo todavía no está disponible.")
    return catalog, tasks


# ------------------------------------------------------------
# Ejecuta operación identificada mediante cola acotada; errores locales seguros
# y 409/Retry-After para saturación/cambio. No expone excepciones remotas/SQL.
# Desconexión HTTP no cancela el job compartido; lifespan sí lo drena al apagar.
# ------------------------------------------------------------
async def execute(tasks, key, factory, response):
    response.headers["Cache-Control"] = "no-store"
    try:
        return await tasks.run(key, factory)
    except (CatalogError, SonarrError) as error:
        response.status_code = 409 if isinstance(error, CatalogError) else 502
        if error.code == "busy":
            response.headers["Retry-After"] = "5"
        return {"success": False, "code": error.code, "error": str(error)}


# ------------------------------------------------------------
# Lista copia local paginada sin contactar Sonarr; incluye procedencia/frescura
# histórica, nunca credenciales. Query valida límites y middleware exige sesión.
# ------------------------------------------------------------
@router.get("/series")
async def list_series(request: Request, response: Response, offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=200)):
    catalog, _ = runtime(request)
    response.headers["Cache-Control"] = "no-store"
    return {"success": True, "series": await catalog.read(offset=offset, limit=limit)}


# ------------------------------------------------------------
# Lee ficha y episodios locales por TVDB ID externo; no induce red ni autoalta.
# Ausente da 404, presente conserva timestamps aunque Sonarr esté fuera de línea.
# ------------------------------------------------------------
@router.get("/series/{tvdb_id}")
async def read_series(tvdb_id: TVDBId, request: Request, response: Response, episodes: bool = False):
    catalog, _ = runtime(request)
    response.headers["Cache-Control"] = "no-store"
    result = await catalog.read(tvdb_id, episodes=episodes)
    if result is None:
        raise HTTPException(404, "La ficha no está en el catálogo local.")
    return {"success": True, "series": result}


# ------------------------------------------------------------
# Actualiza maestros existentes desde el índice, sin episodios ni altas nuevas.
# Deduplica peticiones, respeta TTL salvo force y no escribe en Sonarr.
# ------------------------------------------------------------
@router.post("/library/sync")
async def sync_library(request: Request, response: Response, force: bool = False):
    catalog, tasks = runtime(request)
    # ------------------------------------------------------------
    # Ejecuta catalog.sync_library con el force capturado tras obtener admisión
    # del supervisor. Devuelve su informe y deja sus errores a execute; no
    # conserva sesión SQL ni crea una tarea fuera del dueño.
    # ------------------------------------------------------------
    async def operation():
        return await catalog.sync_library(force=force)
    return await execute(tasks, ("library", force), operation, response)


# ------------------------------------------------------------
# Previsualiza TVDB ID y episodios al vuelo; no escribe en SQLite/Sonarr.
# La portada temporal queda disponible para el proxy bajo el mismo destino.
# ------------------------------------------------------------
@router.get("/preview/{tvdb_id}")
async def preview_series(tvdb_id: TVDBId, request: Request, response: Response, episodes: bool = True):
    catalog, tasks = runtime(request)
    # ------------------------------------------------------------
    # Consulta el ID y el ámbito solicitado, bajo el supervisor de lecturas.
    # Devuelve un DTO temporal; execute traduce errores seguros.
    # ------------------------------------------------------------
    async def operation():
        return await catalog.preview(tvdb_id, episodes=episodes)
    return await execute(tasks, ("preview", tvdb_id, episodes), operation, response)


# ------------------------------------------------------------
# Guarda explícitamente un maestro desde el buscador. Si falta en Sonarr,
# el caller debe confirmar el guardado local antes de usar lookup. No hace alta remota.
# ------------------------------------------------------------
@router.post("/series/{tvdb_id}/save")
async def save_series(tvdb_id: TVDBId, data: SaveSeriesForm, request: Request, response: Response):
    catalog, tasks = runtime(request)
    # Guarda el ID capturado con el modo confirmado y las guardas de resolve.
    # No devuelve resultados de otro destino ni escribe en Sonarr.
    async def operation():
        return await catalog.resolve(tvdb_id, force=True, episodes=True, library_only=not data.local_only)
    return await execute(tasks, ("save", tvdb_id, data.local_only), operation, response)


# ------------------------------------------------------------
# Refresh requiere maestro existente; force=true mantiene refresco manual,
# force=false permite abrir ficha usando TTL M4 sin repetir HTTP por visita.
# Staging de episodios opcional, sin recrear borrados ni modificar torrents.
# ------------------------------------------------------------
@router.post("/series/{tvdb_id}/refresh")
async def refresh_series(tvdb_id: TVDBId, request: Request, response: Response, episodes: bool = True, force: bool = True):
    catalog, tasks = runtime(request)
    # ------------------------------------------------------------
    # Refresca el ID existente mediante catalog.resolve con force/episodes
    # capturados y require_existing. Devuelve el resultado del catálogo; no
    # recrea una ficha borrada y execute conserva propiedad y errores.
    # ------------------------------------------------------------
    async def operation():
        return await catalog.resolve(tvdb_id, force=force, episodes=episodes, require_existing=True)
    return await execute(tasks, ("refresh", tvdb_id, episodes, force), operation, response)


# ------------------------------------------------------------
# Devuelve nombres y recuentos de la selección para el diálogo de borrado.
# La huella debe volver con la confirmación; esta lectura no borra ni hace red.
# ------------------------------------------------------------
@router.post("/series/delete-preview")
async def series_delete_preview(data: SeriesSelection, request: Request, response: Response):
    catalog, tasks = runtime(request)
    ids = tuple(sorted(set(data.tvdb_ids)))
    # Lee el conjunto normalizado una vez, sin contacto con servicios.
    async def operation():
        return await catalog.delete(ids)
    return await execute(tasks, ("delete-preview", ids), operation, response)


# ------------------------------------------------------------
# Borra todos los vínculos y maestros confirmados en SQLite. Admisión protege
# productores de búsqueda, foro e importación. El catálogo revalida el impacto bajo
# transacción antes de escribir. No acepta un borrado parcial ni llama a Sonarr.
# ------------------------------------------------------------
@router.post("/series/delete")
async def delete_series(data: ConfirmSeriesDeletion, request: Request, response: Response):
    from api.ui.catalog_io import _operation_slot
    catalog, tasks = runtime(request)
    ids = tuple(sorted(set(data.tvdb_ids)))
    # Retiene los slots hasta commit/rollback para impedir reinserciones de
    # productores previos. Devuelve acuse o error tipado en el supervisor.
    async def operation():
        search = getattr(request.app.state, 'search_jobs', None)
        imports = getattr(request.app.state, 'catalog_imports', None)
        forum = getattr(request.app.state, 'forum_discovery', None)
        try:
            async with _operation_slot():
                if imports and imports.task and not imports.task.done():
                    raise CatalogError('busy')
                with ExitStack() as slots:
                    for producer in (search, forum):
                        if producer is not None:
                            slots.enter_context(producer.deletion_slot())
                    return await catalog.delete(ids, revision=data.revision)
        except SearchBusy:
            raise CatalogError('busy') from None
        except HTTPException as error:
            if error.status_code == 409:
                raise CatalogError('busy') from None
            raise
    return await execute(tasks, ("delete", ids, data.revision), operation, response)


# ------------------------------------------------------------
# Contadores del supervisor para diagnóstico privado, sin historial ni cuerpos.
# No consulta servicios ni DB; no confunde cola vacía con salud de Sonarr.
# ------------------------------------------------------------
@router.get("/tasks")
async def task_status(request: Request, response: Response):
    _, tasks = runtime(request)
    response.headers["Cache-Control"] = "no-store"
    return tasks.status()
