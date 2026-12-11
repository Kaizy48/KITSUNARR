"""Comparación progresiva, confirmación de números finales y trazabilidad."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from sqlmodel import SQLModel, Session, select

from core.database.connection import create_sqlite_engine
from core.database.models import SystemConfig, TorrentCache, Series, TorrentCandidatePool
from services.arr.sonarr_contracts import SonarrSeason, SonarrEpisode
from services.metadata.catalog import SonarrCatalog
from services.metadata.identity import (IdentityCandidate, IdentityAnswer, progressive_identity,
                                        identity_messages, title_prefixes)
from services.metadata.identity_runner import IdentityRunner
from services.metadata import identity_store as store
from services.metadata.query_identity import seed_query_identity
from services.metadata.search import SearchContext
from tests.test_identity_flow_m5 import remote_series


TITLE = 'The Quintessential Quintuplets'


class ProgressiveRulesTests(unittest.TestCase):
    # ------------------------------------------------------------
    # DTO puro sin biblioteca ni conexiones; cada test recibe candidatos nuevos.
    # ------------------------------------------------------------
    def setUp(self):
        self.base = IdentityCandidate(tvdb_id=355966, title=TITLE)

    # ------------------------------------------------------------
    # Número positivo final exige base exacta y temporada a confirmar, sin asignar
    # una temporada por sí mismo. Etiquetas técnicas/de tipo no impiden el match.
    # ------------------------------------------------------------
    def test_quintuplets_two_variants(self):
        for suffix in ('', ' [Serie]', ' [Audio latino]'):
            with self.subTest(suffix=suffix):
                match = progressive_identity(TITLE + ' 2' + suffix, [self.base])
                self.assertEqual((match.tvdb_id, match.required_season), (355966, 2))
                self.assertEqual([step.title for step in match.steps[:-1]], list(title_prefixes(TITLE + ' 2')))
                self.assertEqual(match.steps[1].score, 1)
                self.assertEqual(match.steps[-1].reason, 'seleccion_global')

    # ------------------------------------------------------------
    # Una palabra residual no numérica se elimina después del intento completo;
    # la decisión procede del prefijo exacto, no del orden de resultados Sonarr.
    # ------------------------------------------------------------
    def test_comparison_really_shortens_title(self):
        match = progressive_identity(TITLE + ' EXTRAEDITIONEXTENDED', [self.base])
        self.assertEqual(match.tvdb_id, 355966)
        self.assertIsNone(match.required_season)
        self.assertEqual(len(match.steps), len(title_prefixes(TITLE + ' EXTRAEDITIONEXTENDED')) + 1)

    # ------------------------------------------------------------
    # No se convierte una secuela exacta rechazada en la serie base: el conjunto
    # de referencia completo sigue vetando el downgrade durante los reintentos.
    # ------------------------------------------------------------
    def test_exact_sequel_prevents_base_fallback(self):
        sequel = IdentityCandidate(tvdb_id=999, title=TITLE + ' 2')
        pool = [self.base, sequel]
        self.assertEqual(progressive_identity(TITLE + ' 2', pool).tvdb_id, 999)
        self.assertIsNone(progressive_identity(TITLE + ' 2', [self.base],
                                             reference_candidates=pool).tvdb_id)

    # ------------------------------------------------------------
    # Cero pegado/separado y marcadores película/OVA no equivalen a la base;
    # incluye títulos que conservan un alias abreviado engañoso.
    # ------------------------------------------------------------
    def test_zero_and_movie_are_not_parent_series(self):
        base = IdentityCandidate(tvdb_id=244061, title='Steins;Gate')
        zero = IdentityCandidate(tvdb_id=339268, title='Steins;Gate 0', aliases=['Steins;Gate'])
        for title in ('Steins;Gate 0', 'Steins;Gate0'):
            self.assertIsNone(progressive_identity(title, [base]).tvdb_id)
        self.assertIsNone(progressive_identity('Steins;Gate', [zero]).tvdb_id)
        for suffix in (' Movie', ' OVA', ' Special'):
            self.assertIsNone(progressive_identity(TITLE + suffix, [self.base]).tvdb_id)

    # ------------------------------------------------------------
    # Artículos genéricos, empate y prefijos demasiado cortos no prueban identidad;
    # se conserva la traza de motivos sin resolver por posición del candidato.
    # ------------------------------------------------------------
    def test_generic_prefix_and_tie_fail_closed(self):
        short = IdentityCandidate(tvdb_id=2, title='The')
        self.assertIsNone(progressive_identity(TITLE, [short]).tvdb_id)
        duplicate = IdentityCandidate(tvdb_id=3, title=TITLE)
        result = progressive_identity(TITLE, [self.base, duplicate])
        self.assertIsNone(result.tvdb_id)
        self.assertEqual(result.steps[-1].reason, 'ambiguo')

    # ------------------------------------------------------------
    # Límite finito compartido con lookup: completo hasta una palabra; contratos
    # vacíos/excesivos fallan sin I/O y ninguna variante inventa tokens.
    # ------------------------------------------------------------
    def test_prefix_order_and_bounds(self):
        self.assertEqual(title_prefixes(TITLE + ' 2'),
                         (TITLE + ' 2', TITLE, 'The Quintessential', 'The'))
        self.assertEqual(len(title_prefixes(' '.join(['x'] * 80))), 64)
        for value in ('', '!!!', 'x' * 501):
            with self.assertRaises(ValueError):
                title_prefixes(value)

    # ------------------------------------------------------------
    # Una sola carga IA contiene original, prefijos y candidatos cerrados. Las
    # variantes son evidencia, no múltiples peticiones ni identidades asignadas.
    # ------------------------------------------------------------
    def test_ai_prompt_contains_comparison_variants(self):
        messages = identity_messages(TITLE + ' 2', 'Sinopsis del tracker', [self.base])
        payload = json.loads(messages[1]['content'])
        self.assertEqual(payload['title'], TITLE + ' 2')
        self.assertEqual(payload['comparison_titles'], list(title_prefixes(TITLE + ' 2')))
        self.assertEqual([item['tvdb_id'] for item in payload['candidates']], [355966])


class ProgressiveWorkerTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Worker/catálogo reales, Sonarr simulado y SQLite/FKs temporal. Cleanup
    # registrado antes de SQL; no utiliza datos, credenciales ni sockets reales.
    # ------------------------------------------------------------
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='progressive-identity-')
        self.addCleanup(folder.cleanup)
        self.engine = create_sqlite_engine(Path(folder.name) / 'test.db')
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(SystemConfig(api_key='fake', sonarr_url='http://sonarr.test', sonarr_key='fake'))
            session.add(TorrentCache(guid='UNF-18258', original_title=TITLE + ' 2', enriched_title=TITLE + ' 2'))
            session.commit()
        self.remote = AsyncMock()
        self.remote.__aenter__.return_value = self.remote
        self.series = remote_series(355966, TITLE)
        self.series.seasons.append(SonarrSeason(season_number=2))
        self.remote.list_series.return_value = [self.series]
        self.remote.lookup_series.side_effect = [[], [self.series], [self.series], []]
        self.remote.get_series_by_tvdb_id.return_value = self.series
        self.remote.get_series.return_value = self.series
        self.remote.get_episodes.return_value = [SonarrEpisode(sonarr_series_id=7,
            sonarr_episode_id=99, season_number=2, episode_number=1, title='Pilot')]
        # ------------------------------------------------------------
        # Cliente de prueba cerrado por el catálogo; no posee recursos externos.
        # ------------------------------------------------------------
        def factory(*auth):
            return self.remote
        self.catalog = SonarrCatalog(self.engine, client_factory=factory)
        self.runner = IdentityRunner(self.catalog)

    # ------------------------------------------------------------
    # Snapshot de la ficha con sesión cerrada, sin red ni cambios persistentes.
    # ------------------------------------------------------------
    def row(self):
        with Session(self.engine) as session:
            return session.get(TorrentCache, 'UNF-18258').model_dump()

    # ------------------------------------------------------------
    # Todas las consultas terminan antes de comparar/confirmar. Verifica recorrido,
    # deduplicación, vínculo final, logs de iteraciones y temporada no inferida.
    # ------------------------------------------------------------
    async def test_all_lookups_before_comparison_and_confirmation(self):
        # ------------------------------------------------------------
        # La comparación global empieza tras obtener el índice completo, sin
        # lookup.
        # ------------------------------------------------------------
        def compare(*args, **kwargs):
            self.remote.lookup_series.assert_not_awaited()
            self.remote.list_series.assert_awaited_once()
            return progressive_identity(*args, **kwargs)
        with patch('services.metadata.identity_runner.progressive_identity', side_effect=compare), \
             patch('services.metadata.catalog.logger.info') as lookup_log, \
             patch('services.metadata.identity_runner.logger.info') as worker_log:
            await self.runner.process()
        self.remote.lookup_series.assert_not_awaited()
        self.remote.list_series.assert_awaited_once()
        self.assertEqual(self.row()['identification_status'], 'ready')
        self.assertEqual(self.row()['parsed_season'], -1)
        with Session(self.engine) as session:
            self.assertEqual(session.get(Series, self.row()['series_id']).tvdb_id, 355966)
            self.assertEqual(len(session.get(TorrentCandidatePool, 'UNF-18258').candidates), 1)
        # Ambos módulos usan el logger central; distingue mensajes, no el mock.
        calls = lookup_log.call_args_list + worker_log.call_args_list
        self.assertTrue(any('Consulta de candidatos' in c.args[0] and c.args[1] == 'UNF-18258' for c in calls))
        self.assertTrue(any('Comparación de identidad' in c.args[0] and c.args[1] == 'UNF-18258' for c in calls))

    # ------------------------------------------------------------
    # Si Sonarr carece de S02 no se crea maestro ni vínculo. La ficha queda
    # revisable, sin solicitudes de episodios innecesarias ni temporada inventada.
    # ------------------------------------------------------------
    async def test_missing_season_rejects_without_metadata(self):
        self.series.seasons = [SonarrSeason(season_number=1)]
        await self.runner.process()
        self.assertEqual(self.row()['identification_status'], 'blocked')
        self.remote.get_episodes.assert_not_awaited()
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(Series)).all(), [])

    # ------------------------------------------------------------
    # Cambio remoto durante la confirmación no permite persistir un maestro
    # sin la temporada exigida; lectura inicial y final deben sostenerla.
    # ------------------------------------------------------------
    async def test_season_disappears_during_confirmation(self):
        self.remote.get_series.side_effect = [self.series, remote_series(355966, TITLE)]
        await self.runner.process()
        self.assertEqual(self.row()['identification_status'], 'blocked')
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(Series)).all(), [])

    # ------------------------------------------------------------
    # IA que elige la base respeta la misma condición S02; null permanece null
    # sin fallback heurístico ni una llamada IA por cada prefijo del título.
    # ------------------------------------------------------------
    async def test_ai_selection_and_null(self):
        self.runner.infer = AsyncMock(return_value=IdentityAnswer(tvdb_id=None, translated_title=TITLE))
        await self.runner.process()
        self.assertEqual(self.row()['identification_status'], 'blocked')
        self.remote.get_episodes.assert_not_awaited()
        self.runner.infer.assert_awaited_once()
        self.runner.infer.reset_mock()
        self.runner.infer.return_value = IdentityAnswer(tvdb_id=355966, translated_title=TITLE)
        await self.runner.process(['UNF-18258'])
        self.assertEqual(self.row()['identification_status'], 'ready')
        self.runner.infer.assert_awaited_once()

    # ------------------------------------------------------------
    # Índice de biblioteca se reutiliza por conexión/TTL. El candidato recomendado
    # sobrevive a la selección adicional y no se convierte en vínculo por consulta.
    # ------------------------------------------------------------
    async def test_recommended_candidate_is_preserved_and_lookup_cached(self):
        from services.metadata.identity import CandidateSet, IdentityCandidate
        snapshot = store.prepare_identity(self.engine, 'UNF-18258')
        found = CandidateSet((IdentityCandidate(tvdb_id=355966, title=TITLE),), (), None, False, snapshot.connection)
        with Session(self.engine) as session:
            seed_query_identity(session, session.get(TorrentCache, 'UNF-18258'), SearchContext(tvdb_id=355966, query_candidates=found))
            session.commit()
        await self.runner.process()
        await self.runner.process(['UNF-18258'])
        self.remote.lookup_series.assert_not_awaited()
        self.remote.list_series.assert_awaited_once()
        with Session(self.engine) as session:
            self.assertTrue(session.get(TorrentCandidatePool, 'UNF-18258').candidates[0]['query_recommended'])
