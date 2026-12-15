"""Catálogo Sonarr API v3; transporte reutilizado por el alta explícita aislada."""

import asyncio
import ipaddress
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError

from services.arr.sonarr_contracts import integer, objects, parse_episodes, parse_series
from services.artwork.images import Image, valid_image

JSON_LIMIT = 8 * 1024 * 1024
IMAGE_LIMIT = 12 * 1024 * 1024
DEADLINE = 30.0
_PATH = re.compile(r"^(?:/[A-Za-z0-9_-]+)*$")
_FILE = re.compile(r"^(?:poster|banner|fanart)(?:-\d{1,4})?\.(?:jpg|png|gif)$")
ERROR_MESSAGES = {
    "configuration": "Revisa la URL y la API key de Sonarr.",
    "auth": "El destino de Sonarr ha rechazado el acceso (401/403). Revisa la API key de Sonarr y, si usas proxy, sus permisos de acceso.",
    "not_found": "El recurso solicitado no existe en Sonarr.",
    "rate_limited": "Sonarr ha limitado las peticiones. Inténtalo más tarde.",
    "timeout": "Sonarr no respondió a tiempo. Revisa su disponibilidad, URL, puerto y proxy desde KITSUNARR.",
    "unavailable": "No se pudo comunicar con Sonarr. Revisa que esté iniciado y que su URL, puerto y proxy sean accesibles desde KITSUNARR. En Docker, localhost apunta al propio contenedor.",
    "http": "Sonarr ha rechazado la petición.",
    "protocol": "El destino respondió, pero no con el formato esperado de Sonarr. Revisa URL, puerto, subruta y proxy; también puede tratarse de una respuesta incompatible.",
    "too_large": "La respuesta de Sonarr supera los límites permitidos.",
    "redirect": "Sonarr redirige la petición. Configura su URL final directamente.",
    "unsupported": "Esta versión de Sonarr no está cubierta por el cliente API v3.",
    "sonarr_url_missing": "Falta la URL de Sonarr. Configura y guarda la dirección de su WebUI accesible desde KITSUNARR.",
    "sonarr_key_missing": "Falta la API key de Sonarr. Cópiala desde Ajustes > General de Sonarr y guarda la conexión.",
    "sonarr_endpoint": "La URL de Sonarr respondió 404 al consultar su API. Revisa puerto, subruta y configuración del proxy; no uses la URL interna de KITSUNARR en este campo.",
    "internal_url_missing": "Falta configurar y GUARDAR la URL interna de KITSUNARR antes de registrar el indexador. Usa la dirección desde la que Sonarr puede acceder a KITSUNARR (IP/nombre de servicio, puerto y subruta si procede). En Docker, localhost es el propio contenedor de Sonarr.",
    "internal_url_invalid": "La URL interna de KITSUNARR no es válida. Usa HTTP o HTTPS, host, puerto y subruta opcional, sin API key ni parámetros. Debe ser accesible desde Sonarr; guárdala antes de registrar.",
}


class SonarrError(Exception):
    # ------------------------------------------------------------
    # Error tipado por código cerrado; no conserva request, URL, headers, body
    # ni excepción HTTP original. Atributos seguros para UI/tests/backoff futuro.
    # Sin I/O; un código desconocido es error de programación (KeyError).
    # ------------------------------------------------------------
    def __init__(self, code: str, *, status: int | None = None, retry_after: int | None = None):
        super().__init__(ERROR_MESSAGES[code])
        self.code, self.status, self.retry_after = code, status, retry_after


@dataclass(frozen=True)
class SonarrStatus:
    version: str
    app_name: str = "Sonarr"


@dataclass(frozen=True)
class SonarrImage:
    content: bytes
    media_type: str


