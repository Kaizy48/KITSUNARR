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
                                        identity_messages, title_prefixes, file_identity_title,
                                        release_coverage_root, title_key)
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


    # ------------------------------------------------------------
    # Aproximación que añade o quita palabras exige dos palabras idénticas en
    # común (barrido 2026-11-28): Ore Monogatari!! y Heike Monogatari no son
    # Monogatari. Un prefijo de fansub ante un nombre largo y las variantes de
    # grafía con el mismo número de palabras se siguen identificando. Puro.
    # ------------------------------------------------------------
    def test_extra_word_does_not_borrow_short_suffix(self):
        monogatari = IdentityCandidate(tvdb_id=102261, title='Monogatari',
                                       aliases=['Bakemonogatari', 'Nisemonogatari', 'Owarimonogatari'])
        for title in ('Ore Monogatari!!', 'Heike Monogatari'):
            self.assertIsNone(progressive_identity(title, [monogatari]).tvdb_id, title)
        bumpkin = IdentityCandidate(tvdb_id=1, title='From Old Country Bumpkin to Master Swordsman',
                                    aliases=['Katainaka no Ossan Kensei ni Naru'])
        self.assertEqual(progressive_identity('GSF Katainaka no Ossan Kensei ni Naru', [bumpkin]).tvdb_id, 1)
        appraiser = IdentityCandidate(tvdb_id=2, title='Even Given the Worthless Appraiser Class',
                                      aliases=['Fuguu Shoku Kanteishi ga Jitsu wa Saikyou Datta'])
        self.assertEqual(progressive_identity('Fuguushoku Kanteishi ga Jitsu wa Saikyou Datta', [appraiser]).tvdb_id, 2)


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
             patch('services.metadata.catalog.logger.debug') as lookup_log, \
             patch('services.metadata.identity_runner.logger.debug') as worker_log:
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


class FileTitleAndCoverageTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Nombre común de vídeos (barrido 0.7.0): grupo, decoraciones y puntos scene
    # se retiran; todos los vídeos deben coincidir y llevar marcador de episodio.
    # Menos de dos vídeos, nombres distintos o material especial dan None. Puro.
    # ------------------------------------------------------------
    def test_file_identity_title(self):
        def paths(*names):
            return [dict(path=name) for name in names]
        self.assertEqual(file_identity_title(paths('[G] 2.5 Jigen no Ririsa - 01v2 [AB12CD34].mkv',
            '[G] 2.5 Jigen no Ririsa - 02 [1080p].mkv', 'Fonts/a.ttf')), '2.5 Jigen no Ririsa')
        self.assertEqual(title_key(file_identity_title(paths('2.5.Dimensional.Seduction.S01E01.1080p.WEB-DL.mkv',
            '2.5.Dimensional.Seduction.S01E02.1080p.WEB-DL.mkv'))), '2 5 dimensional seduction')
        self.assertEqual(file_identity_title(paths('Thundercats 2011 S01E01 Augurios I.mkv',
            'Thundercats 2011 S01E02 Augurios II.mkv')), 'Thundercats 2011')
        for observed in (paths('[G] Anime - 01.mkv'), paths('[G] Anime - 01.mkv', '[G] Other - 02.mkv'),
                         paths('[G] Anime - 01.mkv', '[G] Anime - Movie.mkv'), paths('Anime OVA - 01.mkv', 'Anime OVA - 02.mkv'),
                         paths('a.ass', 'b.ass'), None, {}):
            self.assertIsNone(file_identity_title(observed), observed)

    # ------------------------------------------------------------
    # Sufijos de cobertura sin separador (`86 Eighty-Six Part 2`), con rango `~`
    # (`Black Clover - Arco 01 [001~013]`) y con subtítulo previo (`Dr. Stone:
    # Science Future Part 2`) degradan a la raíz exacta sin atribuir temporada.
    # Un nombre que solo contiene «Part» en medio no es sufijo. Puro.
    # ------------------------------------------------------------
    def test_coverage_suffixes(self):
        self.assertEqual(release_coverage_root('86 Eighty-Six Part 2'), '86 Eighty-Six')
        self.assertEqual(release_coverage_root('Black Clover - Arco 01 [001~013]'), 'Black Clover')
        self.assertIsNone(release_coverage_root('JoJo no Kimyou na Bouken Part 5: Ougon no Kaze'))
        cases = (('86 Eighty-Six Part 2', IdentityCandidate(tvdb_id=1, title='86 EIGHTY-SIX')),
                 ('Black Clover - Arco 01 [001~013]', IdentityCandidate(tvdb_id=2, title='Black Clover')),
                 ('Dr. Stone: Science Future Part 2', IdentityCandidate(tvdb_id=3, title='Dr. STONE')))
        for title, candidate in cases:
            found = progressive_identity(title, [candidate])
            self.assertEqual((found.tvdb_id, found.required_season), (candidate.tvdb_id, None), title)


class FileTitleWorkerTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Ejecuta el worker real sobre una SQLite temporal con Sonarr simulado y la
    # biblioteca dada: título en español sin coincidencia y vídeos en romaji.
    # Devuelve (estado de identidad, TVDB vinculado o None). Sin red real.
    # ------------------------------------------------------------
    async def run_case(self, title, library):
        folder = tempfile.TemporaryDirectory(prefix='file-title-identity-')
        self.addCleanup(folder.cleanup)
        engine = create_sqlite_engine(Path(folder.name) / 'test.db')
        self.addCleanup(engine.dispose)
        SQLModel.metadata.create_all(engine)
        files = json.dumps([dict(path=f'[G] 2.5 Jigen no Ririsa - {n:02d} [ABCDEF12].mkv', size=1) for n in (1, 2)])
        with Session(engine) as session:
            session.add(SystemConfig(api_key='fake', sonarr_url='http://sonarr.test', sonarr_key='fake'))
            session.add(TorrentCache(guid='UNF-16690', original_title=title, enriched_title=title, file_entries_json=files))
            session.commit()
        remote = AsyncMock()
        remote.__aenter__.return_value = remote
        remote.list_series.return_value = library
        remote.get_series_by_tvdb_id.side_effect = lambda tvdb: next(s for s in library if s.series.tvdb_id == tvdb)
        remote.get_series.side_effect = lambda local: next(s for s in library if s.series.sonarr_series_id == local)
        remote.get_episodes.side_effect = lambda local: [SonarrEpisode(sonarr_series_id=local, sonarr_episode_id=local * 10,
            season_number=1, episode_number=1, title='Pilot')]
        runner = IdentityRunner(SonarrCatalog(engine, client_factory=lambda *auth: remote))
        await runner.process()
        with Session(engine) as session:
            row = session.get(TorrentCache, 'UNF-16690')
            return row.identification_status, session.get(Series, row.series_id).tvdb_id if row.series_id else None

    # ------------------------------------------------------------
    # Solo un alias exacto de un único ID acredita la identidad; empate entre dos
    # IDs o ficha de película quedan sin vínculo, con los mismos vídeos.
    # ------------------------------------------------------------
    async def test_exact_file_title_links_single_series(self):
        ririsa = remote_series(428168, '2.5 Dimensional Seduction', aliases=['2.5-jigen no Ririsa'], local=7)
        other = remote_series(1, 'Other Show', local=8)
        self.assertEqual(await self.run_case('2.5 Seducción Dimensional', [ririsa, other]), ('ready', 428168))
        twin = remote_series(2, '2.5 Jigen no Ririsa', local=9)
        self.assertEqual(await self.run_case('2.5 Seducción Dimensional', [ririsa, twin]), ('blocked', None))
        self.assertEqual(await self.run_case('2.5 Seducción Dimensional Movie', [ririsa]), ('blocked', None))
