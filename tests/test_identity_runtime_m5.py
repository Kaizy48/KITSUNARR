"""Integración del worker: datos sintéticos, SQLite temporal y transportes sin sockets."""

import shutil

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import xml.etree.ElementTree as ET
import subprocess
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from sqlmodel import Session, SQLModel, delete, select

from api.ui import ai as ai_api, torrents as torrents_api, identity as tvdb_api
from api.torznab import torznab
from core.app import background
from core.app.catalog_io import catalog_session
from core.database.connection import create_sqlite_engine
from core.database.models import AIConfig, AIModel, Episode, Series, Season, SystemConfig, TorrentCache, TorrentSeriesCandidate
from services.ai.identity import IdentityAIError, identify_cloud
from services.ai.runtime import IdentityAI, reserve_quota, quota_snapshot
from services.arr.sonarr_client import SonarrError
from services.arr.sonarr_contracts import SonarrSeason, SonarrSeries
from services.metadata.catalog import SonarrCatalog, database_call
from services.metadata.contracts import SeriesData
from services.metadata.identity import IdentityAnswer, IdentityCandidate
from services.metadata.identity_runner import IdentityRunner
from services.metadata import identity_store as store
from services.metadata.changes import inputs, invalidate_inputs, retry_configuration
from services.metadata.presentation import torrent_projection, series_projection
from services.metadata.tasks import CatalogTasks


# ------------------------------------------------------------
# Stream JSON sintético raw; HTTPX prueba protocolo/cierre sin abrir sockets.
# Constructor/iterador/cierre solo mantienen bytes de la prueba en RAM.
# ------------------------------------------------------------
class JsonStream(httpx.AsyncByteStream):
    # ------------------------------------------------------------
    # Serializa sobre local, sin datos privados ni I/O externo.
    # ------------------------------------------------------------
    def __init__(self, value):
        self.body = json.dumps(value).encode()
        self.closed = False

    # ------------------------------------------------------------
    # Entrega una única porción, como respuesta HTTP sin compresión.
    # ------------------------------------------------------------
    async def __aiter__(self):
        yield self.body

    # ------------------------------------------------------------
    # Marca liberación verificable, incluso tras fallo de validación.
    # ------------------------------------------------------------
    async def aclose(self):
        self.closed = True


