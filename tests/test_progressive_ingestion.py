"""Guardado por página/ficha, deduplicación concurrente y worker en paralelo."""

import asyncio
from datetime import datetime
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET

import httpx
from sqlmodel import SQLModel, Session, select

import api.torznab.torznab as torznab
import api.ui.torrents as ui
import core.app.indexers.unionfansub as union
from core.app import background
from core.app.indexers import deduplication
from core.app.indexers.base import IndexerSearchError
from core.database.connection import create_sqlite_engine
from core.database.models import SystemConfig, IndexerConfig, TorrentCache, TorrentCandidatePool, Series
from services.arr.sonarr_contracts import SonarrSeason, SonarrEpisode
from services.metadata.catalog import SonarrCatalog, connection_token, database_call
from services.metadata.identity import CandidateSet, IdentityCandidate
from services.metadata.identity_runner import IdentityRunner
from services.metadata.search import SearchContext, search_context_indexer
from tests.test_identity_flow_m5 import remote_series


TITLE = 'The Quintessential Quintuplets'
FIXTURE = Path(__file__).parent / 'fixtures/unionfansub/details_valid.html'


class ProgressiveIngestionTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # SQLite/FKs temporal y parser real sobre fixture anónima. HTTP se simula;
    # engines restaurados al terminar y clientes cerrados por cada búsqueda.
    # No se accede a configuración, secretos o servicios del usuario.
    # ------------------------------------------------------------
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='progressive-ingestion-')
        self.addCleanup(folder.cleanup)
        self.engine = create_sqlite_engine(Path(folder.name) / 'test.db')
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(SystemConfig(api_key='fake', sonarr_url='http://sonarr.test', sonarr_key='fake'))
            session.add(IndexerConfig(identifier='unionfansub', name='Union Fansub'))
            session.commit()
        for module in (union, torznab, ui):
            self.enterContext(patch.object(module, 'engine', self.engine))
        # Estado de disponibilidad propio: un 5xx simulado no debe pausar otras pruebas.
        from core.app.indexers.availability import availability
        self.availability = availability
        self.enterContext(patch.object(availability, 'state', {}))
        self.indexer = union.UnionFansubIndexer()
        self.context = SearchContext(text=TITLE, tracker_query=TITLE)
        self.calls = []
        self.page_count = 1
        self.fail_page = None
        self.fail_details = False
        self.page_hook = None
        self.html = FIXTURE.read_text().replace('Serie de ejemplo 2', TITLE + ' 2')
        self.enterContext(patch.object(self.indexer, '_is_authenticated_tracker_page', return_value=True))
        self.enterContext(patch.object(self.indexer, '_parse_search_rows', side_effect=self.page_rows))
        self.enterContext(patch.object(self.indexer, '_has_next_search_page', side_effect=self.has_next))
        self.enterContext(patch.object(self.indexer, '_complete_optional_snapshot_resources', side_effect=self.optional))
        original_client = httpx.AsyncClient
        self.enterContext(patch.object(union.httpx, 'AsyncClient', side_effect=self.client_factory(original_client)))
        self.enterContext(patch.object(union, 'paced_get', side_effect=self.fast_get))
        for module in (torznab, ui):
            self.enterContext(patch.object(module.indexer_manager, 'get_indexer', return_value=self.indexer))

    # ------------------------------------------------------------
    # Factory síncrona conserva constructor HTTPX antes del patch compartido.
    # Cada cliente posee MockTransport, cerrado por el adaptador; sin sockets.
    # ------------------------------------------------------------
    def client_factory(self, original):
        # ------------------------------------------------------------
        # Crea un cliente propio por búsqueda; no retiene respuestas ni secretos.
        # ------------------------------------------------------------
        def create(**kwargs):
            return original(transport=httpx.MockTransport(self.respond), **kwargs)
        return create

    # ------------------------------------------------------------
    # HTTP simulado: páginas controladas, details realista y errores/pausa opcional.
    # Hooks verifican commits antes de avanzar. Registra solo path/ID, no cookies.
    # ------------------------------------------------------------
    async def respond(self, request):
        if request.url.path == '/browse.php':
            page = int(request.url.params.get('page', '0'))
            self.calls.append(('browse', page))
            if self.page_hook:
                await self.page_hook(page)
            return httpx.Response(503 if page == self.fail_page else 200, text=f'PAGE:{page}')
        identifier = request.url.params['id']
        self.calls.append(('details', identifier))
        return httpx.Response(503 if self.fail_details else 200,
            text=self.html.replace('12345', identifier))

    # ------------------------------------------------------------
    # Elimina espera real solo en tests de coordinación; conserva cliente y HTTP
    # simulado. Las regresiones de pacing existentes verifican los0,75s reales.
    # ------------------------------------------------------------
    async def fast_get(self, client, url, **kwargs):
        return await client.get(url, **kwargs)

    # ------------------------------------------------------------
    # Genera fila de listado por página; parsing profundo sigue usando fixture.
    # ID/título estables permiten comprobar orden y deduplicación por GUID.
    # ------------------------------------------------------------
    def page_rows(self, html):
        identifier = str(18258 + int(html.split(':')[1]))
        return [dict(guid=f'UNF-{identifier}', source_guid=identifier,
            raw_title=TITLE + ' 2', original_title='[Union Fansub | RedLineSP] ' + TITLE + ' 2',
            fansub='RedLineSP')]

    # ------------------------------------------------------------
    # Paginación sintética finita; no altera la política de límites del runtime.
    # ------------------------------------------------------------
    def has_next(self, html, current):
        return current + 1 < self.page_count

    # ------------------------------------------------------------
    # Conserva snapshot validado; no se requieren archivos/foro para estos tests
    # de coordinación. Sus parsers tienen fixtures y regresiones independientes.
    # ------------------------------------------------------------
    async def optional(self, snapshot, *args):
        return snapshot

    # ------------------------------------------------------------
    # Confirma snapshot mediante writer real y avisa al worker solo después de
    # commit. Sin configuración remota nueva ni identidad por consulta textual.
    # ------------------------------------------------------------
    async def persist(self, result, context=None):
        await database_call(torznab._upsert_and_enrich_torznab_result, result,
            'unionfansub', 'Union Fansub', 'http://test', 'fake', context)
        background.wake_worker('test commit progresivo')

    # ------------------------------------------------------------
    # Ejecuta ruta pública del servicio con contexto mínimo, sin servidor ni auth
    # global. Permite inspeccionar bytes XML/JSON y estado persistido de endpoints.
    # ------------------------------------------------------------
    async def request(self, *, interactive=False):
        request = SimpleNamespace(query_params={'q': TITLE}, base_url='http://test/')
        return await ui.interactive_ui_search(TITLE, request) if interactive else await torznab.torznab_endpoint(request)

    # ------------------------------------------------------------
    # Una ficha se confirma y dispara wake ANTES de pedir la segunda página, en
    # Torznab y UI. Primer commit sobrevive a un fallo posterior del listado.
    # ------------------------------------------------------------
    async def test_both_endpoints_commit_before_next_page_and_keep_partial(self):
        for interactive, module in ((False, torznab), (True, ui)):
            with self.subTest(interactive=interactive):
                self.availability.state.clear()
                self.page_count, self.fail_page = 2, 1
                # ------------------------------------------------------------
                # Segundo listado solo puede abrirse después del commit/wake.
                # ------------------------------------------------------------
                async def check(page):
                    if page:
                        with Session(self.engine) as session:
                            self.assertIsNotNone(session.get(TorrentCache, 'UNF-18258'))
                        self.assertGreater(wake.call_count, 0)
                self.page_hook = check
                with patch.object(module, 'wake_worker') as wake:
                    result = await self.request(interactive=interactive)
                if interactive:
                    self.assertTrue(result['success'])
                    self.assertTrue(result['partial'])
                    self.assertEqual(len(result['results']), 1)
                else:
                    self.assertEqual(result.status_code, 200)
                    self.assertEqual(result.headers['x-kitsunarr-partial'], 'true')
                    self.assertEqual(len(ET.fromstring(result.body).findall('./channel/item')), 1)
                with Session(self.engine) as session:
                    session.delete(session.get(TorrentCache, 'UNF-18258'))
                    session.commit()

    # ------------------------------------------------------------
    # Dos aliases producen la misma ficha fría: browse dos veces, details una,
    # entrega una. Se conserva tamaño/frescura y no hay segundo commit por alias.
    # ------------------------------------------------------------
    async def test_aliases_do_not_repeat_cold_scrape(self):
        context = SearchContext(tracker_query=TITLE, tracker_aliases=(TITLE, TITLE + ' 2'))
        consume = AsyncMock(side_effect=self.persist)
        found = await search_context_indexer(self.indexer, context, '',
            asyncio.get_running_loop().time() + 5, on_result=consume)
        self.assertEqual(len(found), 1)
        self.assertEqual(self.calls.count(('details', '18258')), 1)
        self.assertEqual(self.calls.count(('browse', 0)), 2)
        consume.assert_awaited_once()

    # ------------------------------------------------------------
    # Búsquedas simultáneas con recomendaciones distintas comparten details, pero
    # ambas hipótesis se añaden. La segunda relee caché bajo guard tras commit.
    # ------------------------------------------------------------
    async def test_concurrent_queries_share_scrape_and_keep_each_recommendation(self):
        token = connection_token(SonarrCatalog(self.engine)._hypothesis_auth())
        contexts = [SearchContext(tvdb_id=identifier, tracker_query=TITLE,
            query_candidates=CandidateSet((IdentityCandidate(tvdb_id=identifier, title=TITLE),),
                (), identifier, False, token)) for identifier in (355966, 244061)]
        # ------------------------------------------------------------
        # Cada consumidor conserva su propio contexto de hipótesis, sin
        # asignarlo.
        # ------------------------------------------------------------
        async def first(row):
            await self.persist(row, contexts[0])
        # ------------------------------------------------------------
        # Segunda consulta tiene evidencia independiente aunque reutilice
        # details.
        # ------------------------------------------------------------
        async def second(row):
            await self.persist(row, contexts[1])
        found = await asyncio.gather(*(search_context_indexer(self.indexer, context, '',
            asyncio.get_running_loop().time() + 5, on_result=callback)
            for context, callback in zip(contexts, (first, second))))
        self.assertEqual([len(rows) for rows in found], [1, 1])
        self.assertEqual(self.calls.count(('details', '18258')), 1)
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-18258')
            self.assertIsNone(row.series_id)
            pool = session.get(TorrentCandidatePool, row.guid)
            self.assertEqual({item['tvdb_id'] for item in pool.candidates if item['query_recommended']}, {355966, 244061})

    # ------------------------------------------------------------
    # Fallo HTTP no se registra como éxito ni en caché; un nuevo intento puede
    # obtener la ficha porque el guard siempre se libera y no hay histórico RAM.
    # ------------------------------------------------------------
    async def test_failed_scrape_can_retry(self):
        self.fail_details = True
        with self.assertRaises(IndexerSearchError):
            await search_context_indexer(self.indexer, self.context, '',
                asyncio.get_running_loop().time() + 5, on_result=self.persist)
        with Session(self.engine) as session:
            self.assertIsNone(session.get(TorrentCache, 'UNF-18258'))
        self.fail_details = False
        rows = await search_context_indexer(self.indexer, self.context, '',
            asyncio.get_running_loop().time() + 5, on_result=self.persist)
        self.assertEqual(len(rows), 1)
        self.assertEqual(self.calls.count(('details', '18258')), 2)

    # ------------------------------------------------------------
    # Callback de almacenamiento fallido no produce resultado aparente ni marca
    # seen; un nuevo intento vuelve a obtener/confirmar. No red ni SQL externos.
    # ------------------------------------------------------------
    async def test_failed_commit_is_not_delivered(self):
        consume = AsyncMock(side_effect=ValueError('storage'))
        with self.assertRaises(IndexerSearchError):
            await search_context_indexer(self.indexer, self.context, '',
                asyncio.get_running_loop().time() + 5, on_result=consume)
        rows = await search_context_indexer(self.indexer, self.context, '',
            asyncio.get_running_loop().time() + 5, on_result=self.persist)
        self.assertEqual(len(rows), 1)

    # ------------------------------------------------------------
    # Cancelar al dueño antes de guardar libera exclusión. Otro caller obtiene
    # y confirma; no task propia huérfana ni marca de éxito anterior al commit.
    # ------------------------------------------------------------
    async def test_cancelled_owner_releases_guard(self):
        started = asyncio.Event()
        # ------------------------------------------------------------
        # Pausa controlada entre HTTP y guardado; cancelación debe propagarse.
        # ------------------------------------------------------------
        async def blocked(row):
            started.set()
            await asyncio.Event().wait()
        task = asyncio.create_task(search_context_indexer(self.indexer, self.context, '',
            asyncio.get_running_loop().time() + 5, on_result=blocked))
        try:
            await asyncio.wait_for(started.wait(), 3)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        found = await asyncio.wait_for(search_context_indexer(self.indexer, self.context, '',
            asyncio.get_running_loop().time() + 5, on_result=self.persist), 3)
        self.assertEqual(len(found), 1)

    # ------------------------------------------------------------
    # El registro tiene32 locks fijos y64 callers máximos, no un dict creciente
    # por GUID. Cancelar dueños/esperas libera contadores y permite nueva entrada.
    # ------------------------------------------------------------
    async def test_guard_saturation_and_cancellation_are_bounded(self):
        release = asyncio.Event()
        # ------------------------------------------------------------
        # Mantiene la exclusión hasta cancelar; no realiza SQL ni HTTP.
        # ------------------------------------------------------------
        async def hold():
            async with deduplication.ficha_guard(self.engine, 'UNF-bounded'):
                await release.wait()
        tasks = [asyncio.create_task(hold()) for _ in range(64)]
        try:
            async with asyncio.timeout(2):
                while deduplication._pending != 64:
                    await asyncio.sleep(0)
            with self.assertRaises(IndexerSearchError):
                async with deduplication.ficha_guard(self.engine, 'UNF-bounded'):
                    self.fail('No debe entrar el caller65')
            self.assertEqual(len(deduplication._locks), 32)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.assertEqual(deduplication._pending, 0)
        async with deduplication.ficha_guard(self.engine, 'UNF-bounded'):
            self.assertEqual(deduplication._pending, 1)

    # ------------------------------------------------------------
    # Reutilizar una ficha no rejuvenece el raspado ni reabre una identidad ready;
    # la lectura final tampoco resucita un borrado concurrente. SQL temporal real.
    # ------------------------------------------------------------
    async def test_cache_hit_preserves_freshness_and_deleted_rows_stay_deleted(self):
        await self.request()
        with Session(self.engine) as session:
            master = Series(tvdb_id=355966, title=TITLE, origin='sonarr_library',
                in_sonarr_library=True, sonarr_series_id=7, identity_verified_at=datetime.now())
            session.add(master)
            session.flush()
            row = session.get(TorrentCache, 'UNF-18258')
            scraped_at = row.last_scraped_at
            row.series_id = master.id
            row.identification_status = 'ready'
            session.add(row)
            session.commit()
        await self.request()
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-18258')
            self.assertEqual(row.last_scraped_at, scraped_at)
            self.assertEqual(row.identification_status, 'ready')
            session.delete(row)
            session.commit()
        self.assertEqual(torznab._refresh_torznab_results([{'guid': 'UNF-18258'}]), [])
        self.assertEqual(ui._refresh_interactive_search_results(['UNF-18258']), [])
        self.assertEqual(self.calls.count(('details', '18258')), 1)

    # ------------------------------------------------------------
    # Worker REAL y Sonarr simulado identifican la primera ficha mientras el
    # scraper aún espera la página siguiente. La respuesta final relee el TVDB;
    # no se requiere llenar50 fichas ni esperar al worker para responder.
    # ------------------------------------------------------------
    async def test_worker_identifies_while_search_is_running_and_xml_refreshes(self):
        self.page_count = 2
        remote = AsyncMock()
        remote.__aenter__.return_value = remote
        series = remote_series(355966, TITLE)
        series.seasons.append(SonarrSeason(season_number=2))
        remote.list_series.return_value = remote.lookup_series.return_value = [series]
        remote.get_series_by_tvdb_id.return_value = remote.get_series.return_value = series
        remote.get_episodes.return_value = [SonarrEpisode(sonarr_series_id=7,
            sonarr_episode_id=99, season_number=2, episode_number=1, title='Pilot')]
        # ------------------------------------------------------------
        # Cliente del catálogo se cierra por su contexto y no abre sockets.
        # ------------------------------------------------------------
        def factory(*args):
            return remote
        runner = IdentityRunner(SonarrCatalog(self.engine, client_factory=factory))
        background.configure_worker(runner)
        task = asyncio.create_task(background.worker_loop())
        # ------------------------------------------------------------
        # La página1 queda en curso hasta que el worker termina la primera ficha.
        # ------------------------------------------------------------
        async def wait_identified(page):
            if page:
                async with asyncio.timeout(5):
                    while True:
                        with Session(self.engine) as session:
                            if session.get(TorrentCache, 'UNF-18258').identification_status == 'ready':
                                break
                        await asyncio.sleep(.005)
                self.assertFalse(task.done())
        self.page_hook = wait_identified
        try:
            response = await self.request()
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            background.configure_worker(None)
        ns = {'tz': 'http://torznab.com/schemas/2015/feed'}
        items = ET.fromstring(response.body).findall('./channel/item')
        first = next(item for item in items if '18258' in item.findtext('guid'))
        self.assertEqual(first.find('tz:attr[@name="tvdbid"]', ns).attrib['value'], '355966')
        self.assertIn('[tvdb-355966]', first.findtext('title'))
        with Session(self.engine) as session:
            self.assertEqual(session.get(Series, session.get(TorrentCache, 'UNF-18258').series_id).tvdb_id, 355966)
        self.assertEqual(self.engine.pool.checkedout(), 0)
