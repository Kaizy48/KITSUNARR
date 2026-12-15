"""Todos los aliases/páginas, prefiltro uniforme y referencias sin corte1000."""

import asyncio
from dataclasses import replace
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET

import httpx
from sqlmodel import SQLModel, Session

import api.torznab.torznab as torznab
import api.ui.torrents as ui
import core.app.indexers.unionfansub as union
from core.app.indexers.base import SearchResults, IndexerSearchError, IndexerResultError
from services.metadata.search import SearchContext, search_names, search_context_indexer
from services.metadata.search_jobs import SearchJobs
from services.metadata.title_filter import title_match
from core.database.connection import create_sqlite_engine
from core.database.models import TorrentCache, SystemConfig, IndexerConfig


class CompleteAliasTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Todos los aliases, orden estable y dedupe de caja/espacios. Puntuación
    # distinta conserva consulta propia, datos inválidos no llegan al tracker.
    # Sin I/O: prueba selección independiente del catálogo/identificación.
    # ------------------------------------------------------------
    def test_names_are_complete_and_keep_distinct_spellings(self):
        aliases = [f'Alternative {index}' for index in range(80)]
        names = search_names('Rent-a-Girlfriend', 'Rent a Girlfriend',
            aliases + [' RENT-A-GIRLFRIEND ', 'Alternative 79', '', None, '!!!', 'x' * 501, 'bad\x00'])
        self.assertEqual(names[:2], ('Rent-a-Girlfriend', 'Rent a Girlfriend'))
        self.assertEqual(names[2:], tuple(aliases))

    # ------------------------------------------------------------
    # Un acierto aproximado en el alias51 recibe el mismo resultado que usado
    # como consulta principal, manteniendo70% y sin penalizar texto de fansub.
    # Comprueba negativos/caja y no acredita TVDB. Sin I/O ni estado compartido.
    # ------------------------------------------------------------
    def test_fuzzy_filter_is_uniform_for_all_aliases(self):
        for name, title in [('Wistoria Wand and Sword', 'XMX Wistora Wand and Swrod S02'),
                ('Kanojo Okarishimasu', 'XMX Kanojo Okarisimashu Temporada 3'),
                ('The Quintessential Quintuplets', 'The Quintessential Qintuplets 2')]:
            with self.subTest(name=name):
                expected = title_match(name, title)
                self.assertTrue(expected[0])
                self.assertLess(expected[1], 1)
                self.assertEqual(title_match('Unrelated Primary', title,
                    aliases=['Unrelated Secondary'] * 60 + [name]), expected)
                self.assertEqual(title_match('Unrelated Primary', title.upper(),
                    aliases=[name.lower()]), expected)
        for name in ('RentAGirlfriend', 'rentagirlfriend', 'RENTAGIRLFRIEND'):
            self.assertFalse(title_match('Unrelated Primary', 'Girlfriend', aliases=[name])[0])
        self.assertFalse(title_match('Unrelated Primary', 'Anything', aliases=['', None, '!!!'])[0])

    # ------------------------------------------------------------
    # Recorre todos los nombres aunque los primeros estén vacíos, deduplica GUID
    # entre aliases y devuelve solo referencias cuando el consumidor guarda.
    # Productor simulado sin sockets, ninguna llamada por temporadas/episodios.
    # ------------------------------------------------------------
    async def test_all_aliases_run_and_keep_late_results(self):
        names = search_names('Original', 'Canonical', [f'Alias {i}' for i in range(65)])
        calls, delivered = [], []

        # ------------------------------------------------------------
        # Produce una ficha repetida y otra solo en el último alias; sin red.
        # ------------------------------------------------------------
        async def search(query, cookie, **options):
            calls.append(query)
            rows = [{'guid': 'UNF-1', 'description': 'not-retained'}] if len(calls) > 3 else []
            if query == names[-1]:
                rows.append({'guid': 'UNF-2', 'description': 'not-retained'})
            return SearchResults(rows)

        # ------------------------------------------------------------
        # Consumidor registra solo la entrega; en runtime el writer hace commit.
        # ------------------------------------------------------------
        async def consume(row):
            delivered.append(row['guid'])

        indexer = SimpleNamespace(search_for_context=search)
        rows = await search_context_indexer(indexer,
            SearchContext(tracker_query='Original', tracker_aliases=names), '',
            asyncio.get_running_loop().time() + 5, on_result=consume)
        self.assertEqual(calls, list(names))
        self.assertEqual(delivered, ['UNF-1', 'UNF-2'])
        self.assertEqual(rows, [{'guid': 'UNF-1'}, {'guid': 'UNF-2'}])
        self.assertFalse(rows.partial)

    # ------------------------------------------------------------
    # Error de un alias no pierde los siguientes, pero todos fallidos propagan
    # error y un fallo de persistencia no inicia otro alias. Sin HTTP ni SQLite.
    # ------------------------------------------------------------
    async def test_alias_errors_continue_but_storage_errors_stop(self):
        remote = AsyncMock(side_effect=[IndexerSearchError('unavailable'),
            SearchResults(), SearchResults([{'guid': 'UNF-1'}])])
        indexer = SimpleNamespace(search_for_context=remote)
        context = SearchContext(tracker_query='Original', tracker_aliases=('Second', 'Third'))
        rows = await search_context_indexer(indexer, context, '', asyncio.get_running_loop().time() + 5)
        self.assertEqual(remote.await_count, 3)
        self.assertTrue(rows.partial)
        self.assertEqual(rows[0]['guid'], 'UNF-1')
        remote.side_effect = IndexerSearchError('unavailable')
        with self.assertRaises(IndexerSearchError):
            await search_context_indexer(indexer, context, '', asyncio.get_running_loop().time() + 5)
        remote.reset_mock()
        remote.side_effect = None
        remote.return_value = SearchResults([{'guid': 'UNF-1'}])
        with self.assertRaises(IndexerResultError):
            await search_context_indexer(indexer, context, '', asyncio.get_running_loop().time() + 5,
                on_result=AsyncMock(side_effect=ValueError('storage')))
        self.assertEqual(remote.await_count, 1)

    # ------------------------------------------------------------
    # Interactiva usa una sola consulta literal incluso con contexto manipulado;
    # cancelación del dispatcher no consume otro alias. Sin tareas en segundo plano.
    # ------------------------------------------------------------
    async def test_interactive_stays_literal_and_cancellation_stops_aliases(self):
        remote = AsyncMock(return_value=SearchResults())
        indexer = SimpleNamespace(search_for_context=remote, supports_filter_aliases=True)
        context = SearchContext(tracker_query='Literal: Value', tracker_aliases=('Other',),
            filter_aliases=('Other',), interactive=True)
        await search_context_indexer(indexer, context, '', asyncio.get_running_loop().time() + 5)
        self.assertEqual(remote.await_count, 1)
        self.assertEqual(remote.await_args.args[0], 'Literal: Value')
        self.assertEqual(remote.await_args.kwargs.get('filter_aliases', ()), ())
        remote.reset_mock()
        remote.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await search_context_indexer(indexer, replace(context, interactive=False), '',
                asyncio.get_running_loop().time() + 5)
        self.assertEqual(remote.await_count, 1)


class CompletePaginationTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Caché SQL temporal y HTTPX MockTransport; solo el pacing se reemplaza por
    # reloj/espera virtual. La paginación real lee enlaces browse en HTML sintético.
    # Restaura patches/cierra engine y nunca toca datos o cookies del usuario.
    # ------------------------------------------------------------
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='complete-pagination-')
        self.addCleanup(folder.cleanup)
        self.engine = create_sqlite_engine(Path(folder.name) / 'test.db')
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(SystemConfig(api_key='test-key'))
            session.add(IndexerConfig(identifier='unionfansub', name='Union Fansub'))
            session.add_all([TorrentCache(guid=f'UNF-{index}', original_title='Anime',
                enriched_title='Anime', size_bytes=4096, source_guid=str(index)) for index in range(1205)])
            session.commit()
        for module in (union, torznab, ui):
            self.enterContext(patch.object(module, 'engine', self.engine))
        self.indexer = union.UnionFansubIndexer()
        self.page_count, self.per_page = 25, 50
        self.calls = []
        self.noise = False
        self.repeat = False
        self.enterContext(patch.object(self.indexer, '_is_authenticated_tracker_page', return_value=True))
        self.enterContext(patch.object(self.indexer, '_parse_search_rows', side_effect=self.rows))
        original = httpx.AsyncClient
        self.enterContext(patch.object(union.httpx, 'AsyncClient', side_effect=self.client_factory(original)))
        self.enterContext(patch.object(union, 'paced_get', side_effect=self.fast_get))

    # ------------------------------------------------------------
    # Construye clientes propios con transporte controlado; sus context managers
    # siguen cerrando recursos en el adaptador, sin conexiones reales.
    # ------------------------------------------------------------
    def client_factory(self, original):
        # ------------------------------------------------------------
        # Mantiene el constructor HTTPX antes del patch, sin cliente global vivo.
        # ------------------------------------------------------------
        def create(**kwargs):
            return original(transport=httpx.MockTransport(self.respond), **kwargs)
        return create

    # ------------------------------------------------------------
    # Solo browse está permitido: cualquier details indica prefiltro/dedupe mal.
    # El enlace a última página obliga a recorrer más de veinte, hasta la última.
    # ------------------------------------------------------------
    async def respond(self, request):
        self.assertEqual(request.url.path, '/browse.php')
        page = int(request.url.params.get('page', 0))
        self.calls.append(page)
        next_link = f'<a href="/browse.php?page={self.page_count - 1}">Última</a>' if page + 1 < self.page_count else ''
        return httpx.Response(200, text=f'{page}|{next_link}')

    # ------------------------------------------------------------
    # Elimina pausas de pared para pruebas masivas; la suite de pacing y la
    # prueba virtual de este módulo verifican por separado los0,75s y serialización.
    # ------------------------------------------------------------
    async def fast_get(self, client, url, **kwargs):
        return await client.get(url, **kwargs)

    # ------------------------------------------------------------
    # Filas controladas hasta1205cacheadas. Modo ruido devuelve descartes en todas
    # las páginas salvo última, verificando que rechazo no termina paginación.
    # ------------------------------------------------------------
    def rows(self, html):
        page = int(html.split('|', 1)[0])
        if self.repeat:
            identifiers = [0]
            title = 'Anime'
        elif self.noise:
            last = page + 1 >= self.page_count
            identifiers = [0 if last else 10000 + page]
            title = 'Anime' if last else 'Unrelated Series'
        else:
            identifiers = range(page * self.per_page, min((page + 1) * self.per_page, 1205))
            title = 'Anime'
        return [dict(guid=f'UNF-{index}', source_guid=str(index), fansub='Group',
            raw_title=title, original_title=title) for index in identifiers]

    # ------------------------------------------------------------
    # Recorre25páginas/1205fichas con cache real y callback. Comprueba ausencia de
    # truncamiento en scraper/dispatcher y referencias GUID sin payload pesado.
    # ------------------------------------------------------------
    async def test_more_than_twenty_pages_and_thousand_results(self):
        delivered = []

        # ------------------------------------------------------------
        # Fichas ya persistidas en fixture; registra el callback sin otro writer.
        # ------------------------------------------------------------
        async def consume(row):
            delivered.append(row['guid'])

        rows = await search_context_indexer(self.indexer, SearchContext(tracker_query='Anime'), '',
            asyncio.get_running_loop().time() + 30, on_result=consume)
        self.assertEqual(self.calls, list(range(25)))
        self.assertEqual(len(delivered), 1205)
        self.assertEqual(len(set(delivered)), 1205)
        self.assertEqual(rows[-1], {'guid': 'UNF-1204'})
        self.assertFalse(rows.partial)
        self.assertEqual(self.engine.pool.checkedout(), 0)

    # ------------------------------------------------------------
    # Páginas con100% descartes no terminan el recorrido; prefiltro antecede SQL
    # y solo la ficha relevante final llega a lectura de caché. Sin details.
    # ------------------------------------------------------------
    async def test_noise_pages_do_not_stop_or_reach_cache(self):
        self.noise = True
        with patch.object(self.indexer, '_cached_search_result', wraps=self.indexer._cached_search_result) as cache:
            rows = await self.indexer.search_for_context('Anime', '', budget_seconds=30)
        self.assertEqual(len(self.calls), 25)
        self.assertEqual(len(rows), 1)
        self.assertEqual(cache.call_count, 1)
        self.assertFalse(rows.partial)

    # ------------------------------------------------------------
    # En modo frase, la primera página sin filas de la serie corta la paginación;
    # una página idéntica a la anterior la corta en cualquier modo.
    # ------------------------------------------------------------
    async def test_phrase_noise_and_repeated_pages_stop(self):
        self.noise = True
        rows = await self.indexer.search_for_context('Anime', '', budget_seconds=30, phrase=True)
        self.assertEqual((len(self.calls), len(rows)), (1, 0))
        self.calls.clear()
        self.noise, self.repeat = False, True
        rows = await self.indexer.search_for_context('Anime', '', budget_seconds=30)
        self.assertEqual((len(self.calls), len(rows)), (2, 1))

    # ------------------------------------------------------------
    # RSS queda en una página aunque tenga paginador, preservando validación de
    # indexador sin barrer toda la biblioteca. Eliminar cortes no altera este caso.
    # ------------------------------------------------------------
    async def test_rss_still_fetches_only_first_page(self):
        self.per_page = 1
        rows = await self.indexer.search_for_context('', '', budget_seconds=30)
        self.assertEqual(self.calls, [0])
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows.partial)

    # ------------------------------------------------------------
    # El paginador ignora enlaces a foros/otros hosts, inválidos y páginas ya
    # visitadas; reconoce browse absoluto/relativo y query sin path. Sin I/O.
    # ------------------------------------------------------------
    def test_pager_recognizes_only_browse_links(self):
        for href in ('/browse.php?page=29', 'browse.php?page=29', '?page=29',
                     'https://torrent.unionfansub.com/browse.php?page=29'):
            self.assertTrue(self.indexer._has_next_search_page(f'<a href="{href}">next</a>', 20))
        for href in ('/forums.php?page=99', 'https://other.test/browse.php?page=99',
                     '/browse.php?page=19', '/browse.php?page=-2', '/browse.php?page=bad'):
            self.assertFalse(self.indexer._has_next_search_page(f'<a href="{href}">next</a>', 20))

    # ------------------------------------------------------------
    # Prefiltro tolerante del alias aplica antes de SQL/details, incluso cuando
    # aparece tras60otros nombres. Se conserva el resultado real de caché.
    # ------------------------------------------------------------
    async def test_alias_typo_is_accepted_before_cache_lookup(self):
        self.page_count = 1
        row = dict(guid='UNF-0', source_guid='0', fansub='Group',
            raw_title='Kanojo Okarisimashu', original_title='Kanojo Okarisimashu')
        with patch.object(self.indexer, '_parse_search_rows', return_value=[row]), \
                patch.object(self.indexer, '_cached_search_result', wraps=self.indexer._cached_search_result) as cache:
            rows = await self.indexer.search_for_context('Unrelated Primary', '', budget_seconds=30,
                filter_aliases=['Unrelated Secondary'] * 60 + ['Kanojo Okarishimasu'])
        self.assertEqual(len(rows), 1)
        self.assertEqual(cache.call_count, 1)

    # ------------------------------------------------------------
    # Un fallo del writer tras primer commit detiene aliases/páginas posteriores
    # sin ocultar la ficha confirmada. Evita seguir raspando si no podemos guardar.
    # Fixture ya cacheada y callback controlado, sin red ni nuevos datos externos.
    # ------------------------------------------------------------
    async def test_native_storage_error_stops_remaining_aliases(self):
        delivered = []

        # ------------------------------------------------------------
        # Primera ficha se acepta; la siguiente simula almacenamiento inválido.
        # ------------------------------------------------------------
        async def consume(row):
            if delivered:
                raise ValueError('storage')
            delivered.append(row['guid'])

        context = SearchContext(tracker_query='Anime', tracker_aliases=('Alias',))
        rows = await search_context_indexer(self.indexer, context, '',
            asyncio.get_running_loop().time() + 30, on_result=consume)
        self.assertEqual(self.calls, [0])
        self.assertTrue(rows.partial)
        self.assertEqual(rows, [{'guid': 'UNF-0'}])

    # ------------------------------------------------------------
    # Ambos endpoints/supervisor conservan más de1000GUIDs, rehacen DTOs de SQL
    # y Torznab permite offset1200. Proveedor legacy simulado evita1205HTTPs;
    # writers/relectura/enlaces/XML y JSON son reales y SQLite es temporal.
    # ------------------------------------------------------------
    async def test_endpoints_and_supervisor_do_not_truncate_at_thousand(self):
        jobs = SearchJobs()
        self.addAsyncCleanup(jobs.close)
        app = SimpleNamespace(state=SimpleNamespace(search_jobs=jobs))
        results = [dict(guid=f'UNF-{index}', original_title='Anime', title='Anime',
            size_bytes=4096, scraped_from_tracker=False) for index in range(1205)]
        indexer = SimpleNamespace(search_for_context=AsyncMock(return_value=SearchResults(results)))
        for module in (torznab, ui):
            self.enterContext(patch.object(module.indexer_manager, 'get_indexer', return_value=indexer))
            self.enterContext(patch.object(module, 'wake_worker'))
        request = SimpleNamespace(query_params=dict(q='Anime', limit='100', offset='1200'),
            base_url='http://test/', app=app)
        xml = await torznab.torznab_endpoint(request)
        self.assertEqual(xml.status_code, 200)
        items = ET.fromstring(xml.body).findall('./channel/item')
        self.assertEqual(len(items), 5)
        self.assertEqual(xml.headers['x-kitsunarr-partial'], 'false')
        json = await ui.interactive_ui_search('Anime', request)
        self.assertTrue(json['success'])
        self.assertFalse(json['partial'])
        self.assertEqual(len(json['results']), 1205)
        self.assertEqual(jobs._jobs, {})
        self.assertEqual(len(next(iter(jobs._windows.values()))[1].guids), 1205)
