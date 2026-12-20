from datetime import datetime, timedelta
import jwt
from fastapi import APIRouter, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from core.database.engine import engine
from core.database.models import SystemConfig
from core.app.encrypt import MASTER_KEY, hash_password, session_claims, verify_password
from core.app.logger import logger

router = APIRouter(prefix="/api/ui/auth", tags=["UI Auth"])

# ------------------------------------------------------------
# Datos de acceso que envía el formulario de inicio de sesión del
# panel de Kitsunarr.
# ------------------------------------------------------------
class LoginForm(BaseModel):
    username: str
    password: str

# ------------------------------------------------------------
# Datos iniciales para crear el primer administrador durante el
# asistente de configuración de Kitsunarr. Las mismas reglas que el
# formulario: usuario con algún carácter visible y contraseña de 6 o más
# caracteres, para que una petición directa no deje el acceso vacío.
# ------------------------------------------------------------
class SetupForm(BaseModel):
    admin_user: str = Field(min_length=1, max_length=100, pattern=r'\S')
    admin_password: str = Field(min_length=6, max_length=1024)

# ------------------------------------------------------------
# Recibe SetupForm y devuelve success/redirect o rechazo si ya existe
# administrador. En Session propia crea configuración si falta y guarda
# hash_password Argon2; no abre una sesión web todavía. Registra el alta sin
# contraseña y propaga fallos SQL/hash.
# ------------------------------------------------------------
@router.post("/setup")
async def setup_system(data: SetupForm):
    with Session(engine) as session:
        config = session.exec(select(SystemConfig)).first()
        if config and config.admin_password_hash:
            return {"success": False, "error": "El sistema ya ha sido configurado previamente."}

        if not config:
            import secrets
            config = SystemConfig(api_key=secrets.token_hex(16))
            session.add(config)

        config.admin_user = data.admin_user
        config.admin_password_hash = hash_password(data.admin_password)
        session.commit()
        
        logger.info(f"🛡️ Sistema securizado. Administrador '{data.admin_user}' creado con éxito.")
        return {"success": True, "redirect": "/login"}

# ------------------------------------------------------------
# Recibe LoginForm y Response; valida usuario y verify_password sobre
# SystemConfig. Devuelve error local o JSONResponse con JWT HS256 de siete días
# (session_claims: usuario y huella de la contraseña) en cookie HttpOnly/SameSite=Lax. Cierra Session y registra resultado sin
# contraseña; depende de MASTER_KEY y PyJWT, cuyos fallos inesperados se
# propagan.
# ------------------------------------------------------------
@router.post("/login")
async def login(data: LoginForm, response: Response):
    with Session(engine) as session:
        config = session.exec(select(SystemConfig)).first()
        
        if not config or not config.admin_password_hash:
            return {"success": False, "error": "El sistema no está configurado."}
            
        if data.username != config.admin_user or not verify_password(data.password, config.admin_password_hash):
            logger.warning(f"⚠️ Intento de inicio de sesión fallido para el usuario '{data.username}'.")
            return {"success": False, "error": "Credenciales incorrectas"}
            
        expiration = datetime.utcnow() + timedelta(days=7)
        token = jwt.encode(session_claims(config, expiration), MASTER_KEY, algorithm="HS256")
        
        response = JSONResponse(content={"success": True, "redirect": "/"})
        response.set_cookie(
            key="kitsunarr_session", 
            value=token, 
            httponly=True, 
            max_age=7*24*3600,
            samesite="lax"
        )
        
        logger.info(f"✅ Inicio de sesión exitoso: '{data.username}'.")
        return response

# ------------------------------------------------------------
# Devuelve JSON con destino login y orden de borrar la cookie kitsunarr_session,
# registrando el cierre de sesión. No modifica la contraseña ni la DB; los
# tokens emitidos caducan a los siete días o si cambian el usuario o la contraseña
# guardados (session_matches). La usa el botón «Cerrar sesión» de la WebUI.
# ------------------------------------------------------------
@router.post("/logout")
async def logout(response: Response):
    response = JSONResponse(content={"success": True, "redirect": "/login"})
    response.delete_cookie("kitsunarr_session")
    logger.info("👋 Sesión cerrada correctamente.")
    return response
