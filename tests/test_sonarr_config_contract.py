"""Configuración Sonarr: SQLite/secretos temporales y HTTP completamente simulado."""

import unittest
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from sqlmodel import SQLModel, Session

from api.ui import sonarr as api, system
from core.app.encrypt import encrypt_secret, decrypt_secret
from core.database.connection import create_sqlite_engine
from core.database.models import SystemConfig, IndexerConfig, Series, TorrentCache
from services.arr.sonarr_client import SonarrError, SonarrStatus


class SonarrConfigTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Crea DB temporal y clientes ASGI sin servidor/socket ni lifespan. Los dos
    # routers comparten engine sustituido; cleanup cierra HTTP/engine y tempdir.
    # DATA/SECRETS deben estar aislados antes de importar este módulo.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory(prefix="kitsunarr-m3-config-")
        self.addCleanup(directory.cleanup)
        self.engine = create_sqlite_engine(Path(directory.name) / "config.db")
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(IndexerConfig(identifier='unionfansub', name='Union Fansub', is_enabled=True))
            session.add(SystemConfig(api_key=encrypt_secret("kitsunarr-test-key"),
                                     sonarr_url="http://sonarr.test:8989/base",
                                     sonarr_key=encrypt_secret("sonarr-test-key"),
                                     internal_url="http://kitsunarr.test:4080"))
            session.commit()
        for module in (api, system):
            replacement = patch.object(module, "engine", self.engine)
            replacement.start()
            self.addCleanup(replacement.stop)
        app = FastAPI()
        app.include_router(api.router)
        app.include_router(system.router)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)
        self.form = {"url": "http://sonarr.test:8989/base", "api_key": "********"}

    # ------------------------------------------------------------
    # Lee snapshot persistido en sesión corta independiente; datos solo de DB
    # efímera. Devuelve copia scalar/cifrada para comprobar ausencia de mutación.
    # ------------------------------------------------------------
    def snapshot(self):
        with Session(self.engine) as session:
            return session.get(SystemConfig, 1).model_dump()

    # ------------------------------------------------------------
    # Guardar no instancia cliente HTTP ni llama registro, cifra clave y responde
    # tested=False. URLs quedan normalizadas; no expone clave ni cipher en JSON.
    # ------------------------------------------------------------
    async def test_save_only_persists_encrypted_config(self):
        with patch.object(api, "SonarrClient") as client, patch.object(api, "sync_indexer_to_arr", new_callable=AsyncMock) as register:
            result = await self.client.post("/api/ui/system/sonarr", json={"url": "http://new.test/api/v3/", "api_key": "new-test-key"})
            client.assert_not_called()
            register.assert_not_awaited()
        self.assertTrue(result.json()["success"])
        self.assertFalse(result.json()["tested"])
        snapshot = self.snapshot()
        self.assertEqual(snapshot["sonarr_url"], "http://new.test")
        self.assertNotEqual(snapshot["sonarr_key"], "new-test-key")
        self.assertEqual(decrypt_secret(snapshot["sonarr_key"]), "new-test-key")
        self.assertNotIn("new-test-key", result.text)

    # ------------------------------------------------------------
    # Guarda la misma URL normalizada y luego un destino distinto. Comprueba
    # que solo el segundo retira la acreditación y reabre las fichas, junto
    # con el cambio de conexión en SQLite, sin esperar al próximo arranque.
    # ------------------------------------------------------------
    async def test_saving_a_changed_sonarr_retires_previous_binding(self):
        from datetime import datetime, timezone
        with Session(self.engine) as session:
            master = Series(tvdb_id=412656, sonarr_series_id=7, title='Serie', origin='sonarr_library',
                in_sonarr_library=True, identity_verified_at=datetime.now(timezone.utc))
            session.add(master)
            session.flush()
            master_id = master.id
            session.add(TorrentCache(guid='UNF-rebind', original_title='Serie', enriched_title='Serie',
                series_id=master_id, identification_status='ready', identity_source='automatic'))
            session.commit()
        same = await self.client.post('/api/ui/system/sonarr', json={**self.form, 'url': self.form['url'] + '/api/v3/'})
        self.assertTrue(same.json()['success'])
        with Session(self.engine) as session:
            self.assertEqual(session.get(Series, master_id).origin, 'sonarr_library')
            self.assertEqual(session.get(TorrentCache, 'UNF-rebind').identification_status, 'ready')
        changed = await self.client.post('/api/ui/system/config', json={
            'sonarr_url': 'http://other.test', 'sonarr_key': 'other-test-key'})
        self.assertTrue(changed.json()['success'])
        with Session(self.engine) as session:
            master = session.get(Series, master_id)
            torrent = session.get(TorrentCache, 'UNF-rebind')
            self.assertEqual(master.origin, 'imported')
            self.assertIsNone(master.identity_verified_at)
            self.assertEqual((torrent.series_id, torrent.identification_status), (master_id, 'pending'))

    # ------------------------------------------------------------
    # Probar usa campos actuales sin guardar/registrar y cierra Session antes
    # del await HTTP, cliente después. Mock de status no toca ninguna instancia.
    # ------------------------------------------------------------
    async def test_test_only_reads_status_and_closes_db_before_network(self):
        before = self.snapshot()
        with patch.object(api, "SonarrClient") as factory, patch.object(api, "sync_indexer_to_arr", new_callable=AsyncMock) as register:
            remote = factory.return_value.__aenter__.return_value

            # Valida salida del ámbito DB al entrar en HTTP; retorna versión fake.
            # No hace red/escrituras; assertion falla si se mantiene sesión abierta.
            async def status():
                self.assertEqual(self.engine.pool.checkedout(), 0)
                return SonarrStatus("4.0.16.2944")

            remote.get_status.side_effect = status
            result = await self.client.post("/api/ui/system/sonarr/test", json={"url": "http://other.test", "api_key": "temporary-key"})
            factory.assert_called_once_with("http://other.test", "temporary-key")
            remote.get_status.assert_awaited_once()
            factory.return_value.__aexit__.assert_awaited_once()
            register.assert_not_awaited()
        self.assertTrue(result.json()["success"])
        self.assertFalse(result.json()["saved"])
        self.assertEqual(self.snapshot(), before)

    # ------------------------------------------------------------
    # Máscara reutiliza clave solo si esquema/host/puerto/subruta completos son
    # los guardados. Rechazo no hace HTTP ni escribe DB, también ruta /config.
    # ------------------------------------------------------------
    async def test_masked_key_cannot_move_to_another_destination(self):
        before = self.snapshot()
        for path in ("/sonarr", "/sonarr/test", "/config"):
            for url in ("http://evil.test", "http://sonarr.test:8989/other", "https://sonarr.test:8989/base"):
                body = {"sonarr_url": url, "sonarr_key": "********"} if path == "/config" else {**self.form, "url": url}
                with patch.object(api, "SonarrClient") as factory:
                    result = await self.client.post("/api/ui/system" + path, json=body)
                    factory.assert_not_called()
                self.assertFalse(result.json()["success"])
                self.assertEqual(result.json()["code"], "configuration")
                self.assertEqual(self.snapshot(), before)
        result = await self.client.post("/api/ui/system/sonarr", json={**self.form, "url": self.form["url"] + "/api/v3"})
        self.assertTrue(result.json()["success"])
        self.assertEqual(decrypt_secret(self.snapshot()["sonarr_key"]), "sonarr-test-key")

    # ------------------------------------------------------------
    # Errores tipados devuelven mensajes cerrados/código/backoff sin secreto, y
    # test fallido no persiste ni pierde configuración válida anterior.
    # ------------------------------------------------------------
    async def test_safe_connection_errors(self):
        before = self.snapshot()
        for code in ("auth", "timeout", "unavailable", "protocol", "rate_limited"):
            with patch.object(api, "SonarrClient") as factory:
                factory.return_value.__aenter__.return_value.get_status.side_effect = SonarrError(code, retry_after=120)
                result = await self.client.post("/api/ui/system/sonarr/test", json=self.form)
                factory.return_value.__aexit__.assert_awaited_once()
            self.assertEqual(result.json()["code"], code)
            self.assertNotIn("sonarr-test-key", result.text)
            self.assertNotIn("sonarr.test", result.text)
            self.assertEqual(self.snapshot(), before)

    # ------------------------------------------------------------
    # Registrar es la única acción de estas rutas que invoca manager y siempre
    # usa config guardada. No modifica campos locales ni expone error remoto.
    # ------------------------------------------------------------
    async def test_explicit_registration_uses_saved_config(self):
        before = self.snapshot()
        with patch.object(api, "probe_sonarr", new_callable=AsyncMock), patch.object(api, "sync_indexer_to_arr", new_callable=AsyncMock, return_value={"success": True}) as register:
            result = await self.client.post("/api/ui/system/sonarr/register", json={"url": "http://evil.test", "api_key": "ignored"})
            register.assert_awaited_once_with("sonarr", "http://sonarr.test:8989/base", "sonarr-test-key", "http://kitsunarr.test:4080", "kitsunarr-test-key")
        self.assertTrue(result.json()["success"])
        self.assertEqual(self.snapshot(), before)
        with patch.object(api, "probe_sonarr", new_callable=AsyncMock), patch.object(api, "sync_indexer_to_arr", new_callable=AsyncMock, return_value={"success": False, "error": "sonarr-test-key"}):
            result = await self.client.post("/api/ui/system/sonarr/register")
        self.assertEqual(result.json()["code"], "unavailable")
        self.assertNotIn("sonarr-test-key", result.text)

    # ------------------------------------------------------------
    # URL interna se guarda sin registrar/conectar ni tocar otras credenciales.
    # Vacío desconfigura y bloquea registro explícito, sin fallback localhost.
    # ------------------------------------------------------------
    async def test_internal_url_independent_save_and_required_registration(self):
        with patch.object(api, "sync_indexer_to_arr", new_callable=AsyncMock) as register:
            for url in ("http://kitsunarr.test:4080/new", "http://kitsunarr.test:4080/api", ""):
                result = await self.client.post("/api/ui/system/internal-url", json={"internal_url": url})
                self.assertTrue(result.json()["success"])
                self.assertEqual(self.snapshot()["internal_url"], url or None)
            result = await self.client.post("/api/ui/system/sonarr/register")
            self.assertFalse(result.json()["success"])
            self.assertEqual(result.json()["code"], "internal_url_missing")
            self.assertIn("GUARDAR", result.json()["error"])
            register.assert_not_awaited()

    # ------------------------------------------------------------
    # Registro prueba primero status; auth/HTML/API ausente/red no llegan a
    # POST/PUT remoto. DB cerrada, sin cambios locales y cliente siempre cerrado.
    # ------------------------------------------------------------
    async def test_registration_preflight_errors_are_distinct(self):
        before = self.snapshot()
        for code in ("auth", "protocol", "not_found", "timeout", "unavailable"):
            with patch.object(api, "SonarrClient") as factory, patch.object(api, "sync_indexer_to_arr", new_callable=AsyncMock) as register:
                factory.return_value.__aenter__.return_value.get_status.side_effect = SonarrError(code)
                result = await self.client.post("/api/ui/system/sonarr/register")
                self.assertEqual(result.json()["code"], "sonarr_endpoint" if code == "not_found" else code)
                register.assert_not_awaited()
                factory.return_value.__aexit__.assert_awaited_once()
                self.assertEqual(self.engine.pool.checkedout(), 0)
            self.assertEqual(self.snapshot(), before)

    # ------------------------------------------------------------
    # El endpoint transmite solo códigos conocidos del manager, no texto remoto.
    # URL inválida guardada se detecta sin HTTP. Datos ficticios en DB efímera.
    # ------------------------------------------------------------
    async def test_registration_safe_diagnostics_and_bad_internal_url(self):
        for code in ("internal_url_unreachable", "indexer_key", "conflict", "unconfirmed", "busy"):
            with patch.object(api, "probe_sonarr", new_callable=AsyncMock), patch.object(api, "sync_indexer_to_arr", new_callable=AsyncMock, return_value={"success":False,"code":code,"error":"SECRET_REMOTE"}):
                response = await self.client.post("/api/ui/system/sonarr/register")
                self.assertEqual(response.json()["code"], code)
                self.assertNotIn("SECRET_REMOTE", response.text)
        with Session(self.engine) as session:
            config = session.get(SystemConfig,1)
            config.internal_url = "not a url"
            session.add(config); session.commit()
        with patch.object(api, "probe_sonarr", new_callable=AsyncMock) as probe:
            response = await self.client.post("/api/ui/system/sonarr/register")
            self.assertEqual(response.json()["code"], "internal_url_invalid")
            probe.assert_not_awaited()

    # ------------------------------------------------------------
    # Ruta antigua Sonarr ya no guarda ni registra. Tipo desconocido tampoco
    # se interpreta como Radarr; preserva snapshot frente a clientes antiguos.
    # ------------------------------------------------------------
    async def test_legacy_sonarr_sync_has_no_side_effects(self):
        before = self.snapshot()
        with patch.object(system, "sync_indexer_to_arr", new_callable=AsyncMock) as register:
            for app_type in ("sonarr", "unknown"):
                result = await self.client.post("/api/ui/system/sync/" + app_type, json={"url": "http://evil.test", "api_key": "fake"})
                self.assertFalse(result.json()["success"])
            register.assert_not_awaited()
        self.assertEqual(before, self.snapshot())

    # ------------------------------------------------------------
    # Regresión Radarr: conserva guardado/registro y clave enmascarada. Session
    # real debe devolver conexión al pool antes del manager simulado.
    # ------------------------------------------------------------
    async def test_radarr_legacy_flow_preserved(self):
        # Retorna éxito sintético solo tras comprobar que SQLite ya está cerrada.
        # No comunica con Arr; los argumentos son credenciales ficticias.
        async def register(*args):
            self.assertEqual(self.engine.pool.checkedout(), 0)
            self.assertEqual(args[0:3], ("radarr", "http://radarr.test", "radarr-test-key"))
            return {"success": True}

        with patch.object(system, "sync_indexer_to_arr", side_effect=register):
            for key in ("radarr-test-key", "********"):
                result = await self.client.post("/api/ui/system/sync/radarr", json={
                    "url": "http://radarr.test", "api_key": key, "internal_url": "http://kitsunarr.test"})
                self.assertTrue(result.json()["success"])
        self.assertEqual(decrypt_secret(self.snapshot()["radarr_key"]), "radarr-test-key")

    # ------------------------------------------------------------
    # Middleware real exige sesión WebUI en todas las rutas nuevas, ni siquiera
    # una API key pública válida sustituye esa sesión. Sin lifespan/servicios.
    # ------------------------------------------------------------
    async def test_auth_protects_all_new_routes(self):
        import main

        app = FastAPI()
        app.middleware("http")(main.security_middleware)
        app.include_router(api.router)
        with patch.object(main, "engine", self.engine):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                for path in ("/sonarr", "/sonarr/test", "/sonarr/register", "/internal-url"):
                    result = await client.post("/api/ui/system" + path + "?apikey=kitsunarr-test-key", json=self.form)
                    self.assertEqual(result.status_code, 401)

    # ------------------------------------------------------------
    # Formularios SecretStr ocultan clave en repr; cambios URL inválidos son
    # errores seguros sin escritura. No prueba formularios de otros servicios.
    # ------------------------------------------------------------
    async def test_invalid_configuration_safe_and_atomic(self):
        self.assertNotIn("secret-test", repr(api.SonarrForm(url="http://sonarr.test", api_key="secret-test")))
        before = self.snapshot()
        for url, key in (("http://user:secret@host", "secret-test"), ("http://sonarr.test", "x\r\ny"),
                         ("http://169.254.169.254", "secret-test")):
            result = await self.client.post("/api/ui/system/sonarr", json={"url": url, "api_key": key})
            self.assertFalse(result.json()["success"])
            self.assertNotIn("secret-test", result.text)
            self.assertEqual(before, self.snapshot())
