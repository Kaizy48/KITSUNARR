"""Biblioteca exclusiva, cinco adicionales+recomendados y decisión global."""

import asyncio
from datetime import date
import unittest

from sqlmodel import Session, select

from core.app.catalog_io import catalog_session
from core.database.models import TorrentCache, TorrentCandidatePool, SystemConfig, Series
from services.arr.sonarr_client import SonarrError
from services.metadata.catalog import CatalogError
from services.metadata.identity import IdentityCandidate, IdentityAnswer, CandidateSet, progressive_identity, rank_variants
from services.metadata.query_identity import seed_query_identity, seeded_candidates, save_hypotheses
from services.metadata.search import SearchContext
from services.metadata import identity_store as store
from tests import test_identity_flow_m5 as fixtures


class GlobalComparisonTests(unittest.TestCase):
    # ------------------------------------------------------------
    # El primer match completo suficiente no gana si un prefijo conserva mayor
    # evidencia ponderada. Orden de candidatos y recomendación no alteran elección.
    # Regresión pura sin DB, IA ni red; verifica que se evaluaron todas las variantes.
    # ------------------------------------------------------------
    def test_later_variant_can_win_globally(self):
        title = 'The Quintessential Quintuplets 2'
        early = IdentityCandidate(tvdb_id=1, title='The Quintessentual Qintaplats 2', query_recommended=True)
        better = IdentityCandidate(tvdb_id=2, title='The Quintessential Quintuplets')
        for candidates in ([early, better], [better, early]):
            result = progressive_identity(title, candidates)
            self.assertEqual(result.tvdb_id, 2)
            self.assertEqual(result.required_season, 2)
            self.assertEqual(result.steps[0].candidate_id, 1)
            self.assertEqual(result.steps[-1].reason, 'seleccion_global')
            self.assertGreater(len(result.steps), 3)

    # ------------------------------------------------------------
    # Un recorte genérico exacto no vence un título completo más significativo.
    # Comprueba penalización por cobertura, con puntuaciones y ranking explícitos.
    # ------------------------------------------------------------
    def test_short_exact_does_not_outrank_strong_full_title(self):
        title = 'Alpha Beta Gamma Longedition'
        full = IdentityCandidate(tvdb_id=1, title='Alpha Beta Gamma Longeditiom')
        short = IdentityCandidate(tvdb_id=2, title='Alpha Beta Gamma')
        ranked, _ = rank_variants(title, [short, full])
        self.assertEqual(ranked[0].candidate.tvdb_id, 1)
        self.assertGreater(ranked[0].quality, ranked[1].quality)

    # ------------------------------------------------------------
    # Un nombre repetido al principio y al final del título no penaliza la
    # comparación; una repetición en medio del título no se recorta.
    # ------------------------------------------------------------
    def test_repeated_lead_name_is_ignored(self):
        series = IdentityCandidate(tvdb_id=1, title='Della Alpha Beta')
        self.assertEqual(progressive_identity('Alpha Beta Della Alpha Beta', [series]).tvdb_id, 1)
        middle = IdentityCandidate(tvdb_id=2, title='Gamma Delta Epsilon 2')
        self.assertEqual(progressive_identity('Gamma Delta Epsilon 2: Gamma Delta Zeta', [middle]).tvdb_id, 2)

    # ------------------------------------------------------------
    # Aliases del mismo TVDB se agrupan y no empatan entre sí; dos identidades
    # con igual evidencia sí quedan ambiguas aunque una sea recomendada.
    # ------------------------------------------------------------
    def test_aliases_tie_only_between_distinct_identities(self):
        one = IdentityCandidate(tvdb_id=1, title='Anime Title', aliases=['Anime Title', 'ANIME TITLE'])
        self.assertEqual(progressive_identity('Anime Title', [one]).tvdb_id, 1)
        other = IdentityCandidate(tvdb_id=2, title='Anime Title', query_recommended=True)
        self.assertIsNone(progressive_identity('Anime Title', [one, other]).tvdb_id)

    # ------------------------------------------------------------
    # Un nombre compartido sin año selecciona la original aunque se recomiende
    # la otra edición. Un año explícito elige esa edición. Un catálogo con un
    # único nombre elegible permite identificarlo, preservando las cifras reales.
    # ------------------------------------------------------------
    def test_shared_title_prefers_original_without_year(self):
        original = IdentityCandidate(tvdb_id=70355, title='ThunderCats', year=1985)
        matches = (
            ('ThunderCats', 70355),
            ('[Union Fansub | Group 2011] ThunderCats [1080p] S2011', 70355),
            ('ThunderCats 2011', 241431),
            ('ThunderCats (2011)', 241431),
            ('ThunderCats de 2011', 241431),
        )
        for official_title in ('ThunderCats (2011)', 'ThunderCats 2011'):
            remake = IdentityCandidate(tvdb_id=241431, title=official_title,
                aliases=['ThunderCats', 'ThunderCats 20110'], year=2011, query_recommended=True)
            for title, expected in matches:
                with self.subTest(title=title, official_title=official_title):
                    self.assertEqual(progressive_identity(title, [original, remake]).tvdb_id, expected)
            for title in ('ThunderCats', 'ThunderCats: Subtítulo'):
                with self.subTest(title=title, official_title=official_title):
                    self.assertEqual(progressive_identity(title, [remake]).tvdb_id, 241431)
                    self.assertIsNone(progressive_identity(title, [remake],
                        reference_candidates=[original, remake]).tvdb_id)
            self.assertIsNone(progressive_identity('ThunderCats 20110', [remake]).tvdb_id)

    # ------------------------------------------------------------
    # Recupera la identidad a partir del alias alternativo de Sonarr aunque
    # el tracker omita el año del nombre canónico. Un año que contradiga el
    # estreno y una cifra propia del nombre siguen descartando al candidato.
    # ------------------------------------------------------------
    def test_distinct_alias_can_identify_a_series_without_its_canonical_year(self):
        alias = 'Yamada-kun to 7-nin no Majo'
        canonical = 'Yamada-kun and the Seven Witches'
        series = IdentityCandidate(tvdb_id=289744, title=f'{canonical} (2015)',
                                   aliases=[alias, canonical], year=2015)
        for title in (alias, canonical, f'{canonical} [Serie]', f'{alias} (TV)', f'{alias} (2015)', f'{alias} 2015'):
            with self.subTest(title=title):
                self.assertEqual(progressive_identity(title, [series]).tvdb_id, 289744)
        for title in (f'{alias} (2013)', f'{alias} 2013'):
            with self.subTest(title=title):
                self.assertIsNone(progressive_identity(title, [series]).tvdb_id)
        numbered = series.model_copy(update={'title': f'{canonical} 2 (2015)'})
        self.assertIsNone(progressive_identity(alias, [numbered]).tvdb_id)

    # ------------------------------------------------------------
    # Prueba nombres canónicos que llegan fechados sin aliases y dos ediciones
    # fechadas. El año se utiliza para distinguirlas sin inventar temporadas.
    # ------------------------------------------------------------
    def test_yearless_canonical_names_and_dated_homonyms(self):
        original = IdentityCandidate(tvdb_id=1, title='Miniserie (1987)', year=1987)
        newer = IdentityCandidate(tvdb_id=2, title='Miniserie (2022)', year=2022)
        self.assertEqual(progressive_identity('Miniserie', [newer]).tvdb_id, 2)
        self.assertEqual(progressive_identity('Miniserie', [newer, original]).tvdb_id, 1)
        self.assertEqual(progressive_identity('Miniserie 2022', [original, newer]).tvdb_id, 2)
        self.assertIsNone(progressive_identity('Miniserie (1996)', [original, newer]).tvdb_id)

    # ------------------------------------------------------------
    # Los sufijos etiquetados de parte y arco permiten identificar solo una
    # raíz exacta. Una obra distinta con el título completo tiene prioridad.
    # ------------------------------------------------------------
    def test_coverage_suffix_identifies_series_without_inventing_season(self):
        base = IdentityCandidate(tvdb_id=1, title='Bosque de Cristal')
        titles = ('Bosque de Cristal - Arco 02 [014-027]', 'Bosque de Cristal Temporada 3 - Parte 2',
                  'Bosque de Cristal: Parte 2')
        for title in titles:
            with self.subTest(title=title):
                match = progressive_identity(title, [base])
                self.assertEqual((match.tvdb_id, match.required_season), (1, None))
        split_title = 'Bosque de Cristal - Parte 2'
        separate = IdentityCandidate(tvdb_id=2, title=split_title)
        self.assertEqual(progressive_identity(split_title, [base, separate]).tvdb_id, 2)
        self.assertIsNone(progressive_identity('Bosque de Cristal 2', [
            IdentityCandidate(tvdb_id=2, title='Bosque de Cristal 3')]).tvdb_id)

    # ------------------------------------------------------------
    # La etiqueta «The Animation» no compensa nombres distintos. Un alias
    # completo realmente acreditado mantiene la coincidencia exacta.
    # ------------------------------------------------------------
    def test_generic_animation_suffix_does_not_prove_identity(self):
        other = IdentityCandidate(tvdb_id=1, title='Kurokami The Animation')
        self.assertIsNone(progressive_identity('Aria the Animation', [other]).tvdb_id)
        real = IdentityCandidate(tvdb_id=2, title='Aria', aliases=['Aria the Animation'])
        self.assertEqual(progressive_identity('Aria the Animation', [other, real]).tvdb_id, 2)

    # ------------------------------------------------------------
    # Números, películas y especiales conservan vetos en comparación global.
    # Quintuplets2 solo propone temporada a contrastar; cero no se elimina.
    # ------------------------------------------------------------
    def test_numbered_sequels_and_positive_season_guard(self):
        base = IdentityCandidate(tvdb_id=244061, title='Steins;Gate', query_recommended=True)
        zero = IdentityCandidate(tvdb_id=339268, title='Steins;Gate 0', aliases=['Steins;Gate'])
        self.assertEqual(progressive_identity('Steins;Gate0', [base, zero]).tvdb_id, 339268)
        self.assertEqual(progressive_identity('Steins;Gate', [base, zero]).tvdb_id, 244061)
        self.assertIsNone(progressive_identity('Steins;Gate 0', [base]).tvdb_id)
        quint = IdentityCandidate(tvdb_id=355966, title='The Quintessential Quintuplets')
        selected = progressive_identity('The Quintessential Quintuplets 2', [quint])
        self.assertEqual((selected.tvdb_id, selected.required_season), (355966, 2))
        self.assertIsNone(progressive_identity('The Quintessential Quintuplets Movie', [quint]).tvdb_id)