# ------------------------------------------------------------
# Maestro remoto ficticio con temporadas especiales/normal/año y alias; sin red.
# Fechas nuevas y IDs distintos permiten comprobar remapeo a PK neutral.
# ------------------------------------------------------------
def remote():
    return SonarrSeries(series=SeriesData(tvdb_id=101, title="Anime", aliases=["Anime S00E02", "Anime S2016"],
        sonarr_series_id=7, origin="sonarr_library", in_sonarr_library=True,
        identity_verified_at=datetime.now(timezone.utc).replace(tzinfo=None),
        metadata_synced_at=datetime.now(timezone.utc).replace(tzinfo=None)),
        seasons=[SonarrSeason(season_number=n) for n in (0, 1, 2016)])


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Configuración, catálogo/IA/runner/supervisor únicos y ASGI efímeros. Helpers
    # HTTP usan mocks; engines/módulos/clients/tasks se restauran con cleanups.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory(prefix="kitsunarr-m5-runtime-")
        self.addCleanup(directory.cleanup)
        self.engine = create_sqlite_engine(Path(directory.name) / "test.db")
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(SystemConfig(api_key="fake", sonarr_url="http://sonarr.test", sonarr_key="fake"))
            session.add(AIConfig(is_enabled=True, is_automated=True, provider="ollama",
                base_url="http://ollama.test", model_name="test", custom_prompt="Preferencia guardada"))
            session.add(TorrentCache(guid="a", original_title="Anime", enriched_title="Anime [1080p]",
                source_guid="1", size_bytes=5209240670))
            session.add(TorrentCache(guid="b", original_title="Anime", enriched_title="Anime"))
            session.commit()
        self.remote = AsyncMock()
        self.remote.__aenter__.return_value = self.remote
        self.remote.list_series.return_value = [remote()]
        self.remote.lookup_series.return_value = [remote()]
        self.remote.get_series_by_tvdb_id.return_value = remote()
        self.remote.get_series.return_value = remote()
        from services.arr.sonarr_contracts import SonarrEpisode
        self.remote.get_episodes.return_value = [SonarrEpisode(sonarr_series_id=7,
            sonarr_episode_id=99, season_number=0, episode_number=1)]
        # ------------------------------------------------------------
        # Factory sin I/O; catálogo administra entrada/salida del cliente mock.
        # ------------------------------------------------------------
        def factory(*auth):
            return self.remote
        self.catalog = SonarrCatalog(self.engine, client_factory=factory)
        self.ai = SimpleNamespace(infer=AsyncMock(return_value=IdentityAnswer(tvdb_id=101, translated_title="Anime")))
        self.runner = IdentityRunner(self.catalog, ai=self.ai)
        app = FastAPI()
        app.state.identity_runner = self.runner
        app.state.identity_tasks = CatalogTasks(capacity=1)
        self.identity_tasks = app.state.identity_tasks
        app.state.sonarr_catalog = self.catalog
        app.state.catalog_tasks = CatalogTasks()
        self.addAsyncCleanup(app.state.identity_tasks.close)
        self.addAsyncCleanup(app.state.catalog_tasks.close)
        for module in (ai_api, torrents_api, tvdb_api, torznab):
            replacement = patch.object(module, "engine", self.engine)
            replacement.start()
            self.addCleanup(replacement.stop)
        app.include_router(ai_api.router)
        app.include_router(torrents_api.router)
        app.include_router(tvdb_api.router)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    # ------------------------------------------------------------
    # Copia fila local con sesión cerrada; assertions no sostienen transacciones.
    # ------------------------------------------------------------
    def row(self, guid="a"):
        with Session(self.engine) as session:
            return session.get(TorrentCache, guid).model_dump()

    # ------------------------------------------------------------
    # Modifica únicamente columnas ficticias y confirma antes de ejecutar
    # pipeline.
    # ------------------------------------------------------------
    def edit(self, **values):
        with Session(self.engine) as session:
            row = session.get(TorrentCache, "a")
            for name, value in values.items():
                setattr(row, name, value)
            session.add(row)
            session.commit()

    # ------------------------------------------------------------
    # Endpoint específico []/uno no consume cola; persiste neutral, conserva
    # legacy sin doble escritura y proyecta caché con bytes intactos.
    # ------------------------------------------------------------
    async def test_selected_api_and_neutral_read(self):
        result = (await self.client.post("/api/ui/ai/force_specific", json={"guids": []})).json()
        self.assertEqual(result["processed"], 0)
        self.remote.list_series.assert_not_awaited()
        result = (await self.client.post("/api/ui/ai/force_specific", json={"guids": ["a"]})).json()
        self.assertTrue(result["success"])
        self.assertEqual(result["processed"], 1)
        self.assertEqual(self.row("b")["identification_status"], "pending")
        self.assertEqual(self.row()["identification_status"], "ready")
        self.assertIsNone(self.row()["tvdb_id"])
        self.assertIsNone(self.row()["ai_translated_title"])
        result = (await self.client.get("/api/ui/cache")).json()
        torrent = next(row for row in result["torrents"] if row["guid"] == "a")
        self.assertEqual((torrent["tvdb_id"], torrent["ai_translated_title"], torrent["size_bytes"]),
                         ("101", "Anime", 5209240670))
        self.assertEqual(result["linked_series"][0]["metadata_source"], "sonarr")

    # ------------------------------------------------------------
    # Preview comparte preferencia y validación, pero no toca ficha/candidatos.
    # Catálogo sí puede poblarse. Config custom explícita sobrescribe solo RAM.
    # ------------------------------------------------------------
    async def test_preview_uses_saved_prompt_without_torrent_write(self):
        before = self.row()
        form = {"guid": "a", "config": {"provider": "ollama", "model_name": "test", "base_url": "http://ollama.test"}}
        result = (await self.client.post("/api/ui/ai/test", json=form)).json()
        self.assertTrue(result["success"])
        self.assertEqual(self.ai.infer.await_args.args[0].custom_prompt, "Preferencia guardada")
        self.assertEqual(self.row(), before)
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(TorrentSeriesCandidate)).all(), [])
            from core.database.models import TorrentCandidatePool
            self.assertIsNone(session.get(TorrentCandidatePool, 'a'))
        form["config"]["custom_prompt"] = "Preferencia temporal"
        self.assertTrue((await self.client.post("/api/ui/ai/test", json=form)).json()["success"])
        self.assertEqual(self.ai.infer.await_args.args[0].custom_prompt, "Preferencia temporal")

    # ------------------------------------------------------------
    # Sin Sonarr, preview solo normaliza y no acredita IDs; inferencia cerrada usa
    # candidatos vacíos. Ficha/estado se mantienen y no hay lookup remoto.
    # ------------------------------------------------------------
    async def test_preview_without_sonarr_and_disabled_ai(self):
        with Session(self.engine) as session:
            config = session.get(SystemConfig, 1)
            config.sonarr_url = None
            session.add(config); session.commit()
        form = {"guid": "a", "config": {"provider": "ollama", "model_name": "test"}}
        result = (await self.client.post("/api/ui/ai/test", json=form)).json()
        self.assertTrue(result["success"])
        self.assertIsNone(result["preview"]["tvdb_resolution"]["accepted_tvdb_id"])
        self.assertEqual(self.ai.infer.await_args.args[-1], ())
        self.remote.list_series.assert_not_awaited()
        with Session(self.engine) as session:
            config = session.get(AIConfig, 1); config.is_enabled = False
            session.add(config); session.commit()
        self.assertEqual((await self.client.post("/api/ui/ai/test", json=form)).json()["code"], "disabled")

    # ------------------------------------------------------------
    # Sin biblioteca se comparan prefijos localmente, sin lookup, IA ni bucle.
    # Error terminal preserva
    # nombre tracker y no se reabre automáticamente.
    # ------------------------------------------------------------
    async def test_refined_query_is_finite(self):
        self.edit(original_title="Nombre extraño")
        self.remote.list_series.return_value = []
        self.remote.lookup_series.return_value = []
        await self.runner.process(["a"])
        self.remote.lookup_series.assert_not_awaited()
        self.remote.list_series.assert_awaited_once()
        self.assertEqual(self.row()["identification_status"], "blocked")
        self.assertEqual(self.row()["normalized_title"], "Nombre extraño")
        await self.runner.process(["b"])
        calls = self.remote.lookup_series.await_count
        self.assertEqual((await self.runner.process())["processed"], 0)
        self.assertEqual(self.remote.lookup_series.await_count, calls)

    # ------------------------------------------------------------
    # Temporadas del tracker se contrastan con catálogo, no con títulos IA.
    # S00 y años se conservan; temporada no acreditada exige revisión.
    # ------------------------------------------------------------
    async def test_seasons_verified_against_sonarr(self):
        self.edit(original_title="Anime S00E02")
        await self.runner.process(["a"])
        self.assertEqual((self.row()["normalized_title"], self.row()["parsed_season"]), ("Anime S00E02", 0))
        self.edit(original_title="Anime S2016")
        await self.runner.process(["a"])
        self.assertEqual(self.row()["parsed_season"], 2016)
        self.edit(original_title="Anime S02")
        self.remote.lookup_series.return_value = [remote()]
        self.ai.infer.return_value = IdentityAnswer(tvdb_id=101, translated_title="Anime S99")
        await self.runner.process(["a"])
        self.assertEqual((self.row()["parsed_season"], self.row()["normalization_status"]), (-1, "blocked"))
        self.assertNotIn("S99", self.row()["normalized_title"])

    # ------------------------------------------------------------
    # Cambio de prompt durante inferencia descarta respuesta vieja; no basta que
    # coincidan revisión y proveedor. Sin sleeps ni red real.
    # ------------------------------------------------------------
    async def test_ai_configuration_change_rejects_staging(self):
        self.remote.list_series.return_value = [remote()]
        # ------------------------------------------------------------
        # Invalida config cuando el proveedor simulado recibe la petición.
        # ------------------------------------------------------------
        async def infer(*args):
            with Session(self.engine) as session:
                config = session.get(AIConfig, 1); config.custom_prompt = "Nueva"
                session.add(config); session.commit()
            return IdentityAnswer(tvdb_id=None, translated_title="Anime")
        self.ai.infer.side_effect = infer
        self.assertEqual((await self.runner.process(["a"]))["skipped"], 1)
        self.assertEqual(self.row()["identification_status"], "pending")

    # ------------------------------------------------------------
    # Edición manual/None afectan neutral, nunca legacy. Liberación independiente
    # permite identidad automática sin sobrescribir título/temporada manuales.
    # ------------------------------------------------------------
    async def test_manual_edit_unlink_and_independent_release(self):
        await self.runner.process(["a"])
        result = await self.client.put("/api/ui/cache/a", json={
            "tvdb_id": "101", "ai_translated_title": "Decisión personal", "parsed_season": 0})
        self.assertTrue(result.json()["success"])
        await self.runner.process(["a"])
        self.assertEqual(self.row()["normalized_title"], "Decisión personal")
        result = await self.client.put("/api/ui/cache/a", json={"tvdb_id": None})
        self.assertTrue(result.json()["success"])
        self.assertIsNone(self.row()["series_id"])
        self.assertEqual(self.row()["identification_status"], "not_found")
        result = await self.client.post("/api/ui/ai/release_manual/a", json={"identity": True})
        self.assertTrue(result.json()["success"])
        await self.runner.process(["a"])
        self.assertIsNotNone(self.row()["series_id"])
        self.assertEqual((self.row()["normalization_source"], self.row()["normalized_title"]), ("manual", "Decisión personal"))

    # ------------------------------------------------------------
    # El rango elegido a mano se guarda con su temporada, sale en el título y sobrevive al
    # worker; enviar la temporada sin rango lo quita, y editar otros campos no lo toca.
    # Un rango invertido, sin temporada o ajeno al catálogo no guarda nada.
    # ------------------------------------------------------------
    async def test_manual_episode_range(self):
        await self.runner.process(["a"])
        with Session(self.engine) as session:
            session.add_all(Episode(series_id=self.row()["series_id"], season_number=0, episode_number=number,
                                    title=f"Especial {number}") for number in (81, 82))
            session.commit()

        # ------------------------------------------------------------
        # Guarda los cambios por la API y devuelve su respuesta.
        # ------------------------------------------------------------
        async def save(**values):
            return (await self.client.put("/api/ui/cache/a", json={"ai_translated_title": "Título", **values})).json()

        covered = lambda: (self.row()["parsed_season"], self.row()["covered_episode_start"], self.row()["covered_episode_end"])
        self.assertTrue((await save(tvdb_id="101", parsed_season=0, covered_episodes=[81, 82]))["success"])
        await self.runner.process(["a"])
        self.assertEqual(covered(), (0, 81, 82))
        detail = (await self.client.get("/api/ui/cache/torrent/a")).json()["torrent"]
        self.assertIn("S00E81-E82", detail["publication_title"])
        self.assertEqual(detail["covered_episodes"], [81, 82])
        self.assertTrue((await save(tvdb_id="101"))["success"])
        self.assertEqual(covered(), (0, 81, 82))
        for season, episodes, message in ((0, [82, 81], "menor a mayor"), (-1, [81, 81], "temporada"),
                                          (0, [81, 99], "no existe")):
            result = await save(tvdb_id="101", parsed_season=season, covered_episodes=episodes)
            self.assertFalse(result["success"])
            self.assertIn(message, result["error"])
        self.assertEqual(covered(), (0, 81, 82))
        self.assertTrue((await save(tvdb_id="101", parsed_season=0))["success"])
        self.assertEqual(covered(), (0, None, None))

    # ------------------------------------------------------------
    # La ficha que cruza temporadas llega a la estantería y al detalle con el tramo de cada una y
    # si la cubre entera; su temporada y su título publicado no cambian. Fijarla a mano como
    # «sin temporada» retira el dato.
    # ------------------------------------------------------------
    async def test_season_spans_reach_webui_only(self):
        await self.runner.process(["a"])
        series_id = self.row()["series_id"]
        with Session(self.engine) as session:
            session.execute(delete(Episode).where(Episode.series_id == series_id))
            for number in (1, 2):
                if session.get(Season, (series_id, number)) is None:
                    session.add(Season(series_id=series_id, season_number=number))
            session.commit()
            session.add_all(Episode(series_id=series_id, season_number=1 + (number > 4), absolute_number=number,
                                    episode_number=number - 4 * (number > 4)) for number in range(1, 9))
            title = session.get(Series, series_id).title
            session.commit()
        self.edit(original_title=f"{title} [003-008]", parsed_season=-1, covered_episode_start=None, covered_episode_end=None,
                  file_entries_json=json.dumps([dict(path=f"{title} - {number:02d}.mkv") for number in range(3, 9)]))
        expected = [dict(season=1, start=3, end=4, full=False), dict(season=2, start=1, end=4, full=True)]
        shelf = (await self.client.get("/api/ui/cache/series/101")).json()["torrents"]
        self.assertEqual([item["season_spans"] for item in shelf if item["guid"] == "a"], [expected])
        detail = (await self.client.get("/api/ui/cache/torrent/a")).json()["torrent"]
        self.assertEqual((detail["season_spans"], detail["parsed_season"]), (expected, -1))
        self.assertNotIn("S01", detail["publication_title"])
        with Session(self.engine) as session:
            self.assertNotIn("season_spans", torrent_projection(session.get(TorrentCache, "a"), session))
        self.edit(normalization_source="manual")
        self.assertIsNone((await self.client.get("/api/ui/cache/torrent/a")).json()["torrent"]["season_spans"])

    # ------------------------------------------------------------
    # ID no acreditado no aplica ni parte de una edición. Candidatos neutrales
    # de otra revisión no aparecen y borrar torrent elimina relaciones.
    # ------------------------------------------------------------
    async def test_invalid_manual_rolls_back_and_delete_cleans_candidates(self):
        before = self.row()
        result = (await self.client.put("/api/ui/cache/a", json={"tvdb_id": "999", "description": "No guardar"})).json()
        self.assertFalse(result["success"])
        self.assertEqual(before, self.row())
        await self.runner.process(["a"])
        result = (await self.client.get("/api/ui/torrent/a/candidates")).json()
        self.assertEqual(result["results"][0]["tvdb_id"], "101")
        self.edit(identity_input_revision=100)
        self.assertEqual((await self.client.get("/api/ui/torrent/a/candidates")).json()["results"], [])
        self.assertTrue((await self.client.delete("/api/ui/cache/a")).json()["success"])
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(TorrentSeriesCandidate)).all(), [])

    # ------------------------------------------------------------
    # Config nueva reabre terminales no manuales, no ready salvo conexión Sonarr.
    # Solo cambio de contenido invalida revisión, no telemetría/frescura.
    # ------------------------------------------------------------
    async def test_invalidation_and_configuration(self):
        await self.runner.process(["a", "b"])
        self.edit(identity_source="manual", normalization_source="manual")
        with catalog_session(self.engine, write=True) as session:
            row = session.get(TorrentCache, "a"); before = inputs(row)
            row.tracker_seeders = 20
            self.assertFalse(invalidate_inputs(session, row, before))
            row.description = "Cambio real"
            self.assertTrue(invalidate_inputs(session, row, before))
            self.assertEqual((row.identification_status, row.normalization_status), ("ready", "ready"))
        retry_configuration(self.engine, connection_changed=True)
        self.assertEqual(self.row()["identity_source"], "manual")
        self.assertEqual(self.row("b")["identification_status"], "pending")

    # ------------------------------------------------------------
    # Publish/read shim no copia tablas: título/ID/bytes
    # consumidos por Torznab. Maestro importado no se expone como acreditado.
    # ------------------------------------------------------------
    async def test_torznab_projection_and_unaccredited_manual(self):
        await self.runner.process(["a"])
        payload = {"guid": "a", "original_title": "Anime", "title": "Anime [1080p]"}
        torznab._upsert_and_enrich_torznab_result(payload, "test", "Test", "http://test", "fake")
        xml = ET.fromstring(torznab.generate_torznab_xml([payload], "Anime"))
        self.assertEqual(xml.find(".//enclosure").attrib["length"], "5209240670")
        self.assertEqual(xml.find(".//{http://torznab.com/schemas/2015/feed}attr[@name='tvdbid']").attrib["value"], "101")
        with Session(self.engine) as session:
            row = session.get(TorrentCache, "a")
            self.assertEqual(torrent_projection(row, session)["tvdb_id"], "101")
            master = session.get(Series, row.series_id); master.origin = "imported"
            master.identity_verified_at = None
            master.sonarr_series_id = master.in_sonarr_library = None
            master.metadata_synced_at = master.episodes_synced_at = None
            row.identity_source = "manual"
            session.add(master); session.add(row); session.commit()
            self.assertIsNone(torrent_projection(row, session)["tvdb_id"])

    # ------------------------------------------------------------
    # Proyección de serie conserva claves S00/años y arte tracker; helpers JS
    # neutrales no activan TVDB, mientras que el camino legacy sigue disponible.
    # Node ejecuta código local sin DOM real ni red, fallos propagan al test.
    # ------------------------------------------------------------
    @unittest.skipUnless(shutil.which('node'), 'Node necesario para el contrato JavaScript.')
    async def test_neutral_series_seasons_and_artwork(self):
        self.edit(poster_url="https://images.test/poster.jpg")
        await self.runner.process(["a"])
        with Session(self.engine) as session:
            data = series_projection(session, session.get(Series, self.row()["series_id"]))
        self.assertEqual(set(json.loads(data["seasons_data"])), {"0", "1", "2016"})
        self.assertEqual(data["poster_path"], "https://images.test/poster.jpg")
        script = """
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const sandbox = {console, URL, window: {}, document: {addEventListener() {}}};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync('static/js/core/utils.js', 'utf8'), sandbox);
const series = {metadata_source:'sonarr', tvdb_id:101, poster_path:'https://images.test/poster.jpg'};
assert.strictEqual(sandbox.buildSeriesPosterUrl(series), '/api/ui/artwork/series/101/poster');
assert.strictEqual(sandbox.buildSeriesBannerUrl(series), '/api/ui/artwork/series/101/banner');
assert.strictEqual(sandbox.buildTorrentPosterUrl({guid:'UNF-1', metadata_source:'sonarr', tvdb_id:101}), '/api/ui/artwork/torrent/UNF-1/poster');
assert(!sandbox.buildTorrentPosterUrl({metadata_source:'sonarr', tvdb_id:101}).includes('artwork'));
assert(sandbox.buildSeriesPosterUrl({tvdb_id:101}).includes('artwork'));
"""
        subprocess.run(["node", "-e", script], check=True, capture_output=True, timeout=10)

    # ------------------------------------------------------------
    # Selector nuevo y vínculo manual acreditan exclusivamente vía catálogo;
    # búsqueda TVDB antigua conserva su DTO separado. Mock evita red legacy.
    # ------------------------------------------------------------
    async def test_candidate_routes_and_manual_link(self):
        result = (await self.client.get('/api/ui/catalog/candidates', params={'q': 'Anime'})).json()
        self.assertTrue(result['success'])
        self.assertEqual(result['results'][0]['series_name_original'], 'Anime')
        result = (await self.client.post('/api/ui/torrent/a/link_tvdb', json={'tvdb_id': 101})).json()
        self.assertTrue(result['success'], result)
        self.assertEqual(self.row()['identity_source'], 'manual')
        self.assertIsNone(self.row()['tvdb_id'])
        self.assertEqual((await self.client.get('/api/ui/tvdb/remote_search', params={'q': 'Anime'})).status_code, 404)

    # ------------------------------------------------------------
    # Una pausa inicial no consume fichas; resume despierta el mismo worker y
    # completa pendientes. Eventos sincronizan sin depender de servicios reales.
    # ------------------------------------------------------------
    async def test_worker_pause_resume(self):
        background.configure_worker(self.runner)
        self.addCleanup(background.configure_worker, None)
        background.pause_worker()
        sleeping = asyncio.Event()
        real_wait = background._wait
        # ------------------------------------------------------------
        # Notifica la espera y conserva cancelación/eventos del runtime real.
        # ------------------------------------------------------------
        async def wait(until=None):
            sleeping.set()
            await real_wait(until)
        with patch.object(background, "_wait", side_effect=wait):
            task = asyncio.create_task(background.worker_loop())
            try:
                await asyncio.wait_for(sleeping.wait(), 3)
                self.assertEqual(self.row()["normalization_status"], "pending")
                self.remote.list_series.assert_not_awaited()
                sleeping.clear()
                background.resume_worker()
                await asyncio.wait_for(sleeping.wait(), 3)
                self.assertEqual(self.row()["identification_status"], "ready")
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

    # ------------------------------------------------------------
    # Desconexión HTTP no abandona acción aceptada: supervisor retiene la tarea,
    # rechaza otra clave y retira referencias al terminar. Sin espera/red real.
    # ------------------------------------------------------------
    async def test_manual_action_survives_http_cancellation(self):
        entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        # ------------------------------------------------------------
        # Simula operación activa cancelable; no modifica DB, libera señal al
        # salir.
        # ------------------------------------------------------------
        async def process(guids):
            entered.set()
            try:
                await release.wait()
                return {"processed": 1, "failed": 0, "skipped": 0}
            finally:
                finished.set()
        with patch.object(self.runner, "process", side_effect=process):
            request = asyncio.create_task(self.client.post("/api/ui/ai/force_specific", json={"guids": ["a"]}))
            await asyncio.wait_for(entered.wait(), 3)
            request.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await request
            self.assertEqual(self.identity_tasks.status()["active"], 1)
            result = (await self.client.post("/api/ui/ai/force_specific", json={"guids": ["b"]})).json()
            self.assertEqual(result["code"], "busy")
            release.set()
            await asyncio.wait_for(finished.wait(), 3)
            await asyncio.sleep(0)
            self.assertEqual(self.identity_tasks.status()["active"], 0)

    # ------------------------------------------------------------
    # Ejecuta acciones del editor con DOM/fetch sintéticos: cancelar no muta,
    # liberar envía solo un dominio, ID debe acreditarse y búsqueda no autoelige.
    # No navegador, servidores ni claves; Node falla si se incumple el contrato.
    # ------------------------------------------------------------
    @unittest.skipUnless(shutil.which('node'), 'Node necesario para el contrato JavaScript.')
    async def test_editor_neutral_actions(self):
        script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const elements = {}, calls = [];
