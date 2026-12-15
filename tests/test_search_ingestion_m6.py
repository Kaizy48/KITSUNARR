"""Snapshots de búsqueda: propiedad de datos, escritura concurrente y cancelación aisladas."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
import json
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from sqlmodel import SQLModel, Session, select
from core.database.connection import create_sqlite_engine
from core.database.models import TorrentCache, IndexerConfig, SystemConfig
from core.app.catalog_io import catalog_session
from services.metadata.ingestion import upsert_search_snapshot, snapshot_datetime, snapshot_integer
import api.ui.torrents as ui
import api.torznab.torznab as torznab


class SnapshotTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Esquema completo en SQLite temporal; ningún acceso a datos/secretos reales.
    # Cada cleanup devuelve conexiones antes de retirar su directorio.
    # ------------------------------------------------------------
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='m6-snapshot-')
        self.addCleanup(folder.cleanup)
        self.engine = create_sqlite_engine(f'{folder.name}/test.db')
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        self.payload = dict(guid='UNF-1', source_guid='1', original_title='Anime',
            title='Anime [1080p]', tracker_title='Anime', description='Sinopsis',
            size_bytes=5209240670, scraped_from_tracker=True,
            last_scraped_at='2026-09-25T12:00:00Z', scrape_revision=2,
            tracker_seeders=3, tracker_leechers=1, tags='["1080p"]',
            screenshots_json='["https://example.test/a.jpg"]',
            tracker_metadata={'stats': {'files': 12, 'uploader': 'test'}})

    # ------------------------------------------------------------
    # Aplica writer dentro de su transacción real; retorna DTO/flags, no ORM.
    # Propaga errores para comprobar rollback y validaciones del contrato.
    # ------------------------------------------------------------
    def put(self, payload):
        with catalog_session(self.engine, write=True) as session:
            row, created, updated = upsert_search_snapshot(session, payload, 'fake', 'Fake', 'http://test')
            return row.model_dump(), created, updated

    # ------------------------------------------------------------
    # Lee copia desconectada de la fila vigente; sin HTTP ni mutación.
    # ------------------------------------------------------------
    def row(self):
        with Session(self.engine) as session:
            return session.get(TorrentCache, 'UNF-1').model_dump()

    # ------------------------------------------------------------
    # Ambos adaptadores producen el mismo snapshot; solo varía first_seen_at.
    # API key no se guarda en la URL interna ni en campos de la ficha.
    # ------------------------------------------------------------
    def test_both_endpoints_share_snapshot_contract(self):
        with patch.object(torznab, 'engine', self.engine), patch.object(ui, 'engine', self.engine):
            torznab._upsert_and_enrich_torznab_result(deepcopy(self.payload), 'fake', 'Fake', 'http://test', 'private-key')
            first = self.row()
            with Session(self.engine) as session:
                session.delete(session.get(TorrentCache, 'UNF-1'))
                session.commit()
            rendered = ui._persist_interactive_search_results([deepcopy(self.payload)], 'fake', 'Fake', 'http://test')
            second = self.row()
        first.pop('first_seen_at'); second.pop('first_seen_at')
        self.assertEqual(first, second)
        self.assertNotIn('private-key', str(second))
        self.assertNotIn('download_url', rendered[0])

    # Una columna TVDB legacy no demuestra confirmación en la biblioteca Sonarr.
    # El primer feed sigue siendo tracker enriquecido y no anuncia ese ID viejo.
    def test_legacy_identity_is_not_published_without_confirmation(self):
        self.put(self.payload)
        with Session(self.engine) as session:
            session.flush()
            row = session.get(TorrentCache, 'UNF-1')
            row.tvdb_id = '999'
            row.ai_translated_title = 'Otra serie'
            row.ai_status = 'Listo'
            session.add(row); session.commit()
        cached = dict(self.payload, scraped_from_tracker=False)
        with patch.object(torznab, 'engine', self.engine):
            torznab._upsert_and_enrich_torznab_result(cached, 'fake', 'Fake', 'http://test', '')
        self.assertIsNone(cached['tvdb_id'])
        self.assertEqual(cached['title'], 'Anime [1080p]')

    # ------------------------------------------------------------
    # None/ausencia conserva observaciones; cero y lista vacía sí actualizan.
    # Metadatos fusionan claves sin perder los datos no recibidos en el parcial.
    # ------------------------------------------------------------
    def test_partial_snapshot_preserves_omissions(self):
        self.put(self.payload)
        row, _, updated = self.put(dict(guid='UNF-1', tracker_seeders=0,
            screenshots_json='[]', description=None, tracker_metadata={'stats': {'files': 0}}))
        self.assertTrue(updated)
        self.assertEqual(row['description'], 'Sinopsis')
        self.assertEqual(row['size_bytes'], 5209240670)
        self.assertEqual(row['tracker_seeders'], 0)
        self.assertEqual(row['screenshots_json'], '[]')
        self.assertEqual(json.loads(row['tracker_metadata_json'])['stats'], {'files': 0, 'uploader': 'test'})

    # ------------------------------------------------------------
    # Cambios de contenido invalidan una sola revisión automática, no timestamp
    # ni swarm. El mismo snapshot repetido no crea trabajo de IA adicional.
    # ------------------------------------------------------------
    def test_content_invalidates_only_once(self):
        before, _, _ = self.put(self.payload)
        payload = dict(self.payload, description='Nueva sinopsis')
        changed, _, _ = self.put(payload)
        self.assertEqual(changed['identity_input_revision'], before['identity_input_revision'] + 1)
        repeated, _, updated = self.put(payload)
        self.assertFalse(updated)
        self.assertEqual(repeated['identity_input_revision'], changed['identity_input_revision'])
        latest, _, _ = self.put(dict(payload, tracker_seeders=4, last_scraped_at='2026-09-25T13:00:00Z'))
        self.assertEqual(latest['identity_input_revision'], changed['identity_input_revision'])

    # ------------------------------------------------------------
    # Tracker no es propietario de overrides, decisiones manuales, hash ni qB.
    # El escritor solo actualiza el contenido observado e invalida lo automático.
    # ------------------------------------------------------------
    def test_manual_decisions_and_telemetry_survive(self):
        self.put(self.payload)
        owned = dict(identity_source='manual', identification_status='not_found',
            normalization_source='manual', normalization_status='ready', normalized_title='Mi título',
            description_override='Mi sinopsis', tags_override='[]', info_hash='a' * 40,
            exists_in_client=True, progress=42.0, parsed_season=0, rename_mapping='{}')
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-1')
            for key, value in owned.items():
                setattr(row, key, value)
            session.add(row); session.commit()
        row, _, _ = self.put(dict(self.payload, original_title='Otro original', **{key: None for key in owned}))
        for key, value in owned.items():
            self.assertEqual(row[key], value, key)

    # ------------------------------------------------------------
    # Una respuesta cacheada anterior no revierte edición/rehydrate concurrente.
    # Si la fila fue borrada, no resucita a partir de esa respuesta antigua.
    # ------------------------------------------------------------
    def test_cache_hit_uses_current_row_and_never_resurrects(self):
        self.put(self.payload)
        self.put(dict(self.payload, description='', last_scraped_at='2026-09-25T13:00:00Z'))
        stale = dict(self.payload, scraped_from_tracker=False)
        with patch.object(torznab, 'engine', self.engine):
            self.assertEqual(torznab._upsert_and_enrich_torznab_result(stale, 'fake', 'Fake', 'http://test', ''), (False, False))
        self.assertEqual(stale['description'], '')
        with Session(self.engine) as session:
            session.delete(session.get(TorrentCache, 'UNF-1')); session.commit()
        with self.assertRaises(ValueError):
            self.put(dict(self.payload, scraped_from_tracker=False))

    # ------------------------------------------------------------
    # Remoto fuera de orden no retrocede frescura/contenido. La revisión de
    # parser es monótona incluso si un snapshot fresco lleva revisión inferior.
    # ------------------------------------------------------------
    def test_older_remote_is_ignored_and_revision_never_decreases(self):
        self.put(self.payload)
        row, _, updated = self.put(dict(self.payload, description='Vieja', last_scraped_at='2026-09-24T00:00:00Z'))
        self.assertFalse(updated)
        self.assertEqual(row['description'], 'Sinopsis')
        row, _, _ = self.put(dict(self.payload, scrape_revision=1, last_scraped_at='2026-09-26T00:00:00Z'))
        self.assertEqual(row['scrape_revision'], 2)

    # ------------------------------------------------------------
    # Fuente contradictoria aborta el lote UI completo, no deja escrituras
    # parciales anteriores al error ni conexiones retenidas.
    # ------------------------------------------------------------
    def test_source_mismatch_rolls_back_batch(self):
        self.put(self.payload)
        with patch.object(ui, 'engine', self.engine), self.assertRaises(ValueError):
            ui._persist_interactive_search_results([
                dict(self.payload, guid='UNF-2', source_guid='2'),
                dict(self.payload, source_guid='another')], 'fake', 'Fake', 'http://test')
        with Session(self.engine) as session:
            self.assertIsNone(session.get(TorrentCache, 'UNF-2'))
        self.assertEqual(self.engine.pool.checkedout(), 0)

    # ------------------------------------------------------------
    # Dos endpoints compiten por el mismo GUID real: BEGIN IMMEDIATE serializa
    # lectura/escritura, mantiene una sola fila y devuelve ambas conexiones.
    # ------------------------------------------------------------
    def test_simultaneous_ui_and_torznab_insert(self):
        with patch.object(ui, 'engine', self.engine), patch.object(torznab, 'engine', self.engine), ThreadPoolExecutor(2) as executor:
            first = executor.submit(ui._persist_interactive_search_results, [deepcopy(self.payload)], 'fake', 'Fake', 'http://test')
            second = executor.submit(torznab._upsert_and_enrich_torznab_result, deepcopy(self.payload), 'fake', 'Fake', 'http://test', '')
            first.result(timeout=5); second.result(timeout=5)
        with Session(self.engine) as session:
            self.assertEqual(len(session.exec(select(TorrentCache)).all()), 1)
        self.assertEqual(self.engine.pool.checkedout(), 0)

    # ------------------------------------------------------------
    # Fechas convergen a UTC; valores numéricos inválidos no se truncan ni
    # reemplazan tamaño válido por centinela 1 B. Ningún I/O remoto.
    # ------------------------------------------------------------
    def test_strict_values_and_dates(self):
        for value in (True, 1.9, -1, 2**63, '１２', '1.5'):
            self.assertIsNone(snapshot_integer(value))
        self.assertEqual(snapshot_integer('0'), 0)
        self.assertEqual(snapshot_datetime('Fri, 25 Sep 2026 14:00:00 +0200'), datetime(2026, 9, 25, 12))
        self.assertIsNone(snapshot_datetime('invalid'))
        self.put(self.payload)
        row, _, _ = self.put(dict(guid='UNF-1', size_bytes=1, tracker_seeders=True))
        self.assertEqual(row['size_bytes'], 5209240670)
        self.assertEqual(row['tracker_seeders'], 3)

    # ------------------------------------------------------------
    # Observación explícita false elimina freeleech previo; ausencia no inventa
    # cambios. El vencimiento se normaliza en el mismo contrato UTC.
    # ------------------------------------------------------------
    def test_freeleech_observation(self):
        self.put(dict(self.payload, freeleech_present=True, freeleech_until='2026-09-30T00:00:00Z'))
        row, _, _ = self.put(dict(guid='UNF-1'))
        self.assertTrue(row['tracker_freeleech'])
        row, _, _ = self.put(dict(guid='UNF-1', freeleech_present=False))
        self.assertFalse(row['tracker_freeleech'])
        self.assertIsNone(row['freeleech_until'])


class CancellationTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Cancela cada endpoint durante SQLite ya iniciado. No red; el thread debe
    # terminar y su commit despertar worker antes de propagar CancelledError.
    # ------------------------------------------------------------
    async def test_cancelled_search_drains_writer_and_wakes_worker(self):
        for module, writer_name in ((ui, '_persist_interactive_search_results'), (torznab, '_upsert_and_enrich_torznab_result')):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory(prefix='m6-cancel-') as folder:
                engine = create_sqlite_engine(f'{folder}/test.db')
                try:
                    SQLModel.metadata.create_all(engine)
                    with Session(engine) as session:
                        session.add(IndexerConfig(identifier='fake', name='Fake'))
                        session.add(SystemConfig(api_key='test'))
                        session.commit()
                    started, release = threading.Event(), threading.Event()
                    original = getattr(module, writer_name)
                    # --------------------------------------------------------
                    # Barrera controlada: mantiene el writer en thread hasta
                    # cancelar caller; timeout evita bloqueo si falla el test.
                    # --------------------------------------------------------
                    def delayed(*args, **kwargs):
                        started.set()
                        if not release.wait(5):
                            raise TimeoutError('Barrera de prueba no liberada')
                        return original(*args, **kwargs)
                    remote = AsyncMock(return_value=[dict(guid='UNF-1', title='Anime', size_bytes=4096, scraped_from_tracker=True)])
                    with patch.object(module, 'engine', engine), patch.object(module, writer_name, delayed), patch.object(module, 'wake_worker') as wake, patch.object(module.indexer_manager, 'get_indexer', return_value=SimpleNamespace(search=remote)):
                        request = SimpleNamespace(query_params={'q': 'Anime', 't': 'search'}, base_url='http://test/')
                        task = asyncio.create_task(ui.interactive_ui_search('Anime', request) if module is ui else torznab.torznab_endpoint(request))
                        try:
                            self.assertTrue(await asyncio.to_thread(started.wait, 3))
                            task.cancel()
                            await asyncio.sleep(0)
                            self.assertFalse(task.done())
                        finally:
                            release.set()
                            with self.assertRaises(asyncio.CancelledError):
                                await task
                        wake.assert_called()
                    with Session(engine) as session:
                        self.assertIsNotNone(session.get(TorrentCache, 'UNF-1'))
                    self.assertEqual(engine.pool.checkedout(), 0)
                finally:
                    engine.dispose()
