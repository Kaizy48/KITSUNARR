"""Diagnóstico privado de capacidades, sin sondas de red automáticas."""

from fastapi import APIRouter, HTTPException, Request, Response
from services.metadata.catalog import CatalogError

router = APIRouter(prefix='/api/ui/system', tags=['UI health'])


# ------------------------------------------------------------
# Solicita una ronda al worker de lifespan, sin tareas por request ni espera de
# inferencia Ollama. Peticiones simultáneas se fusionan; el GET indica progreso.
# Autenticación privada global, respuesta sin secretos y no-store.
# ------------------------------------------------------------
@router.post('/health/check', status_code=202)
async def check_health(request: Request, response: Response):
    state = getattr(request.app.state, 'health_state', None)
    if state is None:
        raise HTTPException(503, 'Diagnóstico todavía no disponible.')
    if not state.checks_running:
        state.check_requested.set()
    response.headers['Cache-Control'] = 'no-store'
    return {'success': True, 'checks_running': True}


# ------------------------------------------------------------
# Lee snapshot local/caché y estado efímero del supervisor. No prueba servicios
# ni cambia configuración; auth global WebUI, no-store y error cerrado 503.
# ------------------------------------------------------------
@router.get('/health')
async def health(request: Request, response: Response, refresh: bool = False):
    state = getattr(request.app.state, 'health_state', None)
    if state is None:
        raise HTTPException(503, 'Diagnóstico todavía no disponible.')
    response.headers['Cache-Control'] = 'no-store'
    try:
        result = await state.read(force=refresh)
    except CatalogError:
        raise HTTPException(503, 'No se pudo leer el diagnóstico local.') from None
    tasks = getattr(request.app.state, 'catalog_tasks', None)
    result['catalog_tasks'] = tasks.status() if tasks else None
    return result
