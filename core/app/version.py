import os
import re
from pathlib import Path


_DEFAULT_APP_VERSION = "0.6.0"
_VERSION_FILE = Path(__file__).resolve().parents[2] / "VERSION"
_VERSION_RE = re.compile(r"^v?\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
_BUILD_SHA_RE = re.compile(r"^[0-9a-fA-F]{40,64}$")
_BUILD_CHANNEL_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

try:
    _version_file_value = _VERSION_FILE.read_text(encoding="utf-8").strip()
except OSError:
    _version_file_value = _DEFAULT_APP_VERSION

_configured_version = (
    os.getenv("KITSUNARR_APP_VERSION")
    or os.getenv("APP_VERSION")
    or _version_file_value
).strip()
APP_VERSION = (
    _configured_version.lstrip("v")
    if _VERSION_RE.fullmatch(_configured_version)
    else _DEFAULT_APP_VERSION
)

_configured_build_sha = (
    os.getenv("KITSUNARR_BUILD_SHA")
    or os.getenv("BUILD_SHA")
    or ""
).strip()
BUILD_SHA = (
    _configured_build_sha.lower()
    if _BUILD_SHA_RE.fullmatch(_configured_build_sha)
    else ""
)

_configured_build_channel = (
    os.getenv("KITSUNARR_BUILD_CHANNEL")
    or os.getenv("BUILD_CHANNEL")
    or "source"
).strip()
BUILD_CHANNEL = (
    _configured_build_channel.lower()
    if _BUILD_CHANNEL_RE.fullmatch(_configured_build_channel)
    else "source"
)


# ------------------------------------------------------------
# Devuelve la identidad inmutable de esta ejecución. No recibe entradas ni hace
# I/O porque versión, canal y SHA se validan al importar; devuelve un dict nuevo
# apto para la API y nunca expone otras variables de entorno. No lanza errores y
# es la fuente común del comprobador de actualizaciones y sus pruebas.
# ------------------------------------------------------------
def get_build_identity() -> dict[str, str]:
    return {
        "version": APP_VERSION,
        "sha": BUILD_SHA,
        "short_sha": BUILD_SHA[:8] if BUILD_SHA else "",
        "channel": BUILD_CHANNEL,
    }
