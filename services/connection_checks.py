"""Sondas periódicas de configuración guardada, sin generaciones cloud."""

import asyncio
import json
import re

import httpx
from sqlmodel import select

from core.app.catalog_io import catalog_session
from core.app.encrypt import decrypt_secret, encrypt_secret
from core.app.indexers.manager import indexer_manager
from core.app.indexers.availability import availability
from core.app.logger import logger
from core.database.models import IndexerConfig, SystemConfig
from services.ai.runtime import load_config
from services.ai.identity import IdentityAIError
from services.arr.sonarr_client import SonarrClient
from services.metadata.catalog import database_call
from services.metadata.catalog_store import credentials

INTERVAL = 8 * 60 * 60


# ------------------------------------------------------------
# Copia configuración mínima fuera de sesiones HTTP. La copia permanece solo
# en RAM de la sonda; nunca llega a logs/DTO. Ausencia es estado no configurado.
# ------------------------------------------------------------
def settings(engine, service):
    with catalog_session(engine) as session:
        if service == 'sonarr':
            return credentials(session)
        if service == 'indexer':
            return [row.model_dump() for row in session.exec(select(IndexerConfig).where(
                IndexerConfig.is_enabled == True).order_by(IndexerConfig.identifier)).all()]
        if service == 'qbittorrent':
            row = session.get(SystemConfig, 1)
            if not row or not all((row.qbittorrent_url, row.qbittorrent_user, row.qbittorrent_password)):
                return None
            return row.qbittorrent_url, row.qbittorrent_user, decrypt_secret(row.qbittorrent_password)
    return load_config(engine, manual=True)


# ------------------------------------------------------------
# Guarda cookie renovada/resultado solo si nadie editó el tracker durante HTTP.
# Una sesión corta por tracker; no resurrecta borrados ni acredita otra cuenta.
# ------------------------------------------------------------
def save_tracker_result(engine, snapshot, success, cookie):
    with catalog_session(engine, write=True) as session:
        row = session.get(IndexerConfig, snapshot['identifier'])
        if row is None or row.model_dump() != snapshot:
            return False
        row.status = 'ok' if success else 'error'
        if cookie:
            row.cookie_string = encrypt_secret(cookie)
        session.add(row)
    return True


# ------------------------------------------------------------
# Reutiliza test_connection/login del indexador, sin sesión SQLite en red.
# No reintenta indefinidamente; máximo una renovación. Devuelve éxito o código
# cerrado; desconocido/configuración modificada no cuenta como conexión válida.
# Con el tracker caído (availability) no intenta renovar la sesión: la cookie no
# es el problema y el login solo añadiría peticiones a un servidor caído.
# ------------------------------------------------------------
async def check_trackers(engine, rows):
    if not rows:
        return {'success': False, 'code': 'not_configured'}
    success = True
    for row in rows:
        instance = indexer_manager.get_indexer(row['identifier'])
        if instance is None:
            success = False
            continue
        cookie = decrypt_secret(row['cookie_string']) if row['cookie_string'] else ''
        ok = await instance.test_connection(cookie)
        renewed = None
        down = availability.is_down(row['identifier'])
        if not ok and not down and row['auth_type'] == 'login' and row['username'] and row['password']:
            renewed = await instance.login(row['username'], decrypt_secret(row['password']))
            if renewed:
                ok = await instance.test_connection(renewed)
        unchanged = await database_call(save_tracker_result, engine, row, ok, renewed)
        success = success and ok and unchanged
    if not success and any(availability.is_down(row['identifier']) for row in rows):
        return {'success': False, 'code': 'tracker_unavailable'}
    return {'success': bool(success), 'code': 'ok' if success else 'tracker_failed'}


