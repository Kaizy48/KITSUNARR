"""Restauración y fases obligatorias con SQLite temporal y servicios simulados."""

import asyncio
from datetime import datetime
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from sqlmodel import SQLModel, Session, select

from core.app.catalog_format import encode_catalog, decode_catalog, PortableTorrent
from core.app.catalog_io import import_catalog, export_catalog, _preserve
from core.database.connection import create_sqlite_engine
from core.database.models import AIConfig, SystemConfig, IndexerConfig, TorrentCache, TorrentSeriesCandidate, Series
from services.catalog_import import CatalogImportJobs, preflight
from services.metadata.catalog import CatalogError
from database.test_m2_portability import sample_catalog


class ImportJobsTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # DB real aislada, servicios falsos sin sockets; cierre registrado antes de
    # uso.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory(prefix='kitsunarr-import-')
        self.addCleanup(folder.cleanup)
        self.engine = create_sqlite_engine(Path(folder.name) / 'test.db')
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(SystemConfig(api_key='fake', sonarr_url='http://sonarr.test', sonarr_key='fake'))
            session.add(AIConfig(is_enabled=True, provider='ollama', model_name='fake', base_url='http://ollama.test'))
            session.add(IndexerConfig(identifier='unionfansub', name='Union Fansub'))
            session.commit()
        # ------------------------------------------------------------
        # Simula catálogo que acredita el mismo maestro, conservando datos
        # manuales.
        # ------------------------------------------------------------
        async def preview(guid, config):
            with Session(self.engine) as session:
                master = session.exec(select(Series).where(Series.tvdb_id == 42)).one()
                master.origin = 'sonarr_lookup'; master.in_sonarr_library = False
                master.identity_verified_at = datetime(2026, 9, 27)
                session.add(master); session.commit()
            return {'result': {'tvdb_id': 42}, 'preview': {'parsed_season': 0, 'tvdb_resolution': {'rejection_reason': None}}}
        self.runner = SimpleNamespace(import_review_guids=set(),
            process=AsyncMock(return_value={'processed': 1, 'failed': 0}),
            preview=AsyncMock(side_effect=preview), catalog=SimpleNamespace(resolve=AsyncMock()))
        self.rehydrate = SimpleNamespace(_create_rehydrate_job=AsyncMock(return_value=('test-job', True)),
            _register_rehydrate_task=AsyncMock(), _release_rehydrate_task=AsyncMock(), _finish_rehydrate_job=AsyncMock(),
            _run_rehydrate_job=AsyncMock(), _rehydrate_guid=AsyncMock(return_value='unchanged'), get_rehydrate_job_status=AsyncMock(return_value={
                'job': {'status': 'completed', 'refreshed': 1, 'processed': 1, 'failed': 0, 'partial': 0, 'skipped': 0}}))
        self.jobs = CatalogImportJobs(self.engine, self.runner, self.rehydrate)
        self.addAsyncCleanup(self.jobs.close)

    # Todo campo portable se restaura en DB nueva, incluidas relaciones y S00.
    # Los sellos de autoridad/runtime no son datos portables ni credenciales.
    async def test_complete_snapshot_fields_and_relations(self):
        package = sample_catalog()
        import_catalog(self.engine, encode_catalog(package), merge_newer=True)
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-test')
            source = decode_catalog(encode_catalog(package)).torrents[0]
            for name in PortableTorrent.model_fields:
                if name not in ('tvdb_id', 'identity_source', 'normalization_source', 'candidate_hypotheses'):
                    self.assertEqual(getattr(row, name), getattr(source, name), name)
            self.assertEqual(len(session.exec(select(TorrentSeriesCandidate)).all()), 1)
        restored = decode_catalog(export_catalog(self.engine))
        self.assertEqual(restored.torrents[0].parsed_season, 0)
        self.assertEqual(restored.torrents[0].candidate_hypotheses, source.candidate_hypotheses)
        self.assertEqual(restored.episodes[0].tvdb_episode_id, 4201)

    # Solo raspado estrictamente posterior reemplaza campos portables. Igual,
    # anterior o desconocido conserva destino; telemetría viva nunca se importa.
    async def test_merge_freshness_and_live_client_preservation(self):
        sample = sample_catalog()
        import_catalog(self.engine, encode_catalog(sample))
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-test')
            row.progress = .7
            session.add(row); session.commit()
        for date, expected in [(None, 0), ('2026-09-21T00:00:00Z', 0), ('2026-09-22T00:00:00Z', 0), ('2026-09-23T00:00:00Z', 1)]:
            sample['torrents'][0].update(last_scraped_at=date, original_title='Actualizado')
            result = import_catalog(self.engine, encode_catalog(sample), merge_newer=True)
            self.assertEqual(result['updated_torrents'], expected)
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-test')
            self.assertEqual(row.original_title, 'Actualizado')
            self.assertEqual(row.progress, .7)
            self.assertEqual(row.last_scraped_at, datetime(2026, 9, 23))
            self.assertEqual(len(session.exec(select(TorrentSeriesCandidate)).all()), 1)

    # ------------------------------------------------------------
    # Un fallo de dependencia revierte también sobrescrituras del mismo paquete.
    # ------------------------------------------------------------
    async def test_merge_rollback(self):
        sample = sample_catalog()
        import_catalog(self.engine, encode_catalog(sample))
        before = export_catalog(self.engine)
        sample['torrents'][0].update(last_scraped_at='2026-09-24T00:00:00Z', original_title='No confirmar')
        # ------------------------------------------------------------
        # Falla después de modificar torrent, al preservar temporada dependiente.
        # ------------------------------------------------------------
        def fail_after_torrent(skipped, conflicts, collection, key, reason='existing_preserved'):
            if collection == 'seasons':
                raise RuntimeError('test')
            return _preserve(skipped, conflicts, collection, key, reason)
        with patch('core.app.catalog_io._preserve', side_effect=fail_after_torrent):
            with self.assertRaises(RuntimeError):
                import_catalog(self.engine, encode_catalog(sample), merge_newer=True)
        self.assertEqual(decode_catalog(before).model_dump(), decode_catalog(export_catalog(self.engine)).model_dump())

    # ------------------------------------------------------------
    # Fases ejecutadas en orden; manuales pasan preview y no se sobrescriben.
    # ------------------------------------------------------------
    async def test_mandatory_stages_and_manual_review(self):
        job = await self.jobs.start(encode_catalog(sample_catalog()))
        self.assertEqual(job['status'], 'running')
        await self.jobs.task
        result = await self.jobs.read()
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['manual_reviewed'], 1)
        self.rehydrate._run_rehydrate_job.assert_awaited_once_with('test-job', ['UNF-test'])
        self.runner.preview.assert_awaited_once()
        self.runner.process.assert_not_awaited()
        self.assertFalse(self.runner.import_review_guids)
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-test')
            self.assertEqual(row.identification_status, 'ready')
            self.assertEqual(row.identity_source, 'manual')
            self.assertEqual(row.parsed_season, 0)

    # ------------------------------------------------------------
    # Automáticas exigen inferencia incluso si Sonarr encuentra un exacto.
    # ------------------------------------------------------------
    async def test_automatic_forces_ai(self):
        sample = sample_catalog()
        sample['torrents'][0]['identity_source'] = 'automatic'
        await self.jobs.start(encode_catalog(sample)); await self.jobs.task
        self.runner.process.assert_awaited_once_with(['UNF-test'], force_ai=True)
        self.assertEqual(self.jobs.job['status'], 'completed')

    # ------------------------------------------------------------
    # Una ficha raspada con avisos (parcial, ya reintentada por la rehidratación)
    # cuenta como raspada; una fallida u omitida deja la importación incompleta.
    # ------------------------------------------------------------
    async def test_partial_rehydrate_counts_as_scraped(self):
        self.rehydrate.get_rehydrate_job_status.return_value['job']['partial'] = 1
        await self.jobs.start(encode_catalog(sample_catalog())); await self.jobs.task
        self.assertEqual(self.jobs.job['status'], 'completed')
        self.rehydrate.get_rehydrate_job_status.return_value['job'].update(partial=0, failed=1)
        await self.jobs.start(encode_catalog(sample_catalog())); await self.jobs.task
        self.assertEqual(self.jobs.job['status'], 'incomplete')
        self.assertTrue(self.jobs.job['restored'])

    # ------------------------------------------------------------
    # Un fallo IA conserva restauración y marca proceso incompleto con conteo.
    # ------------------------------------------------------------
    async def test_checker_failure_is_not_success(self):
        self.runner.preview.side_effect = ValueError('no revelar cuerpo remoto')
        await self.jobs.start(encode_catalog(sample_catalog())); await self.jobs.task
        self.rehydrate._rehydrate_guid.assert_awaited_once()
        self.assertEqual(self.jobs.job['status'], 'incomplete')
        self.assertEqual(self.jobs.job['failed'], 1)
        self.assertNotIn('cuerpo remoto', str(await self.jobs.read()))

    # ------------------------------------------------------------
    # Discrepancia manual: la ficha se pide otra vez al tracker y, si su serie y
    # su temporada siguen existiendo en Sonarr, la decisión manual se conserva
    # sin reasignar serie ni temporada.
    # ------------------------------------------------------------
    async def test_manual_disagreement_rescrapes_and_keeps_valid_decision(self):
        self.runner.preview.side_effect = None
        self.runner.preview.return_value = {'result': {'tvdb_id': 43}, 'preview': {
            'parsed_season': 2, 'tvdb_resolution': {'rejection_reason': None}}}
        # ------------------------------------------------------------
        # Simula el refresco de la serie en Sonarr, que la deja verificada.
        # ------------------------------------------------------------
        async def resolve(tvdb_id, **kwargs):
            with Session(self.engine) as session:
                master = session.exec(select(Series).where(Series.tvdb_id == tvdb_id)).one()
                master.origin = 'sonarr_lookup'; master.in_sonarr_library = False
                master.identity_verified_at = datetime(2026, 9, 27)
                session.add(master); session.commit()
        self.runner.catalog.resolve.side_effect = resolve
        await self.jobs.start(encode_catalog(sample_catalog())); await self.jobs.task
        self.assertEqual(self.jobs.job['status'], 'completed')
        self.rehydrate._rehydrate_guid.assert_awaited_once()
        self.runner.catalog.resolve.assert_awaited_once_with(42, force=True, episodes=True)
        self.runner.process.assert_not_awaited()
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-test')
            self.assertEqual((row.identity_source, row.identification_status, row.parsed_season), ('manual', 'ready', 0))
            self.assertEqual(session.get(Series, row.series_id).tvdb_id, 42)

    # ------------------------------------------------------------
    # Discrepancia manual que Sonarr ya no respalda (serie sin verificar): la
    # ficha vuelve a la identificación automática en lugar de quedar bloqueada.
    # ------------------------------------------------------------
    async def test_manual_disagreement_without_sonarr_goes_automatic(self):
        self.runner.preview.side_effect = None
        self.runner.preview.return_value = {'result': {'tvdb_id': 43}, 'preview': {
            'parsed_season': 2, 'tvdb_resolution': {'rejection_reason': None}}}
        await self.jobs.start(encode_catalog(sample_catalog())); await self.jobs.task
        self.assertEqual(self.jobs.job['status'], 'completed')
        self.runner.process.assert_awaited_once_with(['UNF-test'], force_ai=True)
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-test')
            self.assertEqual((row.identity_source, row.normalization_source), ('automatic', 'automatic'))

    # ------------------------------------------------------------
    # Si la ficha no vuelve del tracker, no se toca la decisión manual y la
    # importación queda incompleta.
    # ------------------------------------------------------------
    async def test_manual_disagreement_without_tracker_remains_incomplete(self):
        self.runner.preview.side_effect = None
        self.runner.preview.return_value = {'result': {'tvdb_id': 43}, 'preview': {
            'parsed_season': 2, 'tvdb_resolution': {'rejection_reason': None}}}
        self.rehydrate._rehydrate_guid.return_value = 'failed'
        await self.jobs.start(encode_catalog(sample_catalog())); await self.jobs.task
        self.assertEqual(self.jobs.job['status'], 'incomplete')
        self.runner.process.assert_not_awaited()
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-test')
            self.assertEqual((row.identity_source, row.parsed_season), ('manual', 0))

    # ------------------------------------------------------------
    # Configuración modificada durante preview invalida la acreditación por
    # preview; tras volver a raspar, la decisión manual solo se conserva porque
    # Sonarr la respalda, con una huella tomada después del cambio.
    # ------------------------------------------------------------
    async def test_manual_concurrent_configuration_change(self):
        original = self.runner.preview.side_effect
        # ------------------------------------------------------------
        # Cambia modelo después de consulta para simular edición de
        # administrador.
        # ------------------------------------------------------------
        async def changed(guid, config):
            answer = await original(guid, config)
            with Session(self.engine) as session:
                row = session.get(AIConfig, 1); row.model_name = 'another'
                session.add(row); session.commit()
            return answer
        self.runner.preview.side_effect = changed
        await self.jobs.start(encode_catalog(sample_catalog())); await self.jobs.task
        self.assertEqual(self.runner.preview.await_count, 2)
        self.rehydrate._rehydrate_guid.assert_awaited_once()
        self.assertEqual(self.jobs.job['status'], 'completed')
        with Session(self.engine) as session:
            self.assertEqual(session.get(TorrentCache, 'UNF-test').identity_source, 'manual')

    # ------------------------------------------------------------
    # Un índice de rehydrate ocupado impide confirmar restauración prematura.
    # ------------------------------------------------------------
    async def test_rehydrate_busy_before_restore(self):
        self.rehydrate._create_rehydrate_job.return_value = ('other', False)
        with self.assertRaises(CatalogError):
            await self.jobs.start(encode_catalog(sample_catalog()))
        with Session(self.engine) as session:
            self.assertIsNone(session.get(TorrentCache, 'UNF-test'))

    # Reutiliza el rehydrate REAL y sus transacciones sobre DB temporal. Solo la
    # consulta tracker y el checker son dobles; verifica reserva, frescura y cierre.
    async def test_real_rehydrate_pipeline(self):
        from api.ui import torrents
        fields = {'engine': self.engine, '_rehydrate_jobs_lock': asyncio.Lock(),
                  '_rehydrate_active_job': None, '_rehydrate_last_terminal_job': None,
                  '_rehydrate_active_task': None}
        for name, value in fields.items():
            replacement = patch.object(torrents, name, value)
            replacement.start(); self.addCleanup(replacement.stop)
        sample = sample_catalog()
        sample['torrents'][0]['source_guid'] = '202'
        payload = {'structurally_valid': True, 'scraped_from_tracker': True, 'source_guid': '202',
                   'tracker_title': '名前',
                   'size_bytes': 5209240670, 'scrape_revision': torrents.REHYDRATE_SCRAPE_REVISION,
                   'observed_fields': ['source_guid', 'tracker_title', 'size_bytes'], 'partial': False}
        indexer = SimpleNamespace(rehydrate_torrent=AsyncMock(return_value=payload))
        jobs = CatalogImportJobs(self.engine, self.runner, torrents)
        try:
            with patch.object(torrents.indexer_manager, 'get_indexer', return_value=indexer):
                await jobs.start(encode_catalog(sample)); await jobs.task
            self.assertEqual(jobs.job['status'], 'completed', jobs.job)
            self.assertIsNone(torrents._rehydrate_active_job)
            self.assertIsNone(torrents._rehydrate_active_task)
            with Session(self.engine) as session:
                self.assertGreater(session.get(TorrentCache, 'UNF-test').last_scraped_at, datetime(2026, 9, 22))
        finally:
            await jobs.close()

    # ------------------------------------------------------------
    # La rehidratación real repite una vez la ficha que el tracker no devolvió y,
    # si responde, la cuenta como raspada. DB temporal; tracker simulado.
    # ------------------------------------------------------------
    async def test_rehydrate_retries_failed_ficha(self):
        from api.ui import torrents
        fields = {'engine': self.engine, '_rehydrate_jobs_lock': asyncio.Lock(),
                  '_rehydrate_active_job': None, '_rehydrate_last_terminal_job': None,
                  '_rehydrate_active_task': None}
        for name, value in fields.items():
            replacement = patch.object(torrents, name, value)
            replacement.start(); self.addCleanup(replacement.stop)
        sample = sample_catalog()
        sample['torrents'][0]['source_guid'] = '202'
        payload = {'structurally_valid': True, 'scraped_from_tracker': True, 'source_guid': '202',
                   'tracker_title': '名前', 'size_bytes': 5209240670,
                   'scrape_revision': torrents.REHYDRATE_SCRAPE_REVISION,
                   'observed_fields': ['source_guid', 'tracker_title', 'size_bytes'], 'partial': False}
        indexer = SimpleNamespace(rehydrate_torrent=AsyncMock(side_effect=[None, payload]))
        import_catalog(self.engine, encode_catalog(sample))
        job_id, _ = await torrents._create_rehydrate_job('selected', 'complete', 1)
        with patch.object(torrents.indexer_manager, 'get_indexer', return_value=indexer), \
                patch.object(torrents.asyncio, 'sleep', AsyncMock()):
            await torrents._run_rehydrate_job(job_id, ['UNF-test'])
        job = (await torrents.get_rehydrate_job_status(job_id))['job']
        self.assertEqual((job['status'], job['refreshed'], job['failed']), ('completed', 1, 0))
        self.assertEqual(indexer.rehydrate_torrent.await_count, 2)

    # ------------------------------------------------------------
    # Reenviar mismo archivo activo reengancha; otro no crea job ni duplica I/O.
    # ------------------------------------------------------------
    async def test_active_deduplication_and_cancel_cleanup(self):
        entered, release = asyncio.Event(), asyncio.Event()
        # ------------------------------------------------------------
        # Sonda controlada por test sin sleeps reales ni sockets.
        # ------------------------------------------------------------
        async def wait(*args):
            entered.set(); await release.wait()
        self.rehydrate._run_rehydrate_job.side_effect = wait
        raw = encode_catalog(sample_catalog())
        first = await self.jobs.start(raw)
        await entered.wait()
        second = await self.jobs.start(raw)
        self.assertEqual(first['job_id'], second['job_id'])
        changed = sample_catalog(); changed['torrents'][0]['original_title'] = 'Otro'
        with self.assertRaises(CatalogError):
            await self.jobs.start(encode_catalog(changed))
        await self.jobs.close()
        self.assertEqual(self.jobs.job['status'], 'incomplete')
        self.assertFalse(self.runner.import_review_guids)

    # ------------------------------------------------------------
    # Cancelación antes del primer turno de la task también libera la reserva.
    # ------------------------------------------------------------
    async def test_immediate_shutdown_cleans_reservations(self):
        await self.jobs.start(encode_catalog(sample_catalog()))
        await self.jobs.close()
        self.assertFalse(self.runner.import_review_guids)
        self.assertEqual(self.jobs.job['status'], 'incomplete')

    # IA OFF permite revisión determinista obligatoria sin activar el proveedor.
    # DB temporal y servicios simulados: ninguna inferencia ni red real.
    async def test_preflight_without_ai_uses_deterministic_checker(self):
        with Session(self.engine) as session:
            row = session.get(AIConfig, 1)
            row.is_enabled = False
            session.add(row)
            session.commit()
        sample = sample_catalog()
        sample['torrents'][0]['identity_source'] = 'automatic'
        await self.jobs.start(encode_catalog(sample))
        await self.jobs.task
        self.runner.process.assert_awaited_once_with(['UNF-test'], force_ai=False)
        self.assertEqual(self.jobs.job['status'], 'completed')
        with Session(self.engine) as session:
            self.assertFalse(session.get(AIConfig, 1).is_enabled)
