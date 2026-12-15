"""Detección de tracker caído: páginas de error, consultas rechazadas y espera entre sondas."""

import unittest
from unittest.mock import AsyncMock, patch

import httpx

from core.app.indexers import availability as module
from core.app.indexers.availability import (TrackerAvailability, TrackerQueryRejected,
                                            TrackerUnavailable, has_site_chrome)
from core.app.indexers.unionfansub import UnionFansubIndexer
from services.metadata.search import SearchContext, search_context_indexer

CHROME = ('<html><body><a href="browse.php">Explorar</a><a href="logout.php">Salir</a>'
          '<table class="tlist"><tr><td>Cabecera</td></tr></table></body></html>')
EMPTY = ('<html><body><a href="browse.php">Explorar</a><a href="logout.php">Salir</a>'
         '<p>No se ha encontrado nada</p></body></html>')
ERROR = '<br /><b>Fatal error</b>: Uncaught Exception: servidor sin disco'
LOGIN = '<html><body><form action="takelogin.php"><input type="password" name="password"></form></body></html>'


# ------------------------------------------------------------
# Respuesta httpx sintética para un GET al tracker; sin red.
# ------------------------------------------------------------
def response(status, text, url='https://torrent.unionfansub.com/browse.php'):
    return httpx.Response(status, text=text, request=httpx.Request('GET', url))


class TrackerAvailabilityTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Cada prueba usa un estado de disponibilidad propio con reloj controlado,
    # sustituyendo la instancia global que consultan el indexador y la búsqueda.
    # ------------------------------------------------------------
    def setUp(self):
        self.now = [1000.0]
        self.state = TrackerAvailability(clock=lambda: self.now[0])
        self.patches = [patch.object(module, 'availability', self.state),
                        patch('core.app.indexers.unionfansub.availability', self.state)]
        for item in self.patches:
            item.start()
        self.indexer = UnionFansubIndexer()

    # ------------------------------------------------------------
    # Retira los parches del estado global tras cada prueba.
    # ------------------------------------------------------------
    def tearDown(self):
        for item in self.patches:
            item.stop()

    # ------------------------------------------------------------
    # El marco de navegación distingue páginas reales de páginas de error.
    # ------------------------------------------------------------
    def test_site_chrome(self):
        self.assertTrue(has_site_chrome(CHROME))
        self.assertTrue(has_site_chrome(EMPTY))
        self.assertFalse(has_site_chrome(ERROR))
        self.assertFalse(has_site_chrome(LOGIN))

    # ------------------------------------------------------------
    # La espera crece por fallo, tiene tope y se borra con una respuesta válida.
    # ------------------------------------------------------------
    def test_backoff_and_recovery(self):
        self.state.mark_down('unionfansub', 'http_503')
        self.assertTrue(self.state.blocked('unionfansub'))
        self.now[0] += 31
        self.assertFalse(self.state.blocked('unionfansub'))
        self.assertTrue(self.state.is_down('unionfansub'))
        self.state.mark_down('unionfansub', 'http_503')
        self.assertEqual(self.state.snapshot()['unionfansub']['retry_in'], 60)
        for _ in range(10):
            self.state.mark_down('unionfansub', 'http_503')
        self.assertEqual(self.state.snapshot()['unionfansub']['retry_in'], 600)
        self.state.mark_up('unionfansub')
        self.assertFalse(self.state.is_down('unionfansub'))
        self.assertEqual(self.state.snapshot(), {})

    # ------------------------------------------------------------
    # Página de error con el explorador sano: culpa de la consulta, no caída.
    # ------------------------------------------------------------
    async def test_error_page_with_healthy_probe_is_query_rejection(self):
        get = AsyncMock(return_value=response(200, CHROME))
        with patch('core.app.indexers.unionfansub.paced_get', new=get):
            with self.assertRaises(TrackerQueryRejected):
                await self.indexer._raise_invalid_page(None, {'Cookie': 'c'}, ERROR, 'listado',
                                                       rejected=TrackerQueryRejected)
        self.assertFalse(self.state.is_down('unionfansub'))
        self.assertEqual(get.await_args.kwargs['headers'], {'Cookie': 'c'})

    # ------------------------------------------------------------
    # Login o página propia con otra estructura siguen siendo ficha inválida, sin sonda.
    # ------------------------------------------------------------
    async def test_site_page_with_other_structure_is_invalid_snapshot(self):
        from core.app.indexers.snapshots import InvalidTrackerSnapshot
        get = AsyncMock()
        with patch('core.app.indexers.unionfansub.paced_get', new=get):
            for page in (LOGIN, CHROME):
                with self.assertRaises(InvalidTrackerSnapshot):
                    await self.indexer._raise_invalid_page(None, {}, page, 'ficha')
        get.assert_not_awaited()

    # ------------------------------------------------------------
    # Página de error también en la sonda: caída, y la siguiente petición se
    # corta sin tocar la red hasta que vence la espera.
    # ------------------------------------------------------------
    async def test_error_page_with_failed_probe_marks_down_and_blocks(self):
        get = AsyncMock(return_value=response(200, ERROR))
        with patch('core.app.indexers.unionfansub.paced_get', new=get):
            with self.assertRaises(TrackerUnavailable):
                await self.indexer._raise_invalid_page(None, {}, ERROR, 'ficha')
            with self.assertRaises(TrackerUnavailable):
                await self.indexer._tracker_get(None, 'https://torrent.unionfansub.com/browse.php?search=y')
        self.assertEqual(get.await_count, 1)
        self.assertTrue(self.state.is_down('unionfansub'))

    # ------------------------------------------------------------
    # 5xx y errores de transporte son caída; login y redirecciones se devuelven
    # al caller como problema de sesión, sin marcar caída.
    # ------------------------------------------------------------
    async def test_server_error_transport_and_login(self):
        with patch('core.app.indexers.unionfansub.paced_get', new=AsyncMock(return_value=response(502, 'Bad gateway'))):
            with self.assertRaises(TrackerUnavailable):
                await self.indexer._tracker_get(None, 'https://torrent.unionfansub.com/details.php?id=1')
        self.state.mark_up('unionfansub')
        with patch('core.app.indexers.unionfansub.paced_get', new=AsyncMock(side_effect=httpx.ConnectError('x'))):
            with self.assertRaises(TrackerUnavailable):
                await self.indexer._tracker_get(None, 'https://torrent.unionfansub.com/details.php?id=1')
        self.state.mark_up('unionfansub')
        for status, text in ((200, LOGIN), (302, '')):
            with patch('core.app.indexers.unionfansub.paced_get', new=AsyncMock(return_value=response(status, text))):
                result = await self.indexer._tracker_get(None, 'https://torrent.unionfansub.com/details.php?id=1')
            self.assertEqual(result.status_code, status)
        self.assertFalse(self.state.is_down('unionfansub'))

    # ------------------------------------------------------------
    # Un 5xx aislado con el explorador sano no es caída: se devuelve la
    # respuesta para que el caller la trate como fallo de esa petición.
    # ------------------------------------------------------------
    async def test_isolated_server_error_with_healthy_probe(self):
        get = AsyncMock(side_effect=[response(503, 'x'), response(200, CHROME)])
        with patch('core.app.indexers.unionfansub.paced_get', new=get):
            result = await self.indexer._tracker_get(None, 'https://torrent.unionfansub.com/details.php?id=1')
        self.assertEqual(result.status_code, 503)
        self.assertFalse(self.state.is_down('unionfansub'))

    # ------------------------------------------------------------
    # El filelist AJAX no lleva marco de navegación y no se clasifica por contenido.
    # ------------------------------------------------------------
    async def test_ajax_fragment_is_not_classified(self):
        with patch('core.app.indexers.unionfansub.paced_get', new=AsyncMock(return_value=response(200, '<table></table>'))):
            result = await self.indexer._tracker_get(None, 'https://torrent.unionfansub.com/filelist.php?id=1&ajax=1')
        self.assertEqual(result.status_code, 200)

    # ------------------------------------------------------------
    # Con el tracker caído la búsqueda de contexto no insiste con los aliases
    # restantes: una sola petición más su sonda, y propaga la caída.
    # ------------------------------------------------------------
    async def test_context_search_stops_after_outage(self):
        get = AsyncMock(side_effect=[response(200, ERROR), response(200, ERROR)])
        context = SearchContext(action='tvsearch', tracker_query='Serie', tracker_aliases=('Serie', 'Alias uno', 'Alias dos'))
        with patch('core.app.indexers.unionfansub.paced_get', new=get):
            with self.assertRaises(TrackerUnavailable):
                await search_context_indexer(self.indexer, context, 'c', 10**9)
        self.assertEqual(get.await_count, 2)

    # ------------------------------------------------------------
    # Una consulta rechazada salta al siguiente alias sin marcar caída.
    # ------------------------------------------------------------
    async def test_context_search_skips_rejected_query(self):
        get = AsyncMock(side_effect=[response(200, ERROR), response(200, CHROME), response(200, EMPTY)])
        context = SearchContext(action='tvsearch', tracker_query='Serie -rara-', tracker_aliases=('Serie -rara-', 'Serie'))
        with patch('core.app.indexers.unionfansub.paced_get', new=get):
            results = await search_context_indexer(self.indexer, context, 'c', 10**9)
        self.assertEqual(list(results), [])
        self.assertTrue(results.partial)
        self.assertEqual(get.await_count, 3)
        self.assertFalse(self.state.is_down('unionfansub'))

    # ------------------------------------------------------------
    # La prueba de conexión marca caída con página de error, no con login, y
    # disponible con una página válida.
    # ------------------------------------------------------------
    async def test_connection_updates_availability(self):
        with patch('core.app.indexers.unionfansub.paced_get', new=AsyncMock(return_value=response(200, ERROR))):
            self.assertFalse(await self.indexer.test_connection('c'))
        self.assertTrue(self.state.is_down('unionfansub'))
        with patch('core.app.indexers.unionfansub.paced_get', new=AsyncMock(return_value=response(200, CHROME))):
            self.assertTrue(await self.indexer.test_connection('c'))
        self.assertFalse(self.state.is_down('unionfansub'))
        with patch('core.app.indexers.unionfansub.paced_get', new=AsyncMock(return_value=response(200, LOGIN))):
            self.assertFalse(await self.indexer.test_connection('c'))
        self.assertFalse(self.state.is_down('unionfansub'))

    # ------------------------------------------------------------
    # Con el tracker caído, la comprobación periódica no intenta renovar la
    # sesión y devuelve su propio código.
    # ------------------------------------------------------------
    async def test_periodic_check_does_not_relogin_while_down(self):
        from services import connection_checks
        indexer = AsyncMock()
        indexer.test_connection = AsyncMock(side_effect=lambda cookie: self.state.mark_down('unionfansub', 'x') or False)
        row = dict(identifier='unionfansub', cookie_string='', auth_type='login', username='u', password='p')
        with patch.object(connection_checks, 'availability', self.state), \
                patch.object(connection_checks.indexer_manager, 'get_indexer', return_value=indexer), \
                patch.object(connection_checks, 'database_call', new=AsyncMock(return_value=True)):
            result = await connection_checks.check_trackers(None, [row])
        self.assertEqual(result, {'success': False, 'code': 'tracker_unavailable'})
        indexer.login.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