# ------------------------------------------------------------
# GET del modelo OpenAI/Gemini: comprueba acceso, NO inferencia ni cuota de tokens.
# Hosts fijos, modelo validado, límite 64KiB/20s, sin redirects/proxy del entorno.
# No publica cuerpo/clave; 401/403,429 y protocolo se distinguen con códigos.
# ------------------------------------------------------------
async def cloud_ping(config, *, transport=None):
    model = config.model_name.removeprefix('models/')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}', model):
        raise IdentityAIError('configuration')
    key = decrypt_secret(config.api_key)
    if not key or not key.isascii() or any(ord(c) < 33 for c in key):
        raise IdentityAIError('configuration')
    if config.provider == 'openai':
        url, headers, field, expected = 'https://api.openai.com/v1/models/' + model, {'Authorization': 'Bearer ' + key}, 'id', model
    elif config.provider == 'gemini':
        url, headers, field, expected = 'https://generativelanguage.googleapis.com/v1beta/models/' + model, {'x-goog-api-key': key}, 'name', 'models/' + model
    else:
        raise IdentityAIError('configuration')
    async with asyncio.timeout(20):
        async with httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False, timeout=15) as client:
            async with client.stream('GET', url, headers={**headers, 'Accept-Encoding': 'identity'}) as response:
                if response.status_code != 200:
                    raise IdentityAIError('auth' if response.status_code in (401, 403) else
                        'rate_limited' if response.status_code == 429 else 'model' if response.status_code == 404 else 'unavailable')
                if response.headers.get('content-type', '').split(';')[0].strip() != 'application/json':
                    raise IdentityAIError('protocol')
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > 65536:
                        raise IdentityAIError('limit')
                    body.extend(chunk)
    try:
        result = json.loads(body)
        if not isinstance(result, dict) or result.get(field) != expected:
            raise ValueError()
    except (ValueError, TypeError, RecursionError):
        raise IdentityAIError('protocol') from None


# ------------------------------------------------------------
# Una ronda secuencial cada 8h, primera tras 30s o bajo petición explícita de UI.
# Event coalesce peticiones; una sola tarea de lifespan evita rondas solapadas.
# Desactivados/sin configurar no envían HTTP; qB solo login y versión, sin altas.
# Ollama comparte inferencia/carga fría existente; cloud solo GET. Revalida
# configuración antes de registrar. Cancelación cierra clientes y se propaga.
# Estado acotado en HealthState; conserva versión Sonarr validada por el cliente,
# no su respuesta completa. No crea tareas por visita de la WebUI.
# ------------------------------------------------------------
async def run_checks(engine, state, ai):
    delay = 30
    while True:
        try:
            await asyncio.wait_for(state.check_requested.wait(), timeout=delay)
        except TimeoutError:
            pass
        state.check_requested.clear()
        state.checks_running = True
        try:
            await check_round(engine, state, ai)
        finally:
            state.checks_running = False
        delay = INTERVAL


# ------------------------------------------------------------
# Ejecuta sondas elegibles de configuración guardada. Revalida tras I/O y publica
# solo resultados cerrados; un fallo aislado no impide probar el resto. Cancelar
# propaga al cliente y el lifespan drena la ronda. Cloud no genera tokens.
# ------------------------------------------------------------
async def check_round(engine, state, ai):
    for service in ('indexer', 'sonarr', 'qbittorrent', 'ai'):
        result = {'success': False, 'code': 'unavailable', 'kind': 'connection'}
        try:
            snapshot = await database_call(settings, engine, service)
            async with asyncio.timeout(330):
                if service == 'indexer':
                    result.update(await check_trackers(engine, snapshot))
                elif service == 'sonarr':
                    async with SonarrClient(*snapshot) as client:
                        status = await client.get_status()
                    result.update(success=True, code='ok', version=status.version)
                elif service == 'qbittorrent':
                    if snapshot is None:
                        result.update(code='not_configured')
                    else:
                        from services.torrent.qbittorrent import test_qbittorrent_connection
                        checked = await test_qbittorrent_connection(*snapshot)
                        result.update(success=checked.get('success') is True,
                            code='ok' if checked.get('success') is True else checked.get('code')
                            if checked.get('code') in ('auth', 'forbidden', 'timeout', 'protocol', 'configuration') else 'unavailable')
                elif snapshot is None:
                    result.update(code='disabled')
                else:
                    result['kind'] = 'inference' if snapshot.provider == 'ollama' else 'connection'
                    if snapshot.provider == 'ollama':
                        await ai.infer(snapshot, 'Prueba de conexión', '', ())
                    else:
                        await cloud_ping(snapshot)
                    result.update(success=True, code='ok')
                if service != 'indexer' and await database_call(settings, engine, service) != snapshot:
                    result.update(success=False, code='changed')
        except Exception as error:
            code = getattr(error, 'code', 'unavailable')
            result.update(success=False, code=code if code in (
                'busy', 'auth', 'timeout', 'configuration', 'model', 'protocol', 'rate_limited',
                'sonarr_url_missing', 'sonarr_key_missing', 'sonarr_endpoint') else 'unavailable')
        state.record_connection(service, result)
        logger.info('Prueba automática | servicio=%s | resultado=%s | tipo=%s',
            service, result['code'], result['kind'], extra={'category': 'SYSTEM'})
