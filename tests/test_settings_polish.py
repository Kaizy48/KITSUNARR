"""Ajustes verticales y persistencia separada de integración externa."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import httpx
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from bs4 import BeautifulSoup
from sqlmodel import Session, SQLModel
from core.database.connection import create_sqlite_engine
from core.database.models import AIConfig, SystemConfig
from core.app.encrypt import decrypt_secret
from api.ui import system, views


class SettingsBehaviorTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # DB temporal, sin Sonarr/Radarr/cliente real; cierre de todos los recursos.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory(prefix='settings-polish-')
        self.addCleanup(folder.cleanup)
        self.engine = create_sqlite_engine(Path(folder.name) / 'test.db')
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(SystemConfig(api_key='test-only'))
            session.commit()
        app = FastAPI()
        app.include_router(system.router)
        self.enterContext(patch.object(system, 'engine', self.engine))
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test')
        self.addAsyncCleanup(self.client.aclose)

    # Render real en instalación nueva/Ollama/cloud: cuotas visibles fuera de
    # avanzados, ceros y rango válidos. Lectura no crea ni modifica config SQL.
    async def test_limits_visible_for_all_providers_without_advanced(self):
        app = FastAPI()
        app.include_router(views.router)
        app.mount('/static', StaticFiles(directory='static'), name='static')
        with patch.object(views, 'engine', self.engine):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                for provider in (None, 'ollama', 'openai', 'gemini'):
                    with Session(self.engine) as session:
                        if provider:
                            row = session.get(AIConfig, 1) or AIConfig()
                            row.provider = provider
                            row.rpm_limit = row.tpm_limit = row.rpd_limit = 0
                            session.add(row); session.commit()
                    response = await client.get('/config')
                    self.assertEqual(response.status_code, 200)
                    soup = BeautifulSoup(response.text, 'html.parser')
                    for field in ('ai_rpm', 'ai_tpm', 'ai_rpd'):
                        control = soup.find(id=field)
                        self.assertIsNotNone(control)
                        self.assertEqual(control['min'], '0')
                        self.assertEqual(control['max'], '2147483647')
                        self.assertNotEqual(control['value'], '')
                        if provider:
                            self.assertEqual(control['value'], '0')
                        for ancestor in control.parents:
                            self.assertFalse(ancestor.has_attr('hidden'))
                            self.assertFalse(ancestor.has_attr('data-settings-advanced'))
                            self.assertNotIn('hidden', ancestor.get('class', []))
                    if provider is None:
                        with Session(self.engine) as session:
                            self.assertIsNone(session.get(AIConfig, 1))

    # Guardar Radarr es solo SQL: no registra indexador ni reutiliza una máscara
    # en otro host. Una desconexión explícita limpia ambos campos del servicio.
    async def test_radarr_save_is_local_and_mask_is_bound(self):
        with patch.object(system, 'sync_indexer_to_arr') as register:
            result = await self.client.post('/api/ui/system/radarr', json={'url': 'http://radarr.test/', 'api_key': 'a' * 32})
            self.assertTrue(result.json()['success'])
            self.assertNotIn('a' * 32, result.text)
            result = await self.client.post('/api/ui/system/radarr', json={'url': 'http://different.test', 'api_key': '********'})
            self.assertFalse(result.json()['success'])
            with Session(self.engine) as session:
                config = session.get(SystemConfig, 1)
                self.assertEqual(config.radarr_url, 'http://radarr.test')
                self.assertEqual(decrypt_secret(config.radarr_key), 'a' * 32)
            result = await self.client.post('/api/ui/system/radarr', json={'url': '', 'api_key': ''})
            self.assertTrue(result.json()['success'])
            register.assert_not_called()

    # Ejecuta lógica real en Node: dirty, guardado parcial, cuotas0 y protección
    # frente a respuestas tardías; sin navegador, servidores ni paquetes npm.
    @unittest.skipUnless(shutil.which('node'), 'Se requiere Node para verificar JavaScript.')
    async def test_form_behavior(self):
        result = subprocess.run(['node', 'tests/fixtures/settings_form.cjs'], capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
