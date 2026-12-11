"""Reaparición en caché, recomendaciones nuevas y límites del worker Sonarr."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from sqlmodel import SQLModel, Session, select

from api.torznab import torznab
from core.app import background
from core.app.catalog_io import catalog_session, export_catalog
from core.database.connection import create_sqlite_engine
from core.database.models import SystemConfig, TorrentCache, TorrentCandidatePool, Series
from services.arr.sonarr_client import SonarrError
from services.arr.sonarr_contracts import SonarrEpisode
from services.metadata.catalog import SonarrCatalog
from services.metadata.identity import CandidateSet, IdentityCandidate, IdentityAnswer, deterministic_identity
from services.metadata.identity_runner import IdentityRunner
from services.metadata import identity_store as store
from services.metadata.query_identity import seed_query_identity, save_hypotheses, seeded_candidates
from services.metadata.search import SearchContext
from tests.test_identity_flow_m5 import remote_series


class RediscoveryTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # SQLite/FKs y Sonarr simulado aislados; no secretos reales ni red. Registra
    # cleanup antes de configurar filas y cierra engine antes del directorio.
    # ------------------------------------------------------------
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='identity-rediscovery-')
        self.addCleanup(folder.cleanup)
        self.engine = create_sqlite_engine(Path(folder.name) / 'test.db')
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(SystemConfig(api_key='fake', sonarr_url='http://sonarr.test', sonarr_key='fake'))
            session.add(TorrentCache(guid='UNF-1', original_title='Steins;Gate', enriched_title='Steins;Gate', size_bytes=1024))
            session.commit()
        self.remote = AsyncMock()
        self.remote.__aenter__.return_value = self.remote
        self.remote.list_series.return_value = [remote_series(244061, 'Steins;Gate')]
        self.remote.lookup_series.return_value = [remote_series(244061, 'Steins;Gate', local=None)]
        self.remote.get_series_by_tvdb_id.return_value = None
        self.remote.get_series.return_value = remote_series(244061, 'Steins;Gate')
        self.remote.get_episodes.return_value = [SonarrEpisode(sonarr_series_id=7,
            sonarr_episode_id=99, season_number=1, episode_number=1, title='Pilot')]
        # ------------------------------------------------------------
        # Cliente simulado propiedad del contexto de catálogo; no abre sockets.
        # ------------------------------------------------------------
        def factory(*auth):
            return self.remote
        self.catalog = SonarrCatalog(self.engine, client_factory=factory)
        self.runner = IdentityRunner(self.catalog)

    # ------------------------------------------------------------
    # Devuelve una copia desacoplada de la ficha; sesión cerrada, sin
    # red/escritura.
    # ------------------------------------------------------------
    def row(self):
        with Session(self.engine) as session:
            return session.get(TorrentCache, 'UNF-1').model_dump()

    # ------------------------------------------------------------
    # Genera contexto Arr acreditado en configuración de prueba sin maestro;
    # opcionalmente interactivo. No es autorización de identidad del torrent.
    # ------------------------------------------------------------
    def context(self, identifier, title, *, interactive=False):
        token = store.prepare_identity(self.engine, 'UNF-1').connection
        found = CandidateSet((IdentityCandidate(tvdb_id=identifier, title=title),), (), identifier, False, token)
        return SearchContext(tvdb_id=identifier, query_candidates=found, interactive=interactive)

    # ------------------------------------------------------------
    # Reproduce writer Torznab sobre cache hit real: no nuevo raspado, ni SQL
    # abierto durante HTTP. Parcha solo engine del endpoint y conserva la ficha.
    # ------------------------------------------------------------
    def cached_search(self, context):
        result = {'guid': 'UNF-1', 'scraped_from_tracker': False}
        with patch.object(torznab, 'engine', self.engine):
            self.assertEqual(torznab._upsert_and_enrich_torznab_result(
                result, 'unionfansub', 'Union Fansub', 'http://test', 'fake', context), (False, False))
        return result

    # ------------------------------------------------------------
    # GATE no prueba Steins;Gate. Tras rechazo, una búsqueda correcta recupera
    # candidato/revisión en cache hit y el worker real despertado confirma TVDB.
    # Termina task/eventos en finally; no sustituye decisiones por la consulta.
    # ------------------------------------------------------------
    async def test_gate_then_steins_cache_hit_wakes_real_worker(self):
        self.remote.list_series.return_value = [remote_series(295222, 'GATE')]
        self.cached_search(self.context(295222, 'GATE'))
        await self.runner.process()
        self.assertEqual(self.row()['identification_status'], 'blocked')
        old = store.prepare_identity(self.engine, 'UNF-1')
        self.remote.get_series_by_tvdb_id.return_value = remote_series(244061, 'Steins;Gate')
        self.remote.list_series.return_value = [remote_series(295222, 'GATE'), remote_series(244061, 'Steins;Gate')]
        await self.catalog.query_hypothesis(244061)
        self.cached_search(self.context(244061, 'Steins;Gate'))
        self.assertEqual(self.row()['identification_status'], 'pending')
        self.assertIsNone(self.row()['series_id'])
        self.assertFalse(store.commit_identity(self.engine, old, [], None))
        background.configure_worker(self.runner)
        task = asyncio.create_task(background.worker_loop())
        try:
            background.wake_worker('búsqueda Sonarr')
            async with asyncio.timeout(5):
                while self.row()['identification_status'] != 'ready':
                    await asyncio.sleep(.01)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            background.configure_worker(None)
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-1')
            self.assertEqual(session.get(Series, row.series_id).tvdb_id, 244061)
            pool = session.get(TorrentCandidatePool, row.guid)
            self.assertEqual({item['tvdb_id'] for item in pool.candidates if item['query_recommended']}, {244061, 295222})

    # ------------------------------------------------------------
    # Una recomendación descartada no vuelve a abrirse con cada búsqueda; nueva
    # recomendación distinta sí aporta revisión, sin rescatar rechazos ajenos.
    # Rechazos no se exportan y cinco errores de transporte siguen siendo finitos.
    # ------------------------------------------------------------
    async def test_same_recommendation_is_not_an_infinite_retry(self):
        context = self.context(244061, 'Steins;Gate')
        self.cached_search(context)
        await self.runner.process()
        revision = self.row()['identity_input_revision']
        calls = self.remote.lookup_series.await_count
        for _ in range(6):
            self.cached_search(context)
            await self.runner.process()
        self.assertEqual(self.row()['identification_status'], 'blocked')
        self.assertEqual(self.row()['identity_input_revision'], revision)
        self.assertEqual(self.remote.lookup_series.await_count, calls)
        portable = json.loads(export_catalog(self.engine))
        self.assertEqual(portable['data']['torrents'][0]['candidate_hypotheses'], [])
        self.cached_search(self.context(295222, 'GATE'))
        found = seeded_candidates(self.engine, store.prepare_identity(self.engine, 'UNF-1'))
        self.assertEqual([item.tvdb_id for item in found.candidates], [295222])

    # ------------------------------------------------------------
    # Datos anteriores solo conservaban IDs rechazados: una recomendación nueva
    # los rescata una vez sin migrar. UI interactiva, manual y conexión ajena no.
    # ------------------------------------------------------------
    def test_old_rejection_promotion_and_guards(self):
        snapshot = store.prepare_identity(self.engine, 'UNF-1')
        with catalog_session(self.engine, write=True) as session:
            session.add(TorrentCandidatePool(torrent_guid='UNF-1', input_revision=snapshot.revision,
                connection=snapshot.connection.hex(), candidates=[], rejected=[244061]))
            row = session.get(TorrentCache, 'UNF-1')
            row.identification_status = 'blocked'; session.add(row)
        self.cached_search(self.context(244061, 'Steins;Gate', interactive=True))
        self.assertEqual(self.row()['identification_status'], 'blocked')
        self.cached_search(self.context(244061, 'Steins;Gate'))
        self.assertEqual(self.row()['identification_status'], 'pending')
        self.assertTrue(seeded_candidates(self.engine, store.prepare_identity(self.engine, 'UNF-1')).candidates[0].query_recommended)
        with catalog_session(self.engine, write=True) as session:
            row = session.get(TorrentCache, 'UNF-1'); row.identity_source = 'manual'
            row.identification_status = 'not_found'; session.add(row)
        before = self.row()
        self.cached_search(self.context(295222, 'GATE'))
        self.assertEqual(self.row(), before)

    # ------------------------------------------------------------
    # Un null anterior puede tener el ID correcto entre hipótesis sin recomendar;
    # promoverlo aporta evidencia una sola vez y reinicia backoff/contador.
    # No requiere rechazo previo ni nuevo raspado; no vincula por consulta.
    # ------------------------------------------------------------
    async def test_existing_candidate_promotion_after_no_choice(self):
        self.runner.infer = AsyncMock(return_value=IdentityAnswer(tvdb_id=None, translated_title='Steins;Gate'))
        await self.runner.process()
        before = self.row()['identity_input_revision']
        self.cached_search(self.context(244061, 'Steins;Gate'))
        self.assertEqual(self.row()['identity_input_revision'], before + 1)
        self.assertEqual(self.row()['identification_status'], 'pending')
        self.assertEqual(self.row()['identification_attempt_count'], 0)
        self.assertIsNone(self.row()['identification_next_retry_at'])
        await self.runner.process()
        self.cached_search(self.context(244061, 'Steins;Gate'))
        self.assertEqual(self.row()['identification_status'], 'blocked')
        self.assertEqual(self.row()['identity_input_revision'], before + 1)

    # ------------------------------------------------------------
    # Recomendación de otra conexión no puede reactivar/contaminar. Una identidad
    # ya ready conserva vínculo ante otra búsqueda y no vuelve a consultar Sonarr.
    # SQLite temporal, cliente simulado y proyección del writer productivo.
    # ------------------------------------------------------------
    async def test_ready_and_connection_guards(self):
        from dataclasses import replace
        context = self.context(244061, 'Steins;Gate')
        stale = replace(context, query_candidates=replace(context.query_candidates, connection=b'other'))
        before = self.row()
        self.cached_search(stale)
        self.assertEqual(self.row(), before)
        self.remote.get_series_by_tvdb_id.return_value = remote_series(244061, 'Steins;Gate')
        await self.runner.process()
        before = self.row()
        self.cached_search(self.context(295222, 'GATE'))
        await self.runner.process()
        self.assertEqual(self.row()['identification_status'], 'ready')
        self.assertEqual(self.row()['series_id'], before['series_id'])
        self.remote.get_series_by_tvdb_id.assert_awaited_once()

    # ------------------------------------------------------------
    # Otra búsqueda puede invalidar la revisión entre save_hypotheses y su lectura.
    # Simula ese retorno perdido: no AttributeError ni consumo del backoff/red.
    # Ficha sigue pending para el nuevo ciclo; no hay tareas ni sockets externos.
    # ------------------------------------------------------------
    async def test_revision_changed_between_pool_save_and_read(self):
        with patch('services.metadata.query_identity.seeded_candidates', return_value=None):
            result = await self.runner.process()
        self.assertEqual(result['skipped'], 1)
        self.assertEqual(self.row()['identification_status'], 'pending')
        self.assertEqual(self.row()['identification_attempt_count'], 0)
        self.remote.get_series_by_tvdb_id.assert_not_awaited()

    # ------------------------------------------------------------
    # Exito exactamente en quinta selección, nunca sexto; cuatro rechazos reales
    # simulados persisten y la quinta serie se acredita con episodios completos.
    # ------------------------------------------------------------
    async def test_fifth_candidate_can_succeed(self):
        self.remote.list_series.return_value = [remote_series(i, 'Steins;Gate') for i in range(1, 7)]
        self.remote.get_series_by_tvdb_id.side_effect = [None] * 4 + [remote_series(5, 'Steins;Gate')]
        self.remote.get_series.return_value = remote_series(5, 'Steins;Gate')
        # ------------------------------------------------------------
        # Elección IA determinista del siguiente ID no descartado, sin red/cuota.
        # ------------------------------------------------------------
        async def choose(snapshot, found):
            return IdentityAnswer(tvdb_id=found.candidates[0].tvdb_id, translated_title='Steins;Gate')
        self.runner.infer = AsyncMock(side_effect=choose)
        await self.runner.process()
        self.assertEqual(self.runner.infer.await_count, 5)
        self.assertEqual(self.remote.get_series_by_tvdb_id.await_count, 5)
        self.assertEqual(self.row()['identification_status'], 'ready')

    # ------------------------------------------------------------
    # Transporte falla cinco ejecuciones con backoff, conservando candidatos.
    # Acelera solo fechas en SQLite temporal; terminal ya no genera llamadas.
    # ------------------------------------------------------------
    async def test_five_transport_failures_stop(self):
        self.remote.get_series_by_tvdb_id.side_effect = SonarrError('timeout')
        for attempt in range(1, 6):
            await self.runner.process()
            self.assertEqual(self.row()['identification_attempt_count'], attempt)
            self.assertEqual(self.row()['identification_status'], 'blocked' if attempt == 5 else 'transient_error')
            if attempt < 5:
                with catalog_session(self.engine, write=True) as session:
                    row = session.get(TorrentCache, 'UNF-1')
                    row.identification_next_retry_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=1)
                    session.add(row)
        await self.runner.process()
        self.assertEqual(self.remote.get_series_by_tvdb_id.await_count, 5)

    # ------------------------------------------------------------
    # Base y secuela 0 nunca se sustituyen por fuzzy ni aliases abreviados;
    # puntuación/case/S02 no alteran el número propio. No DB/red ni hardcode IDs.
    # ------------------------------------------------------------
    def test_numbered_titles_are_distinct(self):
        base = IdentityCandidate(tvdb_id=1, title='Steins;Gate')
        sequel = IdentityCandidate(tvdb_id=2, title='Steins;Gate 0', aliases=['Steins;Gate'])
        for title in ('Steins:Gate', 'steins gate S02', '[Union Fansub | X] Steins;Gate [1080p]'):
            self.assertEqual(deterministic_identity(title, [base, sequel]), 1)
            self.assertIsNone(deterministic_identity(title, [sequel]))
        for title in ('Steins;Gate 0', 'Steins:Gate0', 'steins gate 0 S01'):
            self.assertEqual(deterministic_identity(title, [base, sequel]), 2)
            self.assertIsNone(deterministic_identity(title, [base]))
        self.assertIsNone(deterministic_identity('Anime 2', [IdentityCandidate(tvdb_id=3, title='Anime 3')]))

    # ------------------------------------------------------------
    # Simula una elección IA de la serie base para una secuela con número.
    # El veto se aplica antes de pedir episodios y deja elegir la identidad correcta.
    # ------------------------------------------------------------
    async def test_ai_numeric_conflict_is_rejected_before_confirmation(self):
        base = remote_series(244061, 'Steins;Gate')
        sequel = remote_series(339268, 'Steins;Gate 0')
        self.remote.list_series.return_value = [base, sequel]
        with catalog_session(self.engine, write=True) as session:
            row = session.get(TorrentCache, 'UNF-1')
            row.original_title = row.enriched_title = 'Steins;Gate 0'
        self.cached_search(self.context(244061, 'Steins;Gate'))
        self.runner.infer = AsyncMock(side_effect=[IdentityAnswer(tvdb_id=244061, translated_title='Steins;Gate'),
            IdentityAnswer(tvdb_id=339268, translated_title='Steins;Gate 0')])
        self.remote.get_series_by_tvdb_id.return_value = sequel
        self.remote.get_series.return_value = sequel
        await self.runner.process()
        self.remote.get_series_by_tvdb_id.assert_awaited_once_with(339268)
        self.assertEqual(self.row()['identification_status'], 'ready')
