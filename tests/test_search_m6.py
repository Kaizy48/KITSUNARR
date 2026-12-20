"""Contrato de búsqueda: contexto, incertidumbre, recursos y frontera Torznab."""

import asyncio
import tempfile
import unittest
import httpx
from dataclasses import replace
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET

from sqlmodel import SQLModel, Session, create_engine, select
from starlette.datastructures import QueryParams
from core.database.models import Series, Season, Episode, IndexerConfig, SystemConfig, TorrentCache
from core.app.indexers.base import SearchResults, IndexerSearchError
import core.app.indexers.unionfansub as union
import api.ui.torrents as ui
from services.metadata.search import (
    SearchError, SearchContext, parse_search, release_numbers,
    matches_search, resolve_search, search_indexer,
)
import api.torznab.torznab as torznab


class SearchParameterTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Comprueba absoluto anime, texto numérico y S00 sin SQL/red. Entradas
    # equivalentes a NewznabRequestGenerator; regresiones fallan por aserción.
    # ------------------------------------------------------------
    def test_anime_absolute_text_and_specials_are_distinct(self):
        context = parse_search({'t': 'tvsearch', 'tvdbid': '355966', 'q': '03'})
        self.assertEqual(context.absolute_episode, 3)
        self.assertIsNone(context.episode)
        self.assertEqual(parse_search({'q': '86'}).text, '86')
        self.assertIsNone(parse_search({'q': '86'}).absolute_episode)
        self.assertEqual(parse_search({'season': '0', 'ep': '01'}).season, 0)

    # ------------------------------------------------------------
    # Valida daily sin confundir fecha de emisión con temporada o pub_date.
    # No I/O; fecha inválida debe dar error local cerrado.
    # ------------------------------------------------------------
    def test_daily_date_and_rss(self):
        context = parse_search({'season': '2024', 'ep': '02/29'})
        self.assertEqual(context.air_date, date(2024, 2, 29))
        self.assertIsNone(context.season)
        self.assertEqual(parse_search({}).source, 'rss')
        with self.assertRaises(SearchError):
            parse_search({'season': '2023', 'ep': '02/29'})

    # ------------------------------------------------------------
    # Rechaza números malformados, duplicados contradictorios y controles antes
    # de I/O; no devuelve valores sensibles en mensaje de error.
    # ------------------------------------------------------------
    def test_invalid_parameters(self):
        for params in ({'tvdbid': '0'}, {'season': '-1'}, {'limit': '101'},
                       {'cat': '5070,'}, {'offset': '2.5'}, {'q': 'x\x00'},
                       {'q': 'x' * 501}, {'t': 'movie'}, {'ep': '9' * 100},
                       QueryParams('tvdbid=1&tvdbId=2'), QueryParams('q=a&q=b')):
            with self.subTest(params=str(params)[:60]), self.assertRaises(SearchError):
                parse_search(params)
        self.assertEqual(parse_search({'cat': '5070,5000,5070'}).categories, (5000, 5070))

    # ------------------------------------------------------------
    # La falta de identidad/numeración nunca equivale a incompatibilidad.
    # Solo ID acreditado distinto se excluye; dato legacy no acredita nada.
    # ------------------------------------------------------------
    def test_unknowns_remain_provisional(self):
        context = SearchContext(tvdb_id=101, season=0, episode=3)
        self.assertTrue(matches_search({'title': 'Anime OVA [HEVC EAC3]', 'tvdb_id': 102}, context))
        self.assertFalse(matches_search({'title': 'Anime', 'confirmed_tvdb_id': 102}, context))

    # ------------------------------------------------------------
    # Comprueba rangos acotados, años y palabras técnicas sin regex parcial.
    # Funciones puras: no se expanden listas de temporadas/episodios gigantes.
    # ------------------------------------------------------------
    def test_explicit_ranges_and_technical_tokens(self):
        self.assertEqual(release_numbers('Anime S2016E01-E12'), ((2016, 2016), ((1, 12),)))
        self.assertEqual(release_numbers('Anime [HEVC EAC3 1080p]')[1], ())
        self.assertTrue(matches_search({'title': 'Anime S00E01-E12'}, SearchContext(season=0, episode=3)))
        self.assertFalse(matches_search({'title': 'Anime S01E01-E12'}, SearchContext(season=0)))
        self.assertFalse(matches_search({'title': 'Anime S01E01-E12'}, SearchContext(episode=13)))

    # ------------------------------------------------------------
    # Un pack multitemporada no acredita correspondencia entre todos sus S/E.
    # Evita perder temporadas completas por un rango referido solo a otra parte.
    # ------------------------------------------------------------
    def test_mixed_season_packs_keep_uncertain_episodes(self):
        self.assertEqual(release_numbers('Anime S01-S03 E01-E12'), ((1, 3), ()))
        self.assertTrue(matches_search({'title': 'Anime S01-S03 E01-E12'}, SearchContext(season=2, episode=20)))
        self.assertFalse(matches_search({'title': 'Anime S01-S03 E01-E12'}, SearchContext(season=4)))
        self.assertTrue(matches_search({'title': 'Anime S01E01 S02E02'}, SearchContext(season=2, episode=3)))

    # ------------------------------------------------------------
    # Absoluto solo filtra usando correspondencia local de la misma identidad.
    # Sin mapa no inventa equivalencia con episodio relativo ni descarta ficha.
    # ------------------------------------------------------------
    def test_absolute_requires_mapping_and_identity(self):
        row = {'title': 'Anime S02E03', 'confirmed_tvdb_id': 101}
        self.assertTrue(matches_search(row, SearchContext(tvdb_id=101, absolute_episode=15)))
        self.assertTrue(matches_search(row, SearchContext(tvdb_id=101, absolute_episode=15, episode_targets=((2, 3),))))
        self.assertFalse(matches_search(row, SearchContext(tvdb_id=101, absolute_episode=15, episode_targets=((1, 3),))))

    # ------------------------------------------------------------
    # Un ID eliminado no resucita desde marcadores embebidos en título/técnicos.
    # Solo el ID efectivo del caller se añade; sin mutación de snapshot ni I/O.
    # ------------------------------------------------------------
    def test_stale_title_marker_is_not_published(self):
        self.assertEqual(torznab._compose_sonarr_title('GATE',
            '[Union Fansub | Group] Gate S2 [HEVC] [Audio: Japonés] [Subs: Español] [MKV]', '295222'),
            '[Union Fansub | Group] GATE [tvdb-295222] [HEVC] [Audio: Japonés] [Subs: Español] [MKV]')
        title = torznab._compose_sonarr_title('Anime [tvdb-999]', '[1080p] [tvdb-999]', None)
        self.assertNotIn('tvdb', title.lower())
        title = torznab._compose_sonarr_title('Anime [tvdb-999]', '[1080p]', '101')
        self.assertIn('[tvdb-101]', title)
        self.assertNotIn('999', title)


class SearchIntegrationTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Cada test obtiene SQLite temporal con esquema actual, sin datos reales.
    # Crea maestro acreditado mínimo e indexador fake; cleanup cierra recursos.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix='search-m6-')
        self.addCleanup(self.folder.cleanup)
        self.engine = create_engine(f'sqlite:///{self.folder.name}/test.db', connect_args={'check_same_thread': False})
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(Series(id=1, tvdb_id=101, title='Anime Canonical', origin='sonarr_lookup', in_sonarr_library=False, identity_verified_at=datetime(2026, 1, 1)))
            session.add(Season(series_id=1, season_number=2))
            session.add(Episode(series_id=1, season_number=2, episode_number=3, absolute_number=15))
            session.add(IndexerConfig(identifier='fake', name='Fake'))
            session.add(SystemConfig(api_key='test-only'))
            session.commit()

    # ------------------------------------------------------------
    # ID+q absoluto resuelve nombre/mapa en SQL sin HTTP; conexiones se devuelven
    # antes de retornar. El contexto no escribe vínculos en fichas.
    # ------------------------------------------------------------
    async def test_local_resolution_no_sonarr(self):
        catalog = SimpleNamespace(resolve=AsyncMock())
        result = await resolve_search(parse_search({'tvdbid': '101', 'q': '15'}), self.engine, catalog)
        self.assertEqual(result.tracker_query, 'Anime Canonical')
        self.assertEqual(result.episode_targets, ((2, 3),))
        catalog.resolve.assert_not_awaited()
        self.assertEqual(self.engine.pool.checkedout(), 0)

    # ------------------------------------------------------------
    # Catálogo sin ID no se degrada a consulta vacía; texto libre no consulta
    # Sonarr. No I/O real y errores esperados se verifican explícitamente.
    # ------------------------------------------------------------
    async def test_unknown_id_is_not_browse(self):
        with self.assertRaises(SearchError):
            await resolve_search(parse_search({'tvdbid': '999'}), self.engine)
        context = parse_search({'q': 'Alias'})
        self.assertEqual(await resolve_search(context, self.engine), context)

    # ------------------------------------------------------------
    # Deadline cancela y espera finally del proveedor sin tareas abandonadas.
    # AsyncMock duerme únicamente hasta cancelación; no red ni persistencia.
    # ------------------------------------------------------------
    async def test_deadline_cancels_provider(self):
        closed = asyncio.Event()
        # --------------------------------------------------------
        # Simula I/O largo y marca liberación en finally tras cancelación.
        # Sin clientes reales; devuelve lista solo si completa la espera.
        # --------------------------------------------------------
        async def remote(query, cookie):
            try:
                await asyncio.sleep(30)
                return []
            finally:
                closed.set()
        with self.assertRaises(TimeoutError):
            await search_indexer(SimpleNamespace(search=remote), '', '', asyncio.get_running_loop().time() + .01)
        self.assertTrue(closed.is_set())

    # ------------------------------------------------------------
    # Ejecuta endpoint con SQL real y proveedor simulado. Patches no sobreviven
    # al await; Request mínimo permite validar contrato sin arrancar workers.
    # ------------------------------------------------------------
    async def request(self, params, rows=None, error=None):
        remote = AsyncMock(return_value=rows or [], side_effect=error)
        with patch.object(torznab, 'engine', self.engine), patch.object(torznab, 'is_worker_paused', return_value=False), patch.object(torznab, 'wake_worker'), patch.object(torznab.indexer_manager, 'get_indexer', return_value=SimpleNamespace(search=remote)):
            response = await torznab.torznab_endpoint(SimpleNamespace(query_params=params, base_url='http://test/'))
        return response, remote

    # ------------------------------------------------------------
    # Endpoint por ID no resuelto falla antes de llamar tracker; no SQL abierto.
    # Error XML no contiene ID/secret; código HTTP indica fallo de dependencia.
    # ------------------------------------------------------------
    async def test_endpoint_unknown_id_does_not_call_tracker(self):
        response, remote = await self.request({'t': 'tvsearch', 'tvdbid': '999'})
        self.assertEqual(response.status_code, 503)
        remote.assert_not_awaited()
        self.assertEqual(ET.fromstring(response.body).tag, 'error')

    # ------------------------------------------------------------
    # Una página usa tamaño en bytes válido y total observado; offset fuera del
    # conjunto devuelve cero. Resultados provisionales no reciben ID solicitado.
    # ------------------------------------------------------------
    async def test_endpoint_pagination_bytes_and_provisional_identity(self):
        rows = [{'guid': f'UNF-{i}', 'title': 'Anime S02E03', 'size_bytes': 4096, 'scraped_from_tracker': True} for i in range(3)]
        response, remote = await self.request({'t': 'tvsearch', 'tvdbid': '101', 'season': '2', 'offset': '1', 'limit': '1'}, rows)
        self.assertEqual(response.status_code, 200)
        remote.assert_awaited_once_with('Anime Canonical', '')
        root = ET.fromstring(response.body)
        ns = {'tz': 'http://torznab.com/schemas/2015/feed'}
        self.assertEqual(len(root.findall('./channel/item')), 1)
        self.assertEqual(root.find('./channel/tz:response', ns).attrib, {'offset': '1', 'total': '3'})
        self.assertIsNone(root.find('./channel/item/tz:attr[@name="tvdbid"]', ns))

    # ------------------------------------------------------------
    # Episodios sueltos (ep, absoluto o «Título S3 10») se responden desde la caché:
    # el tracker solo tiene temporadas, partes y especiales y no se le consulta.
    # ------------------------------------------------------------
    async def test_episode_requests_do_not_reach_tracker(self):
        rows = [{'guid': 'UNF-1', 'title': 'Anime S02E03', 'size_bytes': 4096, 'scraped_from_tracker': True}]
        for params in ({'t': 'tvsearch', 'tvdbid': '101', 'season': '2', 'ep': '3'},
                       {'t': 'tvsearch', 'tvdbid': '101', 'q': '15'},
                       {'t': 'search', 'q': 'Anime S2 3'},
                       {'t': 'search', 'q': 'Anime S02E03'}):
            response, remote = await self.request(params, rows)
            self.assertEqual(response.status_code, 200, params)
            remote.assert_not_awaited()

    # ------------------------------------------------------------
    # 0.6.1: «Nombre 02» cuya base resuelve la misma serie es un episodio; si el
    # texto completo es un nombre/alias de la serie («Título 100») o la base
    # resuelve otra serie, sigue siendo un título.
    # ------------------------------------------------------------
    async def test_trailing_number_of_same_series_is_episode(self):
        full = SimpleNamespace(obvious_id=7, candidates=[SimpleNamespace(tvdb_id=7, title='Hero Academy',
                                                                         aliases=['Psycho Title 100'])])
        base_id = [7]

        # Resolución local simulada de la base: devuelve la serie indicada por base_id.
        async def resolve(context, *args):
            return SimpleNamespace(query_candidates=SimpleNamespace(obvious_id=base_id[0]))
        with patch.object(torznab, 'resolve_search', side_effect=resolve):
            for text, expected in (('Hero Academy 02', (True, 7)), ('Psycho Title 100', (False, None))):
                context = replace(parse_search({'t': 'search', 'q': text}), query_candidates=full)
                self.assertEqual(await torznab._episode_scope(context, None), expected, text)
            base_id[0] = 8
            context = replace(parse_search({'t': 'search', 'q': 'Hero Academy 02'}), query_candidates=full)
            self.assertEqual(await torznab._episode_scope(context, None), (False, None))

    # ------------------------------------------------------------
    # Con el catálogo ocupado al primer intento, «Nombre 02» se reconoce al reintentar y
    # no llega al tracker como si fuera un título.
    # ------------------------------------------------------------
    async def test_busy_catalog_is_retried_for_episodes(self):
        answers = [None, None, SimpleNamespace(obvious_id=7)]

        # Resolución simulada: sin candidatos mientras el catálogo está ocupado.
        async def resolve(context, *args):
            return SimpleNamespace(query_candidates=answers.pop(0))
        with patch.object(torznab, 'resolve_search', side_effect=resolve), patch.object(torznab, 'CATALOG_RETRY_SECONDS', 0):
            context = parse_search({'t': 'search', 'q': 'Hero Academy 02'})
            self.assertEqual(await torznab._episode_scope(context, object()), (True, 7))
        self.assertEqual(answers, [])

    # ------------------------------------------------------------
    # Fallo total no se presenta como feed vacío válido; categorías ajenas no
    # consumen tracker. Mensaje remoto potencialmente sensible no se publica.
    # ------------------------------------------------------------
    async def test_dependency_failure_and_irrelevant_category(self):
        response, _ = await self.request({'q': 'Anime'}, error=RuntimeError('secret-remote'))
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(b'secret-remote', response.body)
        response, remote = await self.request({'cat': '2000'})
        self.assertEqual(response.status_code, 200)
        remote.assert_not_awaited()

    # ------------------------------------------------------------
    # Caps anuncia solo ID implementado, sin retención Usenet ficticia. Una
    # página fuera del conjunto es vacía, no repite primera página ni falla.
    # ------------------------------------------------------------
    async def test_caps_and_offset_outside_results(self):
        response, remote = await self.request({'t': 'caps'})
        root = ET.fromstring(response.body)
        self.assertIn('tvdbid', root.find('./searching/tv-search').attrib['supportedParams'])
        self.assertIsNone(root.find('retention'))
        remote.assert_not_awaited()
        response, _ = await self.request({'q': 'Anime', 'offset': '99'}, [{'guid': 'UNF-1', 'title': 'Anime', 'size_bytes': 4096}])
        self.assertEqual(ET.fromstring(response.body).findall('./channel/item'), [])

    # ------------------------------------------------------------
    # Presupuesto restante se entrega al adaptador contextual sin fallback ni
    # corte numérico (max_results=None). Partial sobrevive a la serialización.
    # ------------------------------------------------------------
    async def test_context_adapter_and_partial_flag(self):
        remote = AsyncMock(return_value=SearchResults([{'guid': 'x'}], partial=True))
        result = await search_indexer(SimpleNamespace(search_for_context=remote), 'Anime', '', asyncio.get_running_loop().time() + 2)
        self.assertTrue(result.partial)
        self.assertLessEqual(remote.await_args.kwargs['budget_seconds'], 2)
        self.assertIsNone(remote.await_args.kwargs['max_results'])
        response, _ = await self.request({'q': 'Anime'}, SearchResults([{'guid': 'UNF-1', 'title': 'Anime', 'size_bytes': 4096}], partial=True))
        self.assertEqual(response.headers['x-kitsunarr-partial'], 'true')

    # ------------------------------------------------------------
    # WebUI conserva éxito parcial y no devuelve éxito ante fallo total. Mismos
    # límites/contexto que Torznab; no arranca workers ni utiliza red real.
    # ------------------------------------------------------------
    async def test_ui_partial_and_failure(self):
        request = SimpleNamespace(query_params={'q': 'Anime'}, base_url='http://test/')
        remote = AsyncMock(return_value=SearchResults([{'guid': 'UNF-ui', 'title': 'Anime', 'size_bytes': 4096}], partial=True))
        with patch.object(ui, 'engine', self.engine), patch.object(ui, 'wake_worker'), patch.object(ui.indexer_manager, 'get_indexer', return_value=SimpleNamespace(search=remote)):
            result = await ui.interactive_ui_search('Anime', request)
            self.assertTrue(result['success'])
            self.assertTrue(result['partial'])
            remote.side_effect = RuntimeError('remote-secret')
            result = await ui.interactive_ui_search('Anime', request)
            self.assertFalse(result['success'])
            self.assertNotIn('remote-secret', result['error'])

    # ------------------------------------------------------------
    # RSS no necesita catálogo, IA ni tracker: sin fichas da la entrada informativa y no
    # guarda nada.
    # ------------------------------------------------------------
    async def test_cold_rss_without_sonarr(self):
        response, remote = await self.request({'t': 'search'}, [])
        remote.assert_not_awaited()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(ET.fromstring(response.body).findall('./channel/item')), 1)
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(TorrentCache)).all(), [])
        self.assertEqual(self.engine.pool.checkedout(), 0)

    # ------------------------------------------------------------
    # Sin maestro local, resolve remoto acredita una serie antes de construir
    # consulta. Simula exclusivamente catálogo, sin altas remotas ni worker.
    # ------------------------------------------------------------
    async def test_cold_catalog_resolution_preserves_explicit_alias(self):
        # --------------------------------------------------------
        # Simula commit del catálogo GET-only y retorna su contrato público;
        # maestro verificado se persiste solo en SQLite temporal.
        # --------------------------------------------------------
        async def resolve(external):
            with Session(self.engine) as session:
                session.add(Series(tvdb_id=external, title='Canonical', origin='sonarr_lookup', in_sonarr_library=False, identity_verified_at=datetime(2026, 1, 1)))
                session.commit()
            return {'success': True}
        catalog = SimpleNamespace(resolve=AsyncMock(side_effect=resolve))
        context = await resolve_search(parse_search({'tvdbid': '202', 'q': 'Alias japonés'}), self.engine, catalog)
        catalog.resolve.assert_awaited_once_with(202)
        self.assertEqual(context.tracker_query, 'Alias japonés')
        self.assertEqual(context.source, 'sonarr')

    # ------------------------------------------------------------
    # Un fallo de persistencia total no se anuncia como lista vacía válida. Si
    # ya hay una ficha confirmada, conserva esa salida con bandera parcial.
    # ------------------------------------------------------------
    async def test_persistence_error_is_failure_or_partial_not_empty_success(self):
        invalid = {'guid': '../bad', 'title': 'Anime', 'size_bytes': 4096}
        response, _ = await self.request({'q': 'Anime'}, [invalid])
        self.assertEqual(response.status_code, 503)
        response, _ = await self.request({'q': 'Anime'}, [
            {'guid': 'UNF-good', 'title': 'Anime', 'size_bytes': 4096}, invalid])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['x-kitsunarr-partial'], 'true')
        self.assertEqual(len(ET.fromstring(response.body).findall('./channel/item')), 1)

    # ------------------------------------------------------------
    # Un 302/autenticación no es búsqueda vacía. AsyncClient simulado
    # siempre sale de su contexto y el error no contiene cookie ni URL remota.
    # ------------------------------------------------------------
    async def test_tracker_auth_failure_is_explicit(self):
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = httpx.Response(302, request=httpx.Request('GET', 'https://test/'))
        with patch.object(union.httpx, 'AsyncClient', return_value=client):
            with self.assertRaises(IndexerSearchError) as raised:
                await union.UnionFansubIndexer().search_for_context('Anime', 'secret-cookie', budget_seconds=5, max_results=2)
        self.assertNotIn('secret-cookie', str(raised.exception))
        client.__aexit__.assert_awaited_once()

    # ------------------------------------------------------------
    # Lista enorme y paginación infinita quedan acotadas antes de consultar DB.
    # Dos fichas cacheadas evitan HTTP de detalle; se marca parcial y cierra SQL.
    # ------------------------------------------------------------
    async def test_tracker_rows_are_bounded_before_sql(self):
        with Session(self.engine) as session:
            for index in range(2):
                session.add(TorrentCache(guid=f'UNF-{index}', original_title='Anime', enriched_title='Anime', size_bytes=4096))
            session.commit()
        rows = [{'guid': f'UNF-{index}', 'source_guid': str(index), 'fansub': 'Group', 'raw_title': 'Anime', 'original_title': 'Anime'} for index in range(100)]
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.get.return_value = httpx.Response(200, text='authenticated page', request=httpx.Request('GET', 'https://test/'))
        indexer = union.UnionFansubIndexer()
        with patch.object(union, 'engine', self.engine), patch.object(union.httpx, 'AsyncClient', return_value=client), patch.object(indexer, '_is_authenticated_tracker_page', return_value=True), patch.object(indexer, '_parse_search_rows', return_value=rows), patch.object(indexer, '_has_next_search_page', return_value=True):
            result = await indexer.search_for_context('Anime', '', budget_seconds=5, max_results=2)
        self.assertEqual(len(result), 2)
        self.assertTrue(result.partial)
        client.get.assert_awaited_once()
        self.assertEqual(self.engine.pool.checkedout(), 0)
        client.get.reset_mock()
        with patch.object(union.httpx, 'AsyncClient', return_value=client):
            result = await indexer.search_for_context('Anime', '', budget_seconds=.01, max_results=2)
        self.assertEqual(result, [])
        self.assertTrue(result.partial)
        client.get.assert_not_awaited()
