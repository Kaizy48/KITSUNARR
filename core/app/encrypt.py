import hashlib
import hmac
import os
import xml.etree.ElementTree as ET
from cryptography.fernet import Fernet
from passlib.context import CryptContext
from dotenv import load_dotenv

load_dotenv()

pwd_context = CryptContext(schemes=["argon2"], deprecated="auto")

SECRETS_DIR = os.getenv("KITSUNARR_SECRETS_DIR", "secrets")
SECRETS_FILE = os.path.join(SECRETS_DIR, "secrets.xml")

# ------------------------------------------------------------
# Sin argumentos: crea el directorio de secretos (0700 si lo crea) y genera
# secrets.xml solo si no existe, con permisos 0600 desde su creación; en otro
# caso lee EncryptionKey. Un secrets.xml existente legible por otros usuarios se
# restringe a 0600 (si el sistema no lo permite, se sigue sin cambios). Devuelve
# la clave Fernet usada también como MASTER_KEY de sesión. Errores de
# archivos/XML se propagan al importar; no regenera una clave existente. Usa
# SECRETS_DIR y SECRETS_FILE; la llama este módulo al importarse para MASTER_KEY.
# ------------------------------------------------------------
def get_or_create_master_key():
    if not os.path.isdir(SECRETS_DIR):
        os.makedirs(SECRETS_DIR, mode=0o700, exist_ok=True)

    if not os.path.exists(SECRETS_FILE):
        key = Fernet.generate_key().decode()
        root = ET.Element("KitsunarrSettings")
        ET.SubElement(root, "EncryptionKey").text = key
        descriptor = os.open(SECRETS_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            ET.ElementTree(root).write(handle)
        return key

    try:
        if os.stat(SECRETS_FILE).st_mode & 0o077:
            os.chmod(SECRETS_FILE, 0o600)
    except OSError:
        pass
    tree = ET.parse(SECRETS_FILE)
    return tree.find("EncryptionKey").text

MASTER_KEY = get_or_create_master_key()
cipher_suite = Fernet(MASTER_KEY.encode())

# ------------------------------------------------------------
# Recibe texto y devuelve un token Fernet mediante cipher_suite; una entrada
# vacía devuelve cadena vacía. Solo cifra en RAM, no escribe DB ni logs. Depende
# de la clave maestra cargada; los errores del cifrador se propagan.
# ------------------------------------------------------------
def encrypt_secret(plain_text: str) -> str:
    if not plain_text: 
        return ""
    return cipher_suite.encrypt(plain_text.encode()).decode()

# ------------------------------------------------------------
# Recibe texto cifrado y devuelve texto descifrado con cipher_suite; vacío
# devuelve cadena vacía. Si falla Fernet devuelve la entrada original por
# compatibilidad, sin demostrar que sea un secreto válido. No hace I/O ni
# registra datos; depende de la clave maestra cargada.
# ------------------------------------------------------------
def decrypt_secret(cipher_text: str) -> str:
    if not cipher_text: 
        return ""
    try:
        return cipher_suite.decrypt(cipher_text.encode()).decode()
    except Exception:
        return cipher_text

# ------------------------------------------------------------
# Huella de la contraseña del administrador para el token de sesión: HMAC-SHA256
# del hash Argon2 guardado con MASTER_KEY, truncado a 32 hex. Si cambia la
# contraseña guardada, cambia la huella y anula las sesiones emitidas antes. No guarda ni
# registra nada. La usan session_claims y session_matches.
# ------------------------------------------------------------
def _password_mark(password_hash: str) -> str:
    return hmac.new(MASTER_KEY.encode(), (password_hash or "").encode(), hashlib.sha256).hexdigest()[:32]

# ------------------------------------------------------------
# Datos del token de sesión para el administrador de config (SystemConfig):
# usuario en sub, huella de su contraseña en pwd y caducidad exp. Sin I/O.
# La usa login en api/ui/auth.py.
# ------------------------------------------------------------
def session_claims(config, expiration) -> dict:
    return {"sub": config.admin_user, "pwd": _password_mark(config.admin_password_hash), "exp": expiration}

# ------------------------------------------------------------
# True si los datos de un token ya verificado (firma y caducidad) pertenecen al
# administrador actual: mismo usuario y misma huella de contraseña. Sin
# administrador configurado nunca es válido. Sin I/O. La usan
# security_middleware en main.py y proxy_download_torrent.
# ------------------------------------------------------------
def session_matches(claims, config) -> bool:
    if not config or not config.admin_password_hash or not isinstance(claims, dict):
        return False
    return (claims.get("sub") == config.admin_user
            and hmac.compare_digest(str(claims.get("pwd", "")), _password_mark(config.admin_password_hash)))

# ------------------------------------------------------------
# Recibe contraseña en claro y devuelve un hash Argon2 usando pwd_context. No
# guarda la contraseña ni el hash y no hace red; los handlers de setup persisten
# el resultado. Los errores de Passlib se propagan.
# ------------------------------------------------------------
def hash_password(password: str) -> str:
    return pwd_context.hash(password)

# ------------------------------------------------------------
# Recibe contraseña y hash Argon2 guardado; devuelve False si falta hash o el
# resultado de pwd_context.verify. No escribe ni registra la contraseña. Errores
# de formato/backend de Passlib se propagan al handler de autenticación.
# ------------------------------------------------------------
def verify_password(plain_password: str, hashed_password: str) -> bool:
    if not hashed_password:
        return False
    return pwd_context.verify(plain_password, hashed_password)
