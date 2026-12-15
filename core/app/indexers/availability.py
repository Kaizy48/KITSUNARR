"""Disponibilidad del tracker: distingue caída, consulta rechazada y respuesta válida."""

import re
import time
from datetime import datetime, timezone

from bs4 import BeautifulSoup

from core.app.indexers.base import IndexerSearchError
from core.app.logger import logger


class TrackerUnavailable(IndexerSearchError):
    """El tracker no responde con sus páginas: caída, mantenimiento o error de servidor."""


class TrackerQueryRejected(IndexerSearchError):
    """El tracker está operativo pero no pudo procesar esta consulta concreta."""


# ------------------------------------------------------------
# Indica si el HTML es una página propia del tracker: trae el marco de
# navegación de una sesión iniciada (enlace a browse.php y a cerrar sesión) o
# alguna de sus estructuras de contenido (tabla de resultados, aviso de búsqueda
# vacía, tabla de ficha). Todas las páginas reales de listado y de ficha cumplen
# ambas cosas; las páginas de error del servidor (PHP, Redis, proxy) ninguna.
# Función pura sobre el texto, sin red ni logging. La usan
# UnionFansubIndexer._tracker_get y UnionFansubIndexer.test_connection.
# ------------------------------------------------------------
def has_site_chrome(html):
    soup = BeautifulSoup(html or '', 'lxml')
    browse = soup.find('a', href=re.compile(r'(?:^|/)browse\.php', re.I)) is not None
    logout = soup.find('a', href=re.compile(r'logout', re.I)) is not None
    if browse and logout:
        return True
    if soup.find('table', class_=('tlist', 'ficha')) is not None:
        return True
    return 'no se ha encontrado nada' in soup.get_text(' ', strip=True).lower()


class TrackerAvailability:
    # ------------------------------------------------------------
    # Estado en memoria por tracker: caído o no, desde cuándo y cuándo se permite
    # la siguiente sonda. La espera crece 30 s, 60 s, 120 s… hasta 10 min. Reloj
    # inyectable para las pruebas. Sin red ni SQL; el estado se pierde al reiniciar.
    # La usan _tracker_get, test_connection, search_context_indexer, Torznab,
    # las pruebas de conexión y HealthState mediante la instancia global `availability`.
    # ------------------------------------------------------------
    def __init__(self, *, clock=time.monotonic, base_seconds=30, max_seconds=600):
        self.clock, self.base, self.max = clock, base_seconds, max_seconds
        self.state = {}

    # ------------------------------------------------------------
    # True si el tracker está marcado como caído y su espera no ha vencido: las
    # peticiones se cortan sin tocar la red. Vencida la espera deja pasar la
    # siguiente petición como sonda. La usa _tracker_get antes de cada GET.
    # ------------------------------------------------------------
    def blocked(self, name):
        item = self.state.get(name)
        return bool(item and self.clock() < item['retry_at'])

    # ------------------------------------------------------------
    # True si la última observación del tracker fue una caída, haya vencido o no
    # la espera. La usan Torznab (respuesta desde caché), las pruebas de conexión
    # (no renovar la sesión) y HealthState (aviso en la WebUI).
    # ------------------------------------------------------------
    def is_down(self, name):
        return name in self.state

    # ------------------------------------------------------------
    # Registra una caída y alarga la espera. Solo el primer fallo de una racha se
    # registra como WARNING para no repetir líneas mientras dure la caída.
    # La usan _tracker_get y test_connection.
    # ------------------------------------------------------------
    def mark_down(self, name, reason):
        item = self.state.get(name)
        failures = (item['failures'] + 1) if item else 1
        wait = min(self.base * 2 ** (failures - 1), self.max)
        self.state[name] = dict(failures=failures, retry_at=self.clock() + wait, reason=reason,
            since=item['since'] if item else datetime.now(timezone.utc).isoformat())
        if item is None:
            logger.warning('Tracker no disponible; peticiones en pausa | tracker=%s | motivo=%s | reintento_s=%s',
                name, reason, wait, extra={'category': 'INDEXER'})

    # ------------------------------------------------------------
    # Borra la caída tras una respuesta válida y lo registra una sola vez.
    # La usan _tracker_get y test_connection.
    # ------------------------------------------------------------
    def mark_up(self, name):
        if self.state.pop(name, None) is not None:
            logger.info('Tracker disponible de nuevo | tracker=%s', name, extra={'category': 'INDEXER'})

    # ------------------------------------------------------------
    # Copia del estado para la WebUI: desde cuándo, motivo y segundos hasta la
    # próxima sonda. Sin secretos ni URLs. La usa HealthState.read.
    # ------------------------------------------------------------
    def snapshot(self):
        now = self.clock()
        return {name: dict(since=item['since'], reason=item['reason'],
                           retry_in=max(0, round(item['retry_at'] - now)))
                for name, item in self.state.items()}


availability = TrackerAvailability()
