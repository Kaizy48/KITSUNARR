"""Caché en bruto de las respuestas del tracker para barridos y reproducciones.

Se instala solo dentro del KITSUNARR aislado del barrido (sonda.py). Envuelve `ScrapePacer.get`, la
única puerta de páginas de Union Fansub (listados browse.php, details, listas AJAX de archivos y foro),
y guarda cada respuesta 200 en `data/tracker-bruto/` (ignorada por Git): el cuerpo comprimido más una
línea de índice con URL saneada, tipo, consulta/página, fecha y tamaño. Nunca guarda cabeceras de
petición, cookies ni parámetros con aspecto de credencial.

Modos (`KITSUNARR_BARRIDO_BRUTO_MODO`): `reutilizar` sirve desde la caché si existe y, si no, consulta
y guarda; `grabar` consulta siempre y sobrescribe (refresco); `no` desactiva la caché. Un acierto de
caché no pasa por el ritmo de raspado porque no toca la red.
"""
from datetime import datetime
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

_SECRET = re.compile(r'pass|key|token|auth|sid|hash|secret|cookie|login|pwd', re.I)
_TRACKER = re.compile(r'(?:^|\.)unionfansub\.com$', re.I)


# ------------------------------------------------------------
# URL canónica para indexar: esquema/host en minúsculas, parámetros ordenados y sin los que parecen
# credenciales. Entrada: URL absoluta. Salida: texto saneado (se guarda tal cual en el índice).
# La usan: TrackerCache.load y TrackerCache.store.
# ------------------------------------------------------------
def canonical(url):
    parts = urlsplit(str(url))
    query = sorted((k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not _SECRET.search(k))
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower().rsplit('@', 1)[-1], parts.path, urlencode(query), ''))


# ------------------------------------------------------------
# Clasifica la petición para el índice (listado, ficha, archivos, foro u otra) y extrae consulta y
# página si las hay. Puro.
# La usa: TrackerCache.store.
# ------------------------------------------------------------
def describe(url):
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    path = parts.path.rsplit('/', 1)[-1].lower()
    kind = ('listado' if path.startswith('browse') else 'ficha' if path.startswith('details')
            else 'foro' if 'foro' in parts.netloc or path.startswith('showthread') else
            'archivos' if 'ajax' in path or 'file' in path else 'otra')
    return kind, query.get('search') or query.get('q'), query.get('page')


# ------------------------------------------------------------
# Caché en disco de respuestas del tracker (cuerpo gzip + metadatos + índice jsonl). La crea instalar();
# load/store la consultan desde el sustituto de ScrapePacer.get.
# ------------------------------------------------------------
class TrackerCache:
    # ------------------------------------------------------------
    # Raíz de la caché y modo. Crea la carpeta con permisos del umask del proceso (0o077 en barrido).
    # Sin dependencias internas en este módulo.
    # ------------------------------------------------------------
    def __init__(self, root, mode='reutilizar'):
        if mode not in ('reutilizar', 'grabar', 'no'):
            raise ValueError('Modo de caché del tracker inválido.')
        self.root, self.mode = Path(root), mode
        (self.root / 'cuerpos').mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------
    # Ruta del cuerpo para una URL canónica (sha256, repartido en subcarpetas de dos caracteres).
    # La usan: load y store.
    # ------------------------------------------------------------
    def path(self, key):
        digest = hashlib.sha256(key.encode()).hexdigest()
        return self.root / 'cuerpos' / digest[:2] / f'{digest}.gz'

    # ------------------------------------------------------------
    # Devuelve una httpx.Response reconstruida desde la caché o None. Solo GET al tracker en modo
    # reutilizar. La respuesta conserva content-type y lleva la cabecera x-kitsunarr-bruto.
    # Usa: canonical y path. La usa: el sustituto get de instalar().
    # ------------------------------------------------------------
    def load(self, url):
        if self.mode != 'reutilizar' or not _TRACKER.search(urlsplit(str(url)).hostname or ''):
            return None
        key = canonical(url)
        body = self.path(key)
        meta = body.with_suffix('.json')
        if not body.exists() or not meta.exists():
            return None
        info = json.loads(meta.read_text(encoding='utf-8'))
        return httpx.Response(info['estado'], headers={'content-type': info.get('tipo_contenido') or 'text/html',
                              'x-kitsunarr-bruto': info['fecha']}, content=gzip.decompress(body.read_bytes()),
                              request=httpx.Request('GET', str(url)))

    # ------------------------------------------------------------
    # Guarda una respuesta 200 del tracker (cuerpo gzip + metadatos) y añade una línea al índice.
    # Redirecciones, 4xx/5xx y 429 no se guardan: no son datos estables del tracker.
    # Usa: canonical, describe y path. La usa: el sustituto get de instalar().
    # ------------------------------------------------------------
    def store(self, url, response):
        if self.mode == 'no' or response.status_code != 200 or not _TRACKER.search(urlsplit(str(url)).hostname or ''):
            return
        key = canonical(url)
        body = self.path(key)
        body.parent.mkdir(exist_ok=True)
        content = response.content
        kind, search, page = describe(key)
        info = dict(url=key, tipo=kind, consulta=search, pagina=page, estado=response.status_code,
                    tipo_contenido=response.headers.get('content-type'), bytes=len(content),
                    fecha=datetime.now().astimezone().isoformat(timespec='seconds'))
        tmp = body.with_suffix('.tmp')
        tmp.write_bytes(gzip.compress(content))
        tmp.replace(body)
        body.with_suffix('.json').write_text(json.dumps(info, ensure_ascii=False), encoding='utf-8')
        with (self.root / 'indice.jsonl').open('a', encoding='utf-8') as index:
            index.write(json.dumps(info, ensure_ascii=False) + '\n')


# ------------------------------------------------------------
# Envuelve ScrapePacer.get con la caché indicada por entorno (KITSUNARR_BARRIDO_BRUTO y _MODO). Sin
# variable no hace nada. Un acierto evita red y espera; un fallo consulta con el ritmo normal y guarda.
# Usa: TrackerCache (load/store). La usan: sonda.py (arranque del KITSUNARR aislado).
# ------------------------------------------------------------
def instalar():
    root = os.environ.get('KITSUNARR_BARRIDO_BRUTO')
    mode = os.environ.get('KITSUNARR_BARRIDO_BRUTO_MODO', 'reutilizar')
    if not root or mode == 'no':
        return None
    from core.app.indexers.pacing import ScrapePacer
    cache = TrackerCache(root, mode)
    original = ScrapePacer.get

    # Sustituto de ScrapePacer.get: sirve la caché o delega en el original y guarda la respuesta.
    # Usa: TrackerCache.load/store y el ScrapePacer.get original. Sustituye a ScrapePacer.get.
    async def get(self, client, url, **kwargs):
        cached = cache.load(url)
        if cached is not None:
            return cached
        response = await original(self, client, url, **kwargs)
        cache.store(url, response)
        return response
    ScrapePacer.get = get
    return cache
