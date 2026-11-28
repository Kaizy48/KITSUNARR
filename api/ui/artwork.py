import mimetypes
import asyncio
from pathlib import Path

from fastapi import APIRouter, Path as ApiPath, Request, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict
from typing import Literal

from core.app.logger import logger
from core.database.engine import engine
from services.artwork.resolver import read_mode, save_mode
from services.arr.sonarr_client import SonarrError
from services.metadata.catalog import CatalogError, database_call


router = APIRouter(prefix="/api/ui/artwork", tags=["UI Artwork"])
STATIC_ROOT = Path(__file__).resolve().parents[2] / "static"
ARTWORK_FALLBACK = STATIC_ROOT / "img" / "Kitsunarr-logo-512x512.png"
ARTWORK_RESPONSE_HEADERS = {
    "Cache-Control": "public, no-cache, max-age=0, must-revalidate",
    "X-Content-Type-Options": "nosniff",
}
ARTWORK_FALLBACK_RESPONSE_HEADERS = {
    "Cache-Control": "no-store, max-age=0",
    "X-Content-Type-Options": "nosniff",
}


class ArtworkSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mode: Literal['requests', 'cache', 'download']


# ------------------------------------------------------------
# Expone únicamente política de imágenes, sin secretos/config completa. Lectura
# SQL breve en thread; sin red ni writes. Autenticación por middleware WebUI.
# ------------------------------------------------------------
@router.get('/settings')
async def get_artwork_settings():
    return {'success': True, 'mode': await database_call(read_mode, engine)}


# ------------------------------------------------------------
# Guarda modo cerrado sin borrar archivos/alterar proveedores. Invalida memoria
# del lifespan tras commit; no hace peticiones externas. 409 si falta singleton;
# cancelación drena SQL y clear en finally evita reutilizar estado previo.
# ------------------------------------------------------------
@router.post('/settings')
async def set_artwork_settings(data: ArtworkSettings, request: Request):
    try:
        saved = await database_call(save_mode, engine, data.mode)
    finally:
        resolver = getattr(request.app.state, 'artwork_resolver', None)
        if resolver is not None:
            resolver.cache.clear()
    if not saved:
        raise HTTPException(409, 'Completa la configuración inicial de KITSUNARR.')
    logger.info('Política de imágenes actualizada | modo=%s', data.mode, extra={'category': 'ARTWORK'})
    return {'success': True, 'mode': data.mode}


# ------------------------------------------------------------
# Adapta resultado neutral a Response raster sin URL/clave; todos los fallbacks
# se resuelven en backend. Usa no-store para aplicar cambios de política/origen
# sin imágenes antiguas fijadas en navegador; RAM/disco del backend hacen caché.
# Fallback logo no se memoriza como éxito. No crea resolver fuera del lifespan.
# ------------------------------------------------------------
async def _serve_neutral(request, **target):
    resolver = getattr(request.app.state, 'artwork_resolver', None)
    result = await resolver.resolve(**target) if resolver else None
    if result is None:
        return _artwork_file_response(ARTWORK_FALLBACK, cacheable=False)
    image, provider, specific, mode = result
    return Response(image.content, media_type=image.media_type, headers={
        **ARTWORK_FALLBACK_RESPONSE_HEADERS,
        'X-Kitsunarr-Artwork-Source': provider,
        'X-Kitsunarr-Artwork-Scope': 'season' if specific else 'general',
        'X-Kitsunarr-Artwork-Mode': mode,
    })


# ------------------------------------------------------------
# Portada de torrent por GUID: resuelve identidad y temporada desde DB, nunca
# desde un ID/URL aportado por el navegador. Sin cambios en metadatos ni grab.
# ------------------------------------------------------------
@router.get('/torrent/{guid}/poster')
async def get_torrent_artwork(request: Request, guid: str = ApiPath(..., min_length=1, max_length=200)):
    return await _serve_neutral(request, guid=guid)


# ------------------------------------------------------------
# Sirve arte de una consulta temporal por TVDB ID. El catálogo resuelve la
# referencia validada sin aceptar URL del navegador ni guardar binarios.
# Ausencia, errores de integración o vencimiento devuelven el logo.
# ------------------------------------------------------------
@router.get('/preview/{tvdb_id}/poster')
async def get_preview_artwork(request: Request, tvdb_id: int = ApiPath(..., ge=1, le=2**31 - 1)):
    catalog = getattr(request.app.state, 'sonarr_catalog', None)
    image = None
    if catalog is not None:
        try:
            async with asyncio.timeout(15):
                image = await catalog.preview_poster(tvdb_id)
        except (CatalogError, SonarrError, TimeoutError):
            pass
    if image is None:
        return _artwork_file_response(ARTWORK_FALLBACK, cacheable=False)
    return Response(image.content, media_type=image.media_type, headers=ARTWORK_FALLBACK_RESPONSE_HEADERS)


# ------------------------------------------------------------
# Arte de maestro neutral por ID externo estable y temporada opcional. -1
# significa general, 0 especiales, años Int32 válidos. Sin lookup/autoalta;
# identidad no acreditada cae al logo, no al cliente legacy TheTVDB. No acepta
# referencias de proveedores futuros ni URLs arbitrarias.
# ------------------------------------------------------------
@router.get('/series/{tvdb_id}/{kind}')
async def get_series_artwork(request: Request, kind: Literal['poster', 'banner'],
                             tvdb_id: int = ApiPath(..., gt=0, le=2147483647),
                             season: int = Query(-1, ge=-1, le=2147483647)):
    return await _serve_neutral(request, tvdb_id=tvdb_id, kind=kind, season=season)


# ------------------------------------------------------------
# Sirve únicamente un fichero raster controlado por el backend, con MIME por
# extensión y cabeceras seguras. No acepta rutas remotas; FileResponse posee el
# cierre del archivo. El logo fallback no se memoriza como descarga exitosa.
# ------------------------------------------------------------
def _artwork_file_response(path: Path, *, cacheable: bool = True) -> FileResponse:
    media_type = mimetypes.guess_type(path.name)[0] or "image/jpeg"
    headers = ARTWORK_RESPONSE_HEADERS if cacheable else ARTWORK_FALLBACK_RESPONSE_HEADERS
    return FileResponse(path, media_type=media_type, headers=headers)

