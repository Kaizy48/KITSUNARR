"""Título original del foro como nombre alternativo y caché persistente de hilos."""

from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from bs4 import BeautifulSoup
from sqlmodel import SQLModel

from core.app.indexers import forum_cache
from core.app.indexers.forum import forum_observation
from core.app.indexers.unionfansub import UnionFansubIndexer
from core.database.connection import create_sqlite_engine
from services.metadata.identity import CandidateSet, IdentityCandidate
from services.metadata.identity_store import forum_original_title

POST = ('<html><title>Serie traducida ‹ Foro</title><div class="post_body">'
        '<div class="portada"><img src="https://galeria.unionfansub.com/p.jpg"></div>'
        '<a href="https://torrent.unionfansub.com/details.php?id=7">t</a>'
        '<div><strong>Título original: </strong>Obra Original 2nd Season</div></div></html>')
URL = 'https://foro.unionfansub.com/showthread.php?tid=55'


class ForumOriginalTitleTests(unittest.TestCase):
    # ------------------------------------------------------------
    # El primer post aporta el título original sin la etiqueta y saneado.
    # ------------------------------------------------------------
    def test_observation_reads_original_title(self):
        observed = forum_observation(BeautifulSoup(POST, 'lxml'), URL, '7')
        self.assertEqual(observed['original_title'], 'Obra Original 2nd Season')
        empty = POST.replace('Obra Original 2nd Season', ' - ')
        self.assertNotIn('original_title', forum_observation(BeautifulSoup(empty, 'lxml'), URL, '7'))

    # ------------------------------------------------------------
    # Solo un hilo verificado aporta título original a la identificación.
    # ------------------------------------------------------------
    def test_identity_reads_only_verified_forum(self):
        verified = json.dumps({'forum': {'verified': True, 'original_title': 'Obra Original'}})
        unverified = json.dumps({'forum': {'verified': False, 'original_title': 'Obra Original'}})
        self.assertEqual(forum_original_title(verified), 'Obra Original')
        self.assertIsNone(forum_original_title(unverified))
        self.assertIsNone(forum_original_title('{roto'))
        self.assertIsNone(forum_original_title(None))


class ForumThreadCacheTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # SQLite temporal con el esquema completo; el indexador usa ese engine.
    # ------------------------------------------------------------
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='forum-cache-')
        self.addCleanup(folder.cleanup)
        self.engine = create_sqlite_engine(Path(folder.name) / 'test.db')
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        self.enterContext(patch('core.app.indexers.unionfansub.engine', self.engine))
        self.indexer = UnionFansubIndexer()

    # ------------------------------------------------------------
    # Caducidad y pertenencia: una copia vieja o sin la ficha pedida no sirve.
    # ------------------------------------------------------------
    def test_load_respects_age_and_membership(self):
        forum_cache.store_thread(self.engine, 55, {'verified': True, 'torrent_ids': [7]}, 'p.jpg')
        self.assertEqual(forum_cache.load_thread(self.engine, 55, '7')[1], 'p.jpg')
        self.assertIsNone(forum_cache.load_thread(self.engine, 55, '8'))
        later = datetime.utcnow() + forum_cache.MAX_AGE + timedelta(minutes=1)
        self.assertIsNone(forum_cache.load_thread(self.engine, 55, '7', now=later))
        self.assertIsNone(forum_cache.load_thread(self.engine, 56))
        self.assertEqual(forum_cache.thread_id(URL), 55)
        self.assertIsNone(forum_cache.thread_id('https://foro.unionfansub.com/showthread.php'))

    # ------------------------------------------------------------
    # Dos fichas del mismo hilo: la segunda no vuelve a descargarlo y recibe la
    # misma observación y portada.
    # ------------------------------------------------------------
    async def test_second_request_uses_stored_thread(self):
        response = httpx.Response(200, text=POST, request=httpx.Request('GET', URL))
        get = AsyncMock(return_value=response)
        with patch('core.app.indexers.unionfansub.paced_get', new=get):
            first, second = {}, {}
            poster = await self.indexer.get_poster(URL, 'c', client=object(), source_guid='7', observation=first)
            again = await self.indexer.get_poster(URL, 'c', client=object(), source_guid='7', observation=second)
        self.assertEqual(get.await_count, 1)
        self.assertEqual(poster, again)
        self.assertEqual(first['original_title'], second['original_title'])
        self.assertEqual(second['torrent_ids'], [7])


class AlternateNameIdentityTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # El título original del foro acredita una coincidencia exacta y única aunque
    # el título de la ficha esté traducido; un nombre que encaja con dos series no.
    # ------------------------------------------------------------
    async def test_forum_title_identifies_translated_card(self):
        from services.metadata import identity_runner
        target = IdentityCandidate(tvdb_id=10, title='Obra Original', aliases=['Original Work'])
        other = IdentityCandidate(tvdb_id=11, title='Otra Serie', aliases=[])
        catalog = SimpleNamespace(
            discover_candidates=AsyncMock(return_value=CandidateSet((target, other), (), None, False, b'c')),
            prepare_series=AsyncMock(return_value=SimpleNamespace(item=None)), engine=None)
        runner = identity_runner.IdentityRunner(catalog)
        snapshot = SimpleNamespace(guid='UNF-1')
        found = CandidateSet((), (), None, False, b'c')
        with patch.object(identity_runner, 'candidate_from_sonarr', return_value=target):
            result = await runner._identity_from_name(snapshot, 'Serie traducida', found, (), 'Obra Original 2nd Season', 'foro')
            self.assertEqual(result[0], 10)
            catalog.discover_candidates.assert_awaited_with('Obra Original', guid='UNF-1', excluded_ids=())
            twin = IdentityCandidate(tvdb_id=12, title='Obra Original', aliases=[])
            catalog.discover_candidates.return_value = CandidateSet((target, twin), (), None, False, b'c')
            self.assertIsNone(await runner._identity_from_name(snapshot, 'Serie traducida', found, (), 'Obra Original', 'foro'))
            self.assertIsNone(await runner._identity_from_name(snapshot, 'Película traducida', found, (), None, 'foro'))


if __name__ == '__main__':
    unittest.main()
