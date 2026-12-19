"""Retirada proveedores externos, descubrimiento progresivo y publicación/pacing aislados."""

import asyncio
from datetime import datetime
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from sqlmodel import Session, SQLModel, select

from core.app.catalog_io import export_catalog, import_catalog, catalog_session
from core.app.indexers.pacing import ScrapePacer, paced_get
from core.database.connection import create_sqlite_engine
from core.database.models import SystemConfig, Series, TorrentCache, TorrentCandidatePool
from services.artwork.resolver import read_plan
from services.metadata.catalog import SonarrCatalog, candidate_queries
from services.metadata.identity import CandidateSet, IdentityCandidate
from services.metadata.identity_store import prepare_identity
from services.metadata.identity_store import normalized_decision
from services.metadata.identity_runner import IdentityRunner
from services.metadata.presentation import torrent_projection
from services.metadata.query_identity import seed_query_identity, seeded_candidates, save_hypotheses
from services.metadata.search import SearchContext
from services.arr.sonarr_client import SonarrError
from services.arr.sonarr_contracts import SonarrSeries
from services.metadata.contracts import SeriesData
from api.torznab import torznab
from api.ui import views


# ------------------------------------------------------------
# DTO sintético: library=True añade ID/pertenencia Sonarr; por defecto lookup.
# No abre red ni usa secretos y sirve a las pruebas manuales/de exportación.
# ------------------------------------------------------------
def remote(identifier, title, *, library=False):
    return SonarrSeries(series=SeriesData(tvdb_id=identifier, title=title,
        sonarr_series_id=identifier if library else None,
        origin='sonarr_library' if library else 'sonarr_lookup',
        in_sonarr_library=library, identity_verified_at=datetime(2026, 1, 1)))


class ProgressiveTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # DB independiente y cliente con contexto simulado; cleanup devuelve las
    # conexiones antes de retirar los temporales. Ninguna API externa real.
    # ------------------------------------------------------------
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='refinement-')
        self.addCleanup(folder.cleanup)
        self.engine = create_sqlite_engine(Path(folder.name) / 'test.db')
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(SystemConfig(api_key='fake', sonarr_url='http://sonarr.test', sonarr_key='fake'))
            session.add(TorrentCache(guid='UNF-1', original_title='Gate', enriched_title='Gate', size_bytes=1024))
            session.commit()
        self.client = AsyncMock()
        self.client.__aenter__.return_value = self.client
        self.client.list_series.return_value = []
        # ------------------------------------------------------------
        # Devuelve cliente prestado al contexto del catálogo, sin abrir sockets.
        # ------------------------------------------------------------
        def factory(*args):
            return self.client
        self.catalog = SonarrCatalog(self.engine, client_factory=factory)

    # ------------------------------------------------------------
    # Respeta el título completo y cada prefijo, hasta una palabra; las palabras
    # Season y el fansub incrustado no se retiran antes de la primera consulta.
    # ------------------------------------------------------------
    def test_prefixes_preserve_tracker_text(self):
        title = 'XMX Gate: Jieitai Kanochi nite, Kaku Tatakaeri 2nd Season'
        result = candidate_queries('[Union Fansub | XMX] ' + title)
        self.assertEqual(result, tuple(' '.join(title.split()[:n]) for n in range(9, 0, -1)))
        self.assertEqual(result[-1], 'XMX')
        self.assertEqual(candidate_queries('GATE'), ('GATE',))
        self.assertLessEqual(len(candidate_queries(' '.join(['x'] * 100))), 64)
        with self.assertRaises(ValueError):
            candidate_queries('!')

    # ------------------------------------------------------------
    # Prefijos/aliases del índice, sin lookup, recomendaciones nuevas ni maestros.
    # Una repetición usa el mismo índice RAM sin otra consulta a Sonarr.
    # ------------------------------------------------------------
    async def test_additive_prefix_lookup_and_cache(self):
        self.client.list_series.return_value = [remote(2, 'GATE', library=True).model_copy(update={
            'series': remote(2, 'GATE', library=True).series.model_copy(update={'aliases': ['Gate: Jieitai']})})]
        found = await self.catalog.discover_candidates('Gate Season 2', progressive=True)
        self.client.lookup_series.assert_not_awaited()
        self.assertEqual([item.tvdb_id for item in found.candidates], [2])
        self.assertIn('Gate: Jieitai', found.candidates[0].aliases)
        self.assertFalse(any(item.query_recommended for item in found.candidates))
        self.assertIsNone(found.obvious_id)
        self.assertEqual(await self.catalog.discover_candidates('Gate Season 2', progressive=True), found)
        self.client.list_series.assert_awaited_once()
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(Series)).all(), [])

    # ------------------------------------------------------------
    # Índice RAM hasta5000series; TTL/conexión invalidan sin historial de términos
    # ni lookup por palabra. Todos los nombres comparten una descarga de biblioteca.
    # ------------------------------------------------------------
    async def test_cache_bound_expiry_connection_and_simple_mode(self):
        self.client.lookup_series.return_value = []
        for i in range(66):
            await self.catalog.discover_candidates(f'Anime{i}', progressive=True)
        self.client.list_series.assert_awaited_once()
        await self.catalog.discover_candidates('Un nombre largo')
        self.client.lookup_series.assert_not_awaited()
        self.catalog._hypothesis_until = 0
        await self.catalog.discover_candidates('Anime65', progressive=True)
        self.assertEqual(self.client.list_series.await_count, 2)
        with Session(self.engine) as session:
            config = session.get(SystemConfig, 1); config.sonarr_key = 'changed'
            session.add(config); session.commit()
        await self.catalog.discover_candidates('Anime65', progressive=True)
        self.assertEqual(self.client.list_series.await_count, 3)

    # ------------------------------------------------------------
    # Error HTTP no es ausencia ni se cachea; descubrimiento limita5adicionales
    # y overflow explícito del contrato sigue impidiendo elegir. El runner bloquea para
    # revisión sin reintentos inútiles ni maestros SQL parciales.
    # ------------------------------------------------------------
    async def test_errors_and_overflow_are_explicit(self):
        self.client.list_series.side_effect = SonarrError('timeout')
        with self.assertRaises(SonarrError):
            await self.catalog.discover_candidates('Gate', progressive=True)
        self.assertFalse(self.catalog._hypothesis_library)
        self.client.list_series.side_effect = None
        self.client.list_series.return_value = [remote(i, 'Anime', library=True) for i in range(1, 12)]
        found = await self.catalog.discover_candidates('Anime', progressive=True)
        self.assertEqual(len(found.candidates), 5)
        self.assertFalse(found.overflow)
        overflow = CandidateSet(found.candidates, (), None, True, found.connection)
        with patch.object(self.catalog, 'discover_candidates', new=AsyncMock(return_value=overflow)):
            result = await IdentityRunner(self.catalog).process(['UNF-1'])
        self.assertEqual(result['failed'], 1)
        with Session(self.engine) as session:
            self.assertEqual(session.get(TorrentCache, 'UNF-1').identification_status, 'blocked')

    # ------------------------------------------------------------
    # Solo la búsqueda Sonarr recomienda; discovery añade hipótesis sin borrar
    # la marca ni confirmar identidad. Interactiva no añade ninguna recomendación.
    # ------------------------------------------------------------
    async def test_recommendation_only_from_arr_and_additive(self):
        self.client.list_series.return_value = [remote(1, 'Gate', library=True), remote(2, 'Otro Gate', library=True)]
        found = await self.catalog.discover_candidates('Gate', progressive=True)
        context = SearchContext(tvdb_id=1, query_candidates=found)
        with catalog_session(self.engine, write=True) as session:
            row = session.get(TorrentCache, 'UNF-1')
            seed_query_identity(session, row, context)
        snapshot = prepare_identity(self.engine, 'UNF-1')
        self.assertTrue(save_hypotheses(self.engine, snapshot, found))
        pool = seeded_candidates(self.engine, snapshot)
        self.assertEqual([c.tvdb_id for c in pool.candidates if c.query_recommended], [1])
        with catalog_session(self.engine, write=True) as session:
            row = session.get(TorrentCache, 'UNF-1')
            seed_query_identity(session, row, SearchContext(tvdb_id=2, interactive=True, query_candidates=found))
            self.assertIsNone(row.series_id)
        self.assertEqual([c.tvdb_id for c in seeded_candidates(self.engine, snapshot).candidates if c.query_recommended], [1])



    # ------------------------------------------------------------
    # Export/import offline conserva la reserva proveedores externos y los candidatos, pero
    # importar no puede crear una recomendación Sonarr sin petición en destino.
    # Usa otra DB nueva y comprueba sus registros sin ejecutar workers/red.
    # ------------------------------------------------------------
    def test_portability_retains_reserved_data_without_recommending(self):
        with Session(self.engine) as session:
            series = Series(tvdb_id=1, title='Gate', origin='imported')
            session.add(series); session.commit(); session.refresh(series)
            session.add(TorrentCandidatePool(torrent_guid='UNF-1', candidates=[
                IdentityCandidate(tvdb_id=1, title='Gate', query_recommended=True).model_dump()]))
            session.commit()
        raw = export_catalog(self.engine)
        with tempfile.TemporaryDirectory(prefix='refinement-import-') as folder:
            target = create_sqlite_engine(Path(folder) / 'target.db')
            try:
                SQLModel.metadata.create_all(target)
                import_catalog(target, raw)
                with Session(target) as session:
                    pool = session.get(TorrentCandidatePool, 'UNF-1')
                    self.assertEqual(pool.candidates[0]['tvdb_id'], 1)
                    self.assertFalse(pool.candidates[0]['query_recommended'])
            finally:
                target.dispose()

    # ------------------------------------------------------------
    # Fallar la identificación no debe borrar una temporada explícita y válida
    # del tracker. Sin maestro no existe evidencia para contradecir S02/S00.
    # ------------------------------------------------------------
    def test_season_survives_missing_identity(self):
        with Session(self.engine) as session:
            for season in (0, 2):
                decision, review = normalized_decision(session, f'Anime S{season:02d}', '', None)
                self.assertEqual(decision.parsed_season, season)
                self.assertFalse(review)

    # ------------------------------------------------------------
    # La vista previa con GUID resuelve con los archivos de la ficha, como el worker:
    # un arco con rango declarado se acredita; sin GUID no hay vídeos que lo
    # respalden y se abstiene sin error. Base temporal, sin red.
    # ------------------------------------------------------------
    def test_preview_uses_torrent_files(self):
        import json
        from core.database.catalog_models import Episode, Season
        from services.metadata.identity_store import preview_decision
        title = 'Anime - Arco 03 [035-045]'
        with Session(self.engine) as session:
            session.add(Series(id=7, tvdb_id=7, sonarr_series_id=7, title='Anime', origin='sonarr_library', in_sonarr_library=True,
                identity_verified_at=datetime(2026, 1, 1)))
            session.flush()
            for season, total in ((1, 30), (2, 40)):
                session.add(Season(series_id=7, season_number=season))
                session.flush()
                for number in range(1, total + 1):
                    session.add(Episode(series_id=7, season_number=season, episode_number=number,
                        absolute_number=number + (30 if season == 2 else 0)))
            row = session.get(TorrentCache, 'UNF-1')
            row.original_title = title
            row.file_entries_json = json.dumps([{'path': f'Anime - {n:03d} - [G].mkv', 'size_bytes': 1}
                                                for n in range(35, 46)])
            session.add(row)
            session.commit()
        with_files, _ = preview_decision(self.engine, title, '', 7, guid='UNF-1')
        without_files, _ = preview_decision(self.engine, title, '', 7)
        self.assertEqual((with_files.parsed_season, with_files.covered_episode_start, with_files.covered_episode_end), (2, 5, 15))
        self.assertEqual(without_files.parsed_season, -1)



    # ------------------------------------------------------------
    # Mismo GUID se publica de nuevo tras cambiar identidad/temporada; snapshot
    # tracker intacto, usando canónico acreditado al publicar, nunca el resultado IA.
    # ------------------------------------------------------------
    def test_dynamic_publication_from_current_database(self):
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-1')
            row.original_title = '[Union Fansub | XMX] Gate: Jieitai'
            row.enriched_title = row.original_title + ' [HEVC] [MKV]'
            row.normalization_status = 'ready'; row.normalization_updated_at = datetime(2026, 1, 1)
            row.normalized_title = 'Nombre IA'; row.parsed_season = 2
            session.add(row); session.commit()
        with patch.object(torznab, 'engine', self.engine):
            first = {'guid': 'UNF-1'}
            torznab._upsert_and_enrich_torznab_result(first, 'unionfansub', 'Union Fansub', 'http://app.test', '')
            self.assertIn(' S02 [HEVC]', first['title']); self.assertNotIn('[tvdb-', first['title'])
            with Session(self.engine) as session:
                series = Series(tvdb_id=295222, title='GATE CANÓNICO', origin='sonarr_library', sonarr_series_id=7,
                                in_sonarr_library=True, identity_verified_at=datetime(2026, 1, 1))
                session.add(series); session.commit(); session.refresh(series)
                row = session.get(TorrentCache, 'UNF-1'); row.series_id = series.id
                row.identification_status = 'ready'; session.add(row); session.commit()
            second = {'guid': 'UNF-1'}
            torznab._upsert_and_enrich_torznab_result(second, 'unionfansub', 'Union Fansub', 'http://app.test', '')
            self.assertEqual(second['title'], '[Union Fansub | XMX] GATE CANÓNICO S02 [tvdb-295222] [HEVC] [MKV]')
            self.assertEqual(second['tvdb_id'], '295222')


class TitleTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Producto cartesiano ID/S, especiales/temporadas por año y ausencia. Codec
    # poco común se conserva; ningún campo exige que el otro esté disponible.
    # ------------------------------------------------------------
    def test_independent_markers(self):
        title = '[Union Fansub | Fansub] Nombre del tracker'
        source = title + ' [HEVC] [Audio: Japonés] [Subs: Español] [OGM]'
        for tvdb in (None, '295222'):
            for season in (-1, None, 0, 2, 2025):
                expected = title + (f' S{season:02d}' if season is not None and season >= 0 else '')
                expected += f' [tvdb-{tvdb}]' if tvdb else ''
                expected += ' [HEVC] [Audio: Japonés] [Subs: Español] [OGM]'
                self.assertEqual(torznab._compose_sonarr_title(title, source, tvdb, season), expected)
        unusual = ' [DivX 640x480] [Audio: Japonés] [Subs: Español] [FLV]'
        self.assertEqual(torznab._compose_sonarr_title(title, title + unusual, '1', 2),
                         title + ' S02 [tvdb-1]' + unusual)

    # ------------------------------------------------------------
    # TVDB/temporada generados anteriores no reaparecen, prefijo no se confunde
    # con codec del fansub y valores fuera de contrato no forman marcadores.
    # ------------------------------------------------------------
    def test_stale_markers_and_fansub(self):
        title = '[Union Fansub | ADV] Gate'
        self.assertEqual(torznab._compose_sonarr_title(title + ' [tvdb-123] [S99]', title + ' [S99] [MKV]', None, 0), title + ' S00 [MKV]')
        self.assertEqual(torznab._compose_sonarr_title(title, title, 'bad', -1), title)


class PacingTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Reloj virtual y GET con yield: aunque llegan8 llamadas concurrentes, nunca
    # se solapan y cada inicio dista la pausa por defecto (0,5 s). No red ni espera de pared.
    # ------------------------------------------------------------
    async def test_global_serialization_and_spacing(self):
        now, starts, active = [0.0], [], [0]
        # ------------------------------------------------------------
        # Avanza solo reloj sintético, cede ejecución para comprobar el lock.
        # ------------------------------------------------------------
        async def sleep(delay):
            now[0] += delay; await asyncio.sleep(0)
        # ------------------------------------------------------------
        # Simula cliente remoto y detecta concurrencia indebida durante HTTP.
        # ------------------------------------------------------------
        async def get(*args, **kwargs):
            active[0] += 1; self.assertEqual(active[0], 1); starts.append(now[0])
            await asyncio.sleep(0); active[0] -= 1
            return httpx.Response(200)
        # ------------------------------------------------------------
        # Reloj escalar del test, sin acceso al reloj o estado de la instalación.
        # ------------------------------------------------------------
        def clock():
            return now[0]
        gate = ScrapePacer(clock=clock, sleep=sleep)
        with patch('core.app.indexers.pacing._pacer', gate), patch('core.app.indexers.pacing._loop', asyncio.get_running_loop()):
            await asyncio.gather(*(paced_get(SimpleNamespace(get=get), 'https://tracker.test') for _ in range(8)))
        self.assertEqual(starts, [i * .5 for i in range(8)])
        self.assertEqual(gate.pending, 0); self.assertFalse(gate.busy)

    # ------------------------------------------------------------
    # Fallo/cancelación no omite separación; 429 (o 503 con Retry-After) limita
    # la siguiente solicitud sin reintentar la anterior. Espera bajo timeout se cancela sin enviar GET.
    # ------------------------------------------------------------
    async def test_failure_429_and_cancel_release_slot(self):
        now, sleeps = [0.0], []
        # ------------------------------------------------------------
        # Reloj virtual para la cortesía y Retry-After, sin sleeps reales.
        # ------------------------------------------------------------
        async def sleep(delay):
            sleeps.append(delay); now[0] += delay
        # ------------------------------------------------------------
        # Reloj virtual compartido con la espera del test; nunca persiste datos.
        # ------------------------------------------------------------
        def clock():
            return now[0]
        gate = ScrapePacer(clock=clock, sleep=sleep)
        client = SimpleNamespace(get=AsyncMock(side_effect=[httpx.ConnectError('unavailable'), httpx.Response(429, headers={'Retry-After': '4'}), httpx.Response(200),
            httpx.Response(503, headers={'Retry-After': '7'}), httpx.Response(503), httpx.Response(200)]))
        with self.assertRaises(httpx.ConnectError):
            await gate.get(client, 'url')
        for _ in range(5):
            await gate.get(client, 'url')
        # 503 sin Retry-After solo deja la pausa normal; con cabecera, la respeta.
        self.assertEqual(sleeps, [.5, 4, .5, 7, .5])
        gate = ScrapePacer(); gate.next_at = gate.clock() + 10
        client.get.reset_mock()
        with self.assertRaises(TimeoutError):
            async with asyncio.timeout(.01):
                await gate.get(client, 'url')
        client.get.assert_not_awaited()
        self.assertEqual(gate.pending, 0); self.assertFalse(gate.busy)

    # ------------------------------------------------------------
    # Cancelar GET en curso libera slot, deja cortesía y nunca deja task huérfana.
    # La cola acotada rechaza entrada33 sin siquiera llamar al cliente.
    # ------------------------------------------------------------
    async def test_cancel_inflight_and_queue_bound(self):
        gate, entered = ScrapePacer(), asyncio.Event()
        # ------------------------------------------------------------
        # Simula solicitud que solo termina con cancelación del caller.
        # ------------------------------------------------------------
        async def get(*args):
            entered.set(); await asyncio.Event().wait()
        client = SimpleNamespace(get=get)
        task = asyncio.create_task(gate.get(client, 'url'))
        await entered.wait(); task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(gate.pending, 0); self.assertGreater(gate.next_at, gate.clock())
        gate.pending = 32
        with self.assertRaises(httpx.PoolTimeout):
            await gate.get(client, 'url')
