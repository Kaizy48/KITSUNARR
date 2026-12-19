"""Alta y edición del indexador: credenciales, intervalo de las últimas subidas y fallos."""

from datetime import datetime, timedelta
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError
from sqlmodel import Session, SQLModel

from api.ui import indexers
from core.app.encrypt import decrypt_secret
from core.database.connection import create_sqlite_engine
from core.database.models import IndexerConfig, IndexerFeed
from services.recent_uploads import JITTER_MINUTES, set_interval


# ------------------------------------------------------------
# Formulario del indexador con los cambios recibidos. Puro.
# ------------------------------------------------------------
def form(**values):
    return indexers.IndexerForm(**dict(dict(identifier='unionfansub', name='Union Fansub', auth_type='cookie'), **values))


class IndexerSettingsTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # SQLite temporal y adaptador simulado. Sin red.
    # ------------------------------------------------------------
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='indexer-')
        self.addCleanup(folder.cleanup)
        self.engine = create_sqlite_engine(Path(folder.name) / 'test.db')
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        self.adapter = SimpleNamespace(login=AsyncMock(return_value='sesion'), test_connection=AsyncMock(return_value=True))
        self.enterContext(patch.object(indexers, 'engine', self.engine))
        self.enterContext(patch.object(indexers.indexer_manager, 'get_indexer', return_value=self.adapter))

    # ------------------------------------------------------------
    # Fila del modelo pedido para el indexador, ya separada de la sesión.
    # ------------------------------------------------------------
    def row(self, model):
        with Session(self.engine) as session:
            row = session.get(model, 'unionfansub')
            return row and SimpleNamespace(**row.model_dump())

    # ------------------------------------------------------------
    # El alta guarda acceso e intervalo; cambiar solo el intervalo conserva el acceso y
    # no hace ninguna petición al tracker.
    # ------------------------------------------------------------
    async def test_add_and_change_only_the_interval(self):
        result = await indexers.save_indexer(form(auth_type='login', username='u', password=' p ', interval_hours=6))
        self.assertEqual(result, {'success': True, 'status': 'ok'})
        self.adapter.login.assert_awaited_once_with('u', ' p ')
        row = self.row(IndexerConfig)
        self.assertEqual((decrypt_secret(row.cookie_string), decrypt_secret(row.password)), ('sesion', ' p '))
        self.adapter.login.reset_mock(), self.adapter.test_connection.reset_mock()
        self.assertTrue((await indexers.save_indexer(form(auth_type='login', interval_hours=12)))['success'])
        self.adapter.login.assert_not_awaited()
        self.adapter.test_connection.assert_not_awaited()
        self.assertEqual((self.row(IndexerConfig), self.row(IndexerFeed).interval_hours), (row, 12))

    # ------------------------------------------------------------
    # Un fallo no guarda nada ni pisa lo que funcionaba, y distingue la caída del tracker.
    # ------------------------------------------------------------
    async def test_failures_change_nothing(self):
        self.assertIn('Falta la cookie', (await indexers.save_indexer(form(interval_hours=5)))['error'])
        self.assertTrue((await indexers.save_indexer(form(cookie_string='buena', interval_hours=8)))['success'])
        before = self.row(IndexerConfig)
        self.assertIn('Faltan', (await indexers.save_indexer(form(auth_type='login')))['error'])
        self.assertIn('Faltan', (await indexers.save_indexer(form(auth_type='login', username='u')))['error'])
        self.adapter.test_connection.return_value = False
        for down, message in ((False, 'inválida'), (True, 'no responde')):
            with patch.object(indexers.availability, 'is_down', return_value=down):
                result = await indexers.save_indexer(form(cookie_string='mala', interval_hours=4))
            self.assertFalse(result['success'])
            self.assertIn(message, result['error'])
        self.assertEqual((self.row(IndexerConfig), self.row(IndexerFeed).interval_hours), (before, 8))

    # ------------------------------------------------------------
    # Una cookie pegada solo con espacios o saltos de línea cuenta como vacía y no
    # llega al tracker; el usuario se recorta y la contraseña se respeta.
    # ------------------------------------------------------------
    async def test_blank_cookie_is_missing(self):
        result = await indexers.save_indexer(form(cookie_string=' \n\t ', interval_hours=8))
        self.assertIn('Falta la cookie', result['error'])
        self.adapter.test_connection.assert_not_awaited()
        self.assertTrue((await indexers.save_indexer(form(auth_type='login', username=' u\n', password=' p ')))['success'])
        self.adapter.login.assert_awaited_once_with('u', ' p ')

    # ------------------------------------------------------------
    # Una cookie que no cabe en una cabecera HTTP falla en local: la prueba de
    # conexión devuelve False sin marcar el tracker como caído.
    # ------------------------------------------------------------
    async def test_invalid_header_is_not_an_outage(self):
        import httpx
        from core.app.indexers import unionfansub
        adapter = unionfansub.UnionFansubIndexer()
        with patch.object(unionfansub, 'paced_get', AsyncMock(side_effect=httpx.LocalProtocolError('cabecera'))), \
                patch.object(unionfansub.availability, 'mark_down') as mark_down:
            self.assertFalse(await adapter.test_connection('a\nb'))
        mark_down.assert_not_called()

    # ------------------------------------------------------------
    # El servidor rechaza intervalos fuera de 4–24 h aunque no vengan del formulario.
    # ------------------------------------------------------------
    def test_interval_bounds(self):
        for hours in (3, 25):
            with self.assertRaises(ValidationError):
                form(interval_hours=hours)

    # ------------------------------------------------------------
    # La próxima consulta se cuenta desde la última correcta y nunca supera el intervalo;
    # cambiarlo repetidamente no la adelanta más, y un reintento pendiente no se toca.
    # ------------------------------------------------------------
    def test_interval_is_counted_from_the_last_check(self):
        checked = datetime(2026, 1, 1)
        with Session(self.engine) as session:
            set_interval(session, 'unionfansub', 8)
            feed = session.get(IndexerFeed, 'unionfansub')
            self.assertIsNone(feed.next_check_at)
            feed.checked_at = checked
            for hours in (4, 24, 4):
                set_interval(session, 'unionfansub', hours, jitter=lambda: 1)
                self.assertEqual(feed.next_check_at, checked + timedelta(hours=hours, minutes=-JITTER_MINUTES))
            feed.failures, feed.next_check_at = 1, checked
            set_interval(session, 'unionfansub', 10)
            self.assertEqual((feed.interval_hours, feed.next_check_at), (10, checked))


if __name__ == '__main__':
    unittest.main()
