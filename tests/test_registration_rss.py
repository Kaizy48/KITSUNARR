"""RSS de Sonarr desde las fichas guardadas y validación del indexador."""

import asyncio
import copy
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

import httpx
from sqlmodel import Session

import api.torznab.torznab as torznab
from services.arr import manager
from core.app.indexers.availability import TrackerUnavailable
from core.app.indexers.base import SearchResults
from core.database.models import Season, Series, SeriesSearch, TorrentCache
from tests import test_supervised_search as supervisor_fixtures


class SonarrFeedTests(unittest.IsolatedAsyncioTestCase):
    # Reutiliza exclusivamente fixture aislada/resolve; no hereda sus tests.
    setUp = supervisor_fixtures.EndpointSupervisorTests.setUp
    resolve = supervisor_fixtures.EndpointSupervisorTests.resolve

    # ------------------------------------------------------------
    # Tracker simulado sin resultados; `down` lo da por caído. Cuenta las llamadas.
    # ------------------------------------------------------------
    async def scrape(self, *args, **kwargs):
        self.calls += 1
        if getattr(self, 'down', False):
            raise TrackerUnavailable('caído')
        return SearchResults()

    # ------------------------------------------------------------
    # Pide el RSS como Sonarr y devuelve los GUID en orden de aparición.
    # ------------------------------------------------------------
    async def feed(self, **params):
        request = SimpleNamespace(query_params=dict(t='tvsearch', cat='5000,5070', **params), base_url='http://test/', app=self.app)
        self.response = await torznab.torznab_endpoint(request)
        self.assertEqual(self.response.status_code, 200)
        return [item.findtext('guid') for item in ET.fromstring(self.response.body).findall('./channel/item')]

    # ------------------------------------------------------------
    # Guarda las filas indicadas en una transacción propia.
    # ------------------------------------------------------------
    def store(self, *rows):
        with Session(self.engine) as session:
            for row in rows:
                session.add(row)
                session.flush()
            session.commit()

    # ------------------------------------------------------------
    # Crea series de Sonarr con temporadas 0-2 y, salvo aviso, su búsqueda completa.
    # ------------------------------------------------------------
    def library(self, *numbers, searched=True):
        now = datetime(2026, 12, 1)
        for number in numbers:
            self.store(Series(id=number, tvdb_id=number * 100, title=f'Anime {number}', origin='sonarr_library',
                sonarr_series_id=number, in_sonarr_library=True, identity_verified_at=now),
                *(Season(series_id=number, season_number=season) for season in range(3)))
            if searched:
                self.store(SeriesSearch(identifier='unionfansub', tvdb_id=number * 100, completed_at=now))

    # ------------------------------------------------------------
    # Ficha identificada de la serie 1, publicada hace los días indicados y con los
    # cambios recibidos. Sin escritura.
    # ------------------------------------------------------------
    def ready(self, number, days, **values):
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        return TorrentCache(**{**dict(guid=f'UNF-{number}', original_title='Anime', enriched_title='Anime',
            size_bytes=4096, published_at=now - timedelta(days=days), first_seen_at=now, parsed_season=1, series_id=1,
            identification_status='ready', normalization_status='ready'), **values})

    # ------------------------------------------------------------
    # Una novedad sale junto a las versiones antiguas de su temporada, y no con las de
    # otras temporadas o series. Las no publicables quedan fuera. Sin tocar el tracker.
    # ------------------------------------------------------------
    async def test_new_release_comes_with_every_version_of_its_season(self):
        self.library(1, 2)
        self.store(self.ready(1, 2), self.ready(2, 900), self.ready(3, 900, published_at=None),
            self.ready(4, 900, parsed_season=2), self.ready(5, 900, series_id=2), self.ready(6, 1, parsed_season=-1),
            self.ready(7, 900, size_bytes=1), self.ready(8, 1, indexer='otro'),
            self.ready(9, 900, file_entries_json=json.dumps([{'path': '01.mka', 'size_bytes': 4096}])))
        self.assertEqual(await self.feed(), ['UNF-1', 'UNF-2', 'UNF-3'])
        self.assertEqual(await self.feed(limit='1', offset='1'), ['UNF-2'])
        self.assertEqual(await self.feed(offset='100'), [])
        self.assertEqual(self.calls, 0)

    # ------------------------------------------------------------
    # Los especiales comparten temporada pero no contenido: solo acompaña a la novedad
    # otra versión del mismo especial.
    # ------------------------------------------------------------
    async def test_specials_are_compared_by_episode(self):
        self.library(1)
        special = lambda number, days, episode: self.ready(number, days, parsed_season=0,
            covered_episode_start=episode, covered_episode_end=episode)
        self.store(special(1, 1, 1), special(2, 900, 1), special(3, 900, 2))
        self.assertEqual(await self.feed(), ['UNF-1', 'UNF-2'])

    # ------------------------------------------------------------
    # Sin búsqueda completa, o con fichas recién guardadas sin identificar, podría
    # faltar una versión mejor: el RSS espera y solo da la entrada informativa.
    # ------------------------------------------------------------
    async def test_feed_waits_until_every_version_is_known(self):
        self.library(1, searched=False)
        self.store(self.ready(1, 1))
        self.assertEqual(await self.feed(), ['KITSUNARR-RSS'])
        self.store(SeriesSearch(identifier='unionfansub', tvdb_id=100, completed_at=datetime(2026, 12, 1)))
        self.assertEqual(await self.feed(), ['UNF-1'])
        self.store(self.ready(2, 900, series_id=None, identification_status='pending'))
        self.assertEqual(await self.feed(), ['KITSUNARR-RSS'])
        with patch.object(torznab, 'RSS_SETTLE', timedelta(0)):
            self.assertEqual(await self.feed(), ['UNF-1'])

    # ------------------------------------------------------------
    # Al llegar al máximo se omite el grupo que no cabe, sin partirlo.
    # ------------------------------------------------------------
    async def test_groups_are_never_split(self):
        self.library(1, 2)
        self.store(self.ready(1, 1), self.ready(2, 900), self.ready(3, 2, series_id=2), self.ready(4, 900, series_id=2))
        with patch.object(torznab, 'RSS_ITEMS', 3):
            self.assertEqual(await self.feed(), ['UNF-1', 'UNF-2'])

    # ------------------------------------------------------------
    # Sin novedades, con la biblioteca vacía o solo con fichas antiguas, hay una única
    # entrada con tamaño válido que no lleva serie: basta para validar el indexador.
    # ------------------------------------------------------------
    async def test_quiet_feed_is_valid_and_not_downloadable(self):
        self.assertEqual(await self.feed(), ['KITSUNARR-RSS'])
        self.library(1)
        self.store(self.ready(1, 31))
        self.assertEqual(await self.feed(), ['KITSUNARR-RSS'])
        self.assertNotIn(b'tvdbid', self.response.body)
        self.assertEqual(self.calls, 0)

    # ------------------------------------------------------------
    # Si Sonarr recibe cortada una búsqueda, el RSS ofrece después todas las versiones de
    # la temporada pedida, aunque sean antiguas, y solo de esa. Caduca a su plazo y
    # espera a la búsqueda completa. Una respuesta entera no deja nada pendiente.
    # ------------------------------------------------------------
    async def test_cut_search_is_completed_by_the_feed(self):
        self.library(1, searched=False)
        self.store(self.ready(1, 900), self.ready(2, 800), self.ready(3, 900, parsed_season=2))
        self.down = True
        request = SimpleNamespace(query_params=dict(t='tvsearch', tvdbid='100', season='1'), base_url='http://test/', app=self.app)
        await torznab.torznab_endpoint(request)
        self.assertEqual(await self.feed(), ['KITSUNARR-RSS'])
        self.down, self.app.state.sonarr_catalog = False, None
        await torznab.complete_recent_series(self.app, {})
        self.assertEqual(await self.feed(), ['UNF-2', 'UNF-1'])
        with Session(self.engine) as session:
            row = session.get(SeriesSearch, ('unionfansub', 100))
            self.assertEqual(row.owed_seasons, [1])
            row.owed_until = datetime(2026, 1, 1)
            session.add(row)
            session.commit()
        self.assertEqual(await self.feed(), ['KITSUNARR-RSS'])
        await torznab.torznab_endpoint(request)
        self.assertEqual(await self.feed(), ['KITSUNARR-RSS'])

    # ------------------------------------------------------------
    # Temporadas anotadas según lo pedido: la indicada, o la serie entera (-1) si no hay
    # ninguna, como en los episodios de anime por número.
    # ------------------------------------------------------------
    async def test_owed_seasons_follow_the_request(self):
        for params, expected in ((dict(season='2', ep='1'), [2]), (dict(season='1'), [1, 2]), (dict(q='15'), [-1, 1, 2])):
            torznab._owe_to_sonarr(torznab.parse_search(dict(t='tvsearch', tvdbid='100', **params)), 100, ['unionfansub'])
            with Session(self.engine) as session:
                self.assertEqual(session.get(SeriesSearch, ('unionfansub', 100)).owed_seasons, expected, params)

    # ------------------------------------------------------------
    # Solo se buscan las series con novedades que faltan; al terminar quedan anotadas.
    # Un fallo no las anota y no se repite hasta pasada la espera.
    # ------------------------------------------------------------
    async def test_recent_series_are_searched_once(self):
        self.library(1, 2, searched=False)
        self.store(self.ready(1, 1), self.ready(2, 900, series_id=2))
        self.app.state.sonarr_catalog = None
        self.down, tried = True, {}
        await torznab.complete_recent_series(self.app, tried)
        self.assertEqual(await self.feed(), ['KITSUNARR-RSS'])
        self.down, calls = False, self.calls
        await torznab.complete_recent_series(self.app, tried)
        self.assertEqual(self.calls, calls)
        await torznab.complete_recent_series(self.app, {})
        self.assertEqual(await self.feed(), ['UNF-1'])
        calls = self.calls
        await torznab.complete_recent_series(self.app, {})
        self.assertEqual(self.calls, calls)

    # ------------------------------------------------------------
    # Reproduce POST administrativo que espera callbackRSS de Sonarr antes de
    # contestar. Manager real confirma GET con clave enmascarada; no retry/duplicado
    # y no falsa confirmación. Todo transporte/DB sintético y tareas drenadas.
    # ------------------------------------------------------------
    async def test_registration_is_validated_without_the_tracker(self):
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
            feed = await asyncio.wait_for(self.feed(), 2.5)
            self.assertEqual(len(feed), 1)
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
        self.assertEqual(self.calls, 0)
