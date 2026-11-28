"""RSS progresivo durante validación Arr: respuestas reales, sin esperar página fría."""

import asyncio
import copy
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

import httpx

import api.torznab.torznab as torznab
from services.arr import manager
from services.metadata.search_jobs import SearchJobs
from core.app.indexers.base import SearchResults
from tests import test_supervised_search as supervisor_fixtures


class RSSProgressTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Supervisor temporal con cierre garantizado; sin red, SQL ni secretos.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        self.jobs = SearchJobs()
        self.addAsyncCleanup(self.jobs.close)

    # ------------------------------------------------------------
    # Primer commit libera RSS antes del deadline aunque el productor siga;
    # liberar segunda ficha prueba continuidad y ausencia de cancelación HTTP.
    # ------------------------------------------------------------
    async def test_first_result_replies_without_finishing_page(self):
        release = asyncio.Event()
        # ------------------------------------------------------------
        # Productor progresivo controlado, sin otra tarea propietaria.
        # ------------------------------------------------------------
        async def produce(emit, deadline):
            emit('UNF-1')
            await release.wait()
            emit('UNF-2')
            return False, False
        snapshot = await asyncio.wait_for(self.jobs.collect(b'rss', produce,
            asyncio.get_running_loop().time() + 30, first_result=True, settle_seconds=0), .2)
        self.assertEqual(snapshot.guids, ('UNF-1',))
        self.assertTrue(snapshot.partial)
        task = self.jobs._jobs[b'rss'].task
        self.assertFalse(task.done())
        release.set()
        await task

    # ------------------------------------------------------------
    # Gracia reúne caché rápida; vacío y fallo despiertan sin esperar30segundos.
    # No existe resultado ficticio para engañar la validación Sonarr.
    # ------------------------------------------------------------
    async def test_cache_empty_and_failed_completion(self):
        # ------------------------------------------------------------
        # Un listado cacheado termina en yields breves dentro de la gracia.
        # ------------------------------------------------------------
        async def cached(emit, deadline):
            for i in range(25):
                emit(f'UNF-{i}')
                await asyncio.sleep(0)
            return False, False
        snapshot = await asyncio.wait_for(self.jobs.collect(b'cache', cached,
            asyncio.get_running_loop().time() + 30, first_result=True, settle_seconds=.1), .3)
        self.assertEqual(len(snapshot.guids), 25)
        self.assertFalse(snapshot.partial)
        # ------------------------------------------------------------
        # Respuesta remota válida pero vacía no inventa una ficha.
        # ------------------------------------------------------------
        async def empty(emit, deadline):
            return False, False
        result = await asyncio.wait_for(self.jobs.collect(b'empty', empty,
            asyncio.get_running_loop().time() + 30, first_result=True), .3)
        self.assertEqual(result.guids, ())
        self.assertFalse(result.failed)
        # ------------------------------------------------------------
        # Un fallo terminal también libera la espera antes del primer commit.
        # ------------------------------------------------------------
        async def failed(emit, deadline):
            raise ValueError('remote detail not exposed')
        result = await asyncio.wait_for(self.jobs.collect(b'failed', failed,
            asyncio.get_running_loop().time() + 30, first_result=True), .3)
        self.assertTrue(result.failed)

    # ------------------------------------------------------------
    # Desconexión antes del primer resultado cancela solo al consumidor; shutdown
    # conserva propiedad del productor y libera su evento sin tareas pendientes.
    # ------------------------------------------------------------
    async def test_cancelled_rss_waiter_does_not_cancel_producer(self):
        started, release = asyncio.Event(), asyncio.Event()
        # ------------------------------------------------------------
        # Productor suspendido hasta verificar la cancelación del consumidor.
        # ------------------------------------------------------------
        async def produce(emit, deadline):
            started.set()
            await release.wait()
            emit('UNF-1')
            return False, False
        caller = asyncio.create_task(self.jobs.collect(b'rss', produce,
            asyncio.get_running_loop().time() + 30, first_result=True))
        await started.wait()
        task = self.jobs._jobs[b'rss'].task
        caller.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await caller
        self.assertFalse(task.done())
        release.set()
        await task

    # ------------------------------------------------------------
    # Apagado antes del primer commit cancela productor y consumidor, sin
    # convertir cancelación en una respuesta exitosa de RSS vacío.
    # ------------------------------------------------------------
    async def test_shutdown_before_first_result_propagates_cancellation(self):
        started = asyncio.Event()
        # ------------------------------------------------------------
        # No confirma fichas; close es quien debe cancelar y drenar la operación.
        # ------------------------------------------------------------
        async def produce(emit, deadline):
            started.set()
            await asyncio.Event().wait()
        caller = asyncio.create_task(self.jobs.collect(b'shutdown', produce,
            asyncio.get_running_loop().time() + 30, first_result=True))
        await started.wait()
        await self.jobs.close()
        with self.assertRaises(asyncio.CancelledError):
            await caller


