"""Consulta de las últimas subidas: novedades, reintentos, calendario y alta en la biblioteca."""

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, select

from core.app.encrypt import encrypt_secret
from core.app.indexers.availability import TrackerUnavailable
from core.app.indexers.snapshots import InvalidTrackerSnapshot
from core.app.indexers.unionfansub import UnionFansubIndexer
from core.database.connection import create_sqlite_engine
from core.database.models import IndexerConfig, IndexerFeed, RecentUpload, TorrentCache
from services import recent_uploads as recent
from services.arr.sonarr_client import SonarrError
from services.metadata.catalog import CatalogError


# ------------------------------------------------------------
# Fila de listado mínima como la de _parse_search_rows. Pura.
# ------------------------------------------------------------
def listed(number, pinned=False):
    return dict(guid=f'UNF-{number}', source_guid=str(number), original_title=f'Serie {number}', pinned=pinned)


class RecentPageTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # HTML de listado con una fila por (id, clase, categoría). Puro.
    # ------------------------------------------------------------
    def page(self, *rows, extra=''):
        body = ''.join(f'<tr class="{css}"><td><a href="browse.php?cat={category}"></a></td><td>'
            f'<a href="details.php?id={number}"><b class="name">Serie</b></a></td>{"<td></td>" * 9}</tr>'
            for number, css, category in rows)
        return f'<table class="tlist"><tr><th></th></tr>{body}</table>{extra}'

    # ------------------------------------------------------------
    # Reconoce filas fijadas, descarta otras categorías, detecta la página siguiente
    # y no usa parámetros de orden ni de texto.
    # ------------------------------------------------------------
    async def test_rows_pinned_flag_and_next_page(self):
        indexer = UnionFansubIndexer()
        anime = next(iter(indexer.ANIME_CATEGORIES))
        html = self.page((5, 'gold', anime), (9, '', anime), (8, '', 9999), extra='<a href="browse.php?page=1">2</a>')
        get = AsyncMock(return_value=httpx.Response(200, text=html, request=httpx.Request('GET', 'https://t.test')))
        with patch.object(indexer, '_tracker_get', get), patch.object(indexer, '_is_authenticated_tracker_page', return_value=True):
            rows, has_next = await indexer.recent_page(object(), 'c', 0)
        self.assertEqual([(row['source_guid'], row['pinned']) for row in rows], [('5', True), ('9', False)])
        self.assertTrue(has_next)
        self.assertNotIn('sort', get.await_args.args[1])
        self.assertNotIn('order', get.await_args.args[1])

    # ------------------------------------------------------------
    # Una sesión caducada es un error, nunca un listado vacío.
    # ------------------------------------------------------------
    async def test_login_redirect_is_an_error(self):
        indexer = UnionFansubIndexer()
        with patch.object(indexer, '_tracker_get', AsyncMock(return_value=httpx.Response(302))):
            with self.assertRaises(InvalidTrackerSnapshot):
                await indexer.recent_page(object(), 'c', 0)


class NewRowsTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Manda el id y no la posición: una fijada antigua no es nueva y una ficha que
    # supera la marca lo es aunque no quepa entre las últimas.
    # ------------------------------------------------------------
    def test_new_rows_use_the_highest_id(self):
        known = set(range(100, 125))
        rows = [listed(3, True), listed(126, True), listed(125), *map(listed, range(110, 125))]
        self.assertEqual(set(recent.new_rows(rows, known, 124)), {125, 126})
        burst = [listed(number) for number in range(125, 165)]
        self.assertEqual(len(recent.new_rows(burst, known, 124)), 40)
        self.assertEqual(len(recent.new_rows(burst, set(), None)), recent.RECENT_LIMIT)


class RecentUploadsTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # SQLite temporal, indexador y runner simulados. Sin red, Sonarr ni esperas.
    # ------------------------------------------------------------
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='recent-')
        self.addCleanup(folder.cleanup)
        self.engine = create_sqlite_engine(Path(folder.name) / 'test.db')
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(IndexerConfig(identifier='unionfansub', name='Union Fansub', cookie_string=encrypt_secret('c')))
            session.commit()
        self.pages = [[listed(number) for number in range(130, 105, -1)]]
        self.indexer = SimpleNamespace(recent_page=AsyncMock(side_effect=self.page),
            rehydrate_torrent=AsyncMock(side_effect=self.ficha), _cached_search_result=MagicMock(return_value=None))
        self.enterContext(patch.object(recent.indexer_manager, 'get_indexer', return_value=self.indexer))
        self.enterContext(patch.object(recent, 'BUSY_SECONDS', 0))
        self.runner = SimpleNamespace(recognize=AsyncMock(side_effect=self.recognize))
        self.library = {'Serie 130': 77}
        self.changed = MagicMock()
        self.service = recent.RecentUploads(self.engine, self.runner, changed=self.changed, paused=lambda: False,
            complete=AsyncMock())

    # ------------------------------------------------------------
    # Página simulada e indicador de siguiente.
    # ------------------------------------------------------------
    async def page(self, client, cookie, number):
        return self.pages[number], number + 1 < len(self.pages)

    # ------------------------------------------------------------
    # Ficha válida mínima, con fecha para comprobar su conversión.
    # ------------------------------------------------------------
    async def ficha(self, source_guid, cookie, title, client=None):
        return dict(source_guid=source_guid, original_title=title, size_bytes=4096, extra='no se guarda',
            published_at=datetime(2026, 12, 1, tzinfo=timezone.utc), last_scraped_at=datetime.now(timezone.utc))

    # ------------------------------------------------------------
    # Biblioteca simulada por título exacto.
    # ------------------------------------------------------------
    async def recognize(self, snapshot):
        return self.library.get(snapshot.title)

    # ------------------------------------------------------------
    # Filas de una tabla, con la sesión ya cerrada.
    # ------------------------------------------------------------
    def rows(self, model):
        with Session(self.engine) as session:
            return [row.model_dump() for row in session.exec(select(model)).all()]

    # ------------------------------------------------------------
    # Adelanta la próxima consulta para que la siguiente revisión la ejecute.
    # ------------------------------------------------------------
    def make_due(self):
        with Session(self.engine) as session:
            feed = session.get(IndexerFeed, 'unionfansub')
            feed.next_check_at = datetime(2020, 1, 1)
            session.add(feed)
            session.commit()

    # ------------------------------------------------------------
    # Primera consulta: guarda las 25, da de alta solo la de la biblioteca, programa
    # la siguiente y no repite nada hasta entonces.
    # ------------------------------------------------------------
    async def test_first_poll_stores_latest_and_saves_library_only(self):
        self.assertEqual(await self.service.tick(), recent.TICK_SECONDS)
        uploads = {row['source_id']: row for row in self.rows(RecentUpload)}
        self.assertEqual(len(uploads), 25)
        self.assertEqual([number for number, row in uploads.items() if row['saved']], [130])
        self.assertEqual(uploads[129]['published_at'], datetime(2026, 12, 1))
        self.assertNotIn('extra', uploads[129]['snapshot'])
        self.assertEqual([row['guid'] for row in self.rows(TorrentCache)], ['UNF-130'])
        self.assertTrue(self.changed.called)
        feed = self.rows(IndexerFeed)[0]
        self.assertEqual((feed['highest_id'], feed['interval_hours'], feed['last_error']), (130, 8, None))
        wait = feed['next_check_at'] - feed['checked_at']
        self.assertTrue(timedelta(hours=7, minutes=55) <= wait <= timedelta(hours=8))
        await self.service.tick()
        self.assertEqual(self.indexer.recent_page.await_count, 1)

    # ------------------------------------------------------------
    # Segunda consulta: solo lee la ficha nueva, conserva 25, no recrea una ficha
    # borrada por el usuario y vuelve a comparar las que no eran de la biblioteca.
    # ------------------------------------------------------------
    async def test_second_poll_reads_only_news_and_respects_deletions(self):
        await self.service.tick()
        with Session(self.engine) as session:
            session.delete(session.get(TorrentCache, 'UNF-130'))
            session.commit()
        self.library['Serie 129'] = 78
        self.pages = [[listed(131), *self.pages[0][:-1]]]
        self.indexer.rehydrate_torrent.reset_mock()
        self.make_due()
        await self.service.tick()
        self.assertEqual([call.args[0] for call in self.indexer.rehydrate_torrent.await_args_list], ['131'])
        self.assertEqual([row['guid'] for row in self.rows(TorrentCache)], ['UNF-129'])
        self.assertEqual(sorted(row['source_id'] for row in self.rows(RecentUpload)), list(range(107, 132)))

    # ------------------------------------------------------------
    # Con más novedades que una página sigue leyendo hasta la última conocida, y las
    # fijadas antiguas no cortan la lectura ni se guardan.
    # ------------------------------------------------------------
    async def test_paging_stops_at_the_known_id(self):
        await self.service.tick()
        self.pages = [[listed(3, True), *map(listed, range(170, 146, -1))], [listed(number) for number in range(146, 121, -1)],
                      [listed(number) for number in range(121, 96, -1)]]
        self.indexer.recent_page.reset_mock()
        self.make_due()
        await self.service.tick()
        self.assertEqual(self.indexer.recent_page.await_count, 2)
        self.assertEqual(sorted(row['source_id'] for row in self.rows(RecentUpload)), list(range(146, 171)))
        read = {call.args[0] for call in self.indexer.rehydrate_torrent.await_args_list}
        self.assertTrue({str(number) for number in range(131, 171)} <= read)
        self.assertNotIn('3', read)

    # ------------------------------------------------------------
    # Una ficha que falla se reintenta en otras consultas hasta el máximo.
    # ------------------------------------------------------------
    async def test_failed_reads_are_retried_up_to_a_limit(self):
        self.pages = [[listed(130)]]
        self.indexer.rehydrate_torrent.side_effect = None
        self.indexer.rehydrate_torrent.return_value = None
        for _ in range(recent.MAX_ATTEMPTS + 2):
            await self.service.tick()
            self.make_due()
        self.assertEqual(self.indexer.rehydrate_torrent.await_count, recent.MAX_ATTEMPTS)

    # ------------------------------------------------------------
    # Un tracker caído a mitad conserva lo listado, adelanta la próxima consulta con
    # espera creciente y no cuenta como intento de la ficha.
    # ------------------------------------------------------------
    async def test_tracker_down_keeps_progress_and_backs_off(self):
        self.indexer.rehydrate_torrent.side_effect = TrackerUnavailable('caído')
        for minutes in (15, 30):
            await self.service.tick()
            feed = self.rows(IndexerFeed)[0]
            self.assertEqual((feed['last_error'], feed['checked_at']), ('unavailable', None))
            wait = feed['next_check_at'] - datetime.now(timezone.utc).replace(tzinfo=None)
            self.assertAlmostEqual(wait.total_seconds(), minutes * 60, delta=5)
            self.make_due()
        self.assertEqual({row['attempts'] for row in self.rows(RecentUpload)}, {0})
        self.indexer.rehydrate_torrent.side_effect = self.ficha
        await self.service.tick()
        self.assertEqual(len(self.rows(TorrentCache)), 1)
        self.assertEqual(self.rows(IndexerFeed)[0]['failures'], 0)

    # ------------------------------------------------------------
    # Sin Sonarr se leen todas y quedan por comparar; después no se vuelven a pedir.
    # Un catálogo ocupado se reintenta en la misma consulta.
    # ------------------------------------------------------------
    async def test_sonarr_failure_defers_the_comparison(self):
        self.runner.recognize.side_effect = SonarrError('timeout')
        await self.service.tick()
        self.assertEqual({row['saved'] for row in self.rows(RecentUpload)}, {None})
        self.assertEqual(self.runner.recognize.await_count, 1)
        self.runner.recognize.side_effect = [CatalogError('busy'), 77, *[None] * 24]
        self.make_due()
        await self.service.tick()
        self.assertEqual(self.indexer.rehydrate_torrent.await_count, 25)
        self.assertEqual([row['guid'] for row in self.rows(TorrentCache)], ['UNF-130'])

    # ------------------------------------------------------------
    # Una ficha ya guardada no genera peticiones ni se compara.
    # ------------------------------------------------------------
    async def test_library_copy_is_reused(self):
        self.pages = [[listed(130)]]
        self.indexer._cached_search_result.return_value = dict(original_title='Serie 130', size_bytes=4096)
        await self.service.tick()
        self.indexer.rehydrate_torrent.assert_not_awaited()
        self.runner.recognize.assert_not_awaited()
        self.assertTrue(self.rows(RecentUpload)[0]['saved'])

    # ------------------------------------------------------------
    # En mantenimiento o con el indexador desactivado no hay peticiones; el intervalo
    # solo admite de 4 a 24 horas.
    # ------------------------------------------------------------
    async def test_paused_disabled_and_interval_bounds(self):
        self.service.paused = lambda: True
        await self.service.tick()
        self.service.paused = lambda: False
        with Session(self.engine) as session:
            session.get(IndexerConfig, 'unionfansub').is_enabled = False
            session.commit()
        await self.service.tick()
        self.indexer.recent_page.assert_not_awaited()
        for hours in (3, 25):
            with Session(self.engine) as session, self.assertRaises(IntegrityError):
                session.add(IndexerFeed(identifier='x', interval_hours=hours))
                session.commit()

    # ------------------------------------------------------------
    # La tarea sobrevive a un fallo inesperado y close la cancela.
    # ------------------------------------------------------------
    async def test_task_survives_errors_and_closes(self):
        seen = asyncio.Event()

        # --------------------------------------------------------
        # Primera revisión con fallo interno; la segunda avisa al test.
        # --------------------------------------------------------
        async def tick():
            if self.service.tick.await_count > 1:
                seen.set()
                return 60
            raise RuntimeError
        self.service.tick = AsyncMock(side_effect=tick)
        with patch.object(recent, 'STARTUP_SECONDS', 0), patch.object(recent, 'TICK_SECONDS', 0):
            self.service.start()
            await asyncio.wait_for(seen.wait(), 2)
        await self.service.close()
        self.assertIsNone(self.service.task)


if __name__ == '__main__':
    unittest.main()
