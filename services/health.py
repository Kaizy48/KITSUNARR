"""Salud de capacidades: configuración local, trabajo y pruebas explícitas separados."""

import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import time

from sqlalchemy import func
from sqlmodel import select

from core.app.catalog_io import catalog_session
from core.app.indexers.availability import availability
from core.database.models import SystemConfig, AIConfig, IndexerConfig, TorrentCache
from services.metadata.catalog import database_call
from services.recent_uploads import feed_status


# ------------------------------------------------------------
# Crea avisos cerrados de configuración y contadores agrupados en una sesión
# breve sin red ni escrituras. No devuelve configuración, URLs ni secretos.
# Configurado no equivale a conexión correcta; opcionales OFF no son errores.
# Ausencia de Sonarr/tracker es crítica; otros avisos no bloquean la navegación.
# Incluye el estado de la consulta de últimas subidas para el indicador RSS.
# ------------------------------------------------------------
def read_health(engine):
    with catalog_session(engine) as session:
        config = session.get(SystemConfig, 1)
        ai = session.get(AIConfig, 1)
        tracker = session.exec(select(IndexerConfig.identifier).where(
            IndexerConfig.is_enabled == True).limit(1)).first() is not None
        tracker_error = session.exec(select(IndexerConfig.identifier).where(
            IndexerConfig.is_enabled == True, IndexerConfig.status == 'error').limit(1)).first() is not None
        sonarr = bool(config and config.sonarr_url and config.sonarr_key)
        internal = bool(config and config.internal_url)
        qb = bool(config and config.qbittorrent_url and config.qbittorrent_user and config.qbittorrent_password)
        ai_enabled = bool(ai and ai.is_enabled)
        ai_ready = bool(ai and ai.model_name and (ai.base_url if ai.provider == 'ollama' else ai.api_key))
        capabilities = {'identification': sonarr, 'tracker_search': tracker,
                        'client': qb, 'registration': sonarr and internal and tracker,
                        'ai': ai_enabled and ai_ready,
                        'local_catalog': True}
        feeds = feed_status(session)
        work = {}
        for name, column in (('identity', TorrentCache.identification_status),
                             ('normalization', TorrentCache.normalization_status)):
            work[name] = dict(session.exec(select(column, func.count()).group_by(column)).all())
    notices = []
    for condition, code, severity, message, capability, action, href in (
        (not sonarr, 'sonarr_missing', 'error', 'Sonarr no está configurado.', 'identification', 'Configurar Sonarr', '/config#sonarr_settings'),
        (not internal, 'internal_url_missing', 'warning', 'Falta la URL interna de KITSUNARR.', 'registration', 'Guardar URL interna', '/config#internal_settings'),
        (not tracker, 'tracker_missing', 'error', 'No hay indexadores habilitados.', 'tracker_search', 'Configurar indexadores', '/indexers'),
        (tracker_error, 'tracker_last_error', 'warning', 'El indexador falló en la última prueba.', 'tracker_search', 'Probar indexadores', '/indexers'),
        (not qb, 'client_missing', 'info', 'qBittorrent no está configurado.', 'client', 'Configurar cliente', '/config#client_settings'),
        (ai_enabled and not ai_ready, 'ai_incomplete', 'warning', 'Configuración de IA incompleta.', 'ai', 'Configurar IA', '/config#ai_settings'),
    ):
        if condition:
            notices.append(dict(code=code, severity=severity, message=message, capability=capability,
                                action=action, href=href))
    return {'capabilities': capabilities, 'notices': notices, 'work': work, 'recent_feeds': feeds,
            'checked_at': datetime.now(timezone.utc).isoformat(), 'network_tested': False}


