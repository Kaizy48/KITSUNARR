import os
import signal
import time
from fastapi import APIRouter, BackgroundTasks, Request
from services.health import record_test
from pydantic import BaseModel
from sqlmodel import Session, select
from typing import Optional

from core.app.catalog_io import catalog_session
from core.database.engine import engine
from core.database.models import SystemConfig, AIConfig
from core.app.encrypt import encrypt_secret, decrypt_secret
from core.app.logger import logger
from core.app.background import wake_worker
from services.arr.manager import sync_indexer_to_arr
from api.ui.sonarr import SonarrForm, resolve_credentials, error_payload
from services.arr.sonarr_client import SonarrError, normalize_sonarr_url, validate_api_key
from services.metadata.catalog import database_call
from services.metadata.changes import reset_identity_for_configuration, retry_configuration

router = APIRouter(prefix="/api/ui/system", tags=["UI System"])


# ------------------------------------------------------------
# Datos generales del sistema que se guardan desde Configuración:
# URLs internas, claves Arr, TheTVDB y credenciales qBittorrent.
# ------------------------------------------------------------
class SystemConfigForm(BaseModel):
    internal_url: Optional[str] = None
    sonarr_url: Optional[str] = None
    sonarr_key: Optional[str] = None
    radarr_url: Optional[str] = None
    radarr_key: Optional[str] = None
    qbittorrent_url: Optional[str] = None
    qbittorrent_user: Optional[str] = None
    qbittorrent_password: Optional[str] = None

# ------------------------------------------------------------
# Guarda configuración general y cifra claves, sin HTTP. Para Sonarr verifica
# destino antes de reutilizar una máscara mediante resolve_credentials; un
# cambio de host/subruta requiere clave explícita. No persiste nada si falla.
# Un cambio Sonarr invalida acreditación e identidad automática en la misma
# transacción. Tras confirmarla, despierta al worker.
# ------------------------------------------------------------
@router.post("/config")
async def save_system_config(data: SystemConfigForm):
    with catalog_session(engine, write=True) as session:
        config = session.exec(select(SystemConfig)).first()
        if not config:
            return {"success": False, "error": "Configuración maestra no encontrada."}

        try:
            sonarr_credentials = resolve_credentials(
                SonarrForm(url=data.sonarr_url, api_key=data.sonarr_key or "********"), config
            ) if data.sonarr_url else None
        except SonarrError as error:
            return error_payload(error)

        previous_sonarr = (config.sonarr_url, decrypt_secret(config.sonarr_key) if config.sonarr_key else None)
        sonarr_changed = previous_sonarr != (sonarr_credentials or (None, None))
        if sonarr_changed:
            reset_identity_for_configuration(session, connection_changed=True)
        config.internal_url = data.internal_url

        config.sonarr_url = sonarr_credentials[0] if sonarr_credentials else None
        config.sonarr_key = encrypt_secret(sonarr_credentials[1]) if sonarr_credentials else None

        config.radarr_url = data.radarr_url
        if data.radarr_key and data.radarr_key.strip() != "********":
            config.radarr_key = encrypt_secret(data.radarr_key.strip())

        config.qbittorrent_url = data.qbittorrent_url
        config.qbittorrent_user = data.qbittorrent_user
        if data.qbittorrent_password and data.qbittorrent_password.strip() != "":
            config.qbittorrent_password = encrypt_secret(data.qbittorrent_password.strip())

        session.add(config)
    if sonarr_changed:
        wake_worker("conexión Sonarr modificada")
    return {"success": True}

# ------------------------------------------------------------
# Sin payload: genera clave local, la cifra y confirma en SystemConfig; después
# intenta sincronizar el indexador en Arr configurados. Devuelve clave nueva y
# acuses por servicio, o false si no hay configuración. Depende de
# encrypt_secret/sync_indexer_to_arr; no revierte la clave ya guardada si falla
# sincronización y la Session actual abarca HTTP.
# ------------------------------------------------------------
@router.post("/apikey/regenerate")
async def regenerate_api_key():
    import secrets
    with Session(engine) as session:
        config = session.exec(select(SystemConfig)).first()
        if not config:
            return {"success": False}

        new_key = secrets.token_hex(16)
        config.api_key = encrypt_secret(new_key)
        session.add(config)
        session.commit()

        s_synced, r_synced = False, False
        if config.sonarr_url and config.sonarr_key:
            res = await sync_indexer_to_arr("sonarr", config.sonarr_url, decrypt_secret(config.sonarr_key), config.internal_url or "http://localhost:4080", new_key)
            s_synced = res.get("success", False)
        if config.radarr_url and config.radarr_key:
            res = await sync_indexer_to_arr("radarr", config.radarr_url, decrypt_secret(config.radarr_key), config.internal_url or "http://localhost:4080", new_key)
            r_synced = res.get("success", False)

        return {"success": True, "api_key": new_key, "sonarr_synced": s_synced, "radarr_synced": r_synced}

