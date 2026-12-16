"""Frontera raster: destinos tracker cerrados, sin credenciales entre hosts."""

from dataclasses import dataclass
from urllib.parse import urlsplit
import asyncio
import re

import httpx

MAX_BYTES = 12 * 1024 * 1024
TRACKER_HOSTS = frozenset({'torrent.unionfansub.com', 'foro.unionfansub.com', 'galeria.unionfansub.com', 'static.unionfansub.com'})


@dataclass(frozen=True)
class Image:
    content: bytes
    media_type: str


# ------------------------------------------------------------
# Valida MIME, tamaño y firma raster básica antes de servir/persistir bytes.
# Sin decodificar píxeles ni I/O; no equivale a validación completa del formato.
# ------------------------------------------------------------
def valid_image(image):
    body, mime = image.content, image.media_type
    if not body or len(body) > MAX_BYTES:
        return False
    return ((mime == 'image/jpeg' and body.startswith(b'\xff\xd8\xff')) or
            (mime == 'image/png' and body.startswith(b'\x89PNG\r\n\x1a\n')) or
            (mime == 'image/gif' and body.startswith((b'GIF87a', b'GIF89a'))) or
            (mime == 'image/webp' and len(body) >= 12 and body[:4] == b'RIFF' and body[8:12] == b'WEBP') or
            (mime == 'image/avif' and len(body) >= 12 and body[4:12] in (b'ftypavif', b'ftypavis')))


# ------------------------------------------------------------
# Admite únicamente HTTPS tracker exacto sin userinfo/puerto/query/controles.
# Query se rechaza deliberadamente: este resolvedor no es un proxy arbitrario.
# Devuelve la misma URL, sin codificarla, para que se pueda validar más de una vez.
# No hace DNS; hosts allowlisted son frontera de confianza del proveedor.
# ------------------------------------------------------------
def tracker_url(value):
    if not isinstance(value, str) or not value or len(value) > 2048 or re.search(r'[\s\\%?#]', value):
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme != 'https' or parts.hostname not in TRACKER_HOSTS or parts.username is not None or parts.password is not None or parts.port is not None:
            return None
        httpx.URL(value)
        return value
    except (ValueError, httpx.InvalidURL):
        return None


# ------------------------------------------------------------
# Descarga una imagen tracker desde referencia validada, máximo tres redirects
# al MISMO host y 12 MiB raw; no TVDB directo ni cookies a otros orígenes.
# No envía Referer: el host de imágenes no lo necesita;
# cookie inválida se omite. Cliente/stream cierran en error/cancelación. Image o None
# ante fallo esperado; errores nunca incluyen URL/cookie/cuerpo remoto.
# ------------------------------------------------------------
async def fetch_tracker_image(url, cookie='', *, transport=None):
    current = tracker_url(url)
    if current is None:
        return None
    original_host = urlsplit(current).hostname
    try:
        async with asyncio.timeout(15), httpx.AsyncClient(
                timeout=httpx.Timeout(8, connect=4), follow_redirects=False,
                trust_env=False, transport=transport) as client:
            for _ in range(4):
                client.cookies.clear()
                headers = {'Accept-Encoding': 'identity'}
                if cookie and original_host != 'static.unionfansub.com' and '\r' not in cookie and '\n' not in cookie:
                    headers['Cookie'] = cookie
                async with client.stream('GET', current, headers=headers) as response:
                    if response.status_code in (301, 302, 303, 307, 308):
                        location = response.headers.get('location')
                        target = tracker_url(str(response.url.join(location))) if location else None
                        if target is None or urlsplit(target).hostname != original_host:
                            return None
                        current = target
                        continue
                    if response.status_code != 200 or response.headers.get('content-encoding', 'identity').lower() != 'identity':
                        return None
                    length = response.headers.get('content-length')
                    if length is not None and (not length.isascii() or not length.isdecimal() or len(length) > 12 or int(length) > MAX_BYTES):
                        return None
                    data = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(data) + len(chunk) > MAX_BYTES:
                            return None
                        data.extend(chunk)
                    image = Image(bytes(data), response.headers.get('content-type', '').split(';')[0].strip().lower())
                    return image if valid_image(image) else None
    except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError):
        return None
    return None