# ------------------------------------------------------------
# Valida destino explícito de administrador, HTTP(S), host/puerto y subruta.
# Permite LAN/loopback (Sonarr self-hosted), rechaza userinfo/query/fragmentos,
# controles, escape de path, link-local/multicast/unspecified y metadata host.
# Sin DNS/red: hostname configurado es frontera de confianza, no URLs remotas.
# Devuelve base sin slash/API; strip_api_suffix=False conserva rutas internas
# de Kitsunarr. Errores públicos nunca incluyen el valor.
# ------------------------------------------------------------
def normalize_sonarr_url(value: str, *, strip_api_suffix: bool = True) -> str:
    if not isinstance(value, str) or not value or len(value) > 2048 or re.search(r"[\s\\%?#]", value):
        raise SonarrError("configuration")
    try:
        parsed = urlsplit(value)
        url = httpx.URL(value)
        if url.scheme not in ("http", "https") or not url.host or parsed.username is not None or parsed.password is not None:
            raise ValueError()
        if url.port is not None and not 1 <= url.port <= 65535:
            raise ValueError()
        host = url.host.lower().rstrip(".")
        if host in ("metadata.google.internal", "metadata", "instance-data"):
            raise ValueError()
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
            if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host) or ".." in host:
                raise ValueError()
            # Rechaza IPv4 abreviado/entero/hex que resolvers interpretan como IP.
            if all(re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]+)", part) for part in host.split(".")):
                raise ValueError()
        if address is not None:
            address = getattr(address, "ipv4_mapped", None) or address
            if address.is_link_local or address.is_multicast or address.is_unspecified or (address.is_reserved and not address.is_loopback):
                raise ValueError()
        path = parsed.path.rstrip("/")
        if not _PATH.fullmatch(path):
            raise ValueError()
        if strip_api_suffix:
            for suffix in ("/api/v3", "/api"):
                if path.endswith(suffix):
                    path = path[:-len(suffix)]
                    break
        return str(url.copy_with(path=path, query=None, fragment=None)).rstrip("/")
    except (ValueError, httpx.InvalidURL):
        raise SonarrError("configuration") from None