# ------------------------------------------------------------
# Callback síncrono sin entradas. Espera 1,5 s y envía SIGTERM al propio servidor
# para que Uvicorn ejecute el cierre del lifespan. El supervisor del despliegue
# se encarga del arranque posterior. Solo lo programa restart_system.
# ------------------------------------------------------------
def force_restart():
    time.sleep(1.5)
    os.kill(os.getpid(), signal.SIGTERM)

# ------------------------------------------------------------
# Tras la autorización del middleware, recibe BackgroundTasks, programa el
# cierre ordenado con force_restart y confirma que se aceptó la solicitud. El
# supervisor externo vuelve a arrancar el servicio después del cierre.
# ------------------------------------------------------------
@router.post("/restart")
async def restart_system(background_tasks: BackgroundTasks):
    logger.warning("🔄 Solicitud de reinicio recibida. Deteniendo sistema...")
    background_tasks.add_task(force_restart)
    return {"success": True}



# ------------------------------------------------------------
# Estado de los interruptores principales de IA que controlan si
# Kitsunarr permite uso manual y procesamiento automático.
# ------------------------------------------------------------
class AdvancedSettingsForm(BaseModel):
    is_enabled: bool
    is_automated: bool

# ------------------------------------------------------------
# Guarda switches; solo cambio efectivo reabre terminales automáticos. Señala
# worker tras cerrar SQLite incluso al apagar, descartando inferencias antiguas
# por la huella de configuración. No consulta servicios ni cambia manuales.
# ------------------------------------------------------------
@router.post("/advanced")
async def save_advanced_settings(data: AdvancedSettingsForm):
    with Session(engine) as session:
        ai_config = session.exec(select(AIConfig)).first()
        if not ai_config:
            ai_config = AIConfig()
        changed = (ai_config.is_enabled, ai_config.is_automated) != (data.is_enabled, data.is_automated)
        ai_config.is_enabled = data.is_enabled
        ai_config.is_automated = data.is_automated
        session.add(ai_config)
        session.commit()

        estado = "Activada" if data.is_enabled else "Desactivada"
        logger.info(f"⚙️ IA {estado}. Modo Automático: {'ON' if data.is_automated else 'OFF'}")
    if changed:
        await database_call(retry_configuration, engine)
        wake_worker("interruptores IA modificados")
    return {"success": True}

# ------------------------------------------------------------
# Datos para crear o actualizar el indexador Torznab de Kitsunarr
# dentro de una aplicación Arr.
# ------------------------------------------------------------
class SyncArrForm(BaseModel):
    url: str
    api_key: str
    internal_url: Optional[str] = None


# ------------------------------------------------------------
# Guarda exclusivamente conexión Radarr, sin registrar indexador ni hacer red.
# Formulario vacío elimina conexión; máscara exige mismo destino validado y
# clave previa. Cifra secretos, cierra SQLite y devuelve solo URL normalizada.
# Separa Guardar de Registrar para el formulario global, igual que Sonarr.
# ------------------------------------------------------------
@router.post('/radarr')
async def save_radarr_config(data: SonarrForm):
    try:
        with Session(engine) as session:
            config = session.get(SystemConfig, 1)
            if config is None:
                return {'success': False, 'error': 'Completa la configuración inicial de KITSUNARR.'}
            url = normalize_sonarr_url(data.url) if data.url and data.url.strip() else None
            key = data.api_key.get_secret_value().strip()
            if url:
                if key == '********':
                    if not config.radarr_url or normalize_sonarr_url(config.radarr_url) != url or not config.radarr_key:
                        return {'success': False, 'error': 'Introduce la clave API de la instancia Radarr indicada.'}
                    key = decrypt_secret(config.radarr_key)
                key = validate_api_key(key)
            config.radarr_url = url
            config.radarr_key = encrypt_secret(key) if url else None
            session.add(config)
            session.commit()
            return {'success': True, 'url': url or ''}
    except SonarrError:
        return {'success': False, 'error': 'Revisa la URL y la clave API de Radarr.'}

