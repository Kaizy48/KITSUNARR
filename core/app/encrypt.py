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
# Sin argumentos: crea el directorio de secretos y genera/escribe secrets.xml
# solo si no existe; en otro caso lee EncryptionKey. Devuelve la clave Fernet
# usada también como MASTER_KEY de sesión. Errores de archivos/XML se propagan al
# importar; no regenera una clave existente ni recupera una clave inválida.
# ------------------------------------------------------------
def get_or_create_master_key():
    os.makedirs(SECRETS_DIR, exist_ok=True)
    
    if not os.path.exists(SECRETS_FILE):
        key = Fernet.generate_key().decode()
        root = ET.Element("KitsunarrSettings")
        ET.SubElement(root, "EncryptionKey").text = key
        tree = ET.ElementTree(root)
        tree.write(SECRETS_FILE)
        return key
    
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
