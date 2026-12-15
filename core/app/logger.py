import ipaddress
import logging
import os
import re
import unicodedata
from logging.handlers import RotatingFileHandler
from pathlib import Path

from dotenv import load_dotenv


load_dotenv()

DATA_DIR = Path(os.getenv("KITSUNARR_DATA_DIR", "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = str(DATA_DIR / "kitsunarr.log")
LOG_MAX_BYTES = 2 * 1024 * 1024
LOG_BACKUP_COUNT = 3
LOG_MESSAGE_MAX_CHARS = 4000

LOG_CATEGORIES = (
    "SYSTEM",
    "SECURITY",
    "AUTH",
    "WORKER",
    "INDEXER",
    "SEARCH",
    "TORZNAB",
    "DOWNLOAD",
    "CACHE",
    "REHYDRATE",
    "TVDB",
    "ARTWORK",
    "SONARR",
    "METADATA",
    "AI",
    "QBITTORRENT",
    "ARR",
    "IMPORT_EXPORT",
    "GENERAL",
)
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

_ANSI_ESCAPE_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
_SECRET_FIELD_PATTERN = (
    r"(?:authorization|proxy[-_]?authorization|api[_-]?key|x[_-]?api[_-]?key|"
    r"x[_-]?auth[_-]?token|key|token|access[_-]?token|refresh[_-]?token|"
    r"id[_-]?token|client[_-]?secret|password|passwd|pwd|cookie|set[_-]?cookie|"
    r"passkey|secret|session|sid|qbt[_-]?sid(?:_\d+)?)"
)
_QUERY_SECRET_RE = re.compile(
    rf"(?i)([?&]{_SECRET_FIELD_PATTERN}=)([^&#\s]*)"
)
_ENCODED_QUERY_SECRET_RE = re.compile(
    rf"(?i)((?:%3f|%26){_SECRET_FIELD_PATTERN}(?:=|%3d))((?:(?!%26)[^&\s])*)"
)
_JSON_SECRET_RE = re.compile(
    rf'''(?i)(["']{_SECRET_FIELD_PATTERN}["']\s*:\s*)(["'])(.*?)(\2)'''
)
_RAW_HEADER_SECRET_RE = re.compile(
    r"(?i)(?P<prefix>(?<![\"'])\b(?:authorization|proxy-authorization|x-api-key|"
    r"x-auth-token|cookie|set-cookie)\b\s*[:=]\s*).*$"
)
_NAMED_SECRET_RE = re.compile(
    rf"(?i)(\b{_SECRET_FIELD_PATTERN}\b\s*[:=]\s*)"
    r"(?:(?:bearer|basic|token)\s+)?"
    r'''(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,;}&]+)'''
)
_AUTH_SCHEME_SECRET_RE = re.compile(
    r"(?i)(\b(?:bearer|basic)\s+)[A-Za-z0-9._~+/=-]+"
)
_URL_USERINFO_RE = re.compile(
    r"(?i)(\b[a-z][a-z0-9+.-]*://)([^/@\s]+)@"
)
_JWT_SECRET_RE = re.compile(
    r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\."
    r"[A-Za-z0-9_-]{8,}(?![A-Za-z0-9_-])"
)
_FERNET_SECRET_RE = re.compile(
    r"(?<![A-Za-z0-9_-])gAAAAA[A-Za-z0-9_-]{24,}(?![A-Za-z0-9_-])"
)
_BRACKETED_IPV6_RE = re.compile(
    r"\[(?P<address>[0-9A-Fa-f:.]+(?:%(?:25)?[A-Za-z0-9_.-]+)?)\]"
    r"(?::\d{1,5})?"
)
_UNBRACKETED_IPV6_RE = re.compile(
    r"(?<![0-9A-Za-z:])(?P<address>[0-9A-Fa-f:.]+(?:%[A-Za-z0-9_.-]+)?)"
    r"(?![0-9A-Za-z:])"
)
_IPV4_RE = re.compile(
    r"(?<![\w.])(?P<address>(?:\d{1,3}\.){3}\d{1,3})(?::\d{1,5})?(?![\w.])"
)
_LEGACY_CATEGORY_RE = re.compile(r"\[([A-Za-z_& -]{2,32})\]")
_STRUCTURAL_TAG_RE = re.compile(
    r"(?i)\[(?:DEBUG|INFO|WARNING|ERROR|CRITICAL|SYSTEM|SECURITY|AUTH|WORKER|"
    r"INDEXER|SEARCH|TORZNAB|DOWNLOAD|CACHE|REHYDRATE|TVDB|ARTWORK|IA|AI|"
    r"QB|QBIT|QBITTORRENT|ARR|SONARR|RADARR|PROWLARR|IMPORT|EXPORT|"
    r"IMPORTACION|EXPORTACION|IMPORT_EXPORT|GENERAL)\]\s*"
)

_CATEGORY_ALIASES = {
    "IA": "AI",
    "QB": "QBITTORRENT",
    "QBIT": "QBITTORRENT",
    "QBITTORRENT": "QBITTORRENT",
    "SONARR": "SONARR",
    "RADARR": "ARR",
    "PROWLARR": "ARR",
    "IMPORT": "IMPORT_EXPORT",
    "EXPORT": "IMPORT_EXPORT",
    "IMPORTACION": "IMPORT_EXPORT",
    "EXPORTACION": "IMPORT_EXPORT",
}


# ------------------------------------------------------------
# Normaliza una categoría de evento. Recibe cualquier valor, devuelve uno de
# LOG_CATEGORIES usando aliases conocidos o GENERAL; no hace I/O ni muta el
# registro y evita que texto externo cree categorías arbitrarias en la WebUI.
# ------------------------------------------------------------
def normalize_log_category(value) -> str:
    raw = str(value or "").strip().upper().replace(" ", "_").replace("-", "_")
    normalized = _CATEGORY_ALIASES.get(raw, raw)
    return normalized if normalized in LOG_CATEGORIES else "GENERAL"


# ------------------------------------------------------------
# Infiere la categoría de un evento legado. Recibe mensaje y ruta Python,
# devuelve una categoría cerrada; primero reconoce etiquetas históricas y luego
# el módulo emisor. No hace I/O ni cambia el texto y sirve al formatter y parser.
# ------------------------------------------------------------
def infer_log_category(message: str, pathname: str = "") -> str:
    tagged_categories = []
    for match in _LEGACY_CATEGORY_RE.finditer(str(message or "")):
        category = normalize_log_category(match.group(1))
        if category != "GENERAL":
            tagged_categories.append(category)
    for preferred in ("REHYDRATE", "ARTWORK", "QBITTORRENT", "DOWNLOAD", "SEARCH"):
        if preferred in tagged_categories:
            return preferred
    if tagged_categories:
        return tagged_categories[0]

    normalized_message = str(message or "").casefold()
    if "qbittorrent" in normalized_message:
        return "QBITTORRENT"
    if "rehidrat" in normalized_message:
        return "REHYDRATE"
    if "búsqueda" in normalized_message or "busqueda" in normalized_message:
        return "SEARCH"
    if "importación" in normalized_message or "exportación" in normalized_message:
        return "IMPORT_EXPORT"

    path = str(pathname or "").replace("\\", "/").lower()
    path_rules = (
        ("tvdb_artwork", "ARTWORK"),
        ("/artwork", "ARTWORK"),
        ("qbittorrent", "QBITTORRENT"),
        ("/services/ai/", "AI"),
        ("/api/ui/ai", "AI"),
        ("/services/arr/", "ARR"),
        ("torznab", "TORZNAB"),
        ("/downloads/", "DOWNLOAD"),
        ("indexer", "INDEXER"),
        ("/auth.py", "AUTH"),
        ("background.py", "WORKER"),
        ("export.py", "IMPORT_EXPORT"),
        ("/torrents.py", "CACHE"),
        ("/tvdb", "TVDB"),
        ("main.py", "SYSTEM"),
    )
    for marker, category in path_rules:
        if marker in path:
            return category
    return "GENERAL"


# ------------------------------------------------------------
# Sustituye el valor completo de una cabecera sensible detectada en texto plano.
# Recibe Match y devuelve únicamente nombre/separador más placeholder; no hace
# I/O. Se usa para Authorization, cookies y cabeceras equivalentes cuyos valores
# pueden contener esquemas, espacios o varias credenciales separadas.
# ------------------------------------------------------------
def _redact_raw_secret_header(match: re.Match) -> str:
    return f"{match.group('prefix')}***"


# ------------------------------------------------------------
# Redacta secretos conocidos sobre texto ya normalizado. Recibe una cadena y
# devuelve otra sin credenciales etiquetadas, cabeceras, userinfo URL, JWT ni
# Fernet; no altera saltos o espaciado y no hace I/O. La usan los saneadores de
# logs de una línea y de Markdown multilinea para compartir la misma defensa.
# ------------------------------------------------------------
def _redact_sensitive_text(text: str) -> str:
    redacted = _URL_USERINFO_RE.sub(r"\1***@", text)
    redacted = _QUERY_SECRET_RE.sub(r"\1***", redacted)
    redacted = _ENCODED_QUERY_SECRET_RE.sub(r"\1***", redacted)
    redacted = _JSON_SECRET_RE.sub(r"\1\2***\2", redacted)
    redacted = _RAW_HEADER_SECRET_RE.sub(_redact_raw_secret_header, redacted)
    redacted = _NAMED_SECRET_RE.sub(r"\1***", redacted)
    redacted = _AUTH_SCHEME_SECRET_RE.sub(r"\1***", redacted)
    redacted = _JWT_SECRET_RE.sub("[TOKEN-CENSURADO]", redacted)
    return _FERNET_SECRET_RE.sub("[TOKEN-CENSURADO]", redacted)


# ------------------------------------------------------------
# Neutraliza un texto destinado a logs. Recibe cualquier valor y límite,
# devuelve una sola línea sin ANSI/controles, con credenciales etiquetadas,
# cabeceras, userinfo URL, JWT y Fernet redactados y longitud acotada; no hace
# I/O. Es la defensa central para mensajes, args, trazas y respuestas externas.
# ------------------------------------------------------------
def sanitize_log_text(value, max_chars: int = LOG_MESSAGE_MAX_CHARS) -> str:
    safe_limit = max(128, min(int(max_chars or LOG_MESSAGE_MAX_CHARS), 16000))
    text = _ANSI_ESCAPE_RE.sub("", str(value if value is not None else ""))
    text = text[: max(4096, min(safe_limit * 4, 64000))]
    text = "".join(" " if unicodedata.category(char).startswith("C") else char for char in text)
    text = re.sub(r"\s+", " ", text).strip()
    text = _redact_sensitive_text(text)
    if len(text) > safe_limit:
        return f"{text[: safe_limit - 1]}…"
    return text


# ------------------------------------------------------------
# Neutraliza texto remoto destinado a una vista Markdown. Recibe cualquier
# valor y límite, devuelve contenido acotado que conserva saltos e indentación,
# elimina ANSI/controles y redacta secretos línea por línea; no interpreta HTML
# ni hace I/O. Lo usa exclusivamente el checker de versiones antes del DTO UI.
# ------------------------------------------------------------
def sanitize_multiline_text(value, max_chars: int = 16000) -> str:
    safe_limit = max(128, min(int(max_chars or 16000), 16000))
    raw_text = str(value if value is not None else "")
    pre_limit = max(4096, min(safe_limit * 4, 64000))
    source_was_truncated = len(raw_text) > pre_limit
    text = _ANSI_ESCAPE_RE.sub("", raw_text[:pre_limit])
    normalized_characters = []
    for char in text.replace("\r\n", "\n").replace("\r", "\n"):
        if char == "\n":
            normalized_characters.append(char)
        elif char == "\t":
            normalized_characters.append("    ")
        elif unicodedata.category(char).startswith("C"):
            normalized_characters.append(" ")
        else:
            normalized_characters.append(char)
    lines = [
        _redact_sensitive_text(line).rstrip()
        for line in "".join(normalized_characters).split("\n")
    ]
    text = "\n".join(lines).strip()
    if len(text) > safe_limit or source_was_truncated:
        return f"{text[: safe_limit - 1].rstrip()}…"
    return text


# ------------------------------------------------------------
# Valida un literal IP extraído de texto. Recibe IPv4/IPv6 con scope opcional,
# devuelve bool y no hace I/O; elimina solo el identificador de zona antes de
# delegar en ipaddress. Los candidatos inválidos se conservan para evitar que
# números o versiones no IP se clasifiquen sin comprobación.
# ------------------------------------------------------------
def _is_valid_log_ip(candidate: str) -> bool:
    normalized = str(candidate or "")
    if "%" in normalized:
        normalized = normalized.split("%", 1)[0]
    try:
        ipaddress.ip_address(normalized)
        return True
    except ValueError:
        return False


# ------------------------------------------------------------
# Redacta un match IPv6 entre corchetes. Recibe Match, devuelve el placeholder
# si la dirección es válida o el texto original si no; no hace I/O y depende de
# _is_valid_log_ip. El puerto asociado se elimina junto con la dirección.
# ------------------------------------------------------------
def _redact_bracketed_ipv6(match: re.Match) -> str:
    address = match.group("address")
    return "[IP-CENSURADA]" if _is_valid_log_ip(address) else match.group(0)


# ------------------------------------------------------------
# Redacta un candidato IPv6 sin corchetes. Recibe Match y devuelve placeholder
# solo para literales validados; no hace I/O. Exige al menos dos puntos antes de
# consultar ipaddress para descartar números, horas y fragmentos ordinarios.
# ------------------------------------------------------------
def _redact_unbracketed_ipv6(match: re.Match) -> str:
    address = match.group("address")
    if address.count(":") < 2:
        return match.group(0)
    return "[IP-CENSURADA]" if _is_valid_log_ip(address) else match.group(0)


# ------------------------------------------------------------
# Redacta un candidato IPv4 con puerto opcional. Recibe Match, devuelve el
# placeholder para una dirección validada o conserva el original; no hace I/O y
# elimina también el puerto para no revelar la topología del servicio.
# ------------------------------------------------------------
def _redact_ipv4(match: re.Match) -> str:
    address = match.group("address")
    return "[IP-CENSURADA]" if _is_valid_log_ip(address) else match.group(0)


# ------------------------------------------------------------
# Aplica el saneado reforzado destinado a archivos exportables. Recibe cualquier
# texto y límite, devuelve una línea con las defensas de sanitize_log_text más
# redacción validada de IPv6/IPv4 públicas o privadas y sus puertos; no hace I/O
# ni intenta censurar títulos libres que el usuario deberá revisar manualmente.
# ------------------------------------------------------------
def sanitize_log_export_text(value, max_chars: int = 12000) -> str:
    text = sanitize_log_text(value, max_chars=max_chars)
    text = _BRACKETED_IPV6_RE.sub(_redact_bracketed_ipv6, text)
    text = _UNBRACKETED_IPV6_RE.sub(_redact_unbracketed_ipv6, text)
    return _IPV4_RE.sub(_redact_ipv4, text)


# ------------------------------------------------------------
# Retira etiquetas históricas ya representadas como nivel/categoría. Recibe el
# mensaje saneado y devuelve texto sin tags conocidos, conservando etiquetas de
# indexador u otros datos. No hace I/O ni infiere categoría; se aplica después de
# infer_log_category para mantener compatibilidad con los logs anteriores.
# ------------------------------------------------------------
def strip_legacy_log_tags(message: str) -> str:
    return re.sub(r"\s+", " ", _STRUCTURAL_TAG_RE.sub("", str(message or ""))).strip()


# ------------------------------------------------------------
# Prepara cada LogRecord antes de formatearlo. Recibe el registro, devuelve True
# y reemplaza mensaje/args por su representación saneada de una línea; asigna
# categoría explícita normalizada o inferida y no genera logs recursivos. Captura
# fallos de interpolación para que un mensaje mal formado no rompa el handler.
# ------------------------------------------------------------
class KitsunarrLogFilter(logging.Filter):
    # ------------------------------------------------------------
    # Ejecuta el saneado y categorización del registro descritos por la clase.
    # Recibe LogRecord, devuelve True y muta solo sus campos de presentación;
    # absorbe errores de interpolación y no escribe ni emite eventos adicionales.
    # Si varios handlers comparten el filtro conserva la categoría calculada en
    # la primera pasada, porque entonces las etiquetas legacy ya se han retirado.
    # ------------------------------------------------------------
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered_message = record.getMessage()
        except Exception:
            rendered_message = str(record.msg)
        explicit_category = getattr(record, "category", None)
        previous_category = getattr(record, "kitsunarr_category", None)
        if explicit_category:
            record.kitsunarr_category = normalize_log_category(explicit_category)
        elif previous_category in LOG_CATEGORIES:
            record.kitsunarr_category = previous_category
        else:
            record.kitsunarr_category = infer_log_category(
                rendered_message,
                getattr(record, "pathname", ""),
            )
        record.msg = strip_legacy_log_tags(sanitize_log_text(rendered_message))
        record.args = ()
        return True


# ------------------------------------------------------------
# Formatea mensajes y excepciones sin filtrar secretos. Hereda Formatter,
# sanea formatException y también la línea final: recibe LogRecord/exc_info y
# devuelve un único texto acotado aunque exista traceback. El formato conserva
# cabecera humana y parseable para api/ui/logs.py, sin hacer I/O adicional.
# ------------------------------------------------------------
class KitsunarrLogFormatter(logging.Formatter):
    # ------------------------------------------------------------
    # Genera la línea final. Recibe LogRecord, devuelve texto de una sola línea
    # con máximo 12.000 caracteres y no hace I/O; delega primero en Formatter y
    # aplica sanitize_log_text también a la traza añadida automáticamente.
    # ------------------------------------------------------------
    def format(self, record: logging.LogRecord) -> str:
        return sanitize_log_text(super().format(record), max_chars=12000)

    # ------------------------------------------------------------
    # Convierte una excepción en traza segura. Recibe exc_info y devuelve texto
    # saneado/acotado; no cambia la excepción ni escribe logs y sirve a format.
    # ------------------------------------------------------------
    def formatException(self, exc_info) -> str:
        return sanitize_log_text(super().formatException(exc_info), max_chars=8000)

logger = logging.getLogger("kitsunarr")
# Nivel por defecto INFO: resumen por búsqueda/ficha. KITSUNARR_LOG_LEVEL=DEBUG
# añade el detalle (cada página pedida, cada descarte del prefiltro, cada
# comparación de identidad y cada item Torznab). Valores desconocidos → INFO.
_requested_level = os.getenv("KITSUNARR_LOG_LEVEL", "INFO").strip().upper()
logger.setLevel(_requested_level if _requested_level in LOG_LEVELS else logging.INFO)
logger.propagate = False

if not logger.handlers:
    file_handler = RotatingFileHandler(
        LOG_FILE,
        maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    console_handler = logging.StreamHandler()
    formatter = KitsunarrLogFormatter(
        "%(asctime)s - [%(levelname)s] - [%(kitsunarr_category)s] - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    safe_filter = KitsunarrLogFilter()
    for handler in (file_handler, console_handler):
        handler.addFilter(safe_filter)
        handler.setFormatter(formatter)
        logger.addHandler(handler)