/* DOM mínimo mutable, sin HTML parser ni red; guarda valores y clases. */
function node(id) {
  return elements[id] ||= {value:'', children:[], classList:{add(){},remove(){}},
    replaceChildren(){this.children=[]},appendChild(child){this.children.push(child)}};
}
/* Option mínimo para los desplegables de episodios: solo texto y valor. */
function Option(text, value) { this.text = text; this.value = value; }
const scope = {console, URL, setTimeout, Option, window:{confirm:()=>false},
 document:{getElementById:node,addEventListener(){}}, showToast(){}};
vm.createContext(scope);
vm.runInContext(fs.readFileSync('static/js/views/edit_torrent.js','utf8'),scope);
/* Respuestas locales verifican URL/payload, sin ejecutar fetch real. */
scope.fetch = async (url,options) => {calls.push([url, options]);return {ok:true,json:async()=>({success:true,series:{title:'Anime'},results:[{tvdb_id:'101'}]})}};
scope.loadEditData = async () => {};
scope.createOmniboxItem = (item) => item;
/* Prueba secuencial de las acciones explícitas y del borrador conservado. */
(async()=>{
 node('edit_cache_guid').value='a';const button={disabled:false};
 await scope.releaseManualDecision('identity',button);assert.strictEqual(calls.length,0);
 scope.window.confirm=()=>true;
 await scope.releaseManualDecision('normalization',button);
 assert.deepStrictEqual(JSON.parse(calls[0][1].body),{normalization:true});assert(!button.disabled);
 node('edit_tvdb_search').value='101';await scope.resolveManualId('101');
 assert.strictEqual(node('edit_tvdb_id').value,'101');assert(calls[1][0].includes('/preview/101'));
 assert.strictEqual(calls[1][1],undefined);
 const before=calls.length;await scope.resolveManualId('2147483648');assert.strictEqual(calls.length,before);
 node('edit_tvdb_search').value='Anime';node('edit_tvdb_id').value='';
 await scope.searchSonarrCandidates(button);assert.strictEqual(node('edit_tvdb_id').value,'');
 assert.strictEqual(node('omnibox_dropdown').children.length,1);assert(!button.disabled);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
        subprocess.run(["node", "-e", script], check=True, capture_output=True, timeout=10)

    # ------------------------------------------------------------
    # Worker sin Sonarr normaliza, espera sin sondeo y se cancela limpiamente.
    # Evento de espera permite observarlo sin tiempos largos ni llamadas externas.
    # ------------------------------------------------------------
    async def test_worker_offline_wait_and_cancel(self):
        with Session(self.engine) as session:
            config = session.get(SystemConfig, 1); config.sonarr_url = None
            session.add(config); session.commit()
        background.configure_worker(self.runner)
        self.addCleanup(background.configure_worker, None)
        entered = asyncio.Event()
        real_wait = background._wait
        # ------------------------------------------------------------
        # Marca estado dormido y usa evento real hasta cancelación del test.
        # ------------------------------------------------------------
        async def wait(until=None):
            self.assertIsNone(until)
            entered.set()
            await real_wait(until)
        with patch.object(background, "_wait", side_effect=wait) as waiter:
            task = asyncio.create_task(background.worker_loop())
            try:
                await asyncio.wait_for(entered.wait(), 3)
                self.assertEqual(self.row()["normalization_status"], "ready")
                self.assertEqual(self.row()["identification_status"], "pending")
                await asyncio.sleep(.02)
                self.assertEqual(waiter.await_count, 1)
                self.remote.list_series.assert_not_awaited()
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

    # ------------------------------------------------------------
    # Más de un lote fallido debe llegar al segundo sin esperar el primer backoff.
    # Al drenar todos, duerme hasta fecha; cuenta intentos en SQLite temporal.
    # ------------------------------------------------------------
    async def test_worker_failed_batch_does_not_starve_next(self):
        with Session(self.engine) as session:
            for number in range(55):
                session.add(TorrentCache(guid=f"x{number:03}", original_title="Anime", enriched_title="Anime"))
            session.commit()
        self.remote.list_series.side_effect = SonarrError("timeout")
        background.configure_worker(self.runner)
        self.addCleanup(background.configure_worker, None)
        entered = asyncio.Event()
        # ------------------------------------------------------------
        # Detiene el worker solo cuando alcanza el vencimiento de todos los
        # lotes.
        # ------------------------------------------------------------
        async def wait(until=None):
            self.assertIsNotNone(until)
            entered.set()
            await asyncio.Event().wait()
        with patch.object(background, "_wait", side_effect=wait):
            task = asyncio.create_task(background.worker_loop())
            try:
                await asyncio.wait_for(entered.wait(), 5)
                with Session(self.engine) as session:
                    rows = session.exec(select(TorrentCache)).all()
                    self.assertEqual(len(rows), 57)
                    self.assertTrue(all(row.identification_attempt_count == 1 for row in rows))
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

    # ------------------------------------------------------------
    # Pausa no procesa fichas, resume despierta sin polling. Runner respeta parada
    # entre fichas explícitas y jamás alcanza las restantes después de la señal.
    # ------------------------------------------------------------
    async def test_pause_before_batch(self):
        self.assertEqual(await self.runner.process(["a", "b"], should_stop=(
            # ------------------------------------------------------------
            # Sonda de prueba sin entradas: solicita detener/pausar el
            # procesamiento antes de avanzar. No produce I/O ni modifica el
            # estado persistente.
            # ------------------------------------------------------------
            lambda: True
        )),
                         {"processed": 0, "skipped": 0, "failed": 0})
        self.assertEqual(self.row()["identity_input_revision"], 0)
        self.remote.list_series.assert_not_awaited()


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # DB aislada de cuotas y respuestas capturadas; se dispone incluso si falla.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory(prefix="kitsunarr-m5-adapters-")
        self.addCleanup(directory.cleanup)
        self.engine = create_sqlite_engine(Path(directory.name) / "quota.db")
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)

    # Cada proveedor respeta las tres cuotas locales, incluidos Ollama y cero.
    # Datos sintéticos y reloj UTC fijo; no inferencia ni conexiones externas.
    async def test_local_limits_apply_to_every_provider(self):
        now = datetime(2026, 11, 18, 12, tzinfo=timezone(timedelta(hours=2)))
        for provider in ('ollama', 'openai', 'gemini'):
            for field in ('rpm_limit', 'tpm_limit', 'rpd_limit'):
                with self.subTest(provider=provider, field=field):
                    config = AIConfig(provider=provider, model_name=field, rpm_limit=0, tpm_limit=0, rpd_limit=0)
                    setattr(config, field, 1026 if field == 'tpm_limit' else 1)
                    reserve_quota(self.engine, config, [], now=now)
                    with self.assertRaises(IdentityAIError) as caught:
                        reserve_quota(self.engine, config, [], now=now)
                    self.assertEqual(caught.exception.code, 'rate_limited')
                    with Session(self.engine) as session:
                        model = session.get(AIModel, f'{provider}:{field}')
                        snapshot = quota_snapshot(model, now=now)
                        self.assertEqual(snapshot['stats']['minute_requests'], 1)
                        self.assertTrue(snapshot['backoff']['active'])
                        self.assertTrue(snapshot['backoff']['until_iso'].endswith('+00:00'))
                    setattr(config, field, 0)
                    reserve_quota(self.engine, config, [], now=now)
                    with Session(self.engine) as session:
                        self.assertEqual(session.get(AIModel, f'{provider}:{field}').daily_count, 2)

    # Proyección solo lectura: ventanas antiguas/futuras/corruptas y nuevo día
    # muestran cero sin tocar el registro; exacto60s ya permite nueva reserva.
    async def test_usage_projection_expires_without_writes(self):
        now = datetime(2026, 11, 18, 10)
        for start in (now - timedelta(seconds=60), now + timedelta(seconds=1), 'bad'):
            model = AIModel(model_key='ollama:test', provider='ollama', model_name='test', rpm_limit=1,
                tpm_limit=1, rpd_limit=1, minute_window_start=start.isoformat() if isinstance(start, datetime) else start,
                minute_requests=1, minute_tokens=5, daily_date='2026-11-17', daily_count=1)
            original = model.model_dump()
            result = quota_snapshot(model, now=now)
            self.assertEqual(result['stats']['minute_requests'], 0)
            self.assertEqual(result['stats']['minute_tokens'], 0)
            self.assertEqual(result['stats']['daily_count'], 0)
            self.assertFalse(result['backoff']['active'])
            self.assertEqual(model.model_dump(), original)

    # Quota agotada impide incluso abrir HTTP. Un fallo de la única petición
    # autorizada también consume reserva; cambiar proveedor no evita su cuota.
    async def test_ollama_budget_prevents_http_and_counts_failure(self):
        calls = []
        # ------------------------------------------------------------
        # Transporte sin sockets que simula error remoto ya enviado.
        # ------------------------------------------------------------
        def handler(request):
            calls.append(request)
            return httpx.Response(503)
        config = AIConfig(provider='ollama', model_name='limited', base_url='http://ollama.test',
            rpm_limit=1, tpm_limit=0, rpd_limit=0)
        ai = IdentityAI(self.engine, transport=httpx.MockTransport(handler))
        with self.assertRaises(IdentityAIError):
            await ai.infer(config, 'Anime', '', ())
        with self.assertRaises(IdentityAIError) as caught:
            await ai.infer(config, 'Anime', '', ())
        self.assertEqual(caught.exception.code, 'rate_limited')
        self.assertEqual(len(calls), 1)

    # Endpoint de consumo refleja bloqueo real, sin inferir ni modificar SQL.
    # Compara el estado persistido antes/después y prueba aislamiento por modelo.
    async def test_usage_endpoint_reports_active_limits_read_only(self):
        config = AIConfig(provider='ollama', model_name='test', rpm_limit=1, tpm_limit=0, rpd_limit=0)
        reserve_quota(self.engine, config, [])
        with Session(self.engine) as session:
            before = session.get(AIModel, 'ollama:test').model_dump()
        with patch.object(ai_api, 'engine', self.engine):
            result = await ai_api.get_model_limits('ollama', 'test')
            empty = await ai_api.get_model_limits('ollama', 'another')
        self.assertEqual(result['stats']['minute_requests'], 1)
        self.assertEqual(result['backoff']['reason'], 'rpm')
        self.assertEqual(result['backoff']['status'], 'paused')
        self.assertIsNone(empty['stats'])
        self.assertFalse(empty['backoff']['active'])
        with Session(self.engine) as session:
            self.assertEqual(session.get(AIModel, 'ollama:test').model_dump(), before)

    # ------------------------------------------------------------
    # Cloud usa HTTPS fijo, clave en cabecera y JSON explícito; acepta solo ID
    # permitido y cierra stream. Nunca consulta un proveedor real.
    # ------------------------------------------------------------
    async def test_cloud_contract_and_secret_headers(self):
        for provider in ("openai", "gemini"):
            answer = json.dumps({"tvdb_id": 101, "translated_title": "Anime [tvdb-999]"})
            body = ({"choices": [{"finish_reason": "stop", "message": {"content": answer}}]} if provider == "openai" else
                    {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": answer}]}}]})
            stream = JsonStream(body)
            # ------------------------------------------------------------
            # Inspecciona solicitud sin publicarla ni exponer la clave ficticia.
            # ------------------------------------------------------------
            def handler(request):
                self.assertEqual(request.url.scheme, "https")
                self.assertEqual(request.url.query, b"")
                self.assertNotIn("fake-secret", request.content.decode())
                key = "authorization" if provider == "openai" else "x-goog-api-key"
                self.assertIn("fake-secret", request.headers[key])
                return httpx.Response(200, headers={"Content-Type": "application/json"}, stream=stream)
            result = await identify_cloud(provider, "test", "fake-secret", "Anime", "", [IdentityCandidate(tvdb_id=101, title="Anime")],
                                          transport=httpx.MockTransport(handler))
            self.assertEqual((result.tvdb_id, result.translated_title), (101, "Anime"))
            self.assertTrue(stream.closed)

    # ------------------------------------------------------------
    # Salida truncada/negada/no JSON no debe producir decisiones parcialmente
    # válidas, aunque exista contenido analizable. Error no refleja payload.
    # ------------------------------------------------------------
    async def test_cloud_rejects_truncation_and_refusal(self):
        answer = '{"tvdb_id":null,"translated_title":"SECRET"}'
        for body in ({"choices": [{"finish_reason": "length", "message": {"content": answer}}]},
                     {"choices": [{"finish_reason": "stop", "message": {"content": answer, "refusal": "SECRET"}}]},
                     {"choices": []}, {"choices": [{"finish_reason": "stop", "message": {"content": "SECRET"}}]}):
            # ------------------------------------------------------------
            # Stream local por respuesta, sin estado ni red externa.
            # ------------------------------------------------------------
            def handler(request):
                return httpx.Response(200, headers={"Content-Type": "application/json"}, stream=JsonStream(body))
            with self.assertRaises(IdentityAIError) as error:
                await identify_cloud("openai", "test", "fake", "Anime", "", (), transport=httpx.MockTransport(handler))
            self.assertEqual(error.exception.code, "protocol")
            self.assertNotIn("SECRET", str(error.exception))

    # ------------------------------------------------------------
    # Ollama concede 300 s inicialmente y 120 s caliente; cambio/expiración/fallo
    # fuerzan ventana fría siguiente sin descargar modelos ni repetir petición.
    # ------------------------------------------------------------
    async def test_ollama_cold_warm_expired_and_failed(self):
        reads, clock = [], [0]
        fail = [False]
        # ------------------------------------------------------------
        # Captura timeout HTTPX y payload; cada inferencia hace exactamente un
        # POST.
        # ------------------------------------------------------------
        def handler(request):
            reads.append(request.extensions["timeout"]["read"])
            self.assertEqual(json.loads(request.content)["keep_alive"], "5m")
            if fail[0]:
                raise httpx.ReadTimeout("secret")
            return httpx.Response(200, headers={"Content-Type": "application/json"}, stream=JsonStream(
                {"done": True, "done_reason": "stop", "message": {"content": '{"tvdb_id":null,"translated_title":"Anime"}'}}))
        # ------------------------------------------------------------
        # Reloj determinista: no sleeps ni espera real de carga fría.
        # ------------------------------------------------------------
        def now():
            return clock[0]
        ai = IdentityAI(self.engine, transport=httpx.MockTransport(handler), clock=now)
        config = AIConfig(provider="ollama", model_name="test", base_url="http://ollama.test")
        await ai.infer(config, "Anime", "", ())
        await ai.infer(config, "Anime", "", ())
        clock[0] = 241
        await ai.infer(config, "Anime", "", ())
        fail[0] = True
        with self.assertRaises(IdentityAIError):
            await ai.infer(config, "Anime", "", ())
        fail[0] = False
        await ai.infer(config, "Anime", "", ())
        self.assertEqual(reads, [290, 110, 290, 110, 290])

    # ------------------------------------------------------------
    # Dos reservas concurrentes con RPM=1 no pueden gastar ambas; cero equivale
    # sin límite y presupuesto imposible falla antes de una llamada remota.
    # ------------------------------------------------------------
    async def test_atomic_quota_zero_and_impossible_budget(self):
        config = AIConfig(provider="openai", model_name="test", rpm_limit=1, tpm_limit=0, rpd_limit=0)
        results = await asyncio.gather(*(database_call(reserve_quota, self.engine, config, []) for _ in range(2)),
                                       return_exceptions=True)
        self.assertEqual(sum(result is None for result in results), 1)
        error = next(result for result in results if isinstance(result, Exception))
        self.assertEqual(error.code, "rate_limited")
        self.assertGreater(error.retry_after, 0)
        config.rpm_limit = 0
        reserve_quota(self.engine, config, [])
        config.tpm_limit = 1
        with self.assertRaises(IdentityAIError) as caught:
            reserve_quota(self.engine, config, [])
        self.assertEqual(caught.exception.code, "configuration")

    # ------------------------------------------------------------
    # El reloj se consulta después de adquirir la transacción: un segundo thread
    # retrasado no lleva una hora anterior a la ventana recién creada por otro.
    # SQLite temporal, sin red; el mock comprueba orden, no temporización frágil.
    # ------------------------------------------------------------
    async def test_quota_clock_is_sampled_under_write_lock(self):
        engine = self.engine
        observed = []
        class TransactionClock(datetime):
            # --------------------------------------------------------
            # Registra conexión adquirida al leer hora UTC; conserva las demás
            # operaciones datetime reales para no cambiar el algoritmo probado.
            # --------------------------------------------------------
            @classmethod
            def now(cls, tz=None):
                observed.append(engine.pool.checkedout())
                return super().now(tz)
        config = AIConfig(provider="openai", model_name="test", rpm_limit=1, tpm_limit=0, rpd_limit=0)
        with patch('services.ai.runtime.datetime', TransactionClock):
            reserve_quota(engine, config, [])
        self.assertEqual(observed, [1])

    # ------------------------------------------------------------
    # La cuota diaria calcula vencimiento UTC y 429 transportado respeta segundos
    # válidos de Retry-After sin reflejar errores remotos ni retry automático.
    # ------------------------------------------------------------
    async def test_daily_quota_and_remote_retry_after(self):
        config = AIConfig(provider="gemini", model_name="test", rpm_limit=0, tpm_limit=0, rpd_limit=1)
        now = datetime(2026, 1, 1, 23, 59, 40)
        reserve_quota(self.engine, config, [], now=now)
        with self.assertRaises(IdentityAIError) as error:
            reserve_quota(self.engine, config, [], now=now)
        self.assertEqual(error.exception.retry_after, 21)
        reserve_quota(self.engine, config, [], now=now+timedelta(seconds=21))
        # ------------------------------------------------------------
        # 429 local devuelve solo código/espera, nunca body recibido.
        # ------------------------------------------------------------
        def handler(request):
            return httpx.Response(429, headers={"Retry-After": "90"}, text="SECRET")
        with self.assertRaises(IdentityAIError) as error:
            await identify_cloud("gemini", "test", "fake", "Anime", "", (), transport=httpx.MockTransport(handler))
        self.assertEqual(error.exception.retry_after, 90)
