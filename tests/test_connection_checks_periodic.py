"""Sondas sin red: contratos de ping, configuración y periodicidad."""

import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from sqlmodel import SQLModel, Session

from core.app.encrypt import encrypt_secret
from core.database.connection import create_sqlite_engine
from core.database.models import AIConfig, IndexerConfig, SystemConfig
from services import connection_checks as checks
from services.health import HealthState
from services.ai.identity import IdentityAIError


class ConnectionChecksTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Cada test recibe SQLite desechable y cleanup anterior a tablas/config.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory(prefix='kitsunarr-probes-')
        self.addCleanup(folder.cleanup)
        self.engine = create_sqlite_engine(Path(folder.name) / 'test.db')
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)

    # IA OFF/qB ausente no hacen llamadas; qB configurado solo usa test existente.
    # El registro conserva cuatro slots cerrados y no expone credenciales.
    async def test_eligible_services_and_qbittorrent(self):
        state = HealthState(self.engine)
        ai = SimpleNamespace(infer=AsyncMock())
        with Session(self.engine) as session:
            session.add(AIConfig(is_enabled=False, provider='ollama'))
            session.commit()
        with patch('services.torrent.qbittorrent.test_qbittorrent_connection', new_callable=AsyncMock) as qb:
            await checks.check_round(self.engine, state, ai)
            qb.assert_not_awaited(); ai.infer.assert_not_awaited()
            with Session(self.engine) as session:
                session.add(SystemConfig(api_key='fake', qbittorrent_url='http://qb.test',
                    qbittorrent_user='demo', qbittorrent_password=encrypt_secret('fake')))
                session.commit()
            qb.return_value = {'success': True, 'message': 'Ignored remote text'}
            await checks.check_round(self.engine, state, ai)
            qb.assert_awaited_once_with('http://qb.test', 'demo', 'fake')
        self.assertTrue(state.connection_checks['qbittorrent']['success'])
        self.assertEqual(len(state.connection_checks), 4)
        self.assertNotIn('fake', json.dumps(state.connection_checks))

    # POST solicita trabajo de lifespan sin tareas por request. Ronda activa no
    # encola otra; cancelación drena la única tarea y retira marca running.
    async def test_explicit_refresh_coalesces_and_shutdown(self):
        from fastapi import FastAPI
        from api.ui.health import router
        state = HealthState(self.engine)
        app = FastAPI(); app.state.health_state = state; app.include_router(router)
        entered = asyncio.Event()
        # ------------------------------------------------------------
        # Mantiene una ronda simulada activa hasta que el test cancela lifespan.
        # ------------------------------------------------------------
        async def round_wait(*args):
            entered.set()
            await asyncio.Event().wait()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
            with patch.object(checks, 'check_round', side_effect=round_wait) as probe:
                task = asyncio.create_task(checks.run_checks(self.engine, state, None))
                try:
                    self.assertEqual((await client.post('/api/ui/system/health/check')).status_code, 202)
                    await asyncio.wait_for(entered.wait(), 2)
                    await client.post('/api/ui/system/health/check')
                    self.assertTrue((await client.get('/api/ui/system/health')).json()['checks_running'])
                    self.assertFalse(state.check_requested.is_set())
                    self.assertEqual(probe.await_count, 1)
                finally:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
        self.assertFalse(state.checks_running)

    # ------------------------------------------------------------
    # GET autenticado de modelo, nunca POST/generación, en los dos proveedores.
    # ------------------------------------------------------------
    async def test_cloud_get_only(self):
        for provider in ('openai', 'gemini'):
            # ------------------------------------------------------------
            # Handler HTTP falso comprueba método/destino/clave y devuelve
            # metadatos.
            # ------------------------------------------------------------
            def handle(request):
                self.assertEqual(request.method, 'GET')
                self.assertNotIn('fake-secret', str(request.url))
                self.assertEqual(request.headers.get('authorization') if provider == 'openai' else request.headers.get('x-goog-api-key'),
                                 'Bearer fake-secret' if provider == 'openai' else 'fake-secret')
                return httpx.Response(200, json={'id': 'test-model', 'name': 'models/test-model'})
            config = AIConfig(provider=provider, model_name='test-model', api_key=encrypt_secret('fake-secret'))
            await checks.cloud_ping(config, transport=httpx.MockTransport(handle))

    # ------------------------------------------------------------
    # Error de auth/protocolo jamás refleja body remoto ni produce reintento.
    # ------------------------------------------------------------
    async def test_cloud_errors_safe(self):
        for status, body, code in ((401, {'secret': 'PRIVATE'}, 'auth'), (429, {}, 'rate_limited'), (200, {'id': 'another'}, 'protocol')):
            # ------------------------------------------------------------
            # Respuesta fija inyectada, sin sockets reales.
            # ------------------------------------------------------------
            def handle(request):
                return httpx.Response(status, json=body)
            with self.assertRaises(IdentityAIError) as caught:
                await checks.cloud_ping(AIConfig(provider='openai', model_name='test', api_key=encrypt_secret('fake')),
                                        transport=httpx.MockTransport(handle))
            self.assertEqual(caught.exception.code, code)
            self.assertNotIn('PRIVATE', str(caught.exception))

    # ------------------------------------------------------------
    # Se conserva último éxito tras un fallo; solo tres slots y copia de lectura.
    # ------------------------------------------------------------
    async def test_health_last_success_and_bounded_slots(self):
        state = HealthState(self.engine)
        state.record_connection('sonarr', {'success': True, 'code': 'ok', 'kind': 'connection'})
        success = state.connection_checks['sonarr']['last_success_at']
        state.record_connection('sonarr', {'success': False, 'code': 'auth', 'kind': 'connection'})
        state.record_connection('unknown', {'success': True})
        data = await state.read()
        self.assertEqual(data['connection_checks']['sonarr']['last_success_at'], success)
        self.assertEqual(len(state.connection_checks), 1)
        self.assertTrue(any(n['code'] == 'connection_sonarr' for n in data['notices']))
        data['connection_checks']['sonarr']['code'] = 'tampered'
        self.assertEqual(state.connection_checks['sonarr']['code'], 'auth')

    # La versión procede del contrato validado SonarrStatus, no de texto remoto
    # libre. Se registra junto a fecha/éxito sin añadir una petición extra.
    async def test_sonarr_version_from_successful_probe(self):
        state = HealthState(self.engine)
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get_status.return_value = SimpleNamespace(version='4.0.20.3014')
        # ------------------------------------------------------------
        # Configuración fija para la lectura y revalidación, sin secretos reales.
        # ------------------------------------------------------------
        def settings(engine, service):
            return ('http://sonarr.test', 'fake') if service == 'sonarr' else [] if service == 'indexer' else None
        with patch.object(checks, 'settings', settings), patch.object(checks, 'SonarrClient', return_value=client):
            await checks.check_round(self.engine, state, SimpleNamespace())
        self.assertTrue(state.connection_checks['sonarr']['success'])
        self.assertEqual(state.connection_checks['sonarr']['version'], '4.0.20.3014')
        client.get_status.assert_awaited_once()

    # ------------------------------------------------------------
    # Login reutilizado tras cookie fallida; guardas protegen configuración
    # editada.
    # ------------------------------------------------------------
    async def test_tracker_login_and_configuration_guard(self):
        with Session(self.engine) as session:
            session.add(IndexerConfig(identifier='unionfansub', name='Union Fansub', auth_type='login',
                                      username='test', password=encrypt_secret('fake'))); session.commit()
        rows = checks.settings(self.engine, 'indexer')
        instance = SimpleNamespace(test_connection=AsyncMock(side_effect=[False, True]), login=AsyncMock(return_value='renewed'))
        with patch.object(checks.indexer_manager, 'get_indexer', return_value=instance):
            self.assertTrue((await checks.check_trackers(self.engine, rows))['success'])
        self.assertFalse(checks.save_tracker_result(self.engine, rows[0], False, 'stale'))
        with Session(self.engine) as session:
            self.assertEqual(session.get(IndexerConfig, 'unionfansub').status, 'ok')

    # Una ronda seguida de espera8h; Ollama hace inferencia, cloud solo ping.
    # Cancelación controlada evita relojes reales/tareas pendientes.
    async def test_interval_and_provider_modes(self):
        for provider in ('ollama', 'openai'):
            state = HealthState(self.engine)
            config = AIConfig(provider=provider, model_name='fake')
            ai = SimpleNamespace(infer=AsyncMock())
            # ------------------------------------------------------------
            # Config ficticia cerrada; Sonarr sin configurar no bloquea sonda IA.
            # ------------------------------------------------------------
            def settings(engine, service):
                if service == 'sonarr':
                    raise ValueError('not configured')
                return [] if service == 'indexer' else None if service == 'qbittorrent' else config
            with patch.object(checks, 'settings', settings), patch.object(checks, 'cloud_ping', new_callable=AsyncMock) as ping:
                await checks.check_round(self.engine, state, ai)
            self.assertEqual(checks.INTERVAL, 28800)
            self.assertTrue(state.connection_checks['ai']['success'])
            self.assertEqual(ai.infer.await_count, int(provider == 'ollama'))
            self.assertEqual(ping.await_count, int(provider == 'openai'))