# ------------------------------------------------------------
# Mantiene sincronización legacy de Radarr. Sonarr ya no permite guardar y
# registrar implícitamente en esta ruta: devuelve instrucción sin I/O; usar
# /sonarr y /sonarr/register por separado. Tipos desconocidos se rechazan.
# Radarr cifra/persiste y cierra Session antes de await al manager; conserva
# respuestas success/error y fallback interno previos, sin ampliar su contrato.
# ------------------------------------------------------------
@router.post("/sync/{app_type}")
async def sync_arr_app(app_type: str, data: SyncArrForm):
    if app_type == "sonarr":
        return {"success": False, "error": "Guarda Sonarr y utiliza Registrar indexador como acción independiente."}
    if app_type != "radarr":
        return {"success": False, "error": "Aplicación Arr no admitida."}
    with Session(engine) as session:
        sys_config = session.exec(select(SystemConfig)).first()
        if not sys_config:
            return {"success": False, "error": "Sistema no configurado."}

        sys_config.radarr_url = data.url

        arr_key_plain = data.api_key
        if data.api_key != "********":
            sys_config.radarr_key = encrypt_secret(data.api_key)
        else:
            stored_key = sys_config.radarr_key
            arr_key_plain = decrypt_secret(stored_key) if stored_key else ""

        sys_config.internal_url = data.internal_url
        session.commit()

        kitsunarr_key_plain = decrypt_secret(sys_config.api_key)
        kitsunarr_url = data.internal_url if data.internal_url else "http://localhost:4080"

    res = await sync_indexer_to_arr(app_type, data.url, arr_key_plain, kitsunarr_url, kitsunarr_key_plain)
    if res.get("success"):
        return {"success": True, "warning": res.get("warning")}
    return {"success": False, "error": res.get("error", "Error desconocido.")}

# ------------------------------------------------------------
# Datos temporales para probar la conexión de Kitsunarr con
# qBittorrent antes de guardar la configuración.
# ------------------------------------------------------------
class QBTestForm(BaseModel):
    qbittorrent_url: str
    qbittorrent_user: str
    qbittorrent_password: str

# ------------------------------------------------------------
# Comprueba credenciales qB indicadas o enmascaradas y devuelve success/error.
# Descifra el password guardado en una Session corta y fuerza un login WebAPI real,
# sin aceptar una cookie cacheada como test de conectividad. Hace red, puede rotar
# el único slot qB y valida versión con test_qbittorrent_connection. La máscara
# exige mismo destino/usuario; errores locales cerrados, sin reflejar credenciales.
# Registra hora/resultado del formulario en salud efímera, no salud en vivo.
# ------------------------------------------------------------
@router.post("/qbittorrent/test")
async def test_qbittorrent(data: QBTestForm, request: Request = None):
    from services.torrent.qbittorrent import test_qbittorrent_connection, QB_DIAGNOSTICS
    pw = data.qbittorrent_password
    if pw == "********":
        with Session(engine) as session:
            sys_conf = session.exec(select(SystemConfig)).first()
            if (sys_conf and sys_conf.qbittorrent_password
                    and (sys_conf.qbittorrent_url or "").strip().rstrip("/") == data.qbittorrent_url.strip().rstrip("/")
                    and sys_conf.qbittorrent_user == data.qbittorrent_user):
                pw = decrypt_secret(sys_conf.qbittorrent_password)
            else:
                return record_test(request, 'qbittorrent', {"success": False, "code": "credentials_required", "error": QB_DIAGNOSTICS["credentials_required"]})

    result = await test_qbittorrent_connection(
        data.qbittorrent_url,
        data.qbittorrent_user,
        pw,
    )
    return record_test(request, 'qbittorrent', result)

# ------------------------------------------------------------
# Datos persistentes de qBittorrent usados para consultar el estado
# de descargas asociadas a fichas de Kitsunarr.
# ------------------------------------------------------------
class QBConfigForm(BaseModel):
    qbittorrent_url: str
    qbittorrent_user: str
    qbittorrent_password: str

# ------------------------------------------------------------
# Guarda URL/usuario/password qB y devuelve success/error. Escribe una transacción
# corta, preserva password enmascarada e invalida después la sesión WebAPI O(1)
# para que el próximo acceso use la configuración confirmada. Depende de cifrado,
# Session e invalidate_qbittorrent_session; fallos DB/lock se propagan.
# ------------------------------------------------------------
@router.post("/qbittorrent")
async def save_qbittorrent(data: QBConfigForm):
    with Session(engine) as session:
        config = session.exec(select(SystemConfig)).first()
        if not config:
            return {"success": False, "error": "Sistema no configurado."}

        config.qbittorrent_url = data.qbittorrent_url
        config.qbittorrent_user = data.qbittorrent_user
        if data.qbittorrent_password != "********":
            config.qbittorrent_password = encrypt_secret(data.qbittorrent_password)

        session.commit()

    from services.torrent.qbittorrent import invalidate_qbittorrent_session

    await invalidate_qbittorrent_session()
    logger.info("💾 Configuración de qBittorrent actualizada exitosamente.")
    return {"success": True}