class RegistrationRSSEndpointTests(unittest.IsolatedAsyncioTestCase):
    # Reutiliza exclusivamente fixture aislada/resolve; no hereda sus tests.
    setUp = supervisor_fixtures.EndpointSupervisorTests.setUp
    resolve = supervisor_fixtures.EndpointSupervisorTests.resolve

    # ------------------------------------------------------------
    # Simula primera página fría: una ficha inválida, una válida, y trabajo
    # restante suspendido. Solo el commit publicable debe despertar RSS.
    # ------------------------------------------------------------
    async def scrape(self, query, cookie, *, budget_seconds, max_results, on_result, skip_guids):
        self.calls += 1
        self.deadlines.append(budget_seconds)
        for identifier, size in ((1, 1), (2, 4096)):
            await on_result(dict(guid=f'UNF-{identifier}', original_title='Anime', title='Anime',
                size_bytes=size, source_guid=str(identifier)))
        self.committed.set()
        await self.release.wait()
        return SearchResults()

    # ------------------------------------------------------------
    # Invoca RSS sin texto como Sonarr TestConnection. Tiempo normal60s permite
    # demostrar que termina por progreso, no por reducir artificialmente deadline.
    # ------------------------------------------------------------
    async def rss(self, **params):
        request = SimpleNamespace(query_params=dict(t='tvsearch', **params), base_url='http://test/', app=self.app)
        with patch.object(torznab, 'SEARCH_SECONDS', 60):
            return await torznab.torznab_endpoint(request)

    # ------------------------------------------------------------
    # XML contiene una ficha efímera con tamaño correcto y URL habitual;
    # registro no espera el resto ni acepta el centinela1Bcomo validación.
    # ------------------------------------------------------------
    async def test_rss_returns_valid_xml_while_page_is_running(self):
        response = await asyncio.wait_for(self.rss(), 3)
        items = ET.fromstring(response.body).findall('./channel/item')
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].find('enclosure').get('length'), '4096')
        self.assertIn('/api/download/UNF-2_base', items[0].findtext('link'))
        self.assertEqual(response.headers['x-kitsunarr-partial'], 'true')
        self.assertEqual(len(self.jobs._jobs), 1)
        self.assertLessEqual(self.deadlines[0], torznab.RSS_REPLY_SECONDS)
        again = await asyncio.wait_for(self.rss(), .3)
        self.assertEqual(again.status_code, 200)
        self.assertEqual(self.calls, 1)

    # ------------------------------------------------------------
    # QyTVDB explícitos no activan espera rápida RSS. El productor se libera
    # para observar kwargs reales sin lanzar red ni introducir esperas largas.
    # ------------------------------------------------------------
    async def test_named_or_id_search_does_not_enable_rss_mode(self):
        self.release.set()
        original = self.jobs.collect
        # ------------------------------------------------------------
        # Captura exclusivamente opción first_result, sin copiar claves/config.
        # ------------------------------------------------------------
        async def collect(*args, **kwargs):
            self.assertFalse(kwargs['first_result'])
            return await original(*args, **kwargs)
        with patch.object(self.jobs, 'collect', side_effect=collect):
            await self.rss(q='Anime')
            await self.rss(tvdbid='123')

    # ------------------------------------------------------------
    # Reproduce POST administrativo que espera callbackRSS de Sonarr antes de
    # contestar. Manager real confirma GET con clave enmascarada; no retry/duplicado
    # y no falsa confirmación. Todo transporte/DB sintético y tareas drenadas.
    # ------------------------------------------------------------
    async def test_registration_finishes_before_cold_page(self):
        rows, methods = [], []
        factory = httpx.AsyncClient
        # ------------------------------------------------------------
        # Arr almacena entrada y comprueba RSS; 2s simula su límite de callback.
        # ------------------------------------------------------------
        async def handler(request):
            methods.append(request.method)
            if request.method == 'GET':
                masked = copy.deepcopy(rows)
                for row in masked:
                    next(field for field in row['fields'] if field['name'] == 'apiKey')['value'] = '********'
                return httpx.Response(200, json=masked)
            payload = json.loads(request.content)
            rows.append({**payload, 'id': 7})
            feed = await asyncio.wait_for(self.rss(), 2.5)
            self.assertEqual(len(ET.fromstring(feed.body).findall('./channel/item')), 1)
            return httpx.Response(201, json={'id': 7})
        # ------------------------------------------------------------
        # Cliente real sobre transporte simulado, cerrado por el manager.
        # ------------------------------------------------------------
        def client(*args, **kwargs):
            return factory(*args, transport=httpx.MockTransport(handler), **kwargs)
        with patch.object(manager.httpx, 'AsyncClient', side_effect=client):
            result = await asyncio.wait_for(manager.sync_indexer_to_arr('sonarr', 'http://arr.test',
                'fake-arr-key', 'http://kitsunarr.test', 'fake-kit-key'), 3)
        self.assertTrue(result['success'])
        self.assertEqual(methods, ['GET', 'POST', 'GET'])
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(self.jobs._jobs), 1)
