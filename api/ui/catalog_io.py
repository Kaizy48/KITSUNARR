"""Rutas autenticadas de intercambio del catálogo, independientes del tracker."""

import asyncio
from contextlib import asynccontextmanager

from fastapi import APIRouter, HTTPException, Request, Response
from sqlalchemy.exc import SQLAlchemyError

from core.app.catalog_format import CatalogFormatError, MAX_BYTES
from core.app.catalog_io import export_catalog, import_catalog, prepare_import
from core.database.engine import engine
from services.metadata.catalog import CatalogError, database_call
from services.arr.sonarr_client import SonarrError

router = APIRouter(prefix="/api/ui/catalog", tags=["Catalog portability"])
_operation_lock = asyncio.Lock()


# ------------------------------------------------------------
# Reserva un slot para lectura del upload y operación; rechaza concurrencia
# con 409, sin acumular cuerpos en memoria. Libera siempre al salir del caller.
# No hace I/O; depende del lock del proceso, no sustituye el lock SQLite.
# ------------------------------------------------------------
@asynccontextmanager
async def _operation_slot():
    if _operation_lock.locked():
        raise HTTPException(409, "Ya hay una operación de catálogo en curso.")
    async with _operation_lock:
        yield


# ------------------------------------------------------------
# Ejecuta función SQLite en thread sin bloquear el loop. El caller mantiene
# el slot hasta terminar. Ante cancelación espera cierre/commit/rollback
# del thread antes de liberar slot. Errores tipados se traducen sin texto SQL,
# rutas ni contenido importado. No contacta servicios ni programa rehidratación.
# ------------------------------------------------------------
async def _run_operation(function, *args):
    task = asyncio.create_task(asyncio.to_thread(function, engine, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                pass
        if not task.cancelled():
            task.exception()
        raise
    except CatalogFormatError as error:
        raise HTTPException(400, str(error)) from None
    except SQLAlchemyError:
        raise HTTPException(409, "No se pudo completar la operación; no se aplicó una importación parcial.") from None


# ------------------------------------------------------------
# Exporta catálogo limitado en un attachment JSON privado. Sin entrada; lee DB
# mediante _run_operation y devuelve Response sin cachear. No exporta secretos,
# configuración ni telemetría. Errores se traducen en el helper de operación.
# ------------------------------------------------------------
@router.get("/export")
async def download_catalog():
    async with _operation_slot():
        payload = await _run_operation(export_catalog)
    return Response(payload, media_type="application/json", headers={
        "Content-Disposition": 'attachment; filename="kitsunarr-torrent-catalog-v2.json"',
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    })


# ------------------------------------------------------------
# Lee JSON crudo de Request por chunks con límite 16 MiB/30 s antes del parser;
# no usa multipart ni el nombre del archivo. Valida/importa mediante helper y
# reserva un job supervisado con restauración/rehydrate/checker obligatorios.
# HTTP202 confirma aceptación, NO finalización. 415/413/408 ante upload inválido;
# 409 ocupado,503 runtime ausente,400 configuración. No conserva el archivo.
# ------------------------------------------------------------
@router.post("/import")
async def upload_catalog(request: Request, response: Response):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "Envíe el archivo como application/json.")
    length = request.headers.get("content-length")
    if length is not None and (len(length) > 20 or not length.isascii() or not length.isdigit() or int(length) > MAX_BYTES):
        raise HTTPException(413, "El archivo supera 16 MiB o su longitud es inválida.")
    async with _operation_slot():
        payload = bytearray()
        try:
            async with asyncio.timeout(30):
                async for chunk in request.stream():
                    if len(payload) + len(chunk) > MAX_BYTES:
                        raise HTTPException(413, "El archivo supera 16 MiB.")
                    payload.extend(chunk)
        except TimeoutError:
            raise HTTPException(408, "Tiempo de subida agotado.") from None
        try:
            await database_call(prepare_import, bytes(payload))
            jobs = getattr(request.app.state, 'catalog_imports', None)
            if jobs is None:
                raise HTTPException(503, 'El servicio de importación no está disponible.')
            result = await jobs.start(bytes(payload))
        except CatalogFormatError as error:
            raise HTTPException(400, str(error)) from None
        except CatalogError:
            raise HTTPException(409, 'Hay otra importación, rehidratación u operación de catálogo activa.') from None
        except SonarrError as error:
            raise HTTPException(400, str(error)) from None
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
    response.headers["Cache-Control"] = "no-store"
    response.status_code = 202
    return {"success": True, 'job': result}


# ------------------------------------------------------------
# Snapshot acotado del único job, sin payload/secretos; permite reenganchar el
# diálogo tras recargar. Lectura autenticada sin provocar trabajo externo.
# ------------------------------------------------------------
@router.get('/import/status')
async def import_status(request: Request, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    jobs = getattr(request.app.state, 'catalog_imports', None)
    return {'success': True, 'job': await jobs.read() if jobs is not None else None}