class LibraryCandidateTests(unittest.IsolatedAsyncioTestCase):
    # Reutiliza solo fixture SQLite/cliente cerrado y lector; no hereda otros tests.
    asyncSetUp = fixtures.IdentityFlowTests.asyncSetUp
    row = fixtures.IdentityFlowTests.row

    # Homónimos con orden y recomendación contrarios. Solo el año acreditado
    # permite confirmar, sin una ficha maestra para el candidato descartado.
    async def test_thundercats_explicit_year_overrides_wrong_alias_and_recommendation(self):
        old = fixtures.remote_series(70355, 'ThunderCats', ['ThunderCats de 2011'], local=8)
        correct = fixtures.remote_series(241431, 'ThunderCats', local=7)
        old.series.first_aired = date(1985, 1, 23)
        correct.series.first_aired = date(2011, 7, 29)
        self.remote.list_series.return_value = [old, correct]
        self.remote.get_series_by_tvdb_id.return_value = correct
        self.remote.get_series.return_value = correct
        hypothesis = await self.catalog.query_hypothesis(70355)
        with catalog_session(self.engine, write=True) as session:
            torrent = session.get(TorrentCache, 'a')
            torrent.original_title = torrent.enriched_title = '[Union Fansub | sempai23] ThunderCats de 2011'
            seed_query_identity(session, torrent, SearchContext(tvdb_id=70355, query_candidates=hypothesis))
        result = await self.runner.process(['a'])
        self.assertEqual(result['processed'], 1)
        self.remote.get_series_by_tvdb_id.assert_awaited_once_with(241431)
        self.assertEqual([row['tvdb_id'] for row in await self.catalog.read()], [241431])
        self.assertEqual(progressive_identity('ThunderCats', list(hypothesis.candidates) + [
            IdentityCandidate(tvdb_id=241431, title='ThunderCats', year=2011)]).tvdb_id, 70355)

    # ------------------------------------------------------------
    # Si Sonarr recomienda la edición numerada por un alias común, el worker
    # solo pide episodios de la original y guarda ese vínculo en SQLite temporal.
    # ------------------------------------------------------------
    async def test_unmarked_recommended_remake_is_ineligible(self):
        original = fixtures.remote_series(70355, 'ThunderCats', local=7)
        remake = fixtures.remote_series(241431, 'ThunderCats (2011)', ['ThunderCats'], local=8)
        original.series.first_aired = date(1985, 1, 23)
        remake.series.first_aired = date(2011, 7, 29)
        self.remote.list_series.return_value = [remake, original]
        self.remote.get_series_by_tvdb_id.return_value = original
        self.remote.get_series.return_value = original
        hypothesis = await self.catalog.query_hypothesis(241431)
        with catalog_session(self.engine, write=True) as session:
            torrent = session.get(TorrentCache, 'a')
            torrent.original_title = torrent.enriched_title = 'ThunderCats'
            seed_query_identity(session, torrent, SearchContext(tvdb_id=241431, query_candidates=hypothesis))

        found = await self.catalog.discover_candidates('ThunderCats', progressive=True, recommended_ids=(241431,))
        self.assertEqual([candidate.tvdb_id for candidate in found.candidates], [70355])
        await self.runner.process(['a'])
        self.assertEqual(self.row()['identification_status'], 'ready')
        self.remote.get_series_by_tvdb_id.assert_awaited_once_with(70355)
        self.assertEqual([row['tvdb_id'] for row in await self.catalog.read()], [70355])

    # ------------------------------------------------------------
    # Reprocesa una ficha ya bloqueada en SQLite desde el alias sin año. Usa
    # el flujo normal de descubrimiento, confirmación y persistencia del worker
    # con Sonarr simulado, tanto con una recomendación previa como sin ella.
    # ------------------------------------------------------------
    async def test_reprocess_yearless_yamada_alias(self):
        alias = 'Yamada-kun to 7-nin no Majo'
        series = fixtures.remote_series(289744, 'Yamada-kun and the Seven Witches (2015)', [alias])
        series.series.first_aired = date(2015, 4, 12)
        self.remote.list_series.return_value = [series]
        self.remote.get_series_by_tvdb_id.return_value = series
        self.remote.get_series.return_value = series
        hypothesis = await self.catalog.query_hypothesis(289744)
        with catalog_session(self.engine, write=True) as session:
            torrent = session.get(TorrentCache, 'a')
            torrent.original_title = torrent.enriched_title = alias
            seed_query_identity(session, torrent, SearchContext(tvdb_id=289744, query_candidates=hypothesis))
            torrent.identification_status = 'blocked'
            variant = session.get(TorrentCache, 'b')
            variant.original_title = variant.enriched_title = f'{alias} (TV)'
            variant.identification_status = 'blocked'
            session.add_all([torrent, variant])

        result = await self.runner.process(['a', 'b'])
        self.assertEqual(result['processed'], 2)
        self.assertEqual([ficha['tvdb_id'] for ficha in await self.catalog.read()], [289744])
        with Session(self.engine) as session:
            master = session.exec(select(Series).where(Series.tvdb_id == 289744)).one()
            for guid in ('a', 'b'):
                torrent = session.get(TorrentCache, guid)
                self.assertEqual((torrent.identification_status, torrent.series_id), ('ready', master.id))

    # ------------------------------------------------------------
    # Simula un título de biblioteca que cambia al confirmar con Sonarr. Un alias
    # del DTO actualizado no prueba el número ausente ni deja un maestro local.
    # ------------------------------------------------------------
    async def test_number_added_to_canonical_title_is_checked_before_linking(self):
        unnumbered = fixtures.remote_series(241431, 'ThunderCats')
        numbered = fixtures.remote_series(241431, 'ThunderCats 2', ['ThunderCats'])
        self.remote.list_series.return_value = [unnumbered]
        self.remote.get_series_by_tvdb_id.return_value = numbered
        self.remote.get_series.return_value = numbered
        with catalog_session(self.engine, write=True) as session:
            torrent = session.get(TorrentCache, 'a')
            torrent.original_title = torrent.enriched_title = 'ThunderCats'

        await self.runner.process(['a'])
        self.remote.get_episodes.assert_awaited_once()
        self.assertEqual(self.row()['identification_status'], 'blocked')
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(Series)).all(), [])

    # ------------------------------------------------------------
    # Todos los recomendados vigentes más cinco candidatos distintos. El índice
    # incluye alternativas poco parecidas pero recomendadas; similitud no las borra.
    # Descubrir no crea maestros ni consulta lookup/episodios.
    # ------------------------------------------------------------
    async def test_five_extras_are_in_addition_to_all_recommendations(self):
        self.remote.list_series.return_value = [fixtures.remote_series(i, 'Anime') for i in range(1, 10)] + [
            fixtures.remote_series(200, 'Other Title'), fixtures.remote_series(201, 'Different Title')]
        found = await self.catalog.discover_candidates('Anime', progressive=True,
            recommended_ids=(200, 201), excluded_ids=(1,))
        recommended = [row.tvdb_id for row in found.candidates if row.query_recommended]
        additional = [row.tvdb_id for row in found.candidates if not row.query_recommended]
        self.assertEqual(recommended, [200, 201])
        self.assertEqual(additional, [2, 3, 4, 5, 6])
        self.remote.lookup_series.assert_not_awaited()
        self.remote.get_episodes.assert_not_awaited()
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(Series)).all(), [])

    # ------------------------------------------------------------
    # ID no instalado no obtiene hipótesis de lookup. Un miss refresca índice
    # cacheado para ver altas nuevas antes del TTL; no crea maestros ni episodios.
    # ------------------------------------------------------------
    async def test_query_missing_id_refreshes_library_without_lookup(self):
        found = await self.catalog.query_hypothesis(101)
        self.assertEqual(found.candidates[0].tvdb_id, 101)
        missing = await self.catalog.query_hypothesis(999)
        self.assertEqual(missing.candidates, ())
        self.remote.list_series.return_value.append(fixtures.remote_series(999, 'New Anime'))
        added = await self.catalog.query_hypothesis(999)
        self.assertEqual(added.candidates[0].tvdb_id, 999)
        self.assertEqual(self.remote.list_series.await_count, 3)
        self.remote.lookup_series.assert_not_awaited()
        self.remote.get_series_by_tvdb_id.assert_not_awaited()

    # ------------------------------------------------------------
    # Biblioteca válida vacía no recurre al buscador general aunque este prometa
    # el candidato exacto; recomendación importada/obsoleta no fuerza elegibilidad.
    # ------------------------------------------------------------
    async def test_empty_library_and_foreign_recommendations_do_not_identify(self):
        self.remote.list_series.return_value = []
        self.remote.lookup_series.return_value = [fixtures.remote_series()]
        snapshot = store.prepare_identity(self.engine, 'a')
        found = CandidateSet((IdentityCandidate(tvdb_id=101, title='Anime'),), (), None, False, snapshot.connection)
        with catalog_session(self.engine, write=True) as session:
            seed_query_identity(session, session.get(TorrentCache, 'a'), SearchContext(tvdb_id=101, query_candidates=found))
        await self.runner.process(['a'])
        self.assertEqual(self.row()['identification_status'], 'blocked')
        self.assertIsNone(self.row()['series_id'])
        self.remote.lookup_series.assert_not_awaited()
        self.remote.get_series_by_tvdb_id.assert_not_awaited()

    # ------------------------------------------------------------
    # Dos recomendados y cinco extras permiten éxito en séptima selección, sin
    # octava. Se simulan seis ausencias y confirmación final con episodios; SQL real.
    # ------------------------------------------------------------
    async def test_seventh_candidate_can_confirm_with_two_recommendations(self):
        self.remote.list_series.return_value = [fixtures.remote_series(i, 'Anime') for i in range(1, 11)]
        snapshot = store.prepare_identity(self.engine, 'a')
        with catalog_session(self.engine, write=True) as session:
            row = session.get(TorrentCache, 'a')
            for identifier in (1, 2):
                found = CandidateSet((IdentityCandidate(tvdb_id=identifier, title='Anime'),), (), None, False, snapshot.connection)
                seed_query_identity(session, row, SearchContext(tvdb_id=identifier, query_candidates=found))
        self.remote.get_series_by_tvdb_id.side_effect = [None] * 6 + [fixtures.remote_series(7)]
        self.remote.get_series.return_value = fixtures.remote_series(7)
        choices = []

        # ------------------------------------------------------------
        # Selecciona un ID elegible por vuelta, sin cuota IA ni identidad
        # inventada.
        # ------------------------------------------------------------
        async def choose(snapshot, found):
            selected = found.candidates[0].tvdb_id
            choices.append(selected)
            return IdentityAnswer(tvdb_id=selected, translated_title='Anime')

        self.runner.infer = choose
        await self.runner.process(['a'])
        self.assertEqual(choices, [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(self.remote.get_series_by_tvdb_id.await_count, 7)
        self.assertEqual(self.row()['identification_status'], 'ready')
        with Session(self.engine) as session:
            pool = session.get(TorrentCandidatePool, 'a')
            self.assertEqual(pool.rejected, [1, 2, 3, 4, 5, 6])
            self.assertEqual(sum(bool(item['query_recommended']) for item in pool.candidates), 2)

    # ------------------------------------------------------------
    # Lecturas concurrentes comparten GET del índice, cola hasta16 y rechazo17.
    # Cancelar consumidores libera esperas/contador y cliente; no quedan tareas.
    # ------------------------------------------------------------
    async def test_library_cache_concurrency_and_queue_are_bounded(self):
        entered, release = asyncio.Event(), asyncio.Event()

        # ------------------------------------------------------------
        # Retiene el único GET para observar cola/admisión sin sockets reales.
        # ------------------------------------------------------------
        async def library():
            entered.set()
            await release.wait()
            return [fixtures.remote_series()]

        self.remote.list_series.side_effect = library
        tasks = [asyncio.create_task(self.catalog.query_hypothesis(101)) for _ in range(16)]
        try:
            await entered.wait()
            with self.assertRaises(CatalogError) as error:
                await self.catalog.query_hypothesis(101)
            self.assertEqual(error.exception.code, 'busy')
            release.set()
            results = await asyncio.gather(*tasks)
            self.assertTrue(all(row.candidates[0].tvdb_id == 101 for row in results))
            self.remote.list_series.assert_awaited_once()
        finally:
            release.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.assertEqual(self.catalog._hypothesis_pending, 0)
        self.assertFalse(self.catalog._hypothesis_lock.locked())

    # ------------------------------------------------------------
    # Cambio de conexión durante GET invalida staging sin contaminar caché previa.
    # Respuestas lookup en un endpoint de biblioteca también fallan por protocolo.
    # ------------------------------------------------------------
    async def test_connection_change_and_wrong_library_origin_are_rejected(self):
        # ------------------------------------------------------------
        # Modifica solo clave ficticia mientras el cliente simulado responde.
        # ------------------------------------------------------------
        async def changed():
            with catalog_session(self.engine, write=True) as session:
                config = session.get(SystemConfig, 1)
                config.sonarr_key = 'changed'
                session.add(config)
            return [fixtures.remote_series()]

        self.remote.list_series.side_effect = changed
        with self.assertRaises(CatalogError) as error:
            await self.catalog.query_hypothesis(101)
        self.assertEqual(error.exception.code, 'changed')
        self.assertEqual(self.catalog._hypothesis_library, {})
        self.remote.list_series.side_effect = None
        self.remote.list_series.return_value = [fixtures.remote_series(local=None)]
        with self.assertRaises(SonarrError) as error:
            await self.catalog.query_hypothesis(101)
        self.assertEqual(error.exception.code, 'protocol')

    # ------------------------------------------------------------
    # Conexión con errores no se trata como biblioteca vacía ni se cachea; la
    # segunda petición puede recuperarse y cerrar el índice de forma normal.
    # ------------------------------------------------------------
    async def test_library_error_does_not_cache_absence(self):
        self.remote.list_series.side_effect = [SonarrError('timeout'), [fixtures.remote_series()]]
        with self.assertRaises(SonarrError):
            await self.catalog.discover_candidates('Anime', progressive=True)
        recovered = await self.catalog.discover_candidates('Anime', progressive=True)
        self.assertEqual([item.tvdb_id for item in recovered.candidates], [101])
        self.assertEqual(self.remote.list_series.await_count, 2)

    # ------------------------------------------------------------
    # Renovar los cinco adicionales no arrastra todos los extras históricos ni
    # borra recomendaciones/rechazos. Solo se modifica pool, no maestros o vínculo.
    # ------------------------------------------------------------
    async def test_additional_window_preserves_recommendations_and_rejections(self):
        snapshot = store.prepare_identity(self.engine, 'a')
        old = CandidateSet(tuple(IdentityCandidate(tvdb_id=i, title='Anime', query_recommended=i == 1)
            for i in range(1, 10)), (), None, False, snapshot.connection)
        self.assertTrue(save_hypotheses(self.engine, snapshot, old, 2))
        new = CandidateSet((old.candidates[0], *(IdentityCandidate(tvdb_id=i, title='Anime')
            for i in range(10, 15))), (), None, False, snapshot.connection)
        self.assertTrue(save_hypotheses(self.engine, snapshot, new, replace_additional=True))
        with Session(self.engine) as session:
            pool = session.get(TorrentCandidatePool, 'a')
            self.assertEqual({item['tvdb_id'] for item in pool.candidates}, {1, 2, 10, 11, 12, 13, 14})
            self.assertEqual(pool.rejected, [2])
            self.assertIsNone(session.get(TorrentCache, 'a').series_id)

    # ------------------------------------------------------------
    # Varias peticiones del mismo ID ausente comparten refresh de la copia previa;
    # no provocan un GET extra por consumidor. Todos terminan sin lookup/candidatos.
    # ------------------------------------------------------------
    async def test_concurrent_missing_ids_share_refresh(self):
        await self.catalog.query_hypothesis(101)
        entered, release = asyncio.Event(), asyncio.Event()

        # ------------------------------------------------------------
        # Retiene refresh mientras se admiten otros consumidores del índice.
        # ------------------------------------------------------------
        async def library():
            entered.set()
            await release.wait()
            return [fixtures.remote_series()]

        self.remote.list_series.side_effect = library
        tasks = [asyncio.create_task(self.catalog.query_hypothesis(999)) for _ in range(8)]
        try:
            await entered.wait()
            release.set()
            results = await asyncio.gather(*tasks)
            self.assertTrue(all(not result.candidates for result in results))
            self.assertEqual(self.remote.list_series.await_count, 2)
            self.remote.lookup_series.assert_not_awaited()
        finally:
            release.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
