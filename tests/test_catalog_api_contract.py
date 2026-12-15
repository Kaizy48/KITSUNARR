"""Rutas del catálogo: ejecutar con DATA_DIR/SECRETS_DIR efímeros antes de importar."""

import asyncio
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from sqlalchemy.exc import OperationalError
from sqlmodel import SQLModel, Session

from api.ui import catalog_io as api
from core.app.catalog_io import prepare_import
from core.database.connection import create_sqlite_engine
from core.database.models import TorrentCache


class CatalogApiTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Crea SQLite temporal y ASGITransport sin servidor/socket; sustituye solo
    # engine/lock de estas rutas, registra cierre de cliente, patches y engine.
    # Los errores de esquema no se ocultan. No arranca workers ni lifespan real.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory(prefix="kitsunarr-m2-api-")
        self.addCleanup(directory.cleanup)
        self.engine = create_sqlite_engine(Path(directory.name) / "catalog.db")
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        for name, value in (("engine", self.engine), ("_operation_lock", asyncio.Lock())):
            replacement = patch.object(api, name, value)
            replacement.start()
            self.addCleanup(replacement.stop)
        app = FastAPI()
        app.include_router(api.router)
        # Supervisor falso: prueba contrato HTTP/restauración real sin red.
        # Las fases obligatorias del supervisor se cubren en test_catalog_import_jobs.
        class OfflineSupervisor:
            # ------------------------------------------------------------
            # Restaura con helper real y devuelve aceptación separada del
            # informe.
            # ------------------------------------------------------------
            async def start(inner, raw):
                report = await api._run_operation(api.import_catalog, raw)
                return {'job_id': 'test-import', 'status': 'running', 'report': report}
        app.state.catalog_imports = OfflineSupervisor()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    # ------------------------------------------------------------
    # Export JSON, import crudo y repetición atraviesan rutas reales con DB
    # temporal. Comprueba headers privados y conteos sin llamadas externas.
    # ------------------------------------------------------------
    async def test_http_round_trip(self):
        response = await self.client.get("/api/ui/catalog/export")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertIn("attachment", response.headers["content-disposition"])
        result = await self.client.post("/api/ui/catalog/import", content=response.content,
                                        headers={"Content-Type": "application/json"})
        self.assertEqual(result.status_code, 202)
        self.assertTrue(result.json()["success"])
        self.assertEqual(result.json()['job']['status'], 'running')

    # ------------------------------------------------------------
    # Importa NULL histórico y S00 por HTTP real ASGI sobre DB nueva: confirma
    # normalización, persistencia, reexport nativo e idempotencia sin servicios.
    # No cambia fixture ni origen; el engine/cliente se cierran en cleanup.
    # ------------------------------------------------------------
    async def test_legacy_null_season_persists_and_round_trips(self):
        payload = json.loads((Path(__file__).parent / "database/fixtures/legacy_060.json").read_bytes())
        special = payload["torrents"][0]
        special["parsed_season"] = 0
        unknown = {**special, "guid": "UNF-null-season", "parsed_season": None}
        payload["torrents"].append(unknown)
        payload["counts"]["torrents"] += 1
        for expected_added in (2, 0):
            response = await self.client.post("/api/ui/catalog/import", json=payload)
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json()['job']['report']["added"]["torrents"], expected_added)
            self.assertEqual(response.json()['job']['status'], 'running')
        with Session(self.engine) as session:
            self.assertEqual(session.get(TorrentCache, unknown["guid"]).parsed_season, -1)
            self.assertEqual(session.get(TorrentCache, special["guid"]).parsed_season, 0)
        exported = await self.client.get("/api/ui/catalog/export")
        self.assertEqual(exported.status_code, 200)
        package, source = prepare_import(exported.content)
        self.assertEqual(source, "torrent_catalog")
        self.assertEqual({row.guid: row.parsed_season for row in package.torrents},
                         {unknown["guid"]: -1, special["guid"]: 0})

    # ------------------------------------------------------------
    # Middleware real exige sesión WebUI en ambas rutas, incluso con API key.
    # Parchea su engine con DB efímera y no arranca lifespan ni servicios.
    # ------------------------------------------------------------
    async def test_real_auth_middleware_protects_both_routes(self):
        import main

        app = FastAPI()
        app.middleware("http")(main.security_middleware)
        app.include_router(api.router)
        with patch.object(main, "engine", self.engine):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                for method, path in (("GET", "export"), ("POST", "import")):
                    response = await client.request(method, f"/api/ui/catalog/{path}?apikey=fake")
                    self.assertEqual(response.status_code, 401)

    # ------------------------------------------------------------
    # Tipo, longitud inválida, cuerpo demasiado grande y JSON corrupto reciben
    # errores públicos controlados. Límites reducidos solo en patch local.
    # ------------------------------------------------------------
    async def test_http_rejections(self):
        for content_type, body, expected in (("text/plain", b"{}", 415), ("application/json", b"broken", 400)):
            result = await self.client.post("/api/ui/catalog/import", content=body, headers={"Content-Type": content_type})
            self.assertEqual(result.status_code, expected)
        with patch.object(api, "MAX_BYTES", 3):
            result = await self.client.post("/api/ui/catalog/import", content=b"1234", headers={"Content-Type": "application/json"})
            self.assertEqual(result.status_code, 413)
        for length in ("-1", "x", "9" * 5000):
            result = await self.client.post("/api/ui/catalog/import", content=b"{}",
                                            headers={"Content-Type": "application/json", "Content-Length": length})
            self.assertEqual(result.status_code, 413)

    # ------------------------------------------------------------
    # Streaming sin Content-Length acumula límite por chunks y libera slot
    # al rechazar. Generador entrega bytes ficticios, sin disco ni red.
    # ------------------------------------------------------------
    async def test_chunked_limit_and_slot_release(self):
        # ------------------------------------------------------------
        # Produce dos chunks conocidos para probar límite acumulado, sin I/O.
        # ------------------------------------------------------------
        async def chunks():
            yield b"123"
            yield b"456"

        with patch.object(api, "MAX_BYTES", 4):
            result = await self.client.post("/api/ui/catalog/import", content=chunks(), headers={"Content-Type": "application/json"})
        self.assertEqual(result.status_code, 413)
        self.assertFalse(api._operation_lock.locked())

    # ------------------------------------------------------------
    # Upload lento caduca antes de parser/DB y libera slot. Sustituye plazo por
    # cero y cede el loop sin espera real; no modifica el límite de producción.
    # ------------------------------------------------------------
    async def test_upload_timeout(self):
        # ------------------------------------------------------------
        # Cede al scheduler para disparar timeout antes de entregar bytes
        # ficticios.
        # ------------------------------------------------------------
        async def delayed_body():
            await asyncio.sleep(0)
            yield b"{}"

        with patch.object(api.asyncio, "timeout", return_value=asyncio.timeout(0)):
            response = await self.client.post("/api/ui/catalog/import", content=delayed_body(), headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 408)
        self.assertFalse(api._operation_lock.locked())

    # ------------------------------------------------------------
    # Slot ocupado rechaza export/import sin consumir un cuerpo nuevo. Simula
    # una petición pendiente manteniendo el mismo lock; no crea threads extra.
    # ------------------------------------------------------------
    async def test_busy_slot_rejects_without_reading(self):
        # ------------------------------------------------------------
        # Si se pide un chunk la prueba falla; no reserva memoria ni hace I/O.
        # ------------------------------------------------------------
        async def forbidden_body():
            raise AssertionError("Se leyó otro upload mientras el slot estaba ocupado")
            yield b""  # pragma: no cover

        async with api._operation_lock:
            exported = await self.client.get("/api/ui/catalog/export")
            imported = await self.client.post("/api/ui/catalog/import", content=forbidden_body(), headers={"Content-Type": "application/json"})
        self.assertEqual(exported.status_code, 409)
        self.assertEqual(imported.status_code, 409)

    # ------------------------------------------------------------
    # La excepción SQL no refleja consulta, valores ni claves en HTTP. Worker
    # simulado falla; solo prueba traducción segura y liberación de recursos.
    # ------------------------------------------------------------
    async def test_database_error_is_redacted(self):
        with patch.object(api, "export_catalog", side_effect=OperationalError("FAKE_PRIVATE_SQL", {}, Exception("secret"))):
            response = await self.client.get("/api/ui/catalog/export")
        self.assertEqual(response.status_code, 409)
        self.assertNotIn("FAKE_PRIVATE_SQL", response.text)
        self.assertNotIn("secret", response.text)
        self.assertFalse(api._operation_lock.locked())

    # ------------------------------------------------------------
    # Cancelar incluso dos veces no libera slot antes de terminar el thread.
    # Events acotados controlan función falsa sin SQLite; finally desbloquea
    # siempre para que una aserción fallida no deje el executor esperando.
    # ------------------------------------------------------------
    async def test_cancellation_waits_for_thread(self):
        started, release = threading.Event(), threading.Event()

        # ------------------------------------------------------------
        # Simula tarea finita; devuelve bytes tras autorización del propio test.
        # ------------------------------------------------------------
        def work(engine):
            started.set()
            if not release.wait(3):
                raise RuntimeError("Timeout del test")
            return b"{}"

        with patch.object(api, "export_catalog", work):
            task = asyncio.create_task(api.download_catalog())
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                task.cancel()
                await asyncio.sleep(0)
                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done())
                self.assertTrue(api._operation_lock.locked())
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 3)
        self.assertFalse(api._operation_lock.locked())

    # ------------------------------------------------------------
    # Usa el productor 0.6.0 real sobre ORM inventado, sin exportar la instancia.
    # Comprueba que el adaptador soporta su forma efectiva y no solo el fixture.
    # ------------------------------------------------------------
    async def test_current_legacy_producer_is_supported(self):
        row = TorrentCache(guid="UNF-compat", original_title="Ficticia", enriched_title="Ficticia")
        payload = {"type": "torrents_only", "version": "0.6.0", "generator": "kitsunarr",
                   "counts": {"torrents": 1, "shows": 0, "episodes": 0, "candidates": 0}, "torrents": [{"guid": row.guid,
                   "original_title": row.original_title, "enriched_title": row.enriched_title,
                   "first_seen_at": row.first_seen_at.isoformat()}]}
        data, source = prepare_import(json.dumps(payload).encode())
        self.assertEqual(source, "legacy_0.6.0")
        self.assertEqual(data.torrents[0].guid, "UNF-compat")


class CatalogUiContractTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Comprueba wiring de UI hacia rutas portables y descarga con cleanup.
    # Lee fuentes del repositorio; no ejecuta navegador ni cambia ficheros.
    # ------------------------------------------------------------
    def test_portable_ui_paths_and_limits(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / "static/js/views/cache.js").read_text()
        template = (root / "templates/views/cache.html").read_text()
        self.assertIn("fetch('/api/ui/catalog/export')", script)
        self.assertIn("fetch('/api/ui/catalog/import'", script)
        self.assertIn("file.size > 16 * 1024 * 1024", script)
        self.assertIn("URL.revokeObjectURL(url)", script)
        self.assertIn('value="catalog" checked', template)