class HealthState:
    # ------------------------------------------------------------
    # Un snapshot local de cinco segundos y cuatro sondas como máximo por app.
    # Sin tasks propias ni historial persistente; el lifespan descarta el estado.
    # ------------------------------------------------------------
    def __init__(self, engine):
        self.engine, self.cache, self.until = engine, None, 0
        self.lock = asyncio.Lock()
        self.tests = {}
        self.connection_checks = {}
        self.check_requested = asyncio.Event()
        self.checks_running = False

    # ------------------------------------------------------------
    # Serializa lectura SQL fuera del event loop; force omite TTL solo local.
    # Copia el DTO para evitar mutaciones compartidas y no contacta proveedores.
    # Avisos de sonda breves; omite ausencias ya descritas por configuración.
    # Añade el aviso «tracker no disponible» y su estado (desde, motivo, próxima
    # sonda) leyendo availability en memoria, sin red ni SQL extra.
    # database_call cierra y drena la sesión incluso al cancelar la petición.
    # ------------------------------------------------------------
    async def read(self, force=False):
        async with self.lock:
            if force or self.cache is None or time.monotonic() >= self.until:
                self.cache = await database_call(read_health, self.engine)
                self.until = time.monotonic() + 5
            result = {**deepcopy(self.cache), 'tests': deepcopy(self.tests),
                      'connection_checks': deepcopy(self.connection_checks),
                      'checks_running': self.checks_running or self.check_requested.is_set(),
                      'tracker_availability': availability.snapshot()}
            if result['tracker_availability']:
                result['notices'].insert(0, dict(code='tracker_unavailable', severity='error',
                    message='El tracker no responde (caída o mantenimiento). Torznab responde con las fichas en caché.',
                    capability='tracker_search', action='Probar indexadores', href='/indexers'))
            for service, item in self.connection_checks.items():
                if not item['success'] and item['code'] not in ('disabled', 'not_configured', 'busy', 'sonarr_url_missing', 'sonarr_key_missing'):
                    if service == 'indexer' and any(notice['code'] == 'tracker_last_error' for notice in result['notices']):
                        continue
                    label = {'indexer': 'Indexador', 'sonarr': 'Sonarr', 'ai': 'IA', 'qbittorrent': 'qBittorrent'}[service]
                    result['notices'].append(dict(code='connection_' + service, severity='warning',
                        message=f'{label}: última prueba fallida.',
                        action='Revisar configuración', href='/indexers' if service == 'indexer' else '/config#' + {'ai': 'ai_settings', 'qbittorrent': 'client_settings', 'sonarr': 'sonarr_settings'}[service]))
            return result

    # ------------------------------------------------------------
    # Cuatro slots efímeros, última ejecución y último éxito separados. Sin secretos
    # ni historial ilimitado; un fallo conserva la hora de éxito anterior.
    # ------------------------------------------------------------
    def record_connection(self, service, result):
        if service not in ('indexer', 'sonarr', 'ai', 'qbittorrent'):
            return
        now = datetime.now(timezone.utc).isoformat()
        previous = self.connection_checks.get(service, {})
        self.connection_checks[service] = {**result, 'checked_at': now,
            'last_success_at': now if result['success'] else previous.get('last_success_at')}

    # ------------------------------------------------------------
    # Guarda solo resultado booleano y hora de un test explícito del formulario.
    # No acredita configuración guardada ni conserva texto/URLs/secretos remotos.
    # Lista cerrada limita memoria; reinicio elimina estos resultados históricos.
    # ------------------------------------------------------------
    def record(self, service, result):
        if service in ('sonarr', 'qbittorrent', 'ai'):
            self.tests[service] = {'success': result.get('success') is True,
                'checked_at': datetime.now(timezone.utc).isoformat(), 'scope': 'form'}
            self.until = 0


# ------------------------------------------------------------
# Hook optativo para handlers usados también directamente en tests/compatibilidad.
# Registra un DTO ya saneado si existe runtime; devuelve el mismo resultado.
# ------------------------------------------------------------
def record_test(request, service, result):
    state = getattr(request.app.state, 'health_state', None) if request is not None else None
    if state is not None:
        state.record(service, result)
    return result
