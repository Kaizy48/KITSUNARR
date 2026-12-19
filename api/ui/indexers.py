from fastapi import APIRouter
from pydantic import BaseModel, Field, field_validator
from typing import Literal, Optional
from sqlmodel import Session, select

from core.database.engine import engine
from core.database.models import FEED_MAX_HOURS, FEED_MIN_HOURS, IndexerConfig
from core.app.catalog_io import catalog_session
from core.app.logger import logger
from core.app.encrypt import encrypt_secret, decrypt_secret
from core.app.indexers.manager import indexer_manager
from core.app.indexers.availability import availability
from services.metadata.catalog import database_call
from services.recent_uploads import set_interval

router = APIRouter(prefix="/api/ui/indexer", tags=["UI Indexers"])

# ------------------------------------------------------------
# Datos de configuración de un indexador que el usuario guarda
# desde el panel de Kitsunarr. Las credenciales vacías conservan las guardadas;
# `interval_hours` es cada cuánto se consultan las últimas subidas.
# ------------------------------------------------------------
class IndexerForm(BaseModel):
    identifier: str
    name: str
    auth_type: Literal['cookie', 'login']
    cookie_string: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    interval_hours: Optional[int] = Field(default=None, ge=FEED_MIN_HOURS, le=FEED_MAX_HOURS)

    # ------------------------------------------------------------
    # Quita los espacios y saltos de línea de los extremos de la cookie y del
    # usuario, que suelen colarse al copiar y pegar: así una cookie en blanco
    # cuenta como vacía. La contraseña se respeta tal cual. Recibe el valor del
    # campo y devuelve el recortado; valores no textuales pasan sin cambios. Pydantic
    # lo aplica al validar el formulario, antes de save_indexer.
    # ------------------------------------------------------------
    @field_validator('cookie_string', 'username')
    @classmethod
    def _trim(cls, value):
        return value.strip() if isinstance(value, str) else value

# ------------------------------------------------------------
# Devuelve (autenticación, estado) del indexador si ya tiene sesión guardada, o None.
# Solo lectura, en sesión propia. La usa save_indexer mediante database_call.
# ------------------------------------------------------------
def _saved_access(identifier):
    with Session(engine) as session:
        row = session.get(IndexerConfig, identifier)
        return (row.auth_type, row.status) if row and row.cookie_string else None

# ------------------------------------------------------------
# Guarda en una transacción las credenciales ya comprobadas (cookie None conserva las
# actuales) y el intervalo. Cifra cookie y contraseña. Devuelve si el indexador es
# nuevo. Depende de set_interval. La usa save_indexer mediante database_call.
# ------------------------------------------------------------
def _store_indexer(data, cookie):
    with catalog_session(engine, write=True) as session:
        row = session.get(IndexerConfig, data.identifier)
        is_new = row is None
        if cookie:
            row = row or IndexerConfig(identifier=data.identifier, name=data.name)
            row.auth_type, row.cookie_string, row.status = data.auth_type, encrypt_secret(cookie), 'ok'
            if data.auth_type == 'login':
                row.username, row.password = data.username, encrypt_secret(data.password)
            session.add(row)
        if data.interval_hours is not None:
            set_interval(session, data.identifier, data.interval_hours)
        return is_new

# ------------------------------------------------------------
# Recibe IndexerForm y devuelve resultado de alta/actualización. Sin credenciales
# nuevas solo cambia el intervalo, sin peticiones al tracker. Con ellas inicia sesión
# si corresponde y prueba la conexión antes de guardar: un fallo no altera lo que ya
# funcionaba. Distingue el tracker caído de unas credenciales incorrectas. Los fallos
# inesperados se propagan. Usa _saved_access, el adaptador y _store_indexer.
# ------------------------------------------------------------
@router.post("")
async def save_indexer(data: IndexerForm):
    instance = indexer_manager.get_indexer(data.identifier)
    if not instance:
        return {"success": False, "error": f"Indexador '{data.identifier}' no implementado."}

    saved = await database_call(_saved_access, data.identifier)
    login = data.auth_type == 'login'
    cookie, status = None, 'ok'
    if data.username or data.password if login else data.cookie_string:
        if login and not (data.username and data.password):
            return {"success": False, "error": "Faltan el usuario o la contraseña."}
        cookie = await instance.login(data.username, data.password) if login else data.cookie_string
        if not cookie or not await instance.test_connection(cookie):
            if availability.is_down(data.identifier):
                error = "El tracker no responde (caída o mantenimiento). No se ha guardado ningún cambio."
            elif login:
                error = ("No se pudo iniciar sesión. Revisa el usuario y la contraseña, o prueba más tarde "
                         "si el tracker no responde. No se ha guardado ningún cambio.")
            else:
                error = "La cookie es inválida. No se ha guardado ningún cambio."
            return {"success": False, "error": error}
    elif saved is None or saved[0] != data.auth_type:
        return {"success": False, "error": "Faltan el usuario y la contraseña." if login else "Falta la cookie."}
    else:
        status = saved[1]

    is_new = await database_call(_store_indexer, data, cookie)
    logger.info("💾 Indexador '%s' %s | credenciales=%s | intervalo=%s h", data.name,
        'añadido' if is_new else 'actualizado', 'nuevas' if cookie else 'conservadas', data.interval_hours or '-')
    return {"success": True, "status": status}

