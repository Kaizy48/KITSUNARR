"""Regresiones de feedback UI: proveedores simulados, SQL efímera, cero red."""

import asyncio
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from pydantic import ValidationError
from sqlmodel import SQLModel, Session
from core.database.connection import create_sqlite_engine
from core.database.models import SystemConfig, IndexerConfig, TorrentCache
from services.health import read_health
from services.metadata.trace import log_torrent_state
from services.metadata.search import SearchContext, search_context_indexer
from core.app.indexers.base import SearchResults
from services.artwork.cache import ArtworkCache
from services.artwork.images import Image
from services.arr.series_add import SeriesAddClient, AddSeriesForm
from services.arr.sonarr_client import SonarrError
from api.ui import sonarr


class FeedbackTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # SQLite temporal con todos los modelos y configuración ficticia. Nunca
    # lee la DB original; cleanup dispone engine antes de retirar el temporal.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory(prefix='kitsunarr-feedback-test-')
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        self.engine = create_sqlite_engine(Path(folder.name) / 'test.db')
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(SystemConfig(sonarr_url='http://sonarr.test', sonarr_key='fixture-key', api_key='fixture-local', internal_url='http://kitsunarr.test'))
            session.commit()

    # ------------------------------------------------------------
    # Cero trackers y tracker desactivado se diagnostican antes de red Arr.
    # No cambia configuración ni supone que el destino remoto esté caído.
    # ------------------------------------------------------------
    async def test_registration_missing_or_disabled_tracker(self):
        with patch.object(sonarr, 'engine', self.engine), patch.object(sonarr, 'probe_sonarr', new_callable=AsyncMock) as remote:
            result = await sonarr.register_sonarr()
            self.assertEqual(result['code'], 'tracker_missing')
            with Session(self.engine) as session:
                session.add(IndexerConfig(identifier='unionfansub', name='Test', is_enabled=False)); session.commit()
            self.assertEqual((await sonarr.register_sonarr())['code'], 'tracker_missing')
            remote.assert_not_called()

    # ------------------------------------------------------------
    # Requisitos críticos producen severidad roja contractual; opcionales no
    # son errores. Configurar tracker elimina solo su aviso, sin sondeos.
    # ------------------------------------------------------------
    async def test_health_essential_and_optional(self):
        health = read_health(self.engine)
        self.assertEqual(next(r['severity'] for r in health['notices'] if r['code'] == 'tracker_missing'), 'error')
        self.assertFalse(health['capabilities']['registration'])
        with Session(self.engine) as session:
            session.add(IndexerConfig(identifier='unionfansub', name='Test', is_enabled=True)); session.commit()
        self.assertTrue(read_health(self.engine)['capabilities']['registration'])

    # ------------------------------------------------------------
    # Evento usa PK real y temporada desconocida -1, nunca textos sensibles ni
    # ID numérico artificial. Captura logger sin depender de nivel global.
    # ------------------------------------------------------------
    async def test_trace_uses_primary_key(self):
        with Session(self.engine) as session:
            session.add(TorrentCache(guid='UNF-123', original_title='Fixture', enriched_title='Fixture', description='private-body')); session.commit()
        with patch('services.metadata.trace.logger.info') as log:
            log_torrent_state(self.engine, 'UNF-123')
        self.assertIn('UNF-123', log.call_args.args)
        self.assertIn(-1, log.call_args.args)
        self.assertNotIn('private-body', str(log.call_args))

    # ------------------------------------------------------------
    # Aliases se ejecutan dentro del mismo deadline y deduplican GUID; un
    # timeout posterior conserva lo obtenido con diagnóstico parcial.
    # ------------------------------------------------------------
    async def test_alias_dedup_and_partial(self):
        context = SearchContext(tracker_query='One', tracker_aliases=('One', 'Alias', 'Other'))
        first = SearchResults([{'guid': 'UNF-1'}]); second = SearchResults([{'guid': 'UNF-1'}, {'guid': 'UNF-2'}])
        with patch('services.metadata.search.search_indexer', new=AsyncMock(side_effect=[first, second, TimeoutError()])) as search:
            result = await search_context_indexer(object(), context, 'private-cookie', 100)
        self.assertEqual([r['guid'] for r in result], ['UNF-1', 'UNF-2'])
        self.assertTrue(result.partial)
        self.assertEqual(search.await_count, 3)
        self.assertTrue(all(c.args[-1] == 100 for c in search.call_args_list))


    # ------------------------------------------------------------
    # Hit RAM no queda detrás de descarga de otra clave con el mismo lock.
    # Test determinista sin red/esperas: el lock sigue adquirido durante get.
    # ------------------------------------------------------------
    async def test_warm_artwork_bypasses_busy_stripe(self):
        cache = ArtworkCache(self.root)
        key = '00' * 32
        asset = Image(b'\x89PNG\r\n\x1a\nfixture', 'image/png')
        cache.memory[key] = (cache.clock() + 60, asset); cache.bytes_used = len(asset.content)
        async with cache.locks[0]:
            async with asyncio.timeout(1):
                result = await cache.get(key, 'cache', AsyncMock())
        self.assertIs(result, asset)


class SeriesAddTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Cliente sin conexiones con primitivas API simuladas; form solo contiene
    # IDs/opciones confirmadas. Cada test cierra pool mediante cleanup async.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        self.client = SeriesAddClient('http://sonarr.test', 'fixture-key')
        self.addAsyncCleanup(self.client.aclose)
        self.form = AddSeriesForm(root_folder_id=1, quality_profile_id=2, confirmed=True)
        self.client.get_series_by_tvdb_id = AsyncMock(return_value=None)
        self.client.options = AsyncMock(return_value={'roots': [{'id': 1, 'path': '/anime'}],
            'profiles': [{'id': 2, 'name': 'Anime'}], 'languages': [], 'monitoring': ['none', 'recent'],
            'tags': [{'id': 3, 'label': 'Anime'}]})
        from types import SimpleNamespace
        self.series = SimpleNamespace(series=SimpleNamespace(tvdb_id=123, title='Anime', sonarr_series_id=7))
        self.client.lookup_series = AsyncMock(return_value=[self.series])
        self.client.get_series = AsyncMock(return_value=self.series)
        self.client._json = AsyncMock(return_value={'id': 7, 'tvdbId': 123})

    # ------------------------------------------------------------
    # Payload mínimo usa ruta/perfil del servidor y no inicia búsquedas por
    # defecto. Acuse verificado antes de éxito, solo un POST y ningún comando.
    # ------------------------------------------------------------
    async def test_add_explicit_options_and_confirmation(self):
        result = await self.client.add(123, self.form)
        self.assertTrue(result['success'])
        self.client._json.assert_awaited_once()
        payload = self.client._json.call_args.kwargs['payload']
        self.assertEqual(payload['rootFolderPath'], '/anime')
        self.assertFalse(payload['monitored'])
        self.assertFalse(payload['addOptions']['searchForMissingEpisodes'])
        self.assertFalse(payload['addOptions']['searchForCutoffUnmetEpisodes'])
        self.assertNotIn('path', payload)
        self.client.get_series.assert_awaited_once_with(7)

    # Los IDs de etiquetas deben pertenecer a Sonarr. Los dos flags se envían
    # por separado y el modo recent usa el valor proporcionado por la instancia.
    async def test_monitor_tags_and_cutoff(self):
        form = self.form.model_copy(update={'monitor': 'recent', 'search_cutoff': True, 'tags': [3]})
        await self.client.add(123, form)
        payload = self.client._json.call_args.kwargs['payload']
        self.assertEqual(payload['tags'], [3])
        self.assertEqual(payload['addOptions'], {'monitor': 'recent', 'searchForMissingEpisodes': False,
            'searchForCutoffUnmetEpisodes': True})
        self.client._json.reset_mock()
        with self.assertRaises(SonarrError):
            await self.client.add(123, form.model_copy(update={'tags': [99]}))
        self.client._json.assert_not_called()

    # ------------------------------------------------------------
    # Duplicado es éxito idempotente sin actualizar opciones ni realizar POST.
    # ------------------------------------------------------------
    async def test_existing_never_posts(self):
        self.client.get_series_by_tvdb_id.return_value = self.series
        self.assertTrue((await self.client.add(123, self.form))['already_exists'])
        self.client._json.assert_not_called(); self.client.options.assert_not_called()

    # ------------------------------------------------------------
    # Selección obsoleta o manipulada se rechaza antes de lookup y escritura.
    # ------------------------------------------------------------
    async def test_unknown_root_rejected(self):
        with self.assertRaises(SonarrError):
            await self.client.add(123, self.form.model_copy(update={'root_folder_id': 99}))
        self.client._json.assert_not_called()

    # ------------------------------------------------------------
    # Timeout ambiguo no reintenta la mutación ni anuncia alta confirmada.
    # ------------------------------------------------------------
    async def test_timeout_never_retries_post(self):
        self.client._json.side_effect = SonarrError('timeout')
        with self.assertRaises(SonarrError):
            await self.client.add(123, self.form)
        self.client._json.assert_awaited_once()

    # ------------------------------------------------------------
    # Confirmación ausente y campos libres de destino fallan en frontera DTO.
    # ------------------------------------------------------------
    async def test_form_requires_confirmation_and_rejects_free_paths(self):
        for body in ({'root_folder_id': 1, 'quality_profile_id': 2}, {**self.form.model_dump(), 'rootFolderPath': '/other'}):
            with self.assertRaises(ValidationError):
                AddSeriesForm.model_validate(body)