# ------------------------------------------------------------
# Valida clave ASCII acotada para header, sin exigir longitud propia de una
# versión Sonarr. Devuelve la misma clave; rechaza máscara/vacío/controles.
# Sin I/O ni representación del secreto en excepciones.
# ------------------------------------------------------------
def validate_api_key(value: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 256 or value == "********" or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
        raise SonarrError("configuration")
    return value


# ------------------------------------------------------------
# Interpreta Retry-After segundos/HTTP-date y devuelve demora acotada 1..3600.
# Si falta/es inválido propone 60 s; no duerme ni reintenta automáticamente.
# ------------------------------------------------------------
def retry_delay(value: str | None) -> int:
    try:
        if value and value.isascii() and value.isdigit() and len(value) <= 8:
            return max(1, min(3600, int(value)))
        stamp = parsedate_to_datetime(value or "")
        return max(1, min(3600, int((stamp - datetime.now(timezone.utc)).total_seconds())))
    except (ValueError, TypeError, OverflowError):
        return 60


# ------------------------------------------------------------
# Hook de json.loads: recibe pares de un objeto y devuelve diccionario si no
# repiten clave; duplicados lanzan ValueError sin reflejar valores remotos. Es
# puro y el lector _json traduce el fallo a SonarrError seguro.
# ------------------------------------------------------------
def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Clave JSON duplicada.")
        result[key] = value
    return result


# ------------------------------------------------------------
# Callback de json.loads: recibe el literal numérico no finito y lanza ValueError
# en vez de aceptarlo como JSON válido. El lector convierte el fallo en
# SonarrError seguro; no retiene ni publica el literal.
# ------------------------------------------------------------
def reject_constant(value):
    raise ValueError("Número JSON no finito.")


# ------------------------------------------------------------
# Rechaza exponentes JSON que desbordan float, incluso en campos no proyectados.
# Hook puro, sin valores remotos en errores; _json traduce fallo a protocol.
# ------------------------------------------------------------
def finite_float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("Número JSON no finito.")
    return result


# ------------------------------------------------------------
# Valida ID aportado por caller antes de red; distingue configuración inválida
# de datos remotos malformados. Devuelve entero positivo, sin coerciones/I/O.
# ------------------------------------------------------------
def request_id(value):
    try:
        return integer(value)
    except ValueError:
        raise SonarrError("configuration") from None


# ------------------------------------------------------------
# Convierte referencia LOCAL acreditada de Sonarr a ruta cerrada de su instancia.
# Nunca acepta URL HTTPS externa, path traversal, query libre ni un MediaCover
# perteneciente a otro ID. MediaCoverProxy conserva hash registrado por Sonarr,
# no construye hashes a partir de URLs remotas. Referencia mal formada produce
# SonarrError configuration para permitir fallback. Sin red/cliente/credenciales.
# ------------------------------------------------------------
def media_cover_path(base_url, reference, expected_series_id=None):
    base = normalize_sonarr_url(base_url)
    if not isinstance(reference, str) or len(reference) > 2048 or re.search(r'[\s\\%#]', reference):
        raise SonarrError('configuration')
    try:
        parts = urlsplit(reference)
    except ValueError:
        raise SonarrError('configuration') from None
    prefix = urlsplit(base).path
    if parts.scheme or parts.netloc or not parts.path.startswith(prefix + '/'):
        raise SonarrError('configuration')
    if parts.query and not re.fullmatch(r'lastWrite=[0-9]{1,20}', parts.query):
        raise SonarrError('configuration')
    path = parts.path[len(prefix):]
    local = re.fullmatch(r'/MediaCover/([0-9]+)/([A-Za-z0-9_-]+\.(?:jpg|png|gif))', path)
    if local:
        identifier = request_id(int(local[1]))
        if expected_series_id is None or identifier != request_id(expected_series_id):
            raise SonarrError('configuration')
        return f'/api/v3/mediacover/{identifier}/{local[2]}'
    if re.fullmatch(r'/MediaCoverProxy/[a-fA-F0-9]{64}/[A-Za-z0-9_-]+\.(?:jpg|png|gif)', path):
        return path
    raise SonarrError('configuration')


class SonarrClient:
    # ------------------------------------------------------------
    # Crea cliente por lote reutilizable, dueño de transporte/pool y cierre.
    # Config valida antes de crear recursos; no abre red hasta un método GET.
    # transport es inyección exclusiva de pruebas. Sin engine/caché/tareas.
    # ------------------------------------------------------------
    def __init__(self, base_url: str, api_key: str, *, transport=None):
        self.base_url = normalize_sonarr_url(base_url)
        self._key = validate_api_key(api_key)
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=5.0, pool=5.0),
            limits=httpx.Limits(max_connections=4, max_keepalive_connections=2),
            follow_redirects=False, trust_env=False, transport=transport,
        )

    # ------------------------------------------------------------
    # Entra en el ámbito del cliente; devuelve self sin I/O ni estado global.
    # El caller debe cerrar con async with o aclose, también ante cancelación.
    # ------------------------------------------------------------
    async def __aenter__(self):
        return self

    # ------------------------------------------------------------
    # Recibe el triple de excepción del contexto async y delega el cierre HTTP en
    # aclose. Devuelve None para no suprimir el fallo del caller, no consulta
    # Sonarr ni programa tareas; errores inesperados de cierre se propagan.
    # ------------------------------------------------------------
    async def __aexit__(self, *exc):
        await self.aclose()

    # ------------------------------------------------------------
    # Libera pool/transport del cliente y referencia de clave; idempotente HTTPX.
    # No escribe DB/archivos; errores de cierre se propagan sin datos de request.
    # ------------------------------------------------------------
    async def aclose(self):
        try:
            await self._client.aclose()
        finally:
            self._key = ""

    # ------------------------------------------------------------
    # Transporte interno sobre path constante. GET por defecto; POST solo lo
    # invoca el servicio separado de alta explícita, jamás catálogo/worker.
    # Stream crudo, sin compresión/redirects, deadline y límite declarado/real.
    # Cierra Response en todo camino. Errores HTTP/red son tipados sin URL/body;
    # CancelledError se propaga. Nunca manda cookies de respuestas anteriores.
    # ------------------------------------------------------------
    async def _read(self, path, *, params=None, limit=JSON_LIMIT, method="GET", payload=None):
        try:
            async with asyncio.timeout(DEADLINE):
                request = self._client.build_request(method, self.base_url + path, params=params, json=payload)
                request.headers.pop("cookie", None)
                request.headers.update({"X-Api-Key": self._key, "Accept-Encoding": "identity"})
                response = await self._client.send(request, stream=True, follow_redirects=False)
                try:
                    status = response.status_code
                    if status in (401, 403):
                        raise SonarrError("auth", status=status)
                    if status == 404:
                        raise SonarrError("not_found", status=status)
                    if status == 429:
                        raise SonarrError("rate_limited", status=status, retry_after=retry_delay(response.headers.get("retry-after")))
                    if 300 <= status < 400:
                        raise SonarrError("redirect", status=status)
                    if status >= 500:
                        raise SonarrError("unavailable", status=status)
                    if status not in ((200, 201) if method == 'POST' else (200,)):
                        raise SonarrError("http", status=status)
                    if response.headers.get("content-encoding", "identity").lower() != "identity":
                        raise SonarrError("protocol")
                    length = response.headers.get("content-length")
                    if length is not None and (not length.isascii() or not length.isdigit() or len(length) > 12 or int(length) > limit):
                        raise SonarrError("too_large")
                    body = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(body) + len(chunk) > limit:
                            raise SonarrError("too_large")
                        body.extend(chunk)
                    return bytes(body), response.headers.get("content-type", "").split(";", 1)[0].lower()
                finally:
                    await response.aclose()
                    self._client.cookies.clear()
        except (httpx.TimeoutException, TimeoutError):
            raise SonarrError("timeout") from None
        except httpx.RequestError:
            raise SonarrError("unavailable") from None

    # ------------------------------------------------------------
    # Obtiene JSON MIME correcto, UTF-8 y profundidad acotada antes del parser.
    # Devuelve objeto/lista sin persistirlo; errores no reflejan cuerpo remoto.
    # Escritura opcional privada comparte límites y no tiene reintentos.
    # ------------------------------------------------------------
    async def _json(self, path, params=None, *, method="GET", payload=None):
        raw, mime = await self._read("/api/v3/" + path, params=params, method=method, payload=payload)
        if mime != "application/json":
            raise SonarrError("protocol")
        try:
            depth, quoted, escaped = 0, False, False
            for char in raw:
                if quoted:
                    if escaped:
                        escaped = False
                    elif char == 92:
                        escaped = True
                    elif char == 34:
                        quoted = False
                elif char == 34:
                    quoted = True
                elif char in (91, 123):
                    depth += 1
                    if depth > 24:
                        raise ValueError()
                elif char in (93, 125):
                    depth -= 1
            return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs, parse_constant=reject_constant, parse_float=finite_float)
        except (ValueError, UnicodeError, RecursionError):
            raise SonarrError("protocol") from None

    # ------------------------------------------------------------
    # Valida referencia de arte, sin fetch ni credential forwarding. Acepta
    # rutas locales Sonarr o HTTPS remoto sin secretos como metadata solamente.
    # get_artwork admite rutas locales/proxy; el resolvedor de arte decide fallback.
    # ------------------------------------------------------------
    def artwork_reference(self, value):
        if not isinstance(value, str) or not value or len(value) > 2048 or re.search(r"[\s\\%#]", value):
            return None
        try:
            parsed = urlsplit(value)
            if parsed.username is not None or parsed.password is not None:
                return None
            if parsed.query and not re.fullmatch(r"lastWrite=\d{1,20}", parsed.query):
                return None
            if value.startswith("/") and not value.startswith("//"):
                prefix = urlsplit(self.base_url).path
                relative = parsed.path[len(prefix):] if parsed.path.startswith(prefix + "/") else ""
                if re.fullmatch(r"/(?:MediaCover/\d+/[A-Za-z0-9_-]+\.(?:jpg|png|gif)|MediaCoverProxy/[a-fA-F0-9]{64}/[A-Za-z0-9_.-]+)", relative):
                    return value
                return None
            url = httpx.URL(value)
            if url.scheme == "https" and url.host and url.port in (None, 443):
                return value
        except (ValueError, httpx.InvalidURL):
            pass
        return None

    # ------------------------------------------------------------
    # Lee status y devuelve versión mínima, no rutas internas/config del servidor.
    # Verifica app Sonarr y major 3/4 cubiertos por API v3; sin mutaciones.
    # ------------------------------------------------------------
    async def get_status(self) -> SonarrStatus:
        data = await self._json("system/status")
        if not isinstance(data, dict) or data.get("appName") != "Sonarr" or not isinstance(data.get("version"), str) or not re.fullmatch(r"\d{1,2}(?:\.\d{1,8}){2,3}", data["version"]):
            raise SonarrError("protocol")
        if data["version"].split(".")[0] not in ("3", "4"):
            raise SonarrError("unsupported")
        return SonarrStatus(version=data["version"])

    # ------------------------------------------------------------
    # Normaliza lista de series completa/lookup, con límites y IDs sin duplicar.
    # Callback de arte no hace I/O. Fila inválida aborta, no retorna parcial.
    # ------------------------------------------------------------
    def _series(self, data, *, library):
        try:
            if not isinstance(data, list):
                raise ValueError()
            rows = objects(data, 5000 if library else 100)
            results = [parse_series(row, library=library, validate_url=self.artwork_reference) for row in rows]
            if len({item.series.tvdb_id for item in results}) != len(results):
                raise ValueError()
            if library and len({item.series.sonarr_series_id for item in results}) != len(results):
                raise ValueError()
            return results
        except (ValueError, TypeError, ValidationError):
            raise SonarrError("protocol") from None

    # ------------------------------------------------------------
    # Lista biblioteca con imágenes por temporada solicitadas al servidor.
    # No añade series ni consulta releases; caller administra caché/persistencia.
    # ------------------------------------------------------------
    async def list_series(self):
        return self._series(await self._json("series", {"includeSeasonImages": "true"}), library=True)

    # ------------------------------------------------------------
    # Busca por ID EXTERNO en biblioteca, sin fallback lookup implícito. None
    # significa lista válida vacía; errores remotos/ID ajeno se diferencian.
    # ------------------------------------------------------------
    async def get_series_by_tvdb_id(self, tvdb_id: int):
        identifier = request_id(tvdb_id)
        rows = self._series(await self._json("series", {"tvdbId": identifier, "includeSeasonImages": "true"}), library=True)
        if len(rows) > 1 or any(item.series.tvdb_id != identifier for item in rows):
            raise SonarrError("protocol")
        return rows[0] if rows else None

    # ------------------------------------------------------------
    # Obtiene ficha por ID INTERNO Sonarr, conservando separación de tvdb_id.
    # Exige respuesta del ID solicitado; 404 es error not_found, no ficha vacía.
    # ------------------------------------------------------------
    async def get_series(self, sonarr_series_id: int):
        identifier = request_id(sonarr_series_id)
        data = await self._json(f"series/{identifier}", {"includeSeasonImages": "true"})
        result = self._series([data], library=True)[0]
        if result.series.sonarr_series_id != identifier:
            raise SonarrError("protocol")
        return result

    # ------------------------------------------------------------
    # Lookup explícito de nombre o tvdb:ID; Sonarr puede consultar SkyHook.
    # No presupone pertenencia/episodios locales y nunca añade series/descargas.
    # Query codificada mediante params, no interpolada como path.
    # ------------------------------------------------------------
    async def lookup_series(self, term: str):
        if not isinstance(term, str) or not term.strip() or len(term) > 500 or any(ord(c) < 32 for c in term):
            raise SonarrError("configuration")
        return self._series(await self._json("series/lookup", {"term": term.strip()}), library=False)

    # ------------------------------------------------------------
    # Lista episodios por ID INTERNO, sin episodeFile/paths ni includes extra.
    # Valida todo antes de devolver; vacío válido no implica serie inexistente:
    # El catálogo debe contrastar existencia antes de sustituir su dataset local.
    # ------------------------------------------------------------
    async def get_episodes(self, sonarr_series_id: int):
        identifier = request_id(sonarr_series_id)
        data = await self._json("episode", {"seriesId": identifier})
        try:
            if not isinstance(data, list):
                raise ValueError()
            return parse_episodes(data, identifier)
        except (ValueError, TypeError, ValidationError):
            raise SonarrError("protocol") from None

    # ------------------------------------------------------------
    # Obtiene exclusivamente MediaCover local por ID/filename cerrado, sin URL
    # arbitraria ni TVDB directo. Devuelve bytes/MIME con firma raster básica;
    # no guarda binarios, 404/HTML/SVG/límites son errores tipados.
    # ------------------------------------------------------------
    async def get_media_cover(self, sonarr_series_id: int, filename="poster.jpg") -> SonarrImage:
        identifier = request_id(sonarr_series_id)
        if not isinstance(filename, str) or not _FILE.fullmatch(filename):
            raise SonarrError("configuration")
        raw, mime = await self._read(f"/api/v3/mediacover/{identifier}/{filename}", limit=IMAGE_LIMIT)
        valid = ((mime == "image/jpeg" and raw.startswith(b"\xff\xd8\xff")) or
                 (mime == "image/png" and raw.startswith(b"\x89PNG\r\n\x1a\n")) or
                 (mime == "image/gif" and raw.startswith((b"GIF87a", b"GIF89a"))))
        if not valid:
            raise SonarrError("protocol")
        return SonarrImage(content=raw, media_type=mime)

    # ------------------------------------------------------------
    # Obtiene solo referencia local/proxy emitida por Sonarr y validada contra
    # su ID. _read confina clave, bytes y cierre; devuelve raster o error tipado.
    # El recurso remoto de temporada sin proxy NO autoriza fetch directo TVDB.
    # ------------------------------------------------------------
    async def get_artwork(self, reference, *, expected_series_id=None):
        path = media_cover_path(self.base_url, reference, expected_series_id)
        raw, mime = await self._read(path, limit=IMAGE_LIMIT)
        image = Image(raw, mime)
        if not valid_image(image):
            raise SonarrError('protocol')
        return image
