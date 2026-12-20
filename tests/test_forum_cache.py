"""Título original, archivos por torrent y caché persistente de los hilos del foro."""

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
        '<div><strong>Título original: </strong>Obra Original 2nd Season</div>'
        '<table id="filelist"><tr><td>A.mkv</td><td>1 GB</td></tr></table></div></html>')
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
        self.assertEqual(second['files'], {'7': [{'path': 'A.mkv', 'size_bytes': 1024 ** 3}]})


MULTI = ('<div class="post_body">'
         '<a href="https://torrent.unionfansub.com/details.php?id=7">Serie - Parte 1</a>'
         '<a href="https://torrent.unionfansub.com/details.php?id=8">Serie - Parte 2</a>'
         '<table id="filelist" class="multifile"><tr><th colspan="2">Serie - Parte 1</th></tr>'
         '<tr><td>Serie 01.mkv</td><td>1.005,77 MB</td></tr><tr><td>Serie 02.mkv</td><td>700 MB</td></tr>'
         '<tr><th colspan="2">Serie - Parte 2</th></tr><tr><td>Serie&nbsp;03.mkv</td><td>1,50 GB</td></tr></table>'
         '</div><div class="post_body"><table id="filelist"><tr><td>Ajeno.mkv</td><td>1 GB</td></tr></table></div>')


class ForumFileListTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Indexador sin red ni DB; cada prueba aporta su HTML sintético.
    # ------------------------------------------------------------
    def setUp(self):
        self.indexer = UnionFansubIndexer()

    # ------------------------------------------------------------
    # Analiza un HTML sintético con _parse_forum_file_lists y devuelve las rutas
    # por torrent. Auxiliar puro de esta clase.
    # ------------------------------------------------------------
    def paths(self, html):
        lists = self.indexer._parse_forum_file_lists(BeautifulSoup(html, 'lxml'), URL)
        return {key: [item['path'] for item in items] for key, items in lists.items()}

    # ------------------------------------------------------------
    # Cada torrent recibe solo los archivos bajo su cabecera, y las respuestas
    # del hilo no aportan ninguno. Los espacios duros del nombre se normalizan.
    # ------------------------------------------------------------
    def test_files_are_split_by_torrent(self):
        self.assertEqual(self.paths(MULTI), {'7': ['Serie 01.mkv', 'Serie 02.mkv'], '8': ['Serie 03.mkv']})

    # ------------------------------------------------------------
    # Con un solo torrent la tabla es suya aunque no tenga cabecera.
    # ------------------------------------------------------------
    def test_single_torrent_owns_the_table(self):
        html = ('<div class="post_body"><a href="https://torrent.unionfansub.com/details.php?id=7">t</a>'
                '<table id="filelist"><tr><td>A.mkv</td><td>1 GB</td></tr></table></div>')
        self.assertEqual(self.paths(html), {'7': ['A.mkv']})

    # ------------------------------------------------------------
    # Nombres iguales, cabeceras repetidas, cabecera desconocida o ausencia de
    # tabla no asignan archivos a nadie.
    # ------------------------------------------------------------
    def test_ambiguous_groups_are_not_assigned(self):
        self.assertEqual(self.paths(MULTI.replace('Parte 2', 'Parte 1')), {})
        self.assertEqual(self.paths(MULTI.replace('<th colspan="2">Serie - Parte 2', '<th colspan="2">Serie - Parte 1')), {})
        self.assertEqual(self.paths(MULTI.replace('<th colspan="2">Serie - Parte 2', '<th colspan="2">Otra')),
                         {'7': ['Serie 01.mkv', 'Serie 02.mkv']})
        self.assertEqual(self.paths(MULTI.replace('id="filelist"', 'id="otra"')), {})

    # ------------------------------------------------------------
    # La lista del hilo solo vale si su recuento es el que anuncia la ficha y
    # el dato guardado es válido.
    # ------------------------------------------------------------
    def test_forum_files_need_the_announced_count(self):
        listed = [dict(path='A.mkv', size_bytes=1), dict(path='B.mkv', size_bytes=None)]
        self.assertEqual([e.path for e in self.indexer._forum_file_entries(listed, 2)], ['A.mkv', 'B.mkv'])
        for value, expected in ((listed, 3), (listed, None), (None, 2), ([], 0), ([{'path': ''}], 1), (['x'], 1)):
            self.assertIsNone(self.indexer._forum_file_entries(value, expected))

    # ------------------------------------------------------------
    # Separador de miles y decimal en las dos convenciones, sin cambiar la
    # lectura de un separador único.
    # ------------------------------------------------------------
    def test_sizes_with_thousands_separator(self):
        size = self.indexer._parse_size_to_bytes
        self.assertEqual(size('1.005,77 MB'), int(1005.77 * 1024 ** 2))
        self.assertEqual(size('1,005.77 MB'), size('1.005,77 MB'))
        self.assertEqual(size('1.234.567 B'), 1234567)
        self.assertEqual(size('1,50 GB'), int(1.5 * 1024 ** 3))
        self.assertEqual(size('1.50 GB'), size('1,50 GB'))

    # ------------------------------------------------------------
    # Con la lista en el hilo no se pide filelist.php, y la ficha no duplica esa
    # lista en sus metadatos del foro. Si el recuento no cuadra, se pide.
    # ------------------------------------------------------------
    async def test_filelist_is_only_a_fallback(self):
        snapshot = self.indexer._parse_ficha_snapshot(
            (Path(__file__).parent / 'fixtures/unionfansub/details_valid.html').read_text(encoding='utf-8'), '12345')
        ajax = (Path(__file__).parent / 'fixtures/unionfansub/filelist_ajax.html').read_text(encoding='utf-8')

        for count, requests in ((12, 0), (11, 1)):
            files = [dict(path=f'E{number}.mkv', size_bytes=1) for number in range(count)]

            # --------------------------------------------------------
            # Sustituye get_poster: entrega una observación verificada con los
            # archivos de esta vuelta y una portada fija, sin red.
            # --------------------------------------------------------
            async def poster(*args, observation, **kwargs):
                observation.update(version=1, verified=True, url=URL, relations=[], torrent_ids=[12345],
                                   files={'12345': files})
                return 'https://galeria.unionfansub.com/p.jpg'

            response = httpx.Response(200, text=ajax, request=httpx.Request('GET', 'https://torrent.unionfansub.com/filelist.php'))
            with patch.object(self.indexer, 'get_poster', new=poster), \
                    patch.object(self.indexer, '_tracker_get', new=AsyncMock(return_value=response)) as get:
                result = await self.indexer._complete_optional_snapshot_resources(snapshot, 'c', object())
            self.assertEqual(get.await_count, requests)
            self.assertEqual(len(result.file_entries), 12)
            self.assertIn('file_entries', result.observed_fields)
            self.assertNotIn('files', result.tracker_metadata['forum'])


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