# ------------------------------------------------------------
# Recibe identifier, busca IndexerConfig y elimina solo esa configuración en una
# sesión cerrada al salir. Devuelve success o false si no existe; no borra fichas
# ni hace HTTP. Errores SQL se propagan.
# ------------------------------------------------------------
@router.delete("/{identifier}")
async def delete_indexer(identifier: str):
    with Session(engine) as session:
        idx = session.exec(select(IndexerConfig).where(IndexerConfig.identifier == identifier)).first()
        if idx:
            name = idx.name
            session.delete(idx)
            session.commit()
            
            logger.info(f"🗑️ Indexador '{name}' eliminado del sistema.")
            
            return {"success": True}
        return {"success": False}

# ------------------------------------------------------------
# Recibe identifier; invierte habilitación y, al activar, usa test_connection del
# adaptador con cookie descifrada. Guarda estado en Session y devuelve
# indicadores o false si falta configuración. No borra fichas; sesión se cierra
# al salir, con HTTP dentro de su alcance actual y fallos inesperados propagados.
# ------------------------------------------------------------
@router.patch("/{identifier}/toggle")
async def toggle_indexer(identifier: str):
    with Session(engine) as session:
        idx = session.exec(select(IndexerConfig).where(IndexerConfig.identifier == identifier)).first()
        if not idx: 
            return {"success": False}
        
        idx.is_enabled = not idx.is_enabled
        
        if idx.is_enabled:
            logger.info(f"▶️ Indexador '{idx.name}' HABILITADO por el usuario.")
            
            instance = indexer_manager.get_indexer(identifier)
            if instance:
                cookie = decrypt_secret(idx.cookie_string) if idx.cookie_string else ""
                is_ok = await instance.test_connection(cookie)
                idx.status = "ok" if is_ok else "error"
                if is_ok:
                    logger.info(f"✅ Auto-test exitoso al activar '{idx.name}'.")
                else:
                    logger.error(f"❌ Auto-test fallido al activar '{idx.name}'.")
        else:
            idx.status = "error"
            logger.info(f"⏸️ Indexador '{idx.name}' DESHABILITADO por el usuario.")

        session.add(idx)
        session.commit()
        session.refresh(idx)
        
        return {
            "success": True, 
            "is_enabled": idx.is_enabled, 
            "status": idx.status
        }

# ------------------------------------------------------------
# Recibe identifier y devuelve success/status tras test_connection del tracker
# configurado. Si falla y hay login, intenta una renovación, cifra cookie y
# confirma estado. Con el tracker caído (availability) no renueva la sesión y
# devuelve el motivo `tracker_unavailable` para la WebUI. No borra fichas; conserva la Session durante HTTP y la cierra
# al salir. Ausencia de fila/adaptador devuelve false y errores inesperados se
# propagan.
# ------------------------------------------------------------
@router.post("/test/{identifier}")
async def test_indexer(identifier: str):
    with Session(engine) as session:
        idx = session.exec(select(IndexerConfig).where(IndexerConfig.identifier == identifier)).first()
        if not idx: 
            logger.error(f"❌ Test fallido: El indexador '{identifier}' no existe en la base de datos.")
            return {"success": False}
        
        logger.info(f"🧪 Iniciando test manual de conexión para el indexador: '{idx.name}'...")
            
        instance = indexer_manager.get_indexer(identifier)
        if not instance: 
            logger.error(f"❌ Test fallido: No hay un scraper programado para '{idx.name}'.")
            return {"success": False}

        cookie = decrypt_secret(idx.cookie_string) if idx.cookie_string else ""
        is_ok = await instance.test_connection(cookie)

        down = availability.is_down(identifier)
        if not is_ok and not down and idx.auth_type == "login" and idx.username and idx.password:
            logger.warning(f"🔄 La cookie actual falló. Intentando Auto-Login para '{idx.name}'...")
            new_cookie = await instance.login(idx.username, decrypt_secret(idx.password))
            if new_cookie:
                idx.cookie_string = encrypt_secret(new_cookie)
                is_ok = await instance.test_connection(new_cookie)

        idx.status = "ok" if is_ok else "error"
        session.commit()
        
        if is_ok:
            logger.info(f"✅ Test exitoso: Conexión establecida y cookie válida para '{idx.name}'.")
        elif down:
            logger.warning(f"⚠️ Test fallido: el tracker no responde (caída o mantenimiento) para '{idx.name}'.")
            return {"success": False, "status": idx.status, "error": "tracker_unavailable"}
        else:
            logger.error(f"❌ Test fallido: La cookie ha expirado o el tracker bloquea la conexión para '{idx.name}'.")
            
        return {"success": is_ok, "status": idx.status}
