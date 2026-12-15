"""Observa la entrada Torznab real de la instancia de pruebas. Nunca atiende descargas."""
import contextvars
import json
import logging
import os
import re
from pathlib import Path
from urllib.parse import parse_qs

from core.app.logger import logger
from main import app
import bruto

# Caché en bruto del tracker (si directo.py la activa por entorno): lee y rellena data/tracker-bruto.
bruto.instalar()

OUTPUT = Path(os.environ['KITSUNARR_BARRIDO_DIR'])
ATTEMPT = contextvars.ContextVar('intento_barrido', default=None)
GUID_EVENT = re.compile(r'(Raspado obtenido|Raspado fallido|Ficha desde caché \(sin nuevo raspado\)|'
                        r'Ficha confirmada y worker avisado|Resultado Torznab emitido).*?\| guid=(UNF-\d+)')
NAMES = {'Raspado obtenido':'raspada', 'Raspado fallido':'fallida',
         'Ficha desde caché (sin nuevo raspado)':'cache', 'Ficha confirmada y worker avisado':'persistida',
         'Resultado Torznab emitido':'publicada'}
# Línea INFO por página: filas, aceptadas y descartadas por el prefiltro.
PAGE = re.compile(r'Página del tracker \|.*?\| filas=(\d+) \| aceptadas=(\d+) \| ya_vistas=\d+ \| descartadas=(\d+)')
ALTERNATE = re.compile(r'Identidad por nombre alternativo \| guid=(UNF-\d+) \| origen=(\w+)')
ACTIVE = OUTPUT / 'privado' / 'activa'

# Los eventos por ficha (caché, persistida, publicada) son DEBUG: la sonda los necesita,
# pero los handlers de consola y fichero siguen en INFO para no llenar el log de la campaña.
for _handler in logger.handlers:
    _handler.setLevel(logging.INFO)
logger.setLevel(logging.DEBUG)


# Añade una línea sin URLs ni claves al intento que originó el trabajo, incluso tras responder al HTTP.
def registrar(evento, valor):
    intento = ATTEMPT.get()
    if intento:
        with (OUTPUT/'trazas'/f'{intento}.jsonl').open('a', encoding='utf-8') as file:
            file.write(json.dumps([evento,valor], ensure_ascii=False)+'\n')


class Observacion(logging.Handler):
    # Selecciona eventos reales de la app y registra GUIDs, filas por página y errores del proveedor.
    def emit(self, record):
        if ATTEMPT.get():
            msg = record.getMessage()
            match = GUID_EVENT.search(msg)
            if match:
                registrar(NAMES[match[1]], match[2])
            elif page := PAGE.search(msg):
                registrar('pagina', [int(n) for n in page.groups()])
            elif alternate := ALTERNATE.search(msg):
                registrar('nombre_alternativo', [alternate[1], alternate[2]])
            elif 'Ninguna frase trajo fichas' in msg:
                registrar('reserva_amplia', 1)
            elif 'Error buscando en el indexador' in msg:
                registrar('error_indexador', 1)


logger.addHandler(Observacion())


# Reenvía el ASGI y el lifespan de producción. Registra únicamente parámetros de búsqueda admitidos
# y el estado HTTP, deniega otros paths y conserva el contexto original en los trabajos supervisados.
async def observar(scope, receive, send):
    if scope['type'] != 'http':
        return await app(scope, receive, send)
    if scope['method']=='GET' and scope['path']=='/__diagnostico/ocupada':
        from services.metadata.catalog import database_call
        from services.metadata.identity_store import pending_identities, next_identity_retry
        from services.metadata.normalization_store import pending_normalizations
        from core.database.engine import engine
        state = app.state
        busy = (bool(state.search_jobs._jobs) or bool(state.forum_discovery.pending)
                or state.identity_runner._lock.locked()
                or bool(await database_call(pending_identities, engine))
                or bool(await database_call(pending_normalizations, engine))
                or bool(await database_call(next_identity_retry, engine)))
        await send({'type':'http.response.start','status':200,'headers':[(b'content-type',b'application/json')]})
        return await send({'type':'http.response.body','body':json.dumps(busy).encode()})
    query = parse_qs(scope.get('query_string', b'').decode('ascii','replace'))
    active = ACTIVE.read_text().strip()
    caps = query.get('t') == ['caps']
    if scope['method'] != 'GET' or scope['path'] != '/api' or not (caps or re.fullmatch(r'[0-9a-f]{32}', active)):
        await send({'type':'http.response.start','status':404,'headers':[]})
        return await send({'type':'http.response.body','body':b''})
    token = ATTEMPT.set(None if caps else active)
    # Copia status y señal de parcialidad al fichero de trazas antes de transmitir la respuesta intacta.
    async def observar_salida(message):
        if message['type'] == 'http.response.start':
            partial = dict(message.get('headers', ())).get(b'x-kitsunarr-partial') == b'true'
            registrar('respuesta', [message['status'], partial])
        await send(message)
    try:
        registrar('peticion', {k:v[0] for k,v in query.items() if k in ('q','season','ep','t','tvdbid','offset')})
        return await app(scope, receive, observar_salida)
    finally:
        ATTEMPT.reset(token)
