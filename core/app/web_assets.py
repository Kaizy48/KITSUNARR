"""Huella de assets locales para invalidar caché de CSS/JS al cambiar el código."""

from functools import lru_cache
import hashlib
from pathlib import Path

STATIC_DIR = Path(__file__).resolve().parents[2] / 'static'


# ------------------------------------------------------------
# Resume un CSS/JS local. mtime_ns/size forman la clave para invalidar la lectura;
# solo se conservan 128 huellas pequeñas, nunca binarios ni descriptores abiertos.
# Errores de lectura se propagan para detectar un asset ausente al renderizar.
# ------------------------------------------------------------
@lru_cache(maxsize=128)
def _fingerprint(path: str, mtime_ns: int, size: int) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]


# ------------------------------------------------------------
# Huella para referencias constantes de las plantillas, no entrada HTTP. Limita
# lectura a CSS/JS bajo static, resuelve subrutas/symlinks y rechaza escapes.
# Stat invalida caché al editar; devuelve token hex para ?v=, sin rutas privadas.
# ------------------------------------------------------------
def asset_version(relative: str) -> str:
    root = STATIC_DIR.resolve()
    path = (root / relative.lstrip('/')).resolve()
    if not path.is_relative_to(root) or path.suffix not in ('.css', '.js'):
        raise ValueError('Referencia de asset inválida.')
    stat = path.stat()
    return _fingerprint(str(path), stat.st_mtime_ns, stat.st_size)
