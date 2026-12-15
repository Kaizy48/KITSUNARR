"""Caché persistente de hilos del foro: un hilo se descarga una vez y se reutiliza entre fichas."""

from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

from core.app.catalog_io import catalog_session
from core.database.models import ForumThread

# Las relaciones de un hilo (secuelas, otros fansubs) cambian poco; los torrents
# nuevos de un hilo se detectan aparte porque la ficha pedida no aparece en él.
MAX_AGE = timedelta(days=7)


# ------------------------------------------------------------
# Extrae el `tid` numérico de una URL de hilo ya saneada; None si no lo hay.
# Función pura. La usa UnionFansubIndexer.get_poster.
# ------------------------------------------------------------
def thread_id(url):
    values = parse_qs(urlsplit(url or '').query).get('tid', [])
    return int(values[0]) if len(values) == 1 and values[0].isdecimal() and len(values[0]) <= 10 else None


# ------------------------------------------------------------
# Devuelve (observación, portada) de un hilo guardado si es reciente (MAX_AGE)
# y, cuando se pide una ficha concreta, si esa ficha figura en sus torrents.
# Si no, None y el caller descarga el hilo. Sesión corta de solo lectura; la
# llama get_poster mediante database_call (fuera del event loop).
# ------------------------------------------------------------
def load_thread(engine, tid, source_guid=None, *, now=None):
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    with catalog_session(engine) as session:
        row = session.get(ForumThread, tid)
        if row is None or now - row.fetched_at > MAX_AGE:
            return None
        observation = dict(row.observation)
        if source_guid is not None and int(source_guid) not in observation.get('torrent_ids', ()):
            return None
        return observation, row.poster_url


# ------------------------------------------------------------
# Guarda o reemplaza la observación verificada de un hilo y su portada, con la
# hora de descarga. Solo datos ya saneados por forum_observation. La llama
# get_poster mediante database_call tras una descarga correcta.
# ------------------------------------------------------------
def store_thread(engine, tid, observation, poster_url):
    with catalog_session(engine, write=True) as session:
        row = session.get(ForumThread, tid) or ForumThread(thread_id=tid, fetched_at=datetime.now(timezone.utc).replace(tzinfo=None))
        row.observation = dict(observation)
        row.poster_url = poster_url
        row.fetched_at = datetime.now(timezone.utc).replace(tzinfo=None)
        session.add(row)
