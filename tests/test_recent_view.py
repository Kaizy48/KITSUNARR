"""Últimas subidas en la WebUI: listado, páginas anteriores, vista previa, alta y estado."""

from datetime import datetime
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, select

from api.ui import recent as api
from core.app.encrypt import encrypt_secret
from core.app.indexers.availability import TrackerUnavailable
from core.database.connection import create_sqlite_engine
from core.database.models import IndexerConfig, IndexerFeed, RecentUpload, TorrentCache
from services import recent_uploads as recent
from services.artwork.resolver import read_plan

ROOT = Path(__file__).resolve().parents[1]
POSTER = 'https://galeria.unionfansub.com/img/a.jpg'


# ------------------------------------------------------------
# Ficha leída mínima con portada. Pura.
# ------------------------------------------------------------
def ficha(number):
    return dict(source_guid=str(number), original_title=f'Serie {number}', fansub='Grupo', size_bytes=4096,
                poster_url=POSTER)


# ------------------------------------------------------------
# Fila del listado del tracker. Pura.
# ------------------------------------------------------------
def listed(number):
    return dict(guid=f'UNF-{number}', original_title=f'Serie {number}', fansub='Grupo')


class RecentViewTests(unittest.TestCase):
    # ------------------------------------------------------------
    # SQLite temporal con dos subidas guardadas (30 leída, 29 sin leer), tracker simulado
    # y la API montada sin autenticación. Sin red.
    # ------------------------------------------------------------
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='recent-view-')
        self.addCleanup(folder.cleanup)
        self.engine = create_sqlite_engine(Path(folder.name) / 'test.db')
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(IndexerConfig(identifier='unionfansub', name='Union Fansub', cookie_string=encrypt_secret('c')))
            session.add(IndexerFeed(identifier='unionfansub', checked_at=datetime(2026, 1, 1), last_error='failed'))
            for number, snapshot in ((30, ficha(30)), (29, None)):
                session.add(RecentUpload(identifier='unionfansub', source_id=number, guid=f'UNF-{number}',
                    title=f'Serie {number}', seen_at=datetime(2026, 1, 1), snapshot=snapshot, saved=False))
            session.commit()
        self.indexer = SimpleNamespace(name='Union Fansub', GUID_PREFIX='UNF',
            recent_page=AsyncMock(return_value=([listed(30), listed(20)], True)),
            rehydrate_torrent=AsyncMock(return_value=ficha(20)))
        self.enterContext(patch.object(recent.indexer_manager, 'get_indexer', return_value=self.indexer))
        self.enterContext(patch.object(api, 'engine', self.engine))
        self.wake = self.enterContext(patch.object(api, 'wake_worker'))
        app = FastAPI()
        app.include_router(api.router)
        app.state.recent_uploads = self.service = recent.RecentUploads(self.engine, None, changed=MagicMock(),
            paused=lambda: False, complete=AsyncMock())
        self.client = self.enterContext(TestClient(app))

    # ------------------------------------------------------------
    # Pide una ruta de la API y devuelve su JSON.
    # ------------------------------------------------------------
    def get(self, path=''):
        return self.client.get('/api/ui/recent' + path).json()

    # ------------------------------------------------------------
    # GUID guardados en la biblioteca.
    # ------------------------------------------------------------
    def library(self):
        with Session(self.engine) as session:
            return list(session.exec(select(TorrentCache.guid)).all())

    # ------------------------------------------------------------
    # El listado sale de la base de datos, del más nuevo al más antiguo, con el estado de
    # la consulta, sin peticiones al tracker, sin guardar nada y sin credenciales.
    # ------------------------------------------------------------
    def test_latest_uploads_use_only_the_database(self):
        data = self.get()
        self.assertEqual([(row['guid'], row['in_library'], row.get('unread', False)) for row in data['torrents']],
                         [('UNF-30', False, False), ('UNF-29', False, True)])
        self.assertEqual(data['torrents'][0]['fansub_name'], 'Grupo')
        self.assertEqual((data['feeds'][0]['name'], data['feeds'][0]['error']), ('Union Fansub', 'failed'))
        self.assertFalse({'cookie', 'cookie_string'} & set(data['feeds'][0]))
        self.assertEqual(self.library(), [])
        self.indexer.recent_page.assert_not_awaited()
        self.indexer.rehydrate_torrent.assert_not_awaited()

    # ------------------------------------------------------------
    # Una página anterior cuesta una petición, se reutiliza, no repite las últimas subidas
    # y no añade filas a las que consulta el RSS.
    # ------------------------------------------------------------
    def test_older_page_is_read_once_and_not_stored(self):
        for _ in range(2):
            data = self.get('/page/1')
            self.assertEqual([row['guid'] for row in data['torrents']], ['UNF-20'])
            self.assertTrue(data['more'] and data['torrents'][0]['unread'])
        self.assertEqual(self.indexer.recent_page.await_count, 1)
        with Session(self.engine) as session:
            self.assertEqual(len(session.exec(select(RecentUpload)).all()), 2)
        self.assertEqual(self.client.get('/api/ui/recent/page/0').status_code, 422)

    # ------------------------------------------------------------
    # La vista previa lee el tracker solo si la ficha no se conocía, y una vez; después su
    # tarjeta sale completa. Un GUID ajeno no provoca peticiones.
    # ------------------------------------------------------------
    def test_preview_reads_unknown_uploads_once(self):
        self.assertEqual(self.get('/torrent/UNF-30')['torrent']['original_title'], 'Serie 30')
        self.assertFalse(self.get('/torrent/OTRO-5')['success'])
        self.indexer.rehydrate_torrent.assert_not_awaited()
        for _ in range(2):
            torrent = self.get('/torrent/UNF-20')['torrent']
        self.assertTrue(torrent['artwork_url'].startswith('/api/ui/poster?url=https%3A%2F%2F'))
        self.assertEqual(self.indexer.rehydrate_torrent.await_count, 1)
        self.assertNotIn('unread', self.get('/page/1')['torrents'][0])
        self.assertEqual(self.library(), [])

    # ------------------------------------------------------------
    # Guardar crea la ficha una sola vez, marca la subida y despierta al worker; desde
    # entonces la vista previa remite a la biblioteca. En pausa no guarda.
    # ------------------------------------------------------------
    def test_save_adds_to_the_library(self):
        with patch.object(api, 'is_worker_paused', return_value=True):
            self.assertFalse(self.client.post('/api/ui/recent/torrent/UNF-30/save').json()['success'])
        self.assertEqual(self.library(), [])
        for _ in range(2):
            self.assertTrue(self.client.post('/api/ui/recent/torrent/UNF-30/save').json()['success'])
        self.assertEqual(self.library(), ['UNF-30'])
        self.assertTrue(self.wake.called)
        self.assertEqual(self.get('/torrent/UNF-30'), {'success': True, 'in_library': True})
        self.assertTrue(self.get()['torrents'][0]['in_library'])
        with Session(self.engine) as session:
            self.assertTrue(session.exec(select(RecentUpload).where(RecentUpload.guid == 'UNF-30')).one().saved)

    # ------------------------------------------------------------
    # Un tracker caído da un mensaje claro y se puede reintentar.
    # ------------------------------------------------------------
    def test_tracker_down_is_reported(self):
        self.indexer.recent_page.side_effect = TrackerUnavailable('caído')
        self.assertIn('no responde', self.get('/page/1')['error'])
        self.indexer.recent_page.side_effect = None
        self.assertTrue(self.get('/page/1')['success'])

    # ------------------------------------------------------------
    # Las fichas abiertas en memoria tienen límite y se descarta la más antigua.
    # ------------------------------------------------------------
    def test_viewed_uploads_are_bounded(self):
        with patch.object(recent, 'MAX_VIEWED', 2):
            for number in (1, 2, 3):
                self.get(f'/torrent/UNF-{number}')
        self.assertEqual(list(self.service.viewed), ['UNF-2', 'UNF-3'])

    # ------------------------------------------------------------
    # La portada de una subida que no está en la biblioteca sale de su ficha guardada.
    # ------------------------------------------------------------
    def test_poster_of_a_stored_upload(self):
        self.assertEqual([item.reference for item in read_plan(self.engine, guid='UNF-30').candidates], [POSTER])
        self.assertEqual(read_plan(self.engine, guid='UNF-29').candidates, ())
        self.assertEqual(read_plan(self.engine, guid='UNF-99').candidates, ())

    # ------------------------------------------------------------
    # Un indexador desactivado no aparece ni consulta el tracker.
    # ------------------------------------------------------------
    def test_disabled_indexer(self):
        with Session(self.engine) as session:
            row = session.get(IndexerConfig, 'unionfansub')
            row.is_enabled = False
            session.add(row)
            session.commit()
        data = self.get()
        self.assertEqual((data['feeds'], data['torrents']), ([], []))
        self.assertEqual(self.get('/page/1')['torrents'], [])
        self.indexer.recent_page.assert_not_awaited()


class StaticVersionTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Todo CSS y JS local de las plantillas lleva versión, para que el navegador no use
    # una copia antigua tras actualizar. Solo lectura.
    # ------------------------------------------------------------
    def test_every_local_asset_is_versioned(self):
        for path in sorted((ROOT / 'templates').rglob('*.html')):
            for tag in re.findall(r'<(?:script|link)\b[^>]*\b(?:src|href)="([^"]*(?:\.css|\.js)[^"]*)"', path.read_text('utf-8')):
                if not tag.startswith('http'):
                    with self.subTest(template=path.name, tag=tag):
                        self.assertIn('asset_version(', tag)


class FrontendRoutesTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Toda ruta /api/ui que pide un JS existe en la API; las partes variables valen por
    # cualquier segmento y las que se completan al concatenar no se miran. Solo lectura del
    # código y del esquema de rutas.
    # ------------------------------------------------------------
    def test_every_requested_route_exists(self):
        from api.ui.router import router
        app = FastAPI()
        app.include_router(router)
        known = {re.sub(r'\{[^}]+\}', '*', path) for path in app.openapi()['paths']}
        for path in sorted((ROOT / 'static/js').rglob('*.js')):
            for literal in re.findall(r'fetch\(\s*(`/api/ui/[^`]+|[\'"]/api/ui/[^\'"]+)[`\'"](?!\s*\+)', path.read_text('utf-8')):
                url = re.sub(r'\$\{[^}]*\}', '*', literal[1:]).split('?')[0]
                pattern = re.compile('/'.join('[^/]+' if part == '*' else f'(?:{re.escape(part)}|[*])'
                                              for part in url.split('/')))
                with self.subTest(script=path.name, url=url):
                    self.assertTrue(any(pattern.fullmatch(route) for route in known))


if __name__ == '__main__':
    unittest.main()
