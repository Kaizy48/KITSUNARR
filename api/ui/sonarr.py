"""Configuración Sonarr: persistencia, diagnóstico y registro explícito separados."""

from fastapi import APIRouter, Request
from services.health import record_test
from pydantic import BaseModel, SecretStr
from sqlmodel import Session, select

from core.app.catalog_io import catalog_session
from core.app.encrypt import decrypt_secret, encrypt_secret
from core.database.engine import engine
from core.database.models import SystemConfig, IndexerConfig
from core.app.background import wake_worker
from services.metadata.changes import reset_identity_for_configuration
from services.arr.manager import sync_indexer_to_arr, registration_error
from services.arr.sonarr_client import SonarrClient, SonarrError, normalize_sonarr_url, validate_api_key

router = APIRouter(prefix="/api/ui/system", tags=["UI Sonarr"])


class SonarrForm(BaseModel):
    url: str
    api_key: SecretStr


class InternalUrlForm(BaseModel):
    internal_url: str


# ------------------------------------------------------------
# Resuelve formulario contra configuración cargada, sin red ni escritura.
# La máscara solo reutiliza secreto si destino completo normalizado no cambia.
# Devuelve URL/clave en memoria; errores seguros, nunca reflejan credenciales.
# ------------------------------------------------------------
def resolve_credentials(data: SonarrForm, config: SystemConfig):
    if not data.url.strip():
        raise SonarrError("sonarr_url_missing")
    url = normalize_sonarr_url(data.url)
    key = data.api_key.get_secret_value()
    if key == "********":
        if not config.sonarr_url or url != normalize_sonarr_url(config.sonarr_url):
            raise SonarrError("configuration")
        key = decrypt_secret(config.sonarr_key) if config.sonarr_key else ""
    if not key or not key.strip():
        raise SonarrError("sonarr_key_missing")
    return url, validate_api_key(key)


# ------------------------------------------------------------
# Consulta status antes de diagnosticar/registrar: acredita destino Sonarr sin
# mutaciones ni DB abierta. Cierra cliente y distingue API ausente de un recurso
# de catálogo inexistente; propaga errores tipados sin cuerpo/URL/credenciales.
# ------------------------------------------------------------
async def probe_sonarr(url: str, key: str):
    try:
        async with SonarrClient(url, key) as client:
            return await client.get_status()
    except SonarrError as error:
        if error.code == "not_found":
            raise SonarrError("sonarr_endpoint") from None
        raise


# ------------------------------------------------------------
# Proyecta error tipado en respuesta UI sin URL, request, headers ni body remoto.
# No hace I/O; retry_after es orientativo, no programa reintentos.
# ------------------------------------------------------------
def error_payload(error: SonarrError):
    return {"success": False, "error": str(error), "code": error.code, "retry_after": error.retry_after}


# ------------------------------------------------------------
# Guarda solo URL/clave Sonarr cifrada en transacción corta; nunca conecta ni
# registra indexador. Máscara protegida por resolve_credentials; errores seguros.
# Devuelve tested=False para separar persistencia de conectividad. Un cambio
# real invalida la acreditación y reabre identidad automática dentro del
# guardado. Despierta al worker solo después del commit.
# ------------------------------------------------------------
@router.post("/sonarr")
async def save_sonarr(data: SonarrForm):
    try:
        with catalog_session(engine, write=True) as session:
            config = session.exec(select(SystemConfig)).first()
            if not config:
                raise SonarrError("configuration")
            url, key = resolve_credentials(data, config)
            changed = (config.sonarr_url, decrypt_secret(config.sonarr_key) if config.sonarr_key else None) != (url, key)
            if changed:
                reset_identity_for_configuration(session, connection_changed=True)
            config.sonarr_url, config.sonarr_key = url, encrypt_secret(key)
            session.add(config)
        if changed:
            wake_worker("conexión Sonarr modificada")
        return {"success": True, "tested": False, "url": url}
    except SonarrError as error:
        return error_payload(error)


# ------------------------------------------------------------
# Prueba los campos del formulario mediante GET system/status, sin guardarlos.
# Cierra Session antes de HTTP y cliente siempre; devuelve solo versión/código.
# No añade series/indexadores ni arranca sincronización de metadatos. Registra
# resultado efímero del formulario, sin atribuirlo a configuración guardada.
# ------------------------------------------------------------
@router.post("/sonarr/test")
async def test_sonarr(data: SonarrForm, request: Request = None):
    try:
        with Session(engine) as session:
            config = session.exec(select(SystemConfig)).first()
            if not config:
                raise SonarrError("configuration")
            url, key = resolve_credentials(data, config)
        status = await probe_sonarr(url, key)
        return record_test(request, 'sonarr', {"success": True, "version": status.version, "saved": False})
    except SonarrError as error:
        return record_test(request, 'sonarr', error_payload(error))


# ------------------------------------------------------------
# Registra Torznab únicamente por orden explícita usando configuración GUARDADA.
# Copia escalares y cierra Session antes de manager (único componente escritor
# remoto). Requiere URL interna explícita, no usa localhost de forma implícita.
# Exige tracker habilitado antes de red y distingue su ausencia local.
# Primero valida URL interna guardada y prueba GET de Sonarr; después el manager
# registra y devuelve códigos cerrados. No refleja texto/body remoto arbitrario.
# ------------------------------------------------------------
@router.post("/sonarr/register")
async def register_sonarr():
    try:
        with Session(engine) as session:
            config = session.exec(select(SystemConfig)).first()
            if not config:
                raise SonarrError("configuration")
            if not config.internal_url or not config.internal_url.strip():
                raise SonarrError("internal_url_missing")
            try:
                internal = normalize_sonarr_url(config.internal_url, strip_api_suffix=False)
            except SonarrError:
                raise SonarrError("internal_url_invalid") from None
            url, key = resolve_credentials(SonarrForm(url=config.sonarr_url or "", api_key="********"), config)
            public_key = validate_api_key(decrypt_secret(config.api_key))
            if session.exec(select(IndexerConfig.identifier).where(
                    IndexerConfig.is_enabled == True).limit(1)).first() is None:
                return {"success": False, "code": "tracker_missing", "error":
                    "No hay ningún indexador habilitado en KITSUNARR. Añade y prueba Union Fansub en Indexadores antes de registrarlo en Sonarr."}
        await probe_sonarr(url, key)
        result = await sync_indexer_to_arr("sonarr", url, key, internal, public_key)
        if not result.get("success"):
            return registration_error(result.get("code", "unavailable"))
        return {"success": True, "warning": "Revisa RSS y búsqueda automática en el indexador de Sonarr."}
    except SonarrError as error:
        return error_payload(error)


# ------------------------------------------------------------
# Guarda URL de acceso de Arr a Kitsunarr sin contacto remoto ni registro.
# Admite vacío para desconfigurar; valida destinos/subrutas como configuración
# administrativa. No modifica claves ni otras opciones; errores tipados seguros.
# ------------------------------------------------------------
@router.post("/internal-url")
async def save_internal_url(data: InternalUrlForm):
    try:
        value = normalize_sonarr_url(data.internal_url, strip_api_suffix=False) if data.internal_url else None
        with Session(engine) as session:
            config = session.exec(select(SystemConfig)).first()
            if not config:
                raise SonarrError("configuration")
            config.internal_url = value
            session.add(config)
            session.commit()
        return {"success": True}
    except SonarrError as error:
        return error_payload(error)
