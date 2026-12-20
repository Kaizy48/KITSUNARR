"""Continuidad tras respuesta, dedupe, límites y cierre de búsquedas."""

import asyncio
from dataclasses import replace
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from xml.etree import ElementTree as ET

from sqlmodel import Session, SQLModel

import api.torznab.torznab as torznab
import api.ui.torrents as ui
from core.app.indexers.base import SearchResults
from core.database.connection import create_sqlite_engine
from core.database.models import SystemConfig, IndexerConfig, TorrentCache
from services.metadata.catalog import database_call
from services.metadata.search import SearchContext
from services.metadata.search_jobs import SearchJobs, SearchBusy, search_key, page_key


class SupervisorTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Crea un supervisor efímero por test y asegura drenaje aun con aserción
    # fallida. No toca SQLite, red ni configuración del usuario.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        self.jobs = SearchJobs()
        self.addAsyncCleanup(self.jobs.close)

    # ------------------------------------------------------------
    # El deadline del consumidor devuelve progreso parcial sin cancelar trabajo;
    # otra petición recibe ese progreso sin lanzar factory ni esperar su plazo.
    # Al liberar el productor se elimina registro sin conservar historial.
    # ------------------------------------------------------------
    async def test_reply_deadline_and_duplicate_do_not_cancel_work(self):
        release = asyncio.Event()
        calls = []

        # Productor simulado publica un GUID confirmado y espera control externo;
        # el deadline recibido debe ser el operativo, mayor al de respuesta.
        async def produce(emit, deadline):
            calls.append(deadline)
            emit('UNF-1')
            await release.wait()
            emit('UNF-2')
            return False, False

        now = asyncio.get_running_loop().time()
        snapshot = await self.jobs.collect(b'work', produce, now + .03)
        self.assertEqual(snapshot.guids, ('UNF-1',))
        self.assertTrue(snapshot.partial)
        self.assertGreater(calls[0], now + 800)
        task = self.jobs._jobs[b'work'].task
        again = await asyncio.wait_for(self.jobs.collect(b'work', produce, now + 10), .2)
        self.assertEqual(snapshot, again)
        self.assertEqual(len(calls), 1)
        release.set()
        await task
        await asyncio.sleep(0)
        self.assertEqual(self.jobs._jobs, {})

    # ------------------------------------------------------------
    # Cancelar HTTP no se propaga a la búsqueda; al liberar productor concluye
    # con dos GUIDs. close sigue siendo dueño exclusivo de la cancelación.
    # ------------------------------------------------------------
    async def test_disconnect_keeps_producer_alive(self):
        started, release = asyncio.Event(), asyncio.Event()

        # ------------------------------------------------------------
        # No emite todavía para mantener al cliente esperando al cancelar.
        # ------------------------------------------------------------
        async def produce(emit, deadline):
            started.set()
            await release.wait()
            emit('UNF-2')
            return False, False

        caller = asyncio.create_task(self.jobs.collect(b'work', produce,
            asyncio.get_running_loop().time() + 10))
        await started.wait()
        task = self.jobs._jobs[b'work'].task
        caller.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await caller
        self.assertFalse(task.done())
        release.set()
        await task

    # ------------------------------------------------------------
    # Un presupuesto operativo corto cancela I/O aunque el caller espere más;
    # no queda trabajo infinito ni se transforma el timeout en éxito completo.
    # ------------------------------------------------------------
    async def test_work_deadline_is_finite(self):
        jobs = SearchJobs(work_seconds=.03)
        self.addAsyncCleanup(jobs.close)
        cancelled = asyncio.Event()

        # ------------------------------------------------------------
        # Reproduce red bloqueada y confirma que timeout operativo entra finally.
        # ------------------------------------------------------------
        async def produce(emit, deadline):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        snapshot = await jobs.collect(b'work', produce, asyncio.get_running_loop().time() + 5)
        self.assertTrue(snapshot.failed)
        self.assertTrue(snapshot.partial)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(jobs._jobs, {})

    # ------------------------------------------------------------
    # Capacidad incluye cola. El noveno trabajo no invoca factory; cerrar cancela
    # activos/pendientes y no admite nada más. Ninguna task queda sin consumir.
    # ------------------------------------------------------------
    async def test_capacity_queue_and_shutdown(self):
        jobs = SearchJobs(capacity=2, concurrency=1)
        self.addAsyncCleanup(jobs.close)
        calls = []

        # ------------------------------------------------------------
        # Espera indefinida controlada por close, solo el primero entra al slot.
        # ------------------------------------------------------------
        async def produce(emit, deadline):
            calls.append(1)
            await asyncio.Event().wait()

        now = asyncio.get_running_loop().time()
        await jobs.collect(b'one', produce, now + .02)
        await jobs.collect(b'two', produce, now + .03)
        with self.assertRaises(SearchBusy):
            await jobs.collect(b'three', produce, now + 10)
        self.assertEqual(len(calls), 1)
        tasks = [job.task for job in jobs._jobs.values()]
        await jobs.close()
        self.assertTrue(all(task.done() for task in tasks))
        self.assertEqual(jobs._jobs, {})
        with self.assertRaises(SearchBusy):
            await jobs.collect(b'one', produce, now + 10)

    # ------------------------------------------------------------
    # El cierre debe esperar SQL ya iniciado incluso al cancelar repetidamente
    # shutdown. database_call drena el thread; solo entonces se vacían registros.
    # ------------------------------------------------------------
    async def test_shutdown_drains_sql_even_when_cancelled_again(self):
        started, release, finished = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(release.set)

        # ------------------------------------------------------------
        # Simula transacción iniciada: no usa DB real ni modifica datos externos.
        # ------------------------------------------------------------
        def write():
            started.set()
            release.wait(3)
            finished.set()

        # ------------------------------------------------------------
        # Cancela durante database_call para verificar su garantía de drenaje.
        # ------------------------------------------------------------
        async def produce(emit, deadline):
            await database_call(write)
            return False, False

        await self.jobs.collect(b'work', produce, asyncio.get_running_loop().time() + .03)
        self.assertTrue(started.is_set())
        closer = asyncio.create_task(self.jobs.close())
        await asyncio.sleep(.01)
        closer.cancel()
        await asyncio.sleep(.01)
        self.assertFalse(closer.done())
        release.set()
        with self.assertRaises(asyncio.CancelledError):
            await closer
        self.assertTrue(finished.is_set())
        self.assertEqual(self.jobs._jobs, {})

    # ------------------------------------------------------------
    # Fallo después de responder: se conserva progreso y se consume/loguea por
    # tipo, sin filtrar texto remoto. El registro termina sin historial de jobs.
    # ------------------------------------------------------------
    async def test_late_failure_is_consumed_without_sensitive_text(self):
        release = asyncio.Event()

        # ------------------------------------------------------------
        # Error tardío con texto sensible ficticio que nunca debe llegar al log.
        # ------------------------------------------------------------
        async def produce(emit, deadline):
            emit('UNF-1')
            await release.wait()
            raise ValueError('private-token-not-for-log')

        await self.jobs.collect(b'work', produce, asyncio.get_running_loop().time() + .02)
        task = self.jobs._jobs[b'work'].task
        with patch('services.metadata.search_jobs.logger') as log:
            release.set()
            await task
        self.assertNotIn('private-token-not-for-log', str(log.mock_calls))
        self.assertIn('ValueError', str(log.mock_calls))
        self.assertEqual(self.jobs._jobs, {})

    # ------------------------------------------------------------
    # Paginación usa un conjunto congelado de GUIDs: progreso posterior no
    # desplaza offset. Ventanas acotadas/expirables y cierre libera toda la RAM.
    # ------------------------------------------------------------
    async def test_pagination_window_is_stable_bounded_and_expires(self):
        jobs = SearchJobs(window_capacity=2, window_seconds=.06)
        self.addAsyncCleanup(jobs.close)
        release = asyncio.Event()
        calls = []

        # ------------------------------------------------------------
        # Dos resultados a tiempos distintos; el segundo no pertenece a página1.
        # ------------------------------------------------------------
        async def produce(emit, deadline):
            calls.append(1)
            emit('UNF-1')
            await release.wait()
            emit('UNF-2')
            return False, False

        now = asyncio.get_running_loop().time()
        first = await jobs.collect(b'work', produce, now + .01, window_key=b'view')
        task = jobs._jobs[b'work'].task
        release.set()
        await task
        second = await jobs.collect(b'work', produce, now + 5, window_key=b'view', offset=1)
        self.assertEqual(first, second)
        self.assertEqual(len(calls), 1)
        await asyncio.sleep(.07)
        third = await jobs.collect(b'work', produce, now + 5, window_key=b'view', offset=1)
        self.assertEqual(third.guids, ('UNF-1', 'UNF-2'))
        for index in range(3):
            await jobs.collect(bytes([index]), produce, now + 5, window_key=bytes([index]))
        self.assertLessEqual(len(jobs._windows), 2)

    # ------------------------------------------------------------
    # Comparten trabajo las numeraciones/páginas; configuración, hipótesis y
    # modo interactivo diferentes no comparten. Claves solo hashes, sin secretos.
    # ------------------------------------------------------------
    def test_keys_scope_context_and_credentials(self):
        context = SearchContext(tracker_query='GATE')
        configs = [dict(identifier='unionfansub', name='Union Fansub', cookie_string='secret-cookie')]
        key = search_key(context, configs, ('db', 'base'), ('sonarr', 'secret-key'))
        other = replace(context, season=2, episode=3, offset=10)
        self.assertEqual(key, search_key(other, configs, ('db', 'base'), ('sonarr', 'secret-key')))
        self.assertNotEqual(page_key(key, context), page_key(key, other))
        self.assertNotEqual(key, search_key(context, configs, ('db', 'base'), ('sonarr', 'different')))
        self.assertNotEqual(key, search_key(replace(context, interactive=True), configs, ('db', 'base'), ('sonarr', 'secret-key')))
        self.assertNotEqual(key, search_key(replace(context, tvdb_id=295222), configs, ('db', 'base'), ('sonarr', 'secret-key')))
        self.assertNotEqual(key, search_key(replace(context, filter_aliases=('Gate anime',)), configs, ('db', 'base'), ('sonarr', 'secret-key')))
        self.assertEqual(len(key), 32)
        self.assertNotIn(b'secret', key)


class EndpointSupervisorTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # SQLite/FKs temporal y productores progresivos controlados. Writers, filtros
    # y XML reales; no red ni secretos del usuario. Restaura todos los patches.
    # ------------------------------------------------------------
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='supervised-search-')
        self.addCleanup(folder.cleanup)
        self.engine = create_sqlite_engine(Path(folder.name) / 'test.db')
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(SystemConfig(api_key='current-test-key'))
            session.add(IndexerConfig(identifier='unionfansub', name='Union Fansub'))
            session.commit()
        self.jobs = SearchJobs()
        self.addAsyncCleanup(self.jobs.close)
        self.app = SimpleNamespace(state=SimpleNamespace(search_jobs=self.jobs))
        self.release, self.committed = asyncio.Event(), asyncio.Event()
        self.calls = 0
        self.deadlines = []
        self.remote_fails = False
        self.indexer = SimpleNamespace(supports_progressive_results=True,
            search_for_context=self.scrape)
        for module in (torznab, ui):
            self.enterContext(patch.object(module, 'engine', self.engine))
            self.enterContext(patch.object(module.indexer_manager, 'get_indexer', return_value=self.indexer))
            self.enterContext(patch.object(module, 'resolve_search', side_effect=self.resolve))
            self.enterContext(patch.object(module, 'wake_worker'))
        self.enterContext(patch.object(torznab, 'SEARCH_SECONDS', .15))
        self.enterContext(patch.object(ui, 'WORK_SECONDS', .15))

    # ------------------------------------------------------------
    # Aísla resolución Sonarr no afectada por este paso; conserva literal y modo
    # interactivo sin hipótesis. Sin I/O ni mutación del contexto recibido.
    # ------------------------------------------------------------
    async def resolve(self, context, *args):
        return replace(context, tracker_query=context.text)

    # ------------------------------------------------------------
    # Publica primera ficha, bloquea la segunda hasta que HTTP haya respondido.
    # Usa el callback real que confirma SQL. Error tardío opcional cubre parciales.
    # ------------------------------------------------------------
    async def scrape(self, query, cookie, *, budget_seconds, max_results, on_result, skip_guids):
        self.calls += 1
        self.deadlines.append(budget_seconds)
        rows = []
        for index in (1, 2):
            if index == 2:
                self.committed.set()
                await self.release.wait()
                if self.remote_fails:
                    raise ValueError('remote-private-text')
            row = dict(guid=f'UNF-{index}', original_title='GATE', title='GATE',
                size_bytes=1024 ** 3 * index, source_guid=str(index),
                tracker_seeders=3, tracker_leechers=1)
            await on_result(row)
            rows.append(row)
        return SearchResults(rows)

    # ------------------------------------------------------------
    # Invoca handlers con supervisor de lifespan simulado. Cada respuesta genera
    # enlaces usando la API key actual, que nunca se guarda en jobs/ventanas.
    # ------------------------------------------------------------
    async def request(self, *, interactive=False, **params):
        request = SimpleNamespace(query_params=dict(q='GATE', **params),
            base_url='http://test/', app=self.app)
        return await ui.interactive_ui_search('GATE', request) if interactive else await torznab.torznab_endpoint(request)

    # ------------------------------------------------------------
    # En ambos endpoints HTTP termina con una ficha y trabajo activo; después
    # aparece la segunda en SQL. Repetición durante trabajo no consulta tracker
    # otra vez y XML reconstruye bytes/swarm/link con credencial actual.
    # ------------------------------------------------------------
    async def test_endpoints_respond_before_work_finishes(self):
        for interactive in (False, True):
            with self.subTest(interactive=interactive):
                self.release.clear()
                result = await self.request(interactive=interactive)
                self.assertGreater(self.deadlines[-1], 800)
                self.assertEqual(len(self.jobs._jobs), 1)
                task = next(iter(self.jobs._jobs.values())).task
                calls = self.calls
                again = await asyncio.wait_for(self.request(interactive=interactive), .3)
                self.assertEqual(self.calls, calls)
                if interactive:
                    self.assertTrue(result['success'])
                    self.assertTrue(result['partial'])
                    self.assertEqual(len(result['results']), 1)
                    self.assertEqual(len(again['results']), 1)
                else:
                    items = ET.fromstring(result.body).findall('./channel/item')
                    self.assertEqual(len(items), 1)
                    self.assertEqual(items[0].find('enclosure').get('length'), str(1024 ** 3))
                    self.assertIn('apikey=current-test-key', items[0].findtext('link'))
                    self.assertEqual(result.headers['x-kitsunarr-partial'], 'true')
                with Session(self.engine) as session:
                    self.assertIsNotNone(session.get(TorrentCache, 'UNF-1'))
                    self.assertIsNone(session.get(TorrentCache, 'UNF-2'))
                self.release.set()
                await task
                with Session(self.engine) as session:
                    self.assertIsNotNone(session.get(TorrentCache, 'UNF-2'))
                    for guid in ('UNF-1', 'UNF-2'):
                        session.delete(session.get(TorrentCache, guid))
                    session.commit()
                self.assertEqual(self.jobs._jobs, {})

    # ------------------------------------------------------------
    # Desconexión del handler real después del primer commit no interrumpe la
    # segunda ficha. Se conserva garantía tanto para XML como para JSON. El plazo es
    # amplio para que la respuesta no termine antes de la desconexión.
    # ------------------------------------------------------------
    async def test_endpoint_disconnect_does_not_cancel_commits(self):
        self.enterContext(patch.object(torznab, 'SEARCH_SECONDS', 30))
        self.enterContext(patch.object(ui, 'WORK_SECONDS', 30))
        for interactive in (False, True):
            with self.subTest(interactive=interactive):
                self.release.clear()
                self.committed.clear()
                caller = asyncio.create_task(self.request(interactive=interactive))
                await self.committed.wait()
                task = next(iter(self.jobs._jobs.values())).task
                caller.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await caller
                self.assertFalse(task.done())
                self.release.set()
                await task
                with Session(self.engine) as session:
                    self.assertIsNotNone(session.get(TorrentCache, 'UNF-2'))

    # ------------------------------------------------------------
    # Peticiones de episodio: la primera lanza una única búsqueda de la
    # serie en segundo plano; las siguientes esperan un margen corto, responden
    # desde la caché como parciales y no vuelven al tracker, tampoco al terminar.
    # ------------------------------------------------------------
    async def test_episode_requests_share_one_series_search(self):
        self.enterContext(patch.dict(torznab._series_refresh, clear=True))
        self.enterContext(patch.object(torznab, 'EPISODE_HOLD_SECONDS', .05))
        first = await self.request(t='tvsearch', tvdbid='101', season='1', ep='3')
        self.assertEqual(first.status_code, 200)
        await self.committed.wait()
        second = await self.request(t='tvsearch', tvdbid='101', season='1', ep='4')
        self.assertEqual((second.status_code, self.calls), (200, 1))
        self.assertEqual(second.headers['x-kitsunarr-partial'], 'true')
        task = next(iter(torznab._series_refresh.values()))[1]
        self.release.set()
        await task
        # Terminada y reciente: más episodios no vuelven al tracker.
        third = await self.request(t='tvsearch', tvdbid='101', season='1', ep='5')
        self.assertEqual((third.headers['x-kitsunarr-partial'], self.calls), ('false', 1))
        # Tampoco después de reiniciar: la búsqueda completa queda guardada.
        torznab._series_refresh.clear()
        await self.request(t='tvsearch', tvdbid='101', season='1', ep='6')
        self.assertEqual(self.calls, 1)

    # ------------------------------------------------------------
    # Una búsqueda de serie fallida no se repite con cada episodio, pero sí pasada la
    # espera de reintento, sin aguardar al plazo de una búsqueda completa.
    # ------------------------------------------------------------
    async def test_failed_series_search_is_retried(self):
        self.enterContext(patch.dict(torznab._series_refresh, clear=True))
        self.remote_fails = True
        self.release.set()
        for episode in ('1', '2'):
            await self.request(t='tvsearch', tvdbid='101', season='1', ep=episode)
            await asyncio.gather(*(task for _, task in torznab._series_refresh.values()))
        self.assertEqual(self.calls, 1)
        with patch.object(torznab, 'COMPLETE_RETRY_SECONDS', 0):
            await self.request(t='tvsearch', tvdbid='101', season='1', ep='3')
        self.assertEqual(self.calls, 2)

    # ------------------------------------------------------------
    # Dos peticiones de la misma temporada comparten productor. Página posterior
    # usa ventana inicial aunque llegue otra ficha durante el raspado; offset0
    # refresca el conjunto observado.
    # ------------------------------------------------------------
    async def test_season_requests_share_work_and_offsets_freeze_guids(self):
        first = await self.request(t='tvsearch', season='1', limit='1')
        self.assertEqual(first.status_code, 200)
        other = await self.request(t='tvsearch', season='1', limit='1')
        self.assertEqual(other.status_code, 200)
        self.assertEqual(self.calls, 1)
        task = next(iter(self.jobs._jobs.values())).task
        self.release.set()
        await task
        page = await self.request(t='tvsearch', season='1', limit='1', offset='1')
        self.assertEqual(self.calls, 1)
        self.assertEqual(len(ET.fromstring(page.body).findall('./channel/item')), 0)
        fresh = await self.request(t='tvsearch', season='1')
        self.assertEqual(len(ET.fromstring(fresh.body).findall('./channel/item')), 2)

    # ------------------------------------------------------------
    # Error posterior a la primera respuesta conserva fichas en SQL y libera
    # job; no inyecta body remoto en la respuesta previa ni corrompe el snapshot.
    # ------------------------------------------------------------
    async def test_late_scrape_failure_keeps_confirmed_rows(self):
        self.remote_fails = True
        first = await self.request()
        task = next(iter(self.jobs._jobs.values())).task
        self.release.set()
        await task
        self.assertEqual(first.status_code, 200)
        self.assertNotIn(b'remote-private-text', first.body)
        self.assertEqual(self.jobs._jobs, {})
        with Session(self.engine) as session:
            self.assertIsNotNone(session.get(TorrentCache, 'UNF-1'))
            self.assertIsNone(session.get(TorrentCache, 'UNF-2'))

    # ------------------------------------------------------------
    # Timeout antes de obtener una ficha devuelve vacío parcial, no fallo total;
    # al liberar la red la ficha aparece en SQL sin otro request del usuario.
    # ------------------------------------------------------------
    async def test_deadline_before_first_result_still_completes(self):
        original = self.indexer.search_for_context

        # Retiene la primera entrega hasta que HTTP finaliza; luego usa writer
        # normal del endpoint, sin tocar la política real de pacing del tracker.
        async def delayed(*args, **kwargs):
            await self.release.wait()
            return await original(*args, **kwargs)

        self.indexer.search_for_context = delayed
        first = await self.request()
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.headers['x-kitsunarr-partial'], 'true')
        self.assertEqual(len(ET.fromstring(first.body).findall('./channel/item')), 0)
        task = next(iter(self.jobs._jobs.values())).task
        self.release.set()
        await task
        with Session(self.engine) as session:
            self.assertIsNotNone(session.get(TorrentCache, 'UNF-2'))

    # ------------------------------------------------------------
    # Fallo total confirmado conserva error de API; saturación devuelve mensaje
    # específico sin lanzar scraping. Ambos contratos se verifican en XML/JSON.
    # ------------------------------------------------------------
    async def test_total_failure_and_busy_are_explicit(self):
        self.indexer.search_for_context = AsyncMock(side_effect=ValueError('private-response'))
        xml = await self.request()
        json = await self.request(interactive=True)
        self.assertEqual(xml.status_code, 503)
        self.assertFalse(json['success'])
        self.assertNotIn('private-response', str(json))
        self.assertNotIn(b'private-response', xml.body)
        jobs = SearchJobs(capacity=1, concurrency=1)
        self.addAsyncCleanup(jobs.close)
        self.app.state.search_jobs = jobs

        # ------------------------------------------------------------
        # Ocupa la única plaza hasta cierre; la petición rechazada no llega a él.
        # ------------------------------------------------------------
        async def occupied(emit, deadline):
            await asyncio.Event().wait()

        await jobs.collect(b'occupied', occupied, asyncio.get_running_loop().time() + .01)
        calls = self.indexer.search_for_context.call_count
        xml = await self.request()
        json = await self.request(interactive=True)
        self.assertEqual(xml.status_code, 503)
        self.assertEqual(json['code'], 'busy')
        self.assertIn('búsquedas en curso', json['error'])
        self.assertEqual(self.indexer.search_for_context.call_count, calls)

    # ------------------------------------------------------------
    # Lifespan real posee SearchJobs y lo cierra ANTES del worker; incluso fallo
    # de cierre legacy drena supervisores y elimina referencias. Red desactivada
    # mediante tareas de salud simuladas; SQLite es la temporal del fixture.
    # ------------------------------------------------------------
    async def test_lifespan_closes_searches_before_worker_and_legacy_error(self):
        import main
        events = []

        # ------------------------------------------------------------
        # Worker controlado observa orden de cancelación, sin procesar catálogo.
        # ------------------------------------------------------------
        async def worker():
            try:
                await asyncio.Event().wait()
            finally:
                events.append('worker')

        # ------------------------------------------------------------
        # Salud inerte: no HTTP ni cuotas al arrancar el lifespan de prueba.
        # ------------------------------------------------------------
        async def health(*args):
            await asyncio.Event().wait()

        # ------------------------------------------------------------
        # El productor confirma que el apagado lo cancela antes de cerrar worker.
        # ------------------------------------------------------------
        async def produce(emit, deadline):
            try:
                await asyncio.Event().wait()
            finally:
                events.append('search')

        app = SimpleNamespace(state=SimpleNamespace())
        with patch.object(main, 'engine', self.engine), \
                patch.object(main, 'create_db_and_tables'), \
                patch.object(main, 'worker_loop', side_effect=worker), \
                patch('services.connection_checks.run_checks', side_effect=health), \
                patch.object(main, 'cancel_active_rehydrate_task', side_effect=RuntimeError('legacy-close')):
            with self.assertRaisesRegex(RuntimeError, 'legacy-close'):
                async with main.lifespan(app):
                    jobs = app.state.search_jobs
                    await jobs.collect(b'work', produce, asyncio.get_running_loop().time() + .01)
                    catalog_tasks = app.state.catalog_tasks
                    identity_tasks = app.state.identity_tasks
        self.assertEqual(events, ['search', 'worker'])
        self.assertTrue(jobs._closed)
        self.assertEqual(jobs._jobs, {})
        self.assertIsNone(app.state.search_jobs)
        self.assertIsNone(app.state.catalog_tasks)
        self.assertTrue(catalog_tasks.status()['closed'])
        self.assertTrue(identity_tasks.status()['closed'])
