"""Catálogo Sonarr: episodios/lifecycle con SQLite efímera y Sonarr simulado."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from sqlalchemy import delete
from sqlmodel import SQLModel, Session, select

from api.ui import catalog as api, torrents as torrent_api
from core.app import background
from core.app.catalog_io import catalog_session, export_catalog, import_catalog
from core.database.connection import create_sqlite_engine
from core.database.models import Episode, Season, Series, SystemConfig, TorrentCache
from services.arr.sonarr_client import SonarrClient, SonarrError, SonarrStatus
from services.arr.sonarr_contracts import SonarrSeries, SonarrSeason, SonarrEpisode
from services.metadata.catalog import SonarrCatalog, CatalogError, database_call
from services.metadata.catalog_store import invalidate_binding
from services.metadata.contracts import SeriesData
from services.metadata.identity_runner import IdentityRunner
from services.metadata.identity_store import commit_identity, prepare_identity
from services.metadata.tasks import CatalogTasks


class JsonStream(httpx.AsyncByteStream):
    # ------------------------------------------------------------
    # Conserva JSON sintético sin preconsumir Response; no abre recursos reales.
    # ------------------------------------------------------------
    def __init__(self, value):
        self.payload = json.dumps(value).encode()

    # ------------------------------------------------------------
    # Entrega un chunk al consumidor raw del cliente; no requiere cierre adicional.
    # ------------------------------------------------------------
    async def __aiter__(self):
        yield self.payload


# ------------------------------------------------------------
# Fixture normalizada con IDs externos/internos distintos y S00; no red ni DB.
# Contratos reales validan datos antes de devolver el staging simulado.
# ------------------------------------------------------------
def series(tvdb_id=101, sonarr_id=7, title="Serie de prueba"):
    now = datetime.now(timezone.utc)
    return SonarrSeries(series=SeriesData(tvdb_id=tvdb_id, sonarr_series_id=sonarr_id,
        title=title, origin="sonarr_library" if sonarr_id else "sonarr_lookup",
        in_sonarr_library=sonarr_id is not None, identity_verified_at=now, metadata_synced_at=now),
        seasons=[SonarrSeason(season_number=0), SonarrSeason(season_number=1)])


# ------------------------------------------------------------
# Episodio sintético: cero conserva especial, IDs distinguen Sonarr y TVDB.
# Sin I/O; DTO convierte después a PK local de la serie en persistencia.
# ------------------------------------------------------------
def episode(sonarr_id=7, episode_id=70, number=0):
    return SonarrEpisode(sonarr_series_id=sonarr_id, sonarr_episode_id=episode_id,
        tvdb_episode_id=700, season_number=0, episode_number=number, title="Especial")


class SonarrCatalogTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # DB nueva fuera de data real; engine legacy FK-off comprueba activación scoped.
    # Cliente inyectado y cerrado; cleanup HTTP/engine/directorio con orden seguro.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory(prefix="kitsunarr-m4-")
        self.addCleanup(directory.cleanup)
        self.engine = create_sqlite_engine(Path(directory.name) / "test.db", enforce_foreign_keys=False)
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(SystemConfig(api_key="kitsunarr-test", sonarr_url="http://sonarr.test", sonarr_key="test-key"))
            session.commit()
        self.remote = AsyncMock()
        self.remote.__aenter__.return_value = self.remote
        self.remote.get_status.return_value = SonarrStatus("4.0.19.2979")
        self.remote.list_series.return_value = [series()]
        self.remote.get_series_by_tvdb_id.return_value = series()
        self.remote.get_series.return_value = series()
        self.remote.get_episodes.return_value = [episode()]
        self.remote.lookup_series.return_value = []
        # ------------------------------------------------------------
        # Factory sin I/O devuelve mock supervisado por async context manager.
        # ------------------------------------------------------------
        def factory(*auth):
            return self.remote
        self.catalog = SonarrCatalog(self.engine, client_factory=factory)
        self.tasks = CatalogTasks()
        self.addAsyncCleanup(self.tasks.close)
        app = FastAPI()
        app.state.sonarr_catalog = self.catalog
        app.state.catalog_tasks = self.tasks
        app.include_router(api.router)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)

    # ------------------------------------------------------------
    # El índice solo actualiza maestros guardados explícitamente, sin episodios.
    # Resolución posterior aprovecha copia fresca y restaura estado FK del pool.
    # ------------------------------------------------------------
    async def test_library_cache_and_fk_scope(self):
        self.assertEqual((await self.catalog.sync_library())["series_count"], 0)
        self.assertIsNone(await self.catalog.read(101))
        await self.catalog.resolve(101, force=True)
        self.remote.list_series.return_value.append(series(202, 8))
        self.assertEqual((await self.catalog.sync_library(force=True))["series_count"], 1)
        self.assertIsNone(await self.catalog.read(202))
        self.assertTrue((await self.catalog.sync_library())["cached"])
        row = await self.catalog.read(101)
        self.assertNotEqual(row["id"], row["sonarr_series_id"])
        self.assertEqual([s["season_number"] for s in row["seasons"]], [0, 1])
        self.assertTrue((await self.catalog.resolve(101))["cached"])
        self.remote.get_episodes.assert_not_awaited()
        self.assertEqual(self.remote.list_series.await_count, 2)
        with self.engine.connect() as connection:
            self.assertEqual(connection.exec_driver_sql("PRAGMA foreign_keys").scalar(), 0)

    # ------------------------------------------------------------
    # Staging completo de episodios conserva S00, IDs y timestamps independientes;
    # una segunda lectura caliente no consulta red ni rejuvenece los datos.
    # ------------------------------------------------------------
    async def test_episode_snapshot_and_hot_cache(self):
        result = await self.catalog.resolve(101, episodes=True)
        self.assertTrue(result["success"])
        row = result["series"]
        self.assertEqual(row["episodes"][0]["season_number"], 0)
        self.assertEqual(row["episodes"][0]["sonarr_episode_id"], 70)
        self.assertIsNotNone(row["episodes_synced_at"])
        self.assertEqual(self.remote.get_series.await_count, 2)
        self.assertTrue((await self.catalog.resolve(101, episodes=True))["cached"])
        self.remote.get_episodes.assert_awaited_once()

    # ------------------------------------------------------------
    # Temporadas por año atraviesan cliente → SQL → export/import sin truncarse.
    # También viajan la marca finale_type del episodio y el rango cubierto de la ficha.
    # DB nueva efímera; verifica también la temporada de escena y la decisión
    # manual del torrent, sin modificar catálogo/configuración del usuario.
    # ------------------------------------------------------------
    async def test_year_seasons_persist_and_export_roundtrip(self):
        item = series()
        item.seasons.append(SonarrSeason(season_number=2016))
        ep = episode()
        ep.season_number = ep.scene_season_number = 2016
        ep.finale_type = "midseason"
        self.remote.get_series_by_tvdb_id.return_value = item
        self.remote.get_series.return_value = item
        self.remote.get_episodes.return_value = [ep]
        row = (await self.catalog.resolve(101, episodes=True))["series"]
        self.assertEqual(row["episodes"][0]["season_number"], 2016)
        with catalog_session(self.engine, write=True) as session:
            session.add(TorrentCache(guid="UNF-year", original_title="Year", enriched_title="Year",
                                    parsed_season=2016, series_id=row["id"], identity_source="manual",
                                    covered_episode_start=1, covered_episode_end=12))
        raw = export_catalog(self.engine)
        with tempfile.TemporaryDirectory(prefix="kitsunarr-m4-year-") as directory:
            target = create_sqlite_engine(Path(directory) / "new.db", enforce_foreign_keys=True)
            try:
                SQLModel.metadata.create_all(target)
                result = import_catalog(target, raw)
                self.assertEqual(result["added"]["episodes"], 1)
                with Session(target) as session:
                    restored = session.exec(select(Episode)).one()
                    self.assertEqual((restored.season_number, restored.scene_season_number), (2016, 2016))
                    self.assertEqual(restored.finale_type, "midseason")
                    imported = session.get(TorrentCache, "UNF-year")
                    self.assertEqual((imported.parsed_season, imported.covered_episode_start,
                                      imported.covered_episode_end), (2016, 1, 12))
                with target.connect() as connection:
                    self.assertEqual(connection.exec_driver_sql("PRAGMA foreign_key_check").all(), [])
            finally:
                target.dispose()

    # ------------------------------------------------------------
    # Error HTTP conserva íntegro snapshot previo sin fingir éxito; no crea serie
    # cuando aún no existe. Lecturas de fallback no retienen conexión durante red.
    # ------------------------------------------------------------
    async def test_offline_preserves_copy_and_freshness(self):
        before = (await self.catalog.resolve(101, episodes=True))["series"]
        self.remote.get_status.side_effect = SonarrError("unavailable")
        result = await self.catalog.resolve(101, force=True, episodes=True)
        self.assertFalse(result["success"])
        self.assertTrue(result["stale"])
        self.assertEqual(result["series"], before)
        with self.assertRaises(SonarrError):
            await self.catalog.resolve(202)
        self.assertIsNone(await self.catalog.read(202))

    # ------------------------------------------------------------
    # Lookup solo después de ausencia de biblioteca; no consulta episodios para
    # resultado no añadido, ni rebautiza un candidato de otra identidad externa.
    # ------------------------------------------------------------
    async def test_lookup_without_library_never_fetches_episodes(self):
        self.remote.get_series_by_tvdb_id.return_value = None
        self.remote.lookup_series.return_value = [series(101, None)]
        result = await self.catalog.resolve(101, episodes=True)
        self.assertTrue(result["success"])
        self.assertFalse(result["episodes_available"])
        self.assertEqual(result["series"]["origin"], "sonarr_lookup")
        self.remote.get_episodes.assert_not_awaited()
        self.remote.lookup_series.assert_awaited_once_with("tvdb:101")
        self.assertTrue((await self.catalog.resolve(101, episodes=True))["cached"])
        self.remote.lookup_series.assert_awaited_once()
        self.remote.lookup_series.return_value = [series(303, None)]
        result = await self.catalog.resolve(202)
        self.assertEqual(result["code"], "not_found")
        self.assertIsNone(result["series"])

    # ------------------------------------------------------------
    # [] solo borra episodios tras acreditar misma serie antes/después; ausencia
    # o cambio de identidad después de red mantiene el conjunto anterior completo.
    # ------------------------------------------------------------
    async def test_empty_episodes_require_final_identity_check(self):
        before = (await self.catalog.resolve(101, episodes=True))["series"]
        self.remote.get_episodes.return_value = []
        self.remote.get_series.side_effect = [series(), SonarrError("not_found")]
        failed = await self.catalog.resolve(101, force=True, episodes=True)
        self.assertFalse(failed["success"])
        self.assertEqual(await self.catalog.read(101, episodes=True), before)
        self.remote.get_series.side_effect = None
        result = await self.catalog.resolve(101, force=True, episodes=True)
        self.assertEqual(result["series"]["episodes"], [])
        self.assertIsNotNone(result["series"]["episodes_synced_at"])

    # ------------------------------------------------------------
    # Reutilización de ID interno no mezcla episodios; solo se consulta el ID
    # recién resuelto por TVDB. Confirmación ajena se trata como protocolo inválido.
    # ------------------------------------------------------------
    async def test_reinstalled_sonarr_ids_and_identity_mismatch(self):
        await self.catalog.resolve(101, episodes=True)
        self.remote.get_series_by_tvdb_id.return_value = series(101, 17)
        self.remote.get_series.return_value = series(101, 17)
        self.remote.get_episodes.return_value = [episode(17, 170)]
        result = await self.catalog.resolve(101, force=True, episodes=True)
        self.assertEqual(result["series"]["sonarr_series_id"], 17)
        self.remote.get_episodes.assert_awaited_with(17)
        self.remote.get_series.return_value = series(202, 17)
        failed = await self.catalog.resolve(101, force=True, episodes=True)
        self.assertEqual(failed["code"], "protocol")
        self.assertEqual(await self.catalog.read(101, episodes=True), result["series"])

    # ------------------------------------------------------------
    # Cambio de configuración durante HTTP descarta staging; no filtra secretos
    # ni confirma contra instancia que ya no es la guardada.
    # ------------------------------------------------------------
    async def test_connection_changed_during_network_rejects_commit(self):
        # ------------------------------------------------------------
        # Mock remoto cambia solo configuración temporal y comprueba DB cerrada.
        # ------------------------------------------------------------
        async def remote():
            self.assertEqual(self.engine.pool.checkedout(), 0)
            with Session(self.engine) as session:
                config = session.get(SystemConfig, 1)
                config.sonarr_url = "http://other.test"
                session.add(config)
                session.commit()
            return [series()]
        self.remote.list_series.side_effect = remote
        with self.assertRaises(CatalogError) as raised:
            await self.catalog.sync_library()
        self.assertEqual(raised.exception.code, "changed")
        self.assertEqual(await self.catalog.read(), [])

    # ------------------------------------------------------------
    # Instancia nueva invalida IDs/frescura ajenos sin perder textos/episodios,
    # decisiones manuales ni telemetría. La serie revalidada recupera autoridad.
    # ------------------------------------------------------------
    async def test_connection_change_preserves_data_and_manual_torrent(self):
        await self.catalog.resolve(101, episodes=True)
        with Session(self.engine) as session:
            row = session.exec(select(Series)).first()
            session.add(TorrentCache(guid="UNF-test", indexer="unionfansub", original_title="Manual", enriched_title="Manual", series_id=row.id, identity_source="manual", normalized_title="No tocar", normalization_source="manual"))
            config = session.get(SystemConfig, 1)
            config.sonarr_url = "http://other.test"
            session.add(config)
            session.commit()
        self.remote.get_series_by_tvdb_id.return_value = series(202, 27)
        await self.catalog.resolve(202)
        old = await self.catalog.read(101, episodes=True)
        self.assertEqual(old["origin"], "imported")
        self.assertIsNone(old["sonarr_series_id"])
        self.assertEqual(old["episodes"][0]["title"], "Especial")
        self.assertIsNone(old["episodes"][0]["sonarr_episode_id"])
        with Session(self.engine) as session:
            torrent = session.get(TorrentCache, "UNF-test")
            self.assertEqual(torrent.normalized_title, "No tocar")
            self.assertEqual(torrent.identity_source, "manual")

    # ------------------------------------------------------------
    # Dos catálogos nuevos simulan reinicios con configuración igual. Verifica
    # que tanto el refresh como el commit del worker dejan visible la serie
    # anterior en Caché y conservan acreditación y episodios en SQLite.
    # ------------------------------------------------------------
    async def test_first_write_after_restart_preserves_other_series(self):
        first = (await self.catalog.resolve(101, episodes=True))['series']
        with Session(self.engine) as session:
            session.add(TorrentCache(guid='UNF-101', original_title='Serie de prueba', enriched_title='Serie de prueba',
                series_id=first['id'], identification_status='ready', identity_source='automatic',
                parsed_season=1, normalization_status='ready', normalization_source='automatic'))
            session.add(TorrentCache(guid='UNF-303', original_title='Otra temporada 1', enriched_title='Otra temporada 1'))
            session.commit()
        first = await self.catalog.read(101, episodes=True)
        reopened = SonarrCatalog(self.engine, client_factory=self.catalog.client_factory)
        self.remote.get_series_by_tvdb_id.return_value = series(202, 8)
        self.assertTrue((await reopened.resolve(202))['success'])
        self.assertEqual(await reopened.read(101, episodes=True), first)

        reopened = SonarrCatalog(self.engine, client_factory=self.catalog.client_factory)
        self.remote.get_series_by_tvdb_id.return_value = series(303, 9)
        self.remote.get_series.return_value = series(303, 9)
        self.remote.get_episodes.return_value = [episode(9, 90).model_copy(update={'tvdb_episode_id': 900})]
        snapshot = prepare_identity(self.engine, 'UNF-303')
        staged = await reopened.prepare_series(303, expected_connection=snapshot.connection)
        self.assertTrue(await reopened.commit_staged(staged, commit_identity, snapshot))
        self.assertEqual(await reopened.read(101, episodes=True), first)
        self.assertEqual((await reopened.read(202))['origin'], 'sonarr_library')
        with patch.object(torrent_api, 'engine', self.engine):
            data = await torrent_api.get_torrent_cache()
        self.assertEqual({row['tvdb_id'] for row in data['linked_series']}, {'101', '303'})

    # ------------------------------------------------------------
    # El worker vuelve a intentar una pérdida de conexión en SQLite temporal.
    # Solo acredita vínculos listos que existen en Sonarr, dejando una copia
    # importada pendiente y una serie ausente intactas. Conserva la temporada.
    # ------------------------------------------------------------
    async def test_startup_recovers_only_locally_confirmed_links(self):
        first = (await self.catalog.resolve(101, episodes=True))['series']
        with catalog_session(self.engine, write=True) as session:
            invalidate_binding(session, first['id'])
            imported = Series(tvdb_id=202, title='Copia importada')
            absent = Series(tvdb_id=303, title='Serie ausente')
            session.add_all([imported, absent])
            session.flush()
            session.add_all([
                TorrentCache(guid='UNF-101', original_title='Serie de prueba', enriched_title='Serie de prueba',
                    series_id=first['id'], identification_status='ready', identity_source='automatic',
                    parsed_season=1, normalization_status='ready', normalization_source='automatic'),
                TorrentCache(guid='UNF-202', original_title='Importada', enriched_title='Importada', series_id=imported.id,
                    identification_status='blocked', identity_source='imported', normalization_status='ready'),
                TorrentCache(guid='UNF-303', original_title='Ausente', enriched_title='Ausente', series_id=absent.id,
                    identification_status='ready', identity_source='manual', normalization_status='ready'),
            ])
        self.remote.list_series.side_effect = [SonarrError('timeout'), [series(), series(202, 8)]]
        self.remote.get_episodes.reset_mock()
        reopened = SonarrCatalog(self.engine, client_factory=self.catalog.client_factory)
        background.configure_worker(IdentityRunner(reopened))
        self.addCleanup(background.configure_worker, None)
        with patch.object(background, '_BINDING_RECOVERY_RETRY', timedelta(milliseconds=1)):
            task = asyncio.create_task(background.worker_loop())
            try:
                async with asyncio.timeout(4):
                    while (await reopened.read(101))['origin'] != 'sonarr_library':
                        await asyncio.sleep(.01)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertEqual(self.remote.list_series.await_count, 2)
        self.remote.get_episodes.assert_not_awaited()
        self.assertEqual((await reopened.read(202))['origin'], 'imported')
        self.assertEqual((await reopened.read(303))['origin'], 'imported')
        self.assertEqual((await reopened.read(101, episodes=True))['episodes'][0]['title'], 'Especial')
        with patch.object(torrent_api, 'engine', self.engine):
            group = await torrent_api.get_torrent_cache()
            shelf = await torrent_api.get_series_shelf('101')
        self.assertEqual([row['tvdb_id'] for row in group['linked_series']], ['101'])
        self.assertEqual(shelf['torrents'][0]['parsed_season'], 1)
        self.assertEqual(shelf['torrents'][0]['identification_status'], 'ready')

    # ------------------------------------------------------------
    # Ausencia de biblioteca no elimina torrents/catálogo; error no equivale a
    # lista vacía. Full sync no descarga episodios ni arte.
    # ------------------------------------------------------------
    async def test_library_absence_is_not_deletion(self):
        await self.catalog.resolve(101, episodes=True)
        self.remote.list_series.return_value = []
        result = await self.catalog.sync_library(force=True)
        self.assertEqual(result["series_count"], 0)
        row = await self.catalog.read(101, episodes=True)
        self.assertIsNone(row["sonarr_series_id"])
        self.assertEqual(len(row["episodes"]), 1)
        self.remote.list_series.side_effect = SonarrError("protocol")
        with self.assertRaises(SonarrError):
            await self.catalog.sync_library(force=True)
        self.assertEqual(await self.catalog.read(101, episodes=True), row)

    # ------------------------------------------------------------
    # TTL del índice no se hereda tras cambiar conexión y resolver otra serie.
    # También confirma revalidación tras reinicio del servicio sin borrar datos.
    # ------------------------------------------------------------
    async def test_library_ttl_reset_when_resolving_new_connection(self):
        await self.catalog.sync_library()
        with Session(self.engine) as session:
            config = session.get(SystemConfig, 1)
            config.sonarr_url = "http://new.test"
            session.add(config)
            session.commit()
        await self.catalog.resolve(101)
        self.assertFalse((await self.catalog.sync_library())["cached"])
        self.assertEqual(self.remote.list_series.await_count, 2)
        self.catalog._connection = None
        result = await self.catalog.resolve(101)
        self.assertFalse(result["cached"])

    # ------------------------------------------------------------
    # IDs internos intercambiados entre series no colisionan ni cambian PK externa;
    # episodios inválidos por binding conservan texto pero pierden acreditación.
    # ------------------------------------------------------------
    async def test_library_swapped_internal_ids(self):
        self.remote.get_series_by_tvdb_id.side_effect = [series(101, 7), series(202, 8)]
        await self.catalog.resolve(101)
        await self.catalog.resolve(202)
        first_id = (await self.catalog.read(101))["id"]
        self.remote.list_series.return_value = [series(101, 8), series(202, 7)]
        await self.catalog.sync_library(force=True)
        self.assertEqual((await self.catalog.read(101))["sonarr_series_id"], 8)
        self.assertEqual((await self.catalog.read(202))["sonarr_series_id"], 7)
        self.assertEqual((await self.catalog.read(101))["id"], first_id)

    # ------------------------------------------------------------
    # Cancelar HTTP remoto libera cliente y guard sin persistir staging incompleto.
    # Una ejecución posterior es posible; no queda lock ni sesión retenida.
    # ------------------------------------------------------------
    async def test_cancel_network_closes_client_and_unlocks(self):
        started = asyncio.Event()
        # ------------------------------------------------------------
        # Simula espera de red cancelable, sin sesión abierta durante el await.
        # ------------------------------------------------------------
        async def wait_status():
            self.assertEqual(self.engine.pool.checkedout(), 0)
            started.set()
            await asyncio.Event().wait()
        self.remote.get_status.side_effect = wait_status
        task = asyncio.create_task(self.catalog.sync_library())
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.remote.__aexit__.assert_awaited_once()
        self.assertEqual(await self.catalog.read(), [])
        self.remote.get_status.side_effect = None
        self.assertTrue((await self.catalog.sync_library())["success"])

    # ------------------------------------------------------------
    # Refresh automático opcional no persiste si pierde su último vínculo durante
    # HTTP; la decisión del torrent y el snapshot del maestro no se restauran solos.
    # ------------------------------------------------------------
    async def test_link_guard_rechecked_before_commit(self):
        await self.catalog.resolve(101)
        before = await self.catalog.read(101)
        with Session(self.engine) as session:
            session.add(TorrentCache(guid="UNF-linked", original_title="Test", enriched_title="Test", series_id=before["id"]))
            session.commit()
        # ------------------------------------------------------------
        # Simula desvínculo concurrente decidido por usuario, solo en DB
        # temporal.
        # ------------------------------------------------------------
        async def remote(identifier):
            with Session(self.engine) as session:
                torrent = session.get(TorrentCache, "UNF-linked")
                torrent.series_id = None
                session.add(torrent)
                session.commit()
            return series()
        self.remote.get_series_by_tvdb_id.side_effect = remote
        with self.assertRaises(CatalogError) as error:
            await self.catalog.resolve(101, force=True, require_linked=True)
        self.assertEqual(error.exception.code, "changed")
        self.assertEqual(await self.catalog.read(101), before)

    # ------------------------------------------------------------
    # Sin configuración, lectura local sigue disponible y resolver devuelve copia
    # explícitamente obsoleta. No arranca HTTP ni convierte el fallo en not_found.
    # ------------------------------------------------------------
    async def test_missing_configuration_and_invalid_api_ids(self):
        await self.catalog.resolve(101)
        with Session(self.engine) as session:
            config = session.get(SystemConfig, 1)
            config.sonarr_url = None
            session.add(config)
            session.commit()
        self.remote.reset_mock()
        result = await self.catalog.resolve(101)
        self.assertEqual(result["code"], "sonarr_url_missing")
        self.assertTrue(result["stale"])
        self.remote.get_status.assert_not_awaited()
        for identifier in (0, -1, 2**31):
            response = await self.client.get(f"/api/ui/catalog/sonarr/series/{identifier}")
            self.assertEqual(response.status_code, 422)

    # ------------------------------------------------------------
    # Borrado externo durante await no resucita el maestro. Coordinación de API
    # serializa además operaciones propias; require_existing rechaza refresh nuevo.
    # ------------------------------------------------------------
    async def test_deleted_during_refresh_is_not_recreated(self):
        await self.catalog.resolve(101)
        # ------------------------------------------------------------
        # Simula borrado por otra conexión, sin HTTP ni estado real del usuario.
        # ------------------------------------------------------------
        async def remote(identifier):
            with catalog_session(self.engine, write=True) as session:
                session.execute(delete(Series).where(Series.tvdb_id == identifier))
            return series()
        self.remote.get_series_by_tvdb_id.side_effect = remote
        with self.assertRaises(CatalogError):
            await self.catalog.resolve(101, force=True, require_existing=True)
        self.assertIsNone(await self.catalog.read(101))
        with self.assertRaises(CatalogError) as error:
            await self.catalog.resolve(101, require_existing=True)
        self.assertEqual(error.exception.code, "missing")

    # ------------------------------------------------------------
    # Colisión SQL de episodio ajeno revierte maestro y dataset juntos. No deja
    # DELETE parcial aunque el error ocurra después del staging remoto completo.
    # ------------------------------------------------------------
    async def test_episode_collision_rolls_back_everything(self):
        first = (await self.catalog.resolve(101, episodes=True))["series"]
        with catalog_session(self.engine, write=True) as session:
            other = Series(tvdb_id=202, title="Otra")
            session.add(other)
            session.flush()
            session.add(Season(series_id=other.id, season_number=0))
            session.flush()
            session.add(Episode(series_id=other.id, season_number=0, episode_number=1, tvdb_episode_id=999))
        bad = episode()
        bad.tvdb_episode_id = 999
        self.remote.get_episodes.return_value = [bad]
        with self.assertRaises(CatalogError) as error:
            await self.catalog.resolve(101, force=True, episodes=True)
        self.assertEqual(error.exception.code, "storage")
        self.assertEqual(await self.catalog.read(101, episodes=True), first)

    # ------------------------------------------------------------
    # API previsualiza sin altas y guarda al confirmar. Borrado de maestro/vínculos
    # requiere impacto vigente y deja integridad FK. ASGI sin sockets.
    # ------------------------------------------------------------
    async def test_api_catalog_roundtrip_and_delete_guard(self):
        base = "/api/ui/catalog/sonarr"
        self.assertTrue((await self.client.post(base + "/library/sync")).json()["success"])
        preview = (await self.client.get(base + "/preview/101")).json()
        self.assertTrue(preview["success"])
        self.assertFalse(preview["saved"])
        self.assertEqual(len(preview["series"]["episodes"]), 1)
        self.assertEqual((await self.client.get(base + "/series?limit=1")).json()["series"], [])
        self.assertTrue((await self.client.post(base + "/series/101/save", json={})).json()["success"])
        self.assertEqual(len((await self.client.get(base + "/series?limit=1")).json()["series"]), 1)
        self.assertEqual((await self.client.get(base + "/series?limit=201")).status_code, 422)
        result = await self.client.post(base + "/series/101/refresh")
        self.assertTrue(result.json()["success"])
        with Session(self.engine) as session:
            row = session.exec(select(Series)).first()
            session.add(TorrentCache(guid="UNF-bound", indexer="unionfansub", original_title="Bound", enriched_title="Bound", series_id=row.id))
            session.commit()
        selection = {"tvdb_ids": [101]}
        impact = (await self.client.post(base + "/series/delete-preview", json=selection)).json()
        self.assertEqual(impact["series"][0]["torrents"], 1)
        deleted = await self.client.post(base + "/series/delete", json={**selection, "revision": impact["revision"]})
        self.assertEqual(deleted.json(), {"success": True, "series": 1, "torrents": 1})
        with Session(self.engine) as session:
            self.assertIsNone(session.get(TorrentCache, "UNF-bound"))
            self.assertEqual(session.exec(select(Episode)).all(), [])
        self.assertEqual((await self.client.get(base + "/series/101")).status_code, 404)
        self.assertFalse((await self.client.post(base + "/series/101/refresh")).json()["success"])

    # Un lookup fuera de Sonarr no produce episodios ni altas hasta que el
    # usuario elige guardar solo el maestro local. No se llama al POST remoto.
    async def test_explicit_save_of_lookup_without_sonarr_add(self):
        base = "/api/ui/catalog/sonarr"
        self.remote.get_series_by_tvdb_id.return_value = None
        self.remote.lookup_series.return_value = [series(sonarr_id=None)]
        preview = (await self.client.get(base + "/preview/101")).json()
        self.assertFalse(preview["series"]["in_sonarr_library"])
        self.assertEqual(preview["series"]["episodes"], [])
        refused = await self.client.post(base + "/series/101/save", json={})
        self.assertEqual((refused.status_code, refused.json()["code"]), (409, "not_in_library"))
        self.assertIsNone(await self.catalog.read(101))
        saved = (await self.client.post(base + "/series/101/save", json={"local_only": True})).json()
        self.assertTrue(saved["success"])
        self.assertEqual(saved["series"]["origin"], "sonarr_lookup")
        self.remote.get_episodes.assert_not_awaited()
        self.remote.add.assert_not_awaited()

    # ------------------------------------------------------------
    # Catálogo mantiene roundtrip portable sin acreditar IDs Sonarr en
    # destino. DB destino independiente y cerrada; no contactos de proveedores.
    # ------------------------------------------------------------
    async def test_portability_of_synced_catalog(self):
        await self.catalog.resolve(101, episodes=True)
        payload = await database_call(export_catalog, self.engine)
        with tempfile.TemporaryDirectory() as directory:
            target = create_sqlite_engine(Path(directory) / "restore.db")
            try:
                SQLModel.metadata.create_all(target)
                import_catalog(target, payload)
                with Session(target) as session:
                    row = session.exec(select(Series)).first()
                    self.assertEqual(row.tvdb_id, 101)
                    self.assertIsNone(row.sonarr_series_id)
                    self.assertEqual(row.origin, "imported")
                    self.assertEqual(session.exec(select(Episode)).first().season_number, 0)
            finally:
                target.dispose()

    # ------------------------------------------------------------
    # Integra el cliente HTTPX real con catálogo/SQLite: GET-only, [] de episodios y shape oficial
    # sintético. Comprueba que nunca haya conexión SQLite prestada durante red.
    # ------------------------------------------------------------
    async def test_real_client_mock_transport_integration(self):
        calls = []
        # ------------------------------------------------------------
        # Transporte determinista sin sockets ni secretos reales; rechaza POST.
        # ------------------------------------------------------------
        def handler(request):
            self.assertEqual(request.method, "GET")
            self.assertEqual(self.engine.pool.checkedout(), 0)
            calls.append(request.url.path)
            if request.url.path.endswith("system/status"):
                return httpx.Response(200, stream=JsonStream({"appName": "Sonarr", "version": "4.0.19.2979"}), headers={"Content-Type": "application/json"})
            if request.url.path.endswith("episode"):
                return httpx.Response(200, stream=JsonStream([]), headers={"Content-Type": "application/json"})
            row = {"id": 7, "tvdbId": 101, "title": "Anime", "seasons": [{"seasonNumber": 0}]}
            return httpx.Response(200, stream=JsonStream([row] if request.url.path.endswith("/series") else row), headers={"Content-Type": "application/json"})
        # ------------------------------------------------------------
        # Cliente crea/cierra su transporte normal con las mismas
        # restricciones.
        # ------------------------------------------------------------
        def factory(*auth):
            return SonarrClient(*auth, transport=httpx.MockTransport(handler))
        catalog = SonarrCatalog(self.engine, client_factory=factory)
        result = await catalog.resolve(101, episodes=True)
        self.assertTrue(result["success"])
        self.assertEqual(result["series"]["episodes"], [])
        self.assertEqual(calls.count("/api/v3/series/7"), 2)

    # ------------------------------------------------------------
    # Composición real crea el catálogo sin red y protege sus rutas con sesión. Al apagar
    # drena una consulta activa y limpia app.state aunque el HTTP no la esperase.
    # DB/clave son temporales; worker sin I/O. Comprueba también composición/cierre
    # del runner y supervisor compartidos, sin abrir conexiones de proveedores.
    # ------------------------------------------------------------
    async def test_main_lifespan_and_authentication(self):
        import main
        app = FastAPI()
        app.include_router(api.router)
        app.middleware("http")(main.security_middleware)
        started = asyncio.Event()
        # ------------------------------------------------------------
        # Worker sin I/O: representa solo la obligación de cancelarlo al apagar.
        # ------------------------------------------------------------
        async def worker():
            await asyncio.Event().wait()
        # ------------------------------------------------------------
        # Espera Sonarr cancelable; observa ausencia de conexiones SQLite
        # abiertas.
        # ------------------------------------------------------------
        async def status():
            self.assertEqual(self.engine.pool.checkedout(), 0)
            started.set()
            await asyncio.Event().wait()
        # ------------------------------------------------------------
        # Cliente remoto del test permite que main componga el servicio real.
        # ------------------------------------------------------------
        def factory(*auth):
            return self.remote
        self.remote.get_status.side_effect = status
        with patch.object(main, "engine", self.engine), patch.object(main, "create_db_and_tables"), patch.object(main, "worker_loop", worker):
            async with main.lifespan(app):
                self.assertIs(app.state.identity_runner.catalog, app.state.sonarr_catalog)
                self.assertIs(app.state.identity_runner.ai, app.state.identity_ai)
                self.assertEqual(app.state.identity_tasks.status()["capacity"], 1)
                self.assertIsNotNone(app.state.sonarr_catalog)
                self.remote.get_status.assert_not_awaited()
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                    self.assertEqual((await client.get("/api/ui/catalog/sonarr/series")).status_code, 401)
                    self.assertEqual((await client.post("/api/ui/catalog/sonarr/library/sync")).status_code, 401)
                app.state.sonarr_catalog.client_factory = factory
                pending = asyncio.create_task(app.state.catalog_tasks.run(("library",), app.state.sonarr_catalog.sync_library))
                await started.wait()
            with self.assertRaises(asyncio.CancelledError):
                await pending
        self.assertIsNone(app.state.sonarr_catalog)
        self.assertIsNone(app.state.catalog_tasks)
        self.assertIsNone(app.state.identity_runner)
        self.assertIsNone(app.state.identity_ai)
        self.assertIsNone(app.state.identity_tasks)
        self.remote.__aexit__.assert_awaited_once()


class CatalogTaskTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Cancelación repetida no abandona thread SQL iniciado: slot solo termina tras
    # cerrar su trabajo. Eventos sustituyen tiempos largos y no hay red ni DB real.
    # ------------------------------------------------------------
    async def test_database_thread_drained_on_repeated_cancel(self):
        started, release, closed = threading.Event(), threading.Event(), threading.Event()
        # ------------------------------------------------------------
        # Representa un writer corto cuyo cierre debe preceder al fin del await.
        # ------------------------------------------------------------
        def work():
            started.set()
            release.wait(5)
            closed.set()
            return 1
        task = asyncio.create_task(database_call(work))
        try:
            for _ in range(1000):
                if started.is_set():
                    break
                await asyncio.sleep(0.001)
            self.assertTrue(started.is_set())
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
            self.assertFalse(task.done())
        finally:
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(closed.is_set())

    # ------------------------------------------------------------
    # Deduplica clave y limita pendientes; cancelación de consumidor no abandona
    # job compartido. Tras terminar retira referencias, sin histórico creciente.
    # ------------------------------------------------------------
    async def test_dedup_capacity_and_disconnected_waiter(self):
        tasks = CatalogTasks(capacity=2)
        self.addAsyncCleanup(tasks.close)
        started, release = asyncio.Event(), asyncio.Event()
        calls = []
        # ------------------------------------------------------------
        # Mantiene un único trabajo activo hasta señal explícita; sin red/DB.
        # ------------------------------------------------------------
        async def work():
            calls.append(1)
            started.set()
            await release.wait()
            return "ok"
        first = asyncio.create_task(tasks.run(("series", 1), work))
        await started.wait()
        duplicate = asyncio.create_task(tasks.run(("series", 1), work))
        pending = asyncio.create_task(tasks.run(("series", 2), work))
        await asyncio.sleep(0)
        self.assertEqual(tasks.status()["pending"], 1)
        with self.assertRaises(CatalogError):
            await tasks.run(("series", 3), work)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        release.set()
        self.assertEqual(await duplicate, "ok")
        self.assertEqual(await pending, "ok")
        self.assertEqual(len(calls), 2)
        self.assertEqual(tasks.status()["active"], 0)

    # ------------------------------------------------------------
    # Shutdown cancela actividad y cola, consume excepciones y rechaza nuevas
    # reservas. El finally remoto confirma cierre antes de que close retorne.
    # ------------------------------------------------------------
    async def test_shutdown_cancels_and_drains(self):
        tasks = CatalogTasks()
        started, closed = asyncio.Event(), asyncio.Event()
        # ------------------------------------------------------------
        # Simula HTTP largo con limpieza obligatoria al cancelar.
        # ------------------------------------------------------------
        async def work():
            try:
                started.set()
                await asyncio.Event().wait()
            finally:
                closed.set()
        waiter = asyncio.create_task(tasks.run(("library",), work))
        await started.wait()
        await tasks.close()
        self.assertTrue(closed.is_set())
        with self.assertRaises(asyncio.CancelledError):
            await waiter
        self.assertEqual(tasks.status()["active"], 0)
        with self.assertRaises(CatalogError):
            await tasks.run(("new",), work)
