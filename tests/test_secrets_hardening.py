"""Permisos de los secretos, sesiones ligadas al administrador y Torznab sin indexadores."""

import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from core.app import encrypt


class SecretsFileTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Carpeta temporal propia; las rutas del módulo se sustituyen solo durante
    # cada prueba, sin tocar los secretos reales.
    # ------------------------------------------------------------
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='kitsunarr-secrets-')
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / 'secrets'
        self.file = self.folder / 'secrets.xml'
        for name, value in (('SECRETS_DIR', str(self.folder)), ('SECRETS_FILE', str(self.file))):
            replacement = patch.object(encrypt, name, value)
            replacement.start(); self.addCleanup(replacement.stop)

    # ------------------------------------------------------------
    # Una instalación nueva crea la carpeta 0700 y secrets.xml 0600, y la clave
    # se relee igual en el siguiente arranque.
    # ------------------------------------------------------------
    def test_new_secrets_are_private(self):
        key = encrypt.get_or_create_master_key()
        self.assertEqual(stat.S_IMODE(os.stat(self.folder).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.file).st_mode), 0o600)
        self.assertEqual(encrypt.get_or_create_master_key(), key)

    # ------------------------------------------------------------
    # Un secrets.xml existente legible por otros usuarios queda en 0600 al
    # arrancar, sin cambiar la clave.
    # ------------------------------------------------------------
    def test_existing_secrets_are_restricted(self):
        key = encrypt.get_or_create_master_key()
        os.chmod(self.file, 0o644)
        self.assertEqual(encrypt.get_or_create_master_key(), key)
        self.assertEqual(stat.S_IMODE(os.stat(self.file).st_mode), 0o600)


class SessionTokenTests(unittest.TestCase):
    # ------------------------------------------------------------
    # El token solo vale para el administrador actual: otro usuario, otra
    # contraseña (otro hash) o la ausencia de administrador lo anulan.
    # ------------------------------------------------------------
    def test_session_belongs_to_current_admin(self):
        config = SimpleNamespace(admin_user='admin', admin_password_hash='hash-1')
        claims = encrypt.session_claims(config, 0)
        self.assertTrue(encrypt.session_matches(claims, config))
        self.assertFalse(encrypt.session_matches({**claims, 'sub': 'otro'}, config))
        self.assertFalse(encrypt.session_matches({'sub': 'admin'}, config))
        self.assertFalse(encrypt.session_matches(claims, SimpleNamespace(admin_user='admin', admin_password_hash='hash-2')))
        self.assertFalse(encrypt.session_matches(claims, SimpleNamespace(admin_user='admin', admin_password_hash=None)))
        self.assertFalse(encrypt.session_matches(claims, None))


class DisabledIndexerTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Sin indexadores habilitados Torznab responde 503 (servicio no disponible) y
    # no 401, que Sonarr interpreta como API key incorrecta. Ajustes simulados,
    # sin base de datos ni red.
    # ------------------------------------------------------------
    async def test_no_indexers_is_unavailable(self):
        from fastapi import FastAPI
        from api.torznab import torznab
        app = FastAPI()
        app.include_router(torznab.router)
        with patch.object(torznab, '_search_settings', return_value=('clave', None, [])), \
                patch.object(torznab, 'is_worker_paused', return_value=False), \
                patch.object(torznab, 'resolve_search', AsyncMock(side_effect=lambda context, *args: context)), \
                patch.object(torznab, '_episode_scope', AsyncMock(return_value=(False, None))):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url='http://app.test') as client:
                response = await client.get('/api', params={'t': 'search', 'q': 'Serie'})
        self.assertEqual(response.status_code, 503)
        self.assertIn('No hay indexadores habilitados', response.text)


if __name__ == '__main__':
    unittest.main()
