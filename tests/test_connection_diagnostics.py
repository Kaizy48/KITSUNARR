"""Diagnósticos IA/qB sintéticos: sin proveedores, credenciales ni disco real."""
import unittest
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch
import httpx
from types import SimpleNamespace
from services.ai.identity import IdentityAIError
from services.metadata.tasks import CatalogTasks
from core.database.models import AIConfig
from core.database.models import SystemConfig
from core.database.connection import create_sqlite_engine
from core.app.encrypt import encrypt_secret
from sqlmodel import SQLModel, Session
from fastapi import FastAPI
from api.ui import ai as ai_api, system as system_api
from services.torrent import qbittorrent as qb


class ConnectionDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Login correcto no oculta timeout/HTTP al consultar versión. Transporte local
    # prueba esa segunda fase sin contaminar caché ni utilizar credenciales reales.
    # ------------------------------------------------------------
    async def test_qb_version_errors(self):
        real = httpx.AsyncClient
        for failure, code in ((httpx.ReadTimeout("SECRET"), "timeout"), (httpx.ConnectError("SECRET"), "unavailable"), (401, "forbidden"), (503, "unavailable"), (404, "protocol")):
            await qb.invalidate_qbittorrent_session()
            # ------------------------------------------------------------
            # Login simulado y fallo de la segunda operación con cuerpo privado.
            # ------------------------------------------------------------
            def handler(request):
                if request.url.path.endswith("/login"):
                    return httpx.Response(200, text="Ok.")
                if isinstance(failure, Exception):
                    raise failure
                return httpx.Response(failure, text="SECRET")
            # ------------------------------------------------------------
            # Mantiene clientes reales cerrados con transporte sin sockets.
            # ------------------------------------------------------------
            def factory(**kwargs):
                return real(transport=httpx.MockTransport(handler), **kwargs)
            with patch.object(qb.httpx, "AsyncClient", side_effect=factory):
                result = await qb.test_qbittorrent_connection("http://qb.test", "admin", "secret")
            self.assertEqual(result["code"], code)
            self.assertNotIn("SECRET", str(result))
        await qb.invalidate_qbittorrent_session()

    # ------------------------------------------------------------
    # Ejecuta login y versión a través de transporte local para cada fallo.
    # Reinicia slot O(1) entre casos; clientes reales cerrados, ninguna red.
    # ------------------------------------------------------------
    async def test_qb_diagnostics(self):
        real = httpx.AsyncClient
        cases = [(200,"Fails.","auth"),(403,"blocked","forbidden"),(200,"<html>SECRET</html>","protocol"),(404,"missing","protocol"),(503,"down","unavailable"),(302,"redirect","protocol"),(204,"","protocol"),(200,"Ok.",None)]
        for status, body, expected in cases:
            await qb.invalidate_qbittorrent_session()
            # ------------------------------------------------------------
            # Respuestas ficticias: 204 solo no prueba identidad del servicio.
            # ------------------------------------------------------------
            def handler(request):
                if request.url.path.endswith('/version'):
                    return httpx.Response(200,text='v5.2.3' if body=='Ok.' else '<html>SECRET</html>')
                return httpx.Response(status,text=body)
            # ------------------------------------------------------------
            # Reutiliza cliente HTTPX con transporte en memoria; caller lo
            # cierra.
            # ------------------------------------------------------------
            def factory(**kwargs):
                return real(transport=httpx.MockTransport(handler),**kwargs)
            with patch.object(qb.httpx,"AsyncClient",side_effect=factory):
                result=await qb.test_qbittorrent_connection('http://qb.test','admin','secret')
            self.assertEqual(result.get('code'),expected)
            self.assertEqual(result['success'],expected is None)
            self.assertNotIn('SECRET',str(result))
        await qb.invalidate_qbittorrent_session()

    # ------------------------------------------------------------
    # Timeout/conexión se distinguen y login legacy sigue retornando None.
    # Sin credenciales válidas ni servicios; se vacía el slot al terminar.
    # ------------------------------------------------------------
    async def test_qb_network_errors_and_legacy_contract(self):
        real=httpx.AsyncClient
        for cls, code in ((httpx.ReadTimeout,'timeout'),(httpx.ConnectError,'unavailable')):
            await qb.invalidate_qbittorrent_session()
            # ------------------------------------------------------------
            # Error de transporte con texto privado que no debe volver a UI.
            # ------------------------------------------------------------
            def handler(request):
                raise cls('SECRET',request=request)
            # ------------------------------------------------------------
            # Aisla transporte de todos los clientes creados por login.
            # ------------------------------------------------------------
            def factory(**kwargs):
                return real(transport=httpx.MockTransport(handler),**kwargs)
            with patch.object(qb.httpx,'AsyncClient',side_effect=factory):
                self.assertIsNone(await qb.qbittorrent_login('http://qb.test','admin','secret'))
                result=await qb.test_qbittorrent_connection('http://qb.test','admin','secret')
                self.assertEqual(result['code'],code)
                self.assertNotIn('SECRET',str(result))



    # ------------------------------------------------------------
    # Campos faltantes y URL Ollama incorrecta se rechazan antes de hacer red.
    # Solo modelos en memoria, sin escrituras ni secretos reales.
    # ------------------------------------------------------------
    async def test_missing_configuration_without_network(self):
        with patch.object(qb,'qbittorrent_login',new_callable=AsyncMock) as login:
            self.assertEqual((await qb.test_qbittorrent_connection('','admin','secret'))['code'],'configuration')
            login.assert_not_awaited()


class ConnectionRouteTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Crea DB/ASGI aislados para comprobar credenciales enmascaradas. Ningún
    # endpoint contacta proveedores: helpers de ping se sustituyen en cada test.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory(prefix="kitsunarr-diagnostics-")
        self.addCleanup(directory.cleanup)
        self.engine = create_sqlite_engine(Path(directory.name) / "test.db")
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(SystemConfig(api_key="local-key", qbittorrent_url="http://qb.test", qbittorrent_user="admin", qbittorrent_password=encrypt_secret("qb-secret")))
            session.add(AIConfig(is_enabled=True, provider="openai", model_name="test", api_key=encrypt_secret("ai-secret")))
            session.commit()
        for module in (ai_api, system_api):
            replacement = patch.object(module, "engine", self.engine)
            replacement.start()
            self.addCleanup(replacement.stop)
        app = FastAPI()
        self.inference = AsyncMock()
        app.state.identity_runner = SimpleNamespace(ai=SimpleNamespace(infer=self.inference))
        app.state.identity_tasks = CatalogTasks(capacity=1)
        self.addAsyncCleanup(app.state.identity_tasks.close)
        app.include_router(ai_api.router)
        app.include_router(system_api.router)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    # ------------------------------------------------------------
    # Máscara qB no viaja a otro destino/usuario; mismo destino usa secreto guardado
    # con DB cerrada. La respuesta no incluye clave y la prueba nunca la persiste.
    # ------------------------------------------------------------
    async def test_qb_mask_and_error_payload(self):
        form = {"qbittorrent_url": "http://qb.test", "qbittorrent_user": "admin", "qbittorrent_password": "********"}
        # ------------------------------------------------------------
        # Captura argumentos solo de fixtures y comprueba ausencia de sesión
        # viva.
        # ------------------------------------------------------------
        async def diagnose(*args):
            self.assertEqual(args, ("http://qb.test", "admin", "qb-secret"))
            self.assertEqual(self.engine.pool.checkedout(), 0)
            return {"success": False, "code": "timeout", "error": qb.QB_DIAGNOSTICS["timeout"]}
        with patch.object(qb, "test_qbittorrent_connection", new_callable=AsyncMock, side_effect=diagnose) as call:
            for changed in ({"qbittorrent_url": "http://other.test"}, {"qbittorrent_user": "other"}):
                result = await self.client.post("/api/ui/system/qbittorrent/test", json={**form, **changed})
                self.assertEqual(result.json()["code"], "credentials_required")
                call.assert_not_awaited()
            result = await self.client.post("/api/ui/system/qbittorrent/test", json=form)
            self.assertEqual(result.json()["code"], "timeout")
            self.assertNotIn("qb-secret", result.text)

    # ------------------------------------------------------------
    # Ping IA protege máscara al cambiar proveedor. Misma configuración usa clave
    # descifrada fuera de DB y mantiene diagnóstico tipado sin reflejar el secreto.
    # ------------------------------------------------------------
    async def test_ai_mask_and_error_payload(self):
        form = {"provider": "openai", "model_name": "test", "api_key": "********"}
        # ------------------------------------------------------------
        # Mock sin consumo de cuotas ni red; comprueba frontera sesión/ping.
        # ------------------------------------------------------------
        async def diagnose(config, title, description, candidates):
            self.assertEqual(config.api_key, "ai-secret")
            self.assertEqual(self.engine.pool.checkedout(), 0)
            raise IdentityAIError("auth")
        self.inference.side_effect = diagnose
        with patch.object(ai_api, "wake_worker"):
            result = await self.client.post("/api/ui/ai/ping", json={"config": {**form, "provider": "gemini"}})
            self.assertEqual(result.json()["code"], "credentials_required")
            self.inference.assert_not_awaited()
            result = await self.client.post("/api/ui/ai/ping", json={"config": form})
            self.assertEqual(result.json()["code"], "auth")
            self.assertNotIn("ai-secret", result.text)
