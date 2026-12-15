"""Contratos WebUI aislados: diagnóstico, biblioteca, rutas y UI neutral."""

import shutil

import json
import asyncio
from datetime import datetime
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch, AsyncMock

import httpx
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from sqlmodel import SQLModel, Session, select

from core.database.connection import create_sqlite_engine
from core.database.models import SystemConfig, AIConfig, Series, Season, Episode, IndexerConfig, TorrentCache, TorrentSeriesCandidate
from services.health import HealthState, read_health
from services.metadata.catalog import SonarrCatalog, CatalogError
from services.metadata.catalog_store import browse_catalog
from services.metadata.tasks import CatalogTasks
from api.ui import health, catalog, views, sonarr


class WebUIM9Tests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # DB nueva con datos sintéticos y runtime local, sin lifespan/worker/red.
    # Cleanup cierra cliente, supervisor y engine antes de eliminar temporales.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='kitsunarr-m9-test-')
        self.addCleanup(self.temp.cleanup)
        self.engine = create_sqlite_engine(Path(self.temp.name) / 'test.db')
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(SystemConfig(api_key='synthetic-secret', admin_password_hash='synthetic-hash'))
            session.add(AIConfig())
            for i in range(51):
                row = Series(tvdb_id=i+1, title=f'Anime {i:03}', origin='sonarr_library',
                    in_sonarr_library=True, sonarr_series_id=i+100, identity_verified_at=datetime(2026, 1, 1))
                session.add(row)
                session.flush()
                session.add(TorrentCache(guid=f'test-link-{i+1}', original_title=row.title, enriched_title=row.title,
                    series_id=row.id, identification_status='ready'))
            session.commit()
        self.app = FastAPI()
        self.app.state.health_state = HealthState(self.engine)
        self.app.state.sonarr_catalog = SonarrCatalog(self.engine)
        self.app.state.catalog_tasks = CatalogTasks()
        self.addAsyncCleanup(self.app.state.catalog_tasks.close)
        self.app.include_router(health.router)
        self.app.include_router(catalog.router)
        self.app.include_router(sonarr.router)
        self.app.include_router(views.router)
        self.app.mount('/static', StaticFiles(directory='static'), name='static')
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(self.app), base_url='http://test')
        self.addAsyncCleanup(self.client.aclose)

    # ------------------------------------------------------------
    # Sin Sonarr/tracker/qB muestra capacidad afectada, pero no bloquea lectura.
    # Opcionales OFF no son fallos y el DTO nunca contiene secretos/config cruda.
    # ------------------------------------------------------------
    async def test_missing_capabilities_are_not_global_block(self):
        result = await self.client.get('/api/ui/system/health')
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.headers['cache-control'], 'no-store')
        data = result.json()
        self.assertFalse(data['network_tested'])
        self.assertTrue(data['capabilities']['local_catalog'])
        self.assertFalse(data['capabilities']['identification'])
        self.assertEqual({row['code'] for row in data['notices']}, {'sonarr_missing', 'internal_url_missing', 'tracker_missing', 'client_missing'})
        self.assertNotIn('synthetic-secret', result.text)
        self.assertNotIn('synthetic-hash', result.text)
        self.assertNotIn('enrichment', data['work'])
        self.assertEqual(self.engine.pool.checkedout(), 0)

    # Biblioteca enlaza página de serie con héroe/desplegables y scroll principal,
    # sin modal de detalle ni controles torrent. Render local, sin red ni cambios.
    async def test_torrent_shelf_and_metadata_detail_are_separate(self):
        shelf = await self.client.get('/cache/series/101')
        metadata = await self.client.get('/library/101')
        self.assertEqual(shelf.status_code, 200)
        self.assertEqual(metadata.status_code, 200)
        for item in ('series_catalog_controls', 'series_season_cards', 'data-series-tab'):
            self.assertNotIn(item, shelf.text)
            self.assertNotIn(item, metadata.text)
        for item in ('series_hero_banner', 'shelves_container', '<details id="global_tags_bar"'):
            self.assertIn(item, shelf.text)
            self.assertNotIn(item, metadata.text)
        for item in ('catalog_detail_page', 'catalog-series-layout', 'catalog_detail_seasons', 'sonarr_add_open', 'catalog_detail_linked'):
            self.assertIn(item, metadata.text)
        self.assertNotIn('catalog_detail_banner', metadata.text)
        library = await self.client.get('/library')
        self.assertNotIn('catalog_detail_dialog', metadata.text + library.text)
        self.assertNotIn('js/views/catalog_detail.js', library.text)
        cache = await self.client.get('/cache')
        self.assertIn('<details id="global_tags_bar"', cache.text)
        self.assertIn('catalog_import_dialog', cache.text)

    # Un proxy con subruta sirve la ficha maestra y assets bajo el mismo prefijo;
    # render local ASGI sin consultar Sonarr ni necesitar un registro existente.
    async def test_master_page_with_reverse_proxy_prefix(self):
        transport = httpx.ASGITransport(app=self.app, root_path='/kitsunarr')
        async with httpx.AsyncClient(transport=transport, base_url='http://test/kitsunarr') as client:
            result = await client.get('/library/101')
        self.assertEqual(result.status_code, 200)
        self.assertIn('id="catalog_detail_page"', result.text)
        self.assertIn('/kitsunarr/static/js/views/catalog_detail.js', result.text)

    # Node ejecuta renderer de importación, títulos y filtros reales; no sustituye
    # validación visual en navegador ni contacta servicios externos.
    @unittest.skipUnless(shutil.which('node'), 'Node necesario para el contrato JavaScript.')
    async def test_library_import_feedback_handlers(self):
        result = subprocess.run(['node', 'tests/fixtures/library_import_feedback.cjs'],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    # Formulario y galería sobre DOM nominal: filtros, S00, XSS, temporadas
    # desplegables, paginado local, offline y respuestas tardías al navegar.
    @unittest.skipUnless(shutil.which('node'), 'Node necesario para el contrato JavaScript.')
    async def test_library_polish_handlers(self):
        result = subprocess.run(['node', 'tests/fixtures/library_polish.cjs'],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    # Búsqueda SQL por alias JSON conserva Unicode, comodines literales y total
    # sin duplicar tarjetas. DTO de póster incluye estado pero no URLs/secretos.
    async def test_library_alias_and_status(self):
        with Session(self.engine) as session:
            row = session.exec(select(Series).where(Series.tvdb_id == 1)).one()
            row.aliases = ['Alias español 100%', '別名']; row.status = 'continuing'
            session.add(row); session.commit()
        for query in ('español', '別名', '100%'):
            data = browse_catalog(self.engine, query)
            self.assertEqual(data['total'], 1)
            self.assertEqual(data['series'][0]['status'], 'continuing')
            self.assertNotIn('poster_url', data['series'][0])
        self.assertEqual(browse_catalog(self.engine, '%')['total'], 1)
        self.assertEqual(browse_catalog(self.engine, 'not present')['total'], 0)

    # Tarjetas resumen temporadas regulares y vínculos listos sin cargar detalle
    # de episodios ni mezclar series. S00 y vínculos pendientes no inflan cifras.
    async def test_library_card_counts_regular_seasons_and_ready_links(self):
        with Session(self.engine) as session:
            series_id = session.exec(select(Series.id).where(Series.tvdb_id == 1)).one()
            session.add_all([Season(series_id=series_id, season_number=n) for n in (0, 1, 2)])
            session.add(TorrentCache(guid='pending', original_title='Anime', enriched_title='Anime', series_id=series_id))
            session.commit()
        data = browse_catalog(self.engine, 'Anime 000')
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['series'][0]['season_count'], 2)
        self.assertEqual(data['series'][0]['linked_torrents_count'], 1)
        detail = await self.app.state.sonarr_catalog.read(1, episodes=True)
        self.assertEqual(detail['linked_torrents_count'], 1)
        other = browse_catalog(self.engine, 'Anime 001')['series'][0]
        self.assertEqual((other['season_count'], other['linked_torrents_count']), (0, 1))

    # Apertura bajo TTL y refresh explícito comparten supervisor sin cambiar
    # default de callers previos; nunca permite recrear un maestro eliminado.
    async def test_detail_refresh_cache_policy(self):
        resolve = AsyncMock(return_value={'success': True, 'series': {'tvdb_id': 1}})
        with patch.object(self.app.state.sonarr_catalog, 'resolve', resolve):
            result = await self.client.post('/api/ui/catalog/sonarr/series/1/refresh?force=false&episodes=true')
            self.assertEqual(result.status_code, 200)
            resolve.assert_awaited_with(1, force=False, episodes=True, require_existing=True)
            await self.client.post('/api/ui/catalog/sonarr/series/1/refresh')
            resolve.assert_awaited_with(1, force=True, episodes=True, require_existing=True)

    # ------------------------------------------------------------
    # Presencia de configuración no es conectividad. Snapshot local refrescable
    # después del guardado, IA incompleta y error indexador separados de OFF.
    # ------------------------------------------------------------
    async def test_configuration_and_cached_refresh(self):
        state = self.app.state.health_state
        before = await state.read()
        with Session(self.engine) as session:
            config = session.get(SystemConfig, 1)
            config.sonarr_url = 'http://sonarr.test'; config.sonarr_key = 'fake'
            config.internal_url = 'http://kitsunarr.test'
            session.add(config)
            ai = session.get(AIConfig, 1); ai.is_enabled = True; ai.model_name = ''
            session.add(ai)
            session.add(IndexerConfig(identifier='unionfansub', name='Fixture', status='error'))
            session.commit()
        self.assertEqual((await state.read())['capabilities'], before['capabilities'])
        after = await state.read(force=True)
        self.assertTrue(after['capabilities']['identification'])
        self.assertFalse(after['network_tested'])
        self.assertIn('ai_incomplete', {row['code'] for row in after['notices']})
        self.assertIn('tracker_last_error', {row['code'] for row in after['notices']})
        after['capabilities']['identification'] = False
        self.assertTrue((await state.read())['capabilities']['identification'])

    # ------------------------------------------------------------
    # Tres slots efímeros: solo booleano/hora, no mensajes remotos ni URLs.
    # Un test del formulario no acredita la configuración actualmente guardada.
    # ------------------------------------------------------------
    async def test_test_history_is_bounded_and_not_configuration(self):
        state = self.app.state.health_state
        for name in ('sonarr', 'qbittorrent', 'ai', 'unknown'):
            state.record(name, {'success': True, 'error': 'private-secret', 'url': 'http://secret.test'})
        data = await state.read()
        self.assertEqual(len(data['tests']), 3)
        self.assertFalse(data['capabilities']['identification'])
        self.assertEqual(data['tests']['sonarr']['scope'], 'form')
        self.assertNotIn('private-secret', json.dumps(data))
        self.assertNotIn('secret.test', json.dumps(data))

    # ------------------------------------------------------------
    # Diez consumidores comparten una lectura breve, no diez snapshots/sondas.
    # Cancelación/liberación permanecen propiedad de database_call y del lock.
    # ------------------------------------------------------------
    async def test_concurrent_health_uses_one_snapshot(self):
        with patch('services.health.read_health', wraps=read_health) as read:
            results = await asyncio.gather(*(self.app.state.health_state.read() for _ in range(10)))
            self.assertEqual(read.call_count, 1)
        self.assertEqual(len(results), 10)
        self.assertFalse(self.app.state.health_state.lock.locked())
        self.assertEqual(self.engine.pool.checkedout(), 0)

    # ------------------------------------------------------------
    # Un fallo de persistencia produce 503 local, no estado saludable inventado
    # ni SQL/secreto en respuesta. No necesita una avería en la DB del usuario.
    # ------------------------------------------------------------
    async def test_health_storage_failure_is_safe(self):
        with patch.object(self.app.state.health_state, 'read', AsyncMock(side_effect=CatalogError('storage'))):
            result = await self.client.get('/api/ui/system/health')
        self.assertEqual(result.status_code, 503)
        self.assertEqual(result.json()['detail'], 'No se pudo leer el diagnóstico local.')

    # ------------------------------------------------------------
    # Catálogo importado legible sin proveedor; S00 y años no son posiciones de
    # array ni se reinterpretan. Leer episodios no acredita datos importados.
    # ------------------------------------------------------------
    async def test_imported_episodes_remain_readable_without_network(self):
        with Session(self.engine) as session:
            series = session.exec(select(Series).where(Series.tvdb_id == 1)).one()
            series.origin = 'imported'
            series.sonarr_series_id = series.in_sonarr_library = series.identity_verified_at = None
            session.add(series)
            session.add_all([Season(series_id=series.id, season_number=n) for n in (0, 2020)])
            session.flush()
            session.add_all([Episode(series_id=series.id, season_number=n, episode_number=1, title='<img onerror=alert(1)>') for n in (0, 2020)])
            session.commit()
        result = await self.client.get('/api/ui/catalog/sonarr/series/1?episodes=true')
        data = result.json()['series']
        self.assertEqual(data['origin'], 'imported')
        self.assertIsNone(data['identity_verified_at'])
        self.assertEqual([row['season_number'] for row in data['episodes']], [0, 2020])
        self.assertEqual(browse_catalog(self.engine, 'Anime 000')['total'], 0)

    # ------------------------------------------------------------
    # Test Sonarr real de endpoint con probe simulado actualiza salud sin guardar
    # formulario ni hacer red. Configurar y probar siguen acciones distintas.
    # ------------------------------------------------------------
    async def test_probe_records_form_without_saving(self):
        from types import SimpleNamespace
        with patch.object(sonarr, 'engine', self.engine), patch.object(sonarr, 'probe_sonarr', AsyncMock(return_value=SimpleNamespace(version='4.0.0'))):
            response = await self.client.post('/api/ui/system/sonarr/test', json={'url': 'http://sonarr.test', 'api_key': 'fake'})
        self.assertTrue(response.json()['success'])
        data = (await self.client.get('/api/ui/system/health')).json()
        self.assertTrue(data['tests']['sonarr']['success'])
        self.assertFalse(data['capabilities']['identification'])

    # ------------------------------------------------------------
    # Paginación SQL estable, título/ID externo y comodines literales. Sin red,
    # URLs remotas, falsos vacíos ni materialización de toda la biblioteca.
    # ------------------------------------------------------------
    async def test_browse_pagination_and_filters(self):
        with Session(self.engine) as session:
            session.add(Series(tvdb_id=112, title='Sonarr sin vincular', origin='sonarr_library',
                sonarr_series_id=222, in_sonarr_library=True, identity_verified_at=datetime(2026, 1, 1)))
            lookup = Series(tvdb_id=113, title='Guardada fuera de Sonarr', origin='sonarr_lookup',
                in_sonarr_library=False, identity_verified_at=datetime(2026, 1, 1))
            session.add(lookup)
            session.flush()
            session.add(TorrentCache(guid='lookup-link', original_title='Local', enriched_title='Local',
                series_id=lookup.id, identification_status='ready'))
            session.commit()
        first = (await self.client.get('/api/ui/catalog/sonarr/browse')).json()
        second = (await self.client.get('/api/ui/catalog/sonarr/browse?offset=48')).json()
        self.assertEqual(first['total'], 51)
        self.assertEqual(len(first['series']), 48)
        self.assertEqual(len(second['series']), 3)
        self.assertFalse({r['tvdb_id'] for r in first['series']} & {r['tvdb_id'] for r in second['series']})
        for offset, count in ((0, 25), (25, 25), (50, 1)):
            page = (await self.client.get(f'/api/ui/catalog/sonarr/browse?limit=25&offset={offset}')).json()
            self.assertEqual((page['total'], len(page['series'])), (51, count))
        self.assertEqual(browse_catalog(self.engine, 'Anime 050')['total'], 1)
        self.assertEqual(browse_catalog(self.engine, '51')['series'][0]['tvdb_id'], 51)
        self.assertEqual(browse_catalog(self.engine, '%')['total'], 0)
        self.assertNotIn('poster_url', first['series'][0])

    # ------------------------------------------------------------
    # Entradas fuera de límites se rechazan antes del servicio/SQL. La biblioteca
    # no interpreta un ID negativo ni una query gigantesca como búsqueda libre.
    # ------------------------------------------------------------
    async def test_query_limits(self):
        for query in ('limit=201', 'offset=-1', 'q=' + 'a' * 201):
            response = await self.client.get('/api/ui/catalog/sonarr/browse?' + query)
            self.assertEqual(response.status_code, 422)

    # ------------------------------------------------------------
    # Rutas nuevas y aliases HTML no llaman proveedores ni renderizan código TVDB.
    # Biblioteca/búsqueda se distinguen por modo; los controles quedan al pie.
    # ------------------------------------------------------------
    async def test_pages_and_legacy_redirects(self):
        for old, new in (('/tvdb_cache', '/library'), ('/tvdb_search', '/series_search')):
            result = await self.client.get(old)
            self.assertEqual(result.status_code, 307)
            self.assertEqual(result.headers['location'], new)
            page = await self.client.get(new)
            self.assertEqual(page.status_code, 200)
            self.assertIn('catalog_browser', page.text)
            self.assertNotIn('tvdb_search.js', page.text)
            self.assertNotIn('tvdb_cache.js', page.text)
            self.assertEqual(page.text.count('js/core/health.js'), 1)
            if new == '/library':
                self.assertLess(page.text.index('id="catalog_cards"'), page.text.index('id="catalog_pagination"'))
        cache = await self.client.get('/cache')
        self.assertEqual(cache.status_code, 200)
        self.assertLess(cache.text.index('id="cache-grid"'), cache.text.index('id="cache_pagination"'))
        self.assertIn('id="cache_previous"', cache.text)
        self.assertIn('id="cache_next"', cache.text)

    # ------------------------------------------------------------
    # Nuevas APIs y páginas siguen protegidas por middleware de sesión real;
    # ninguna API key Torznab concede acceso a biblioteca o diagnóstico privado.
    # ------------------------------------------------------------
    async def test_authentication(self):
        import main
        protected = FastAPI(); protected.middleware('http')(main.security_middleware)
        protected.include_router(health.router); protected.include_router(catalog.router)
        with patch.object(main, 'engine', self.engine):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(protected), base_url='http://test') as client:
                for path in ('/api/ui/system/health', '/api/ui/catalog/sonarr/browse'):
                    self.assertEqual((await client.get(path + '?apikey=synthetic-secret')).status_code, 401)

    # ------------------------------------------------------------
    # La selección múltiple incluye vínculos pendientes y falla completa
    # si el impacto cambia. Tras confirmar elimina maestros y fichas reales,
    # conservando la ficha que solo tenía una hipótesis sobre esa serie.
    # ------------------------------------------------------------
    async def test_delete_guard_and_success(self):
        prefix = '/api/ui/catalog/sonarr/series/delete'
        selection = {'tvdb_ids': [1, 2]}
        first = (await self.client.post(prefix + '-preview', json=selection)).json()
        self.assertEqual([item['torrents'] for item in first['series']], [1, 1])
        with Session(self.engine) as session:
            row = session.exec(select(Series).where(Series.tvdb_id == 1)).one()
            session.add(TorrentCache(guid='UNF-fixture', original_title='Fixture', enriched_title='Fixture', series_id=row.id))
            session.add(TorrentSeriesCandidate(torrent_guid='test-link-3', series_id=row.id, input_revision=0))
            session.commit()
        response = await self.client.post(prefix, json={**selection, 'revision': first['revision']})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['code'], 'changed')
        with Session(self.engine) as session:
            self.assertIsNotNone(session.get(TorrentCache, 'test-link-2'))
        impact = (await self.client.post(prefix + '-preview', json=selection)).json()
        self.assertEqual([item['torrents'] for item in impact['series']], [2, 1])
        from services.metadata.search_jobs import SearchJobs
        jobs = self.app.state.search_jobs = SearchJobs()
        entered, release = asyncio.Event(), asyncio.Event()

        # Representa un raspado persistente que aún puede reinsertar fichas.
        async def search(_emit, _deadline):
            entered.set()
            await release.wait()
            return False, False

        wait = asyncio.create_task(jobs.collect(b'test', search, asyncio.get_running_loop().time() + 3))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            busy = await self.client.post(prefix, json={**selection, 'revision': impact['revision']})
            self.assertEqual((busy.status_code, busy.json()['code']), (409, 'busy'))
        finally:
            release.set()
            await wait
            await jobs.close()
            self.app.state.search_jobs = None
        response = await self.client.post(prefix, json={**selection, 'revision': impact['revision']})
        self.assertEqual(response.json(), {'success': True, 'series': 2, 'torrents': 3})
        with Session(self.engine) as session:
            self.assertIsNotNone(session.get(TorrentCache, 'test-link-3'))
            self.assertIsNone(session.get(TorrentCache, 'UNF-fixture'))
            self.assertEqual(session.exec(select(TorrentSeriesCandidate)).all(), [])
        self.assertEqual(browse_catalog(self.engine)['total'], 49)

    # ------------------------------------------------------------
    # Plantillas vigentes no solicitan clave TVDB ni exportan catálogo viejo.
    # Scripts nuevos no usan innerHTML ni APIs de proveedor desde navegador.
    # ------------------------------------------------------------
    async def test_frontend_boundaries(self):
        config = Path('templates/views/config.html').read_text()
        self.assertNotIn('tvdb_api_key_input', config)
        for anchor in ('sonarr_settings', 'internal_settings', 'client_settings', 'ai_settings'):
            self.assertIn(f'id="{anchor}"', config)
        for path in ('static/js/core/health.js', 'static/js/views/library.js', 'static/js/views/catalog_detail.js'):
            source = Path(path).read_text()
            self.assertNotIn('.innerHTML', source)
            self.assertNotIn('/api/ui/tvdb', source)
        self.assertNotIn('value="tvdb"', Path('templates/views/cache.html').read_text())

    # ------------------------------------------------------------
    # Ejecuta handlers JS reales con DOM mínimo y datos hostiles, sin navegador,
    # paquetes npm ni red. No sustituye la revisión visual accesible manual.
    # ------------------------------------------------------------
    @unittest.skipUnless(shutil.which('node'), 'Node necesario para el contrato JavaScript.')
    async def test_javascript_behavior(self):
        result = subprocess.run(['node', 'tests/fixtures/webui_m9.cjs'], capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
