"""Regresiones de raíces, evidencia de temporada y relaciones sin rastreo."""

from datetime import date, datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from bs4 import BeautifulSoup
from sqlmodel import Session, SQLModel, select

from core.app.catalog_io import export_catalog, import_catalog, catalog_session
from core.app.indexers.forum import forum_observation
from core.app.indexers.unionfansub import UnionFansubIndexer
from core.database.connection import create_sqlite_engine
from core.database.models import TorrentCache, Series, SeriesSeasonAlias, Episode
from services.arr.sonarr_contracts import parse_series
from services.metadata.catalog_store import store_series, replace_episodes, special_minutes
from services.metadata.identity import IdentityCandidate, progressive_identity, rank_variants
from services.metadata.normalization import normalize_release
from services.metadata.normalization_store import prepare_normalization, commit_normalization
from services.metadata.season_resolution import forum_single_work, season_spans, resolve_season
from tests import test_identity_flow_m5 as flow


# ------------------------------------------------------------
# Catálogo mínimo determinista con numeración oficial y scene opcional. No I/O;
# usado por reglas puras para distinguir cantidad, identidad y equivalencia.
# ------------------------------------------------------------
def episodes(counts, *, scene=None):
    return [dict(season_number=season, episode_number=n, scene_season_number=scene or season)
            for season, count in counts.items() for n in range(1, count + 1)]


# ------------------------------------------------------------
# Rutas sintéticas de episodios y extras; no crea multimedia ni toca el cliente.
# ------------------------------------------------------------
def files(count, *, prefix='Anime - ', extension='mkv', extras=()):
    return [dict(path=f'{prefix}{n:02d}.{extension}') for n in range(1, count + 1)] + [
        dict(path=name) for name in extras]


class SubtitleFallbackTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Descubrimiento y elección aceptan raíz exacta Campione con cobertura corta;
    # no HTTP por palabra ni bajada del80% para el resto del comparador.
    # ------------------------------------------------------------
    def test_campione_discovery_and_identity(self):
        title = 'Campione!: Matsurowanu Kamigami to Kamigoroshi no Maou'
        candidate = IdentityCandidate(tvdb_id=259646, title='Campione!')
        for minimum in (.5, .8):
            ranked, _ = rank_variants(title, [candidate], minimum=minimum)
            self.assertEqual(ranked[0].candidate.tvdb_id, 259646)
        self.assertEqual(progressive_identity(title, [candidate]).tvdb_id, 259646)

    # ------------------------------------------------------------
    # Secuelas, material especial y prefijos no delimitados siguen protegidos;
    # alias exacto completo rechazado impide degradar otra obra a su raíz.
    # ------------------------------------------------------------
    def test_no_arbitrary_prefix_or_number_downgrade(self):
        gate = IdentityCandidate(tvdb_id=1, title='GATE')
        for title in ('GATE Keepers', 'GATE: Movie', 'GATE: New Story 0'):
            self.assertIsNone(progressive_identity(title, [gate]).tvdb_id)
        base = IdentityCandidate(tvdb_id=2, title='Campione!')
        exact = IdentityCandidate(tvdb_id=3, title='Campione!: Another Very Long Story')
        self.assertIsNone(progressive_identity(exact.title, [base], reference_candidates=[base, exact]).tvdb_id)

    # ------------------------------------------------------------
    # Dos IDs con raíz exacta permanecen ambiguos y un match completo suficiente
    # conserva prioridad sobre el fallback, sin depender del orden de entrada.
    # ------------------------------------------------------------
    def test_ambiguity_and_full_title_priority(self):
        title = 'Campione!: Another Very Long Story'
        base = IdentityCandidate(tvdb_id=1, title='Campione!')
        duplicate = IdentityCandidate(tvdb_id=2, title='Campione!')
        self.assertIsNone(progressive_identity(title, [base, duplicate]).tvdb_id)
        full = IdentityCandidate(tvdb_id=3, title='Campione!: Another Very Long Stori')
        self.assertEqual(progressive_identity(title, [base, full]).tvdb_id, 3)


class SeasonRulesTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Variantes reales equivalentes; capitalización, ceros y ordinal no afectan
    # al valor, pero continúan siendo evidencia tracker pendiente de contraste.
    # ------------------------------------------------------------
    def test_numeric_and_ordinal_forms(self):
        for title in ('Anime Season1', 'Anime Season 01', 'Anime Temporada1',
                      'Anime temporada 01', 'Anime 1st Season', 'Anime Primera temporada', 'Anime T1'):
            with self.subTest(title=title):
                self.assertEqual(normalize_release(title).decision.parsed_season, 1)
        self.assertEqual(normalize_release('Anime', 'Segunda temporada 5-toubun no Hanayome.').decision.parsed_season, 2)
        self.assertEqual(normalize_release('Anime', 'Continuación de la segunda temporada de Anime.').decision.parsed_season, 2)

    # ------------------------------------------------------------
    # Prosa, cifras del nombre, contradicciones y rangos no se convierten en una
    # temporada arbitraria; tercera/segunda incompatibles requieren revisión.
    # ------------------------------------------------------------
    def test_narrative_names_and_conflicts(self):
        for desc in ('Tras la primera temporada de otra serie…', 'Temporada 5-toubun no Hanayome'):
            self.assertEqual(normalize_release('Anime', desc).decision.parsed_season, -1)
        self.assertTrue(normalize_release('Anime 3rd Season', 'Segunda temporada de Anime').needs_review)
        self.assertTrue(normalize_release('Anime S01-S03').needs_review)

    # ------------------------------------------------------------
    # Única S01 con 13 vídeos acredita la temporada; S00 no impide episodios normales,
    # pero ausencia de vídeos o cantidad incompatible no inventa la temporada. El
    # audio externo hereda temporada descriptiva con motivo audio_*.
    # ------------------------------------------------------------
    def test_single_season_and_media_count(self):
        for known in ([1], [0, 1]):
            result = resolve_season('Campione!', '', seasons=known, episodes=episodes({1: 13, 0: 2}), files=files(13))
            self.assertEqual(result.number, 1)
        for observed in (None, [], files(12)):
            self.assertEqual(resolve_season('Campione!', '', seasons=[1], episodes=episodes({1: 13}), files=observed).number, -1)
        # Audio externo: hereda la temporada solo para mostrarla; Torznab no lo publica.
        audio = resolve_season('Campione!', '', seasons=[1], episodes=episodes({1: 13}), files=files(13, extension='mka'))
        self.assertEqual((audio.number, audio.videos, audio.reason), (1, 0, 'audio_unica_temporada_y_archivos_compatibles'))

    # ------------------------------------------------------------
    # Dos temporadas de12no se distinguen por cantidad; ordinal/archivo/alias
    # scoped aportan prueba adicional. Símbolos∬no equivalen a nombre base.
    # ------------------------------------------------------------
    def test_equal_counts_require_evidence(self):
        catalog = dict(seasons=[1, 2], episodes=episodes({1: 12, 2: 12}), files=files(12))
        self.assertEqual(resolve_season('Anime', '', **catalog).number, -1)
        self.assertEqual(resolve_season('Anime', 'Segunda temporada de Anime', **catalog).number, 2)
        self.assertEqual(resolve_season('Anime', '', **{**catalog, 'files': files(12, prefix='Anime S02E')}).number, 2)
        alias = [dict(title='Anime ∬', season_number=None, scene_season_number=2)]
        self.assertEqual(resolve_season('Anime ∬', '', aliases=alias, **catalog).number, 2)
        self.assertEqual(resolve_season('Anime', '', aliases=alias, **catalog).number, -1)

    # ------------------------------------------------------------
    # Una secuencia absoluta completa y única acredita una temporada aunque
    # el título la omita. Una secuencia relativa que también encaja en parte
    # de otra temporada, duplicados y archivos sin número quedan pendientes.
    # ------------------------------------------------------------
    def test_complete_file_numbers_identify_only_one_possible_season(self):
        records = episodes({1: 5, 2: 3})
        for row in records:
            row['absolute_number'] = row['episode_number'] + (5 if row['season_number'] == 2 else 0)
        catalog = dict(seasons=[1, 2], episodes=records)
        observed = [dict(path=f'Anime - {number:02d}v2 [1080p].mkv') for number in (6, 7, 8)]
        found = resolve_season('Anime', '', files=observed, **catalog)
        self.assertEqual((found.number, found.reason), (2, 'temporada_completa_por_numeracion'))
        for ambiguous in (files(3), observed[:2], [observed[0], observed[0], observed[2]],
                          [*observed[:2], dict(path='Anime extra.mkv')]):
            self.assertEqual(resolve_season('Anime', '', files=ambiguous, **catalog).number, -1)

    # ------------------------------------------------------------
    # Una «2nd Season» sin equivalencia scene 2 se revisa; un «Part 2» es parcial.
    # Nunca se anuncia una temporada completa por una tolerancia ciega de archivos.
    # ------------------------------------------------------------
    def test_gate_and_partial_cours_are_reviewed(self):
        gate = resolve_season('GATE 2nd Season', '', seasons=[1], episodes=episodes({1: 24}), files=files(12, prefix='GATE S02E'))
        self.assertEqual(gate.number, -1)
        self.assertTrue(gate.review)
        part = resolve_season('ReZero 2nd Season Part 2', '', seasons=[1, 2], episodes=episodes({1: 25, 2: 25}), files=files(12))
        self.assertEqual((part.number, part.reason), (-1, 'pack_parcial_o_sobrantes'))
        not_observed = resolve_season('Anime Temporada 2 - Parte 2', '',
            seasons=[1, 2], episodes=episodes({1: 12, 2: 12}))
        self.assertEqual((not_observed.number, not_observed.reason),
                         (-1, 'parte_sin_archivos_verificables'))

    # ------------------------------------------------------------
    # OP/EDse reconocen por nombre; un vídeo desconocido sobrante no se ignora.
    # Modelo híbrido: S01 completa más OVA/23β marcados acredita S01 sin contar
    # los especiales; con S01 incompleta o título de OVA sigue siendo mixto.
    # ------------------------------------------------------------
    def test_extras_and_mixed_specials(self):
        catalog = dict(seasons=[0, 1], episodes=episodes({1: 12, 0: 2}))
        result = resolve_season('Anime S01', '', files=files(12, extras=['NCOP.mkv', 'NCED.mp4', 'sub.ass']), **catalog)
        self.assertEqual((result.number, result.extras), (1, 2))
        # Un vídeo sobrante sin número de la temporada se admite como extra si
        # los numerados la cubren exactamente; más sobrantes que media temporada no.
        result = resolve_season('Anime S01', '', files=files(12, extras=['unknown.mkv']), **catalog)
        self.assertEqual((result.number, result.reason), (1, 'temporada_con_extras'))
        crowded = files(12, extras=[f'unknown {letter}.mkv' for letter in 'abcdefg'])
        result = resolve_season('Anime S01', '', files=crowded, **catalog)
        self.assertEqual(result.number, -1)
        self.assertTrue(result.review)
        # «SPnn» y «NN OVA» son especiales: la temporada completa los admite como híbrido.
        sp = files(12, extras=['Anime - 13 OVA.mkv', 'Anime - SP01.mkv', 'Anime - SP02.mkv'])
        result = resolve_season('Anime S01', '', files=sp, **catalog)
        self.assertEqual((result.number, result.reason), (1, 'temporada_con_especiales'))
        for extra in ('Anime OVA.mkv', 'Anime 23 β.mkv'):
            result = resolve_season('Anime S01', '', files=files(12, extras=[extra]), **catalog)
            self.assertEqual((result.number, result.reason, result.review), (1, 'temporada_con_especiales', False))
            self.assertEqual(result.videos, 13)
            result = resolve_season('Anime S01', '', files=files(11, extras=[extra]), **catalog)
            self.assertEqual((result.number, result.reason), (-1, 'conflicto_o_contenido_mixto'))
            result = resolve_season('Anime OVA', '', files=files(12, extras=[extra]), **catalog)
            self.assertEqual((result.number, result.reason), (-1, 'conflicto_o_contenido_mixto'))
            self.assertTrue(result.review)
        unique = resolve_season('Anime', '', files=files(12, prefix='[G] Anime - ', extras=['[G] Anime - OVA 01.mkv']), **catalog)
        self.assertEqual((unique.number, unique.reason), (1, 'temporada_con_especiales'))

    # ------------------------------------------------------------
    # Un SxxExx con temporada positiva es episodio regular aunque su título diga
    # «especiales». Un único 00 inicial de un pack 00–NN es un extra especial: no
    # cuenta para la cobertura.
    # ------------------------------------------------------------
    def test_explicit_episodes_and_episode_zero(self):
        catalog = dict(seasons=[0, 1, 2, 3], episodes=episodes({0: 3, 1: 13, 2: 25, 3: 25}))
        names = [dict(path=f'MHA S03E{n:02d} – Título.mkv') for n in range(1, 26)]
        names[13] = dict(path='MHA S03E14 – Hagan ataques especiales.mkv')
        found = resolve_season('MHA Tercera Temporada', '', files=names, **catalog)
        self.assertEqual((found.number, found.reason), (3, 'evidencia_contrastada'))
        zero = [dict(path=f'MHA S2 - {n:02d} - [G].mkv') for n in range(0, 26)]
        found = resolve_season('MHA - Temporada 2', '', files=zero, **catalog)
        self.assertEqual((found.number, found.reason, found.videos), (2, 'temporada_con_especiales', 26))
        self.assertEqual(resolve_season('MHA - Temporada 2', '', files=zero[:25], **catalog).number, -1)
        # Dos versiones del 00 son extras sin número de la temporada: 01–25 la cubren entera.
        double = zero + [dict(path='MHA S2 - 00v2 - [G].mkv')]
        found = resolve_season('MHA - Temporada 2', '', files=double, **catalog)
        self.assertEqual((found.number, found.reason, found.start), (2, 'temporada_con_extras', None))

    # ------------------------------------------------------------
    # Sin otra evidencia, la fecha de la ficha descarta temporadas aún no emitidas
    # (ficha de 2023 con 12 vídeos y S2 de 2025).
    # Con dos temporadas emitidas, sin fecha o sin fechas de catálogo se abstiene.
    # ------------------------------------------------------------
    def test_publication_date_limits_aired_seasons(self):
        rows = episodes({1: 12, 2: 12})
        for row in rows:
            row['air_date'] = '2023-10-0%d' % (row['episode_number'] % 9 + 1) if row['season_number'] == 1 else '2025-01-10'
        catalog = dict(seasons=[0, 1, 2], episodes=rows)
        observed = files(12, prefix='[G] Hyakkano - ')
        found = resolve_season('Hyakkano', '', files=observed, published=datetime(2023, 12, 24), **catalog)
        self.assertEqual((found.number, found.reason), (1, 'unica_temporada_emitida_al_publicar'))
        for published in (None, datetime(2025, 6, 1)):
            self.assertEqual(resolve_season('Hyakkano', '', files=observed, published=published, **catalog).number, -1)
        self.assertEqual(resolve_season('Hyakkano', '', files=observed[:11], published=datetime(2023, 12, 24), **catalog).number, -1)
        rows[-1]['air_date'] = None
        self.assertEqual(resolve_season('Hyakkano', '', files=observed, published=datetime(2023, 12, 24), **catalog).number, -1)

    # ------------------------------------------------------------
    # Año de la obra del foro (obra de 2017 con S2/S3
    # posteriores): elige la única temporada estrenada ese año si los vídeos la
    # cubren completa. Dos estrenos el mismo año o cobertura parcial se abstienen.
    # ------------------------------------------------------------
    def test_work_year_selects_unique_season(self):
        rows = episodes({1: 12, 2: 13, 3: 12})
        years = {1: '2017-07-%02d', 2: '2022-07-%02d', 3: '2024-01-%02d'}
        for row in rows:
            row['air_date'] = years[row['season_number']] % row['episode_number']
        catalog = dict(seasons=[0, 1, 2, 3], episodes=rows)
        observed = files(12, prefix='[G] Youkoso - ')
        found = resolve_season('Classroom of the Elite', '', files=observed, work_year=2017, **catalog)
        self.assertEqual((found.number, found.reason), (1, 'temporada_por_ano_de_obra'))
        self.assertEqual(resolve_season('Classroom', '', files=observed, work_year=2024, **catalog).number, 3)
        for year, observed_files in ((2022, observed), (2017, observed[:11]), (None, observed), (1500, observed)):
            self.assertEqual(resolve_season('Classroom', '', files=observed_files, work_year=year, **catalog).number, -1)
        for row in rows:
            if row['season_number'] == 3:
                row['air_date'] = '2017-10-%02d' % row['episode_number']
        self.assertEqual(resolve_season('Classroom', '', files=observed, work_year=2017, **catalog).number, -1)

    # ------------------------------------------------------------
    # Partes de temporada: un pack que coincide exactamente con un bloque de emisión
    # (marcas finaleType) acredita temporada + rango, con temporada declarada o, sin
    # ella, si el título es el nombre exacto de la serie. «Part N» numerado desde 1 se
    # traduce al bloque N. Sin marcas intermedias, con subtítulo propio, con números
    # que forman otra temporada completa o con bloques ambiguos se abstiene.
    # ------------------------------------------------------------
    def test_season_parts_follow_finale_blocks(self):
        rows = episodes({1: 12, 2: 24})
        for row in rows:
            if (row['season_number'], row['episode_number']) in ((1, 12), (2, 12), (2, 24)):
                row['finale_type'] = 'season' if row['episode_number'] != 12 or row['season_number'] == 1 else 'midseason'
        catalog = dict(seasons=[1, 2], episodes=rows)
        second = [dict(path=f'[G] Anime S2 - {n:02d}.mkv') for n in range(13, 25)]
        found = resolve_season('Anime Season 2', '', files=second, **catalog)
        self.assertEqual((found.number, found.start, found.end, found.reason), (2, 13, 24, 'parte_de_temporada'))
        restarted = files(12, prefix='[G] Anime S2 Part 2 - ')
        found = resolve_season('Anime Season 2 Part 2', '', files=restarted, **catalog)
        self.assertEqual((found.number, found.start, found.end), (2, 13, 24))
        found = resolve_season('Anime Season 2 Part 1', '', files=files(12, prefix='[G] Anime - '), **catalog)
        self.assertEqual((found.number, found.start, found.end), (2, 1, 12))
        self.assertEqual(resolve_season('Anime Season 2 Part 3', '', files=restarted, **catalog).number, -1)
        undeclared = resolve_season('Anime', '', files=second, names=['Anime'], **catalog)
        self.assertEqual((undeclared.number, undeclared.start, undeclared.reason), (2, 13, 'parte_por_bloque_unico'))
        self.assertEqual(resolve_season('Anime: Director Cut', '', files=second, names=['Anime'], **catalog).number, -1)
        self.assertEqual(resolve_season('Anime', '', files=second, **catalog).number, -1)
        # 1..12 es S1 completa: no se interpreta como primera parte de S2.
        self.assertEqual(resolve_season('Anime', '', files=files(12), names=['Anime'], **catalog).start, None)
        plain = dict(seasons=[1, 2], episodes=episodes({1: 12, 2: 24}))
        # Sin bloque que lo respalde, un pack parcial con temporada solo declarada no se publica:
        # la temporada del fansub puede no ser la de Sonarr.
        self.assertEqual(resolve_season('Anime Season 2', '', files=second, **plain).number, -1)
        self.assertEqual(resolve_season('Anime Season 2', '', files=second[:-1], **catalog).number, -1)

    # ------------------------------------------------------------
    # Temporada 2 del fansub cuando Sonarr emite los dos cours bajo S01: se acredita como
    # el bloque 2 de S01 si los vídeos coinciden con él (absoluta 13..24 o reiniciada
    # 1..12), también con «Part 2» coherente. Sin marcas, con otro número de vídeos o con
    # una parte distinta sigue sin equivalencia.
    # ------------------------------------------------------------
    def test_fansub_season_maps_to_sonarr_cour(self):
        rows = episodes({1: 24})
        for row in rows:
            if row['episode_number'] in (12, 24):
                row['finale_type'] = 'midseason' if row['episode_number'] == 12 else 'series'
        catalog = dict(seasons=[1], episodes=rows)
        second = [dict(path=f'[G] Anime - {n:02d}.mkv') for n in range(13, 25)]
        for observed in (second, files(12, prefix='[G] Anime - ')):
            found = resolve_season('Anime 2nd Season', '', files=observed, **catalog)
            self.assertEqual((found.number, found.start, found.end, found.reason),
                             (1, 13, 24, 'temporada_del_fansub_como_parte'))
        self.assertEqual(resolve_season('Anime 2nd Season', '', files=second[:-1], **catalog).reason,
                         'numeracion_sin_equivalencia')
        self.assertEqual(resolve_season('Anime 3rd Season', '', files=second, **catalog).number, -1)
        self.assertEqual(resolve_season('Anime 2nd Season Part 3', '', files=second, **catalog).number, -1)
        self.assertEqual(resolve_season('Anime Part 2', 'Segunda temporada.', files=second, **catalog).start, 13)
        plain = dict(seasons=[1], episodes=episodes({1: 24}))
        self.assertEqual(resolve_season('Anime 2nd Season', '', files=second, **plain).number, -1)

    # ------------------------------------------------------------
    # Especial de un vídeo con episodio S00 concreto: por el título distintivo del episodio
    # (sin nombre de serie ni «Movie/OVA») en el título o el archivo, o por S00Exx explícito
    # que exista. Títulos genéricos, varias coincidencias sin una más específica, vías que
    # discrepan o packs de varios vídeos quedan como S00 sin episodio (no publicable).
    # ------------------------------------------------------------
    def test_special_episode_matches_catalog(self):
        rows = episodes({1: 12})
        for number, label in enumerate(('Memories in the Rain', 'Anime the Movie: The Lost Tower',
                                        'The Lost Tower - Theater Manners', 'Movie', 'Hero Notebook'), 1):
            rows.append(dict(season_number=0, episode_number=number, scene_season_number=0, title=label))
        catalog = dict(seasons=[0, 1], episodes=rows, names=['Anime'])
        found = resolve_season('Anime: Memories in the Rain', '', files=files(1, prefix='Anime OVA '), **catalog)
        self.assertEqual((found.number, found.start, found.end, found.reason), (0, 1, 1, 'especial_con_episodio'))
        movie = resolve_season('Anime Movie 4 - The Lost Tower', '', files=[dict(path='[G] Anime Movie.mkv')], **catalog)
        self.assertEqual((movie.number, movie.start), (0, 2))
        both = resolve_season('Anime Movie', '', files=[dict(path='The Lost Tower - Theater Manners.mkv')], **catalog)
        self.assertEqual(both.start, 3)
        self.assertEqual(resolve_season('Anime OVA', '', files=[dict(path='Anime - S00E05.mkv')], **catalog).start, 5)
        for title, path in (('Anime Movie', 'Anime Movie.mkv'), ('Anime OVA 2', 'Anime OVA 2.mkv'),
                            ('Anime OVA: Memories in the Rain', 'Anime S00E05.mkv'),
                            ('Anime OVA', 'Anime S00E09.mkv')):
            found = resolve_season(title, '', files=[dict(path=path)], **catalog)
            self.assertEqual((found.number, found.start, found.reason), (0, None, 'especial_catalogado'))
        pack = resolve_season('Anime: Memories in the Rain', '', files=files(2, prefix='Anime OVA '), **catalog)
        self.assertEqual((pack.number, pack.start), (0, None))

    # ------------------------------------------------------------
    # Un pack de especiales lleva rango solo si cada archivo identifica su episodio S00, sin
    # repetidos ni huecos, por S00Exx o por título; sin marca de especial hace falta S00Exx.
    # Una temporada declarada o de archivos normales no se convierte en especiales.
    # ------------------------------------------------------------
    def test_special_pack_needs_every_episode(self):
        rows = episodes({1: 3})
        for number, label in enumerate(('First Snow Night', 'Summer Beach Trip', 'Episode 3', 'Last Winter Dream'), 1):
            rows.append(dict(season_number=0, episode_number=number, scene_season_number=0, title=label))
        catalog = dict(seasons=[0, 1], episodes=rows, names=['Anime'])
        solve = lambda title, *names: resolve_season(title, '', files=[dict(path=name) for name in names], **catalog)
        for found in (solve('Anime', 'Anime - S00E02.mkv', 'Anime - S00E01.mkv'),
                      solve('Anime', 'Anime - S00E01.mkv', 'Anime - S00E02 - OVA.mkv'),
                      solve('Anime OVA', 'Anime - First Snow Night.mkv', 'Anime - Summer Beach Trip.mkv'),
                      solve('Anime Especiales', 'Anime - First Snow Night.mkv', 'Anime - S00E02.mkv')):
            self.assertEqual((found.number, found.start, found.end, found.reason), (0, 1, 2, 'especiales_con_rango'))
        for names in (('Anime - S00E01.mkv', 'Anime - S00E03.mkv'), ('Anime - S00E01.mkv', 'Anime - S00E09.mkv'),
                      ('Anime - S00E01 [720p].mkv', 'Anime - S00E01 [1080p].mkv'),
                      ('Anime OVA - First Snow Night.mkv', 'Anime OVA - 2.mkv'),
                      ('Anime OVA - Summer Beach Trip.mkv', 'Anime OVA - Episode 3.mkv')):
            with self.subTest(names=names):
                self.assertIsNone(solve('Anime', *names).start)
        self.assertIsNone(solve('Anime', 'Anime - First Snow Night.mkv', 'Anime - Summer Beach Trip.mkv').start)
        self.assertNotEqual(solve('Anime S01', 'Anime - S00E01.mkv', 'Anime - S00E02.mkv').number, 0)
        self.assertEqual(solve('Anime', *(f'Anime - S01E0{n}.mkv' for n in (1, 2, 3))).number, 1)

    # ------------------------------------------------------------
    # Un torrent que cruza temporadas da el tramo de cada una, por número absoluto o por SxxEyy.
    # Se abstiene si cabe en una sola, si faltan datos o hay huecos, si el título no es el de la
    # serie o su rango no coincide, y ante audio externo. resolve_season sigue sin temporada.
    # ------------------------------------------------------------
    def test_season_spans_across_seasons(self):
        rows, absolute = [], 0
        for number, count in ((1, 10), (2, 12), (3, 12)):
            for episode in range(1, count + 1):
                absolute += 1
                rows.append(dict(season_number=number, episode_number=episode, absolute_number=absolute))
        arc = lambda first, last: [dict(path=f'[G] Anime - {n:03d}.mkv') for n in range(first, last + 1)]
        solve = lambda title, paths, catalog=rows: season_spans(title, paths, catalog, ['Anime'])
        self.assertEqual(solve('Anime - Arco 02 [008-025]', arc(8, 25)), [(1, 8, 10), (2, 1, 12), (3, 1, 3)])
        self.assertEqual(solve('[Union Fansub | G] Anime [008~025]', arc(8, 25)), [(1, 8, 10), (2, 1, 12), (3, 1, 3)])
        self.assertEqual(solve('Anime', [*arc(1, 22), dict(path='NCOP.mkv'), dict(path='Anime OVA.mkv')]),
                         [(1, 1, 10), (2, 1, 12)])
        explicit = [dict(path=f'S0{s}/Anime S0{s}E{n:02d}.mkv') for s, count in ((1, 10), (2, 12)) for n in range(1, count + 1)]
        self.assertEqual(solve('Anime T1 + T2', explicit), [(1, 1, 10), (2, 1, 12)])
        self.assertEqual(resolve_season('Anime T1 + T2', '', files=explicit, seasons=[1, 2, 3], episodes=rows).number, -1)
        tricky = {8: '008 - Plan de 360 grados', 9: '009 - Reportaje especial', 11: '011v2 - Ending', 12: '012 - - 013 Doble'}
        named = [dict(path=f'[G] Anime - {tricky.get(n, f"{n:03d} - Normal")} [AB12CD34].mkv') for n in range(8, 16) if n != 13]
        self.assertEqual(solve('Anime', [*named, dict(path='[G] Anime - 015,5 - Resumen.mkv')]), [(1, 8, 10), (2, 1, 5)])
        skipped = [dict(path=f'Anime S0{s}E01.mkv') for s in (1, 3)]
        for title, paths in (('Anime', arc(11, 20)), ('Anime', arc(1, 12)), ('Anime', arc(30, 40)), ('Anime Alternative', arc(8, 25)),
                             ('Anime - Arco 02 [008-026]', arc(8, 25)), ('Anime', [*arc(8, 12), *arc(12, 14)]),
                             ('Anime', [*arc(8, 9), *arc(11, 12), *arc(14, 14)]), ('Anime', skipped),
                             ('Anime', [*explicit, dict(path='Anime - 23.mkv')]), ('Anime', None), ('Anime', arc(10, 10)),
                             ('Anime', [dict(path=f'Anime - {n:03d}.mka') for n in range(8, 26)])):
            with self.subTest(title=title, count=len(paths or ())):
                self.assertIsNone(solve(title, paths))
        self.assertIsNone(solve('Anime', arc(8, 25), [{**row, 'absolute_number': None} for row in rows]))

    # ------------------------------------------------------------
    # Sin título reconocible, año y duración del hilo identifican un especial solo si un único
    # episodio S00 encaja. Un vecino de un año contiguo, un dato ausente en Sonarr, un resumen
    # o un S00Exx ajeno lo impiden. El título directo manda sobre esa evidencia.
    # ------------------------------------------------------------
    def test_special_by_year_and_length(self):
        special = lambda number, title, year, minutes: dict(season_number=0, episode_number=number,
            scene_season_number=0, title=title, air_date=date(year, 6, 1) if year else None, runtime=minutes)
        base = [special(1, 'First Snow Night', 2015, 24), special(2, 'Summer Beach Trip', 2019, 90),
                special(3, 'Theater Manners', 2019, 3)]
        solve = lambda work, rows=base, path='Anime OVA.mkv', title='Anime OVA': resolve_season(title, '',
            files=[dict(path=path)], seasons=[0, 1], episodes=episodes({1: 3}) + rows, names=['Anime'], single_work=work)
        found = solve((2019, 97))
        self.assertEqual((found.number, found.start, found.end, found.reason), (0, 2, 2, 'especial_con_episodio'))
        self.assertEqual(solve((2015, 25)).start, 1)
        self.assertEqual(solve((2019, 97), title='Anime OVA: First Snow Night').start, 1)
        for work in (None, (2019, None), (2018, 90), (2019, 45)):
            with self.subTest(work=work):
                self.assertIsNone(solve(work).start)
        for extra in (special(4, 'Other Trip', 2018, 88), special(4, 'Other Trip', None, 90),
                      special(4, 'Other Trip', 2019, None)):
            with self.subTest(extra=extra):
                self.assertIsNone(solve((2019, 90), [*base, extra]).start)
        self.assertIsNone(solve((2019, 90), path='Anime S00E09.mkv').start)
        self.assertIsNone(solve((2019, 90), [special(1, 'Recap', 2019, 90), base[0]]).start)
        only = [special(1, 'TBA', 2019, None)]
        self.assertEqual(solve((2019, None), only).start, 1)
        self.assertEqual(solve((2019, 24), only).start, 1)
        self.assertIsNone(solve((2018, None), only).start)
        self.assertIsNone(solve((2019, 24), [special(1, 'TBA', 2019, 90)]).start)

    # ------------------------------------------------------------
    # Año y duración solo se usan si el hilo verificado declara un único episodio.
    # ------------------------------------------------------------
    def test_single_work_needs_one_episode(self):
        read = lambda **fields: forum_single_work(json.dumps({'forum': {'verified': True, 'work_year': 2019, **fields}}))
        self.assertEqual(read(episode_count=1, episode_minutes=90), (2019, 90))
        self.assertEqual(read(episode_count=1), (2019, None))
        for value in (read(), read(episode_count=2, episode_minutes=24), read(episode_count=1, verified=False),
                      read(episode_count=1, work_year=None), forum_single_work('{'), forum_single_work(None)):
            self.assertIsNone(value)

    # ------------------------------------------------------------
    # Audio externo: sus pistas se resuelven como vídeos (una por episodio aunque haya
    # varios idiomas) para mostrar la temporada; el motivo lleva prefijo audio_ y el
    # recuento de vídeos es 0. Torznab no publica audio (contrato aparte).
    # ------------------------------------------------------------
    def test_external_audio_inherits_season_for_display(self):
        catalog = dict(seasons=[1, 2], episodes=episodes({1: 12, 2: 12}))
        tracks = [dict(path=f'Anime S2 - {n:02d} [{lang}].mka') for n in range(1, 13) for lang in ('lat', 'cas')]
        found = resolve_season('Anime 2nd Season [Audio latino]', '', files=tracks + [dict(path='leeme.txt')], **catalog)
        self.assertEqual((found.number, found.videos, found.reason[:6]), (2, 0, 'audio_'))
        self.assertTrue(resolve_season('Anime [Audio]', '', files=tracks[:3], **catalog).number < 0)
        regional = [dict(path=f'[G] Anime - {n:02d} [ABCD1234].{lang}.m4a') for n in range(1, 13) for lang in ('es-419', 'es-ES')]
        self.assertEqual(resolve_season('Anime 2nd Season [Audios]', '', files=regional, **catalog).number, 2)

    # ------------------------------------------------------------
    # Especiales requieren catálogo; S00admite subconjunto de especiales sin
    # fingir temporadas normales. Un archivo con dos temporadas queda bloqueado.
    # ------------------------------------------------------------
    def test_specials_and_conflicting_files(self):
        catalog = dict(seasons=[0, 1], episodes=episodes({1: 12, 0: 7}))
        self.assertEqual(resolve_season('Anime OVA', '', files=files(1, prefix='Anime OVA '), **catalog).number, 0)
        self.assertEqual(resolve_season('Anime S00', '', files=files(1, prefix='Anime S00E'), **catalog).number, 0)
        self.assertEqual(resolve_season('Anime OVA', '', seasons=[1], episodes=episodes({1: 12})).number, -1)
        mixed = files(1, prefix='Anime S01E') + files(1, prefix='Anime S02E')
        self.assertTrue(resolve_season('Anime', '', files=mixed, **catalog).review)

    # ------------------------------------------------------------
    # Cantidad exacta no valida numeración ajena ni versiones duplicadas; límites
    # inválidos no se truncan. Ningún fichero se abre durante la comprobación.
    # ------------------------------------------------------------
    def test_duplicate_numbers_and_invalid_file_lists(self):
        catalog = dict(seasons=[1], episodes=episodes({1: 2}))
        for observed in ([dict(path='Anime - 31.mkv'), dict(path='Anime - 32.mkv')],
                         [dict(path='Anime unknown.mkv'), dict(path='Anime - 31.mkv')],
                         [dict(path='Anime - 01.mkv'), dict(path='Anime - 01v2.mkv')]):
            self.assertEqual(resolve_season('Anime S01', '', files=observed, **catalog).number, -1)
        for observed in ({}, [dict(path=5)], files(5001)):
            with self.assertRaises(ValueError):
                resolve_season('Anime', '', files=observed, **catalog)

    # ------------------------------------------------------------
    # Notación NxNN (1x01–1x13) acredita la temporada del
    # archivo; resoluciones como 1920x1080 no cuentan. Sigue exigiendo la
    # cantidad y la numeración del catálogo. Puro, sin I/O.
    # ------------------------------------------------------------
    def test_cross_notation_files(self):
        catalog = dict(seasons=[0, 1, 2, 3], episodes=episodes({0: 4, 1: 13, 2: 12, 3: 16}))
        found = resolve_season('Arifureta', '', files=files(13, prefix='Arifureta 1x'), **catalog)
        self.assertEqual((found.number, found.reason), (1, 'evidencia_contrastada'))
        self.assertEqual(resolve_season('Arifureta', '', files=files(12, prefix='Arifureta 1x'), **catalog).number, -1)
        self.assertEqual(resolve_season('Arifureta', '', files=files(12, prefix='Arifureta 2x'), **catalog).number, 2)
        resolution = [dict(path=f'Anime - {n:02d} [1920x1080].mkv') for n in range(1, 14)]
        self.assertEqual(resolve_season('Anime', '', files=resolution, **catalog).number, -1)
        mixed = files(1, prefix='Anime 1x') + files(1, prefix='Anime 2x')
        self.assertTrue(resolve_season('Anime', '', files=mixed, **catalog).review)

    # ------------------------------------------------------------
    # Decoraciones técnicas entre paréntesis o corchetes no aportan episodio
    # (`- 01 (EAC3 2.0)`). Un `[01]` como única cifra
    # sigue contando y los duplicados reales continúan rechazándose.
    # ------------------------------------------------------------
    def test_decorations_do_not_fabricate_episode_numbers(self):
        catalog = dict(seasons=[0, 1], episodes=episodes({1: 12, 0: 1}))
        observed = [dict(path=f'[Erai-raws] Failure Frame - {n:02d}{" (EAC3 2.0)" if n < 3 else ""} [1080p][Multiple Subtitle].mkv')
                    for n in range(1, 13)]
        found = resolve_season('Failure Frame', '', files=observed, **catalog)
        self.assertEqual((found.number, found.reason), (1, 'unica_temporada_y_archivos_compatibles'))
        bracketed = [dict(path=f'[Group] Anime [{n:02d}].mkv') for n in range(1, 13)]
        self.assertEqual(resolve_season('Anime', '', files=bracketed, **catalog).number, 1)
        duplicated = observed[:11] + [dict(path='[Erai-raws] Failure Frame - 01v2 [1080p].mkv')]
        self.assertEqual(resolve_season('Failure Frame', '', files=duplicated, **catalog).number, -1)


class ForumObservationTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Primer post sintético con portada/torrent/aristas, más reply no confiable;
    # no contiene datos privados y no hace peticiones a sus destinos.
    # ------------------------------------------------------------
    def page(self):
        return BeautifulSoup('''<title>Anime ‹ Unión Fansub</title><div class="post_body">
        <a href="https://torrent.unionfansub.com/details.php?id=12345&amp;hit=1">Torrent</a>
        <div class="portada"><img src="https://galeria.unionfansub.com/cover.jpg"></div>
        <div><strong>Secuela:</strong><a href="showthread.php?tid=200">Movie</a></div>
        <div><strong>Otros Fansubs:</strong><span><a href="showthread.php?tid=201">Fansub</a>
        <a href="https://evil.test/showthread.php?tid=202">Bad</a>
        <a href="https://user:pass@foro.unionfansub.com/showthread.php?tid=203">Bad</a></span></div>
        <a href="https://[invalid">Malformed</a></div>
        <div class="post_body"><strong>Secuela:</strong><a href="showthread.php?tid=999">Reply</a></div>''', 'lxml')

    # ------------------------------------------------------------
    # Aristas tipadas y deduplicadas, sin queryprivada ni reply; un torrent ajeno
    # invalida observación completa. No asigna identidad ni incrementa temporada.
    # ------------------------------------------------------------
    def test_relations_are_scoped_and_verified(self):
        url = 'https://foro.unionfansub.com/showthread.php?tid=100'
        result = forum_observation(self.page(), url, '12345')
        self.assertEqual([r['thread_id'] for r in result['relations']], [200, 201])
        self.assertEqual(result['torrent_ids'], [12345])
        self.assertIsNone(forum_observation(self.page(), url, '999'))

    # ------------------------------------------------------------
    # El enlace de ayuda global nunca sirve como fallback del hilo del anime;
    # el enlace rotulado de descarga sí y sin parámetros externos/fragmento.
    # ------------------------------------------------------------
    def test_details_ignore_help_thread(self):
        indexer = UnionFansubIndexer()
        html = (Path(__file__).parent / 'fixtures/unionfansub/details_valid.html').read_text()
        html = re_without_forum(html)
        help_link = '<a href="https://foro.unionfansub.com/showthread.php?tid=20545">conectable</a>'
        self.assertIsNone(indexer._parse_ficha_snapshot(help_link + html, '12345').forum_url)
        direct = '<a title="Descarga Directa en el Foro" href="//foro.unionfansub.com/showthread.php?tid=100">Anime</a>'
        self.assertEqual(indexer._parse_ficha_snapshot(help_link + html + direct, '12345').forum_url,
                         'https://foro.unionfansub.com/showthread.php?tid=100')


# ------------------------------------------------------------
# Retira únicamente enlaces de foro de fixture pública sintética para simular
# ficha sin descarga directa. No modifica fichero ni resto del contrato HTML.
# ------------------------------------------------------------
def re_without_forum(html):
    soup = BeautifulSoup(html, 'lxml')
    for link in soup.select('a[href]'):
        if 'showthread.php' in link['href']:
            link.decompose()
    return str(soup)


class SeasonPersistenceTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = flow.IdentityFlowTests.asyncSetUp
    row = flow.IdentityFlowTests.row

    # ------------------------------------------------------------
    # Runner real sobre SQLite y Sonarr simulado: fallback+episodios+temporada
    # en mismo flujo, snapshot/hash intactos. Una segunda vuelta no hace red.
    # Proyección WebUI y XML publican canónico/S01del estado confirmado.
    # ------------------------------------------------------------
    async def test_campione_end_to_end_and_no_repeated_work(self):
        remote = flow.remote_series(259646, 'Campione!')
        self.remote.list_series.return_value = [remote]
        self.remote.get_series_by_tvdb_id.return_value = remote
        self.remote.get_series.return_value = remote
        self.remote.get_episodes.return_value = [flow.SonarrEpisode(sonarr_series_id=7, sonarr_episode_id=i,
            season_number=1, episode_number=i) for i in range(1, 14)]
        title = '[Union Fansub | Test] Campione!: Matsurowanu Kamigami to Kamigoroshi no Maou'
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'a')
            row.original_title = title
            row.tracker_title = title
            row.file_entries_json = json.dumps(files(13))
            row.info_hash = 'a' * 40
            session.add(row); session.commit()
        result = await self.runner.process(['a'])
        row = self.row('a')
        self.assertEqual(result['processed'], 1)
        self.assertEqual((row['identification_status'], row['parsed_season']), ('ready', 1))
        self.assertEqual((row['original_title'], row['info_hash']), (title, 'a' * 40))
        from services.metadata.presentation import torrent_projection
        from api.torznab.torznab import generate_torznab_xml
        from xml.etree import ElementTree as ET
        with Session(self.engine) as session:
            dto = torrent_projection(session.get(TorrentCache, 'a'), session)
        self.assertEqual(dto['display_title'], 'Campione! S01')
        xml = generate_torznab_xml([dict(guid='a', title=dto['publication_title'], size_bytes=4096,
            tvdb_id=dto['tvdb_id'], parsed_season=dto['parsed_season'])], '')
        item = ET.fromstring(xml).find('./channel/item')
        attrs = {(node.get('name'), node.get('value')) for node in item.findall('{http://torznab.com/schemas/2015/feed}attr')}
        self.assertIn(('tvdbid', '259646'), attrs)
        self.assertIn(('season', '1'), attrs)
        calls = self.remote.get_episodes.await_count
        await self.runner.process()
        self.assertEqual(self.remote.get_episodes.await_count, calls)  # b no coincide con Campione
        calls = self.remote.get_episodes.await_count
        await self.runner.process()
        self.assertEqual(self.remote.get_episodes.await_count, calls)

    # ------------------------------------------------------------
    # Película cuyo título Sonarr escribe de otra forma: el nombre exacto de la serie más año y
    # duración del hilo acreditan serie y episodio. Sin duración queda sin identificar. La
    # duración llega de Sonarr, se guarda aparte y se sustituye al volver a sincronizar.
    # ------------------------------------------------------------
    async def test_movie_identified_by_year_and_length(self):
        remote = flow.remote_series(259646, 'Campione!')
        self.remote.list_series.return_value = [remote]
        self.remote.get_series_by_tvdb_id.return_value = remote
        self.remote.get_series.return_value = remote
        special = lambda number, title, year, minutes: flow.SonarrEpisode(sonarr_series_id=7, sonarr_episode_id=90 + number,
            season_number=0, episode_number=number, title=title, air_date=date(year, 6, 1), runtime=minutes)
        batch = [flow.SonarrEpisode(sonarr_series_id=7, sonarr_episode_id=i, season_number=1, episode_number=i, runtime=24)
                 for i in range(1, 14)] + [special(1, 'Crimson Lord', 2019, 60), special(2, 'Eternity Hall', 2017, 55)]
        self.remote.get_episodes.return_value = batch
        forum = dict(verified=True, work_year=2019, episode_count=1)
        with Session(self.engine) as session:
            for guid, extra in (('a', dict(episode_minutes=61)), ('b', {})):
                row = session.get(TorrentCache, guid)
                row.original_title = row.tracker_title = 'Campione! Movie 2: Guren no Ou'
                row.file_entries_json = json.dumps([dict(path='Campione! Movie 2.mkv')])
                row.tracker_metadata_json = json.dumps({'forum': forum | extra})
                session.add(row)
            session.commit()
        await self.runner.process(['a', 'b'])
        row = self.row('a')
        self.assertEqual((row['identification_status'], row['parsed_season'], row['covered_episode_start']), ('ready', 0, 1))
        self.assertEqual(self.row('b')['identification_status'], 'blocked')
        with Session(self.engine) as session:
            self.assertEqual(special_minutes(session, row['series_id']), {1: 60, 2: 55})
            replace_episodes(session, session.get(Series, row['series_id']), batch[:-1])
            session.commit()
            self.assertEqual(special_minutes(session, row['series_id']), {1: 60})

    # ------------------------------------------------------------
    # Scopes se preservan desde respuesta Sonarr, se exportan/restauran como
    # metadatos no acreditados y se eliminan con su maestro por FK. Sin red.
    # ------------------------------------------------------------
    async def test_alias_scopes_portability_and_authority(self):
        item = parse_series(dict(id=7, tvdbId=101, title='Anime', alternateTitles=[
            dict(title='Anime 2', seasonNumber=-1, sceneSeasonNumber=2)],
            seasons=[dict(seasonNumber=1), dict(seasonNumber=2)]), library=True, validate_url=(
                # ------------------------------------------------------------
                # Validador de URL de prueba: recibe el valor remoto y devuelve
                # None sin red; aísla el contrato de numeración que está
                # verificando parse_series.
                # ------------------------------------------------------------
                lambda value: None
            ))
        with catalog_session(self.engine, write=True) as session:
            identifier = store_series(session, item)
            self.assertEqual(session.exec(select(SeriesSeasonAlias)).one().scene_season_number, 2)
            torrent = session.get(TorrentCache, 'a')
            torrent.tracker_metadata_json = json.dumps({'version': 1, 'forum': forum_observation(
                ForumObservationTests().page(), 'https://foro.unionfansub.com/showthread.php?tid=100', '12345')})
            session.add(torrent)
        payload = export_catalog(self.engine)
        with tempfile.TemporaryDirectory() as folder:
            other = create_sqlite_engine(Path(folder) / 'other.db')
            try:
                SQLModel.metadata.create_all(other)
                import_catalog(other, payload)
                with Session(other) as session:
                    self.assertEqual(session.exec(select(SeriesSeasonAlias)).one().scene_season_number, 2)
                    self.assertEqual(session.exec(select(Series)).one().origin, 'imported')
                    restored = json.loads(session.get(TorrentCache, 'a').tracker_metadata_json)['forum']
                    self.assertEqual([entry['thread_id'] for entry in restored['relations']], [200, 201])
                    session.delete(session.exec(select(Series)).one()); session.commit()
                    self.assertEqual(session.exec(select(SeriesSeasonAlias)).all(), [])
            finally:
                other.dispose()

    # ------------------------------------------------------------
    # Una normalización automática de identidad ready usa archivos actuales;
    # edición concurrente invalida snapshot y propiedad manual impide escritura.
    # ------------------------------------------------------------
    async def test_file_guard_and_manual_protection(self):
        await self.runner.process(['a'])
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'a'); row.normalization_status = 'pending'
            session.add(row); session.commit()
        snapshot = prepare_normalization(self.engine, 'a')
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'a'); row.file_entries_json = json.dumps(files(1))
            session.add(row); session.commit()
        self.assertFalse(commit_normalization(self.engine, snapshot))
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'a'); row.normalization_source = 'manual'; row.parsed_season = 0
            session.add(row); session.commit()
        self.assertFalse(commit_normalization(self.engine, prepare_normalization(self.engine, 'a')))
        self.assertEqual(self.row('a')['parsed_season'], 0)

    # ------------------------------------------------------------
    # Episodios idénticos no reabren trabajo; cambio real despierta normalización
    # sin reidentificar. Decision manual de otra ficha queda protegida.
    # ------------------------------------------------------------
    async def test_catalog_changes_requeue_only_automatic_normalization(self):
        await self.runner.process(['a', 'b'])
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'b'); row.normalization_source = 'manual'
            session.add(row); session.commit()
        result = await self.catalog.resolve(101, force=True, episodes=True)
        self.assertTrue(result['success'])
        self.assertEqual(self.row('a')['normalization_status'], 'ready')
        self.remote.get_episodes.return_value.append(flow.SonarrEpisode(sonarr_series_id=7,
            sonarr_episode_id=100, season_number=1, episode_number=2))
        await self.catalog.resolve(101, force=True, episodes=True)
        self.assertEqual(self.row('a')['normalization_status'], 'pending')
        self.assertEqual(self.row('a')['identification_status'], 'ready')
        self.assertEqual(self.row('b')['normalization_status'], 'ready')
        calls = self.remote.get_episodes.await_count
        await self.runner.process()
        self.assertEqual(self.remote.get_episodes.await_count, calls)
        self.assertEqual(self.row('a')['normalization_status'], 'ready')

    # ------------------------------------------------------------
    # Validación de scopes acepta -1como desconocido pero nunca bool/número
    # negativo arbitrario. Fallo previo a SQL conserva el catálogo existente.
    # ------------------------------------------------------------
    async def test_invalid_alias_scopes_fail_before_persistence(self):
        for value in (True, -2, '2', 2**31):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_series(dict(id=7, tvdbId=101, title='Anime', alternateTitles=[
                    dict(title='Anime', sceneSeasonNumber=value)]), library=True, validate_url=(
                        # ------------------------------------------------------------
                        # Validador de URL de prueba: recibe el valor remoto y
                        # devuelve None sin red; aísla el contrato de numeración
                        # que está verificando parse_series.
                        # ------------------------------------------------------------
                        lambda url: None
                    ))
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(SeriesSeasonAlias)).all(), [])

    # ------------------------------------------------------------
    # Rehydrate explícito vuelve a calcular reglas sobre ficha sin reidentificar
    # y limpia URL de ayuda cuya ausencia fue observada. Normalización manual
    # conserva estado/temporada; datos desconocidos no se borran por omisión.
    # ------------------------------------------------------------
    async def test_rehydrate_reopens_season_and_clears_invalid_thread(self):
        from api.ui import torrents as api
        from datetime import datetime, timezone
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'a')
            row.source_guid = '12345'; row.tracker_title = 'Anime'; row.forum_url = 'https://foro.unionfansub.com/showthread.php?tid=20545'
            row.normalization_status = 'ready';session.add(row);session.commit()
        payload = dict(structurally_valid=True, scraped_from_tracker=True, source_guid='12345', tracker_title='Anime',
            size_bytes=1234, forum_url=None, observed_fields=['source_guid', 'tracker_title', 'size_bytes', 'forum_url'])
        with patch.object(api, 'engine', self.engine):
            self.assertTrue(api._merge_rehydrate_payload('a', payload, datetime.now(timezone.utc))[0])
        self.assertIsNone(self.row('a')['forum_url'])
        self.assertEqual(self.row('a')['normalization_status'], 'pending')


class ForumFetchTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Una sola respuesta aporta portada y relaciones; ninguna arista dispara
    # red. Un primer post sin el GUID esperado no presta la portada del hilo.
    # ------------------------------------------------------------
    async def test_single_fetch_collects_relations(self):
        import httpx
        indexer = UnionFansubIndexer()
        html = str(ForumObservationTests().page())
        url = 'https://foro.unionfansub.com/showthread.php?tid=100'
        client = AsyncMock()
        client.get.return_value = httpx.Response(200, text=html, request=httpx.Request('GET', url))
        observation = {}
        with patch('core.app.indexers.unionfansub.paced_get', new=AsyncMock(side_effect=client.get)) as get:
            poster = await indexer.get_poster(url, 'fake-cookie', client=client,
                source_guid='12345', observation=observation)
            self.assertEqual(poster, 'https://galeria.unionfansub.com/cover.jpg')
            self.assertEqual(len(observation['relations']), 2)
            self.assertEqual(get.await_count, 1)
            self.assertIsNone(await indexer.get_poster(url, 'fake-cookie', client=client, source_guid='999'))


class LaxerCoverageTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Un episodio «N.5» es un resumen (especial) y no rompe la parte de
    # temporada; un arco con numeración absoluta que cae entero en una temporada se
    # publica como rango, y el rango declarado en el título debe coincidir.
    # ------------------------------------------------------------
    def test_half_episode_and_absolute_arc(self):
        rows = episodes({1: 23})
        for row in rows:
            row['absolute_number'] = row['episode_number']
            if row['episode_number'] in (11, 23):
                row['finale_type'] = 'midseason' if row['episode_number'] == 11 else 'season'
        catalog = dict(seasons=[1], episodes=rows)
        second = [dict(path=f'Anime - {n:02d} [1080p].mkv') for n in range(12, 24)] + [dict(path='Anime - 17.5 [1080p].mkv')]
        found = resolve_season('Anime Part 2', '', files=second, names=['Anime'], **catalog)
        self.assertEqual((found.number, found.start, found.end, found.reason), (1, 12, 23, 'temporada_con_especiales'))
        long_rows = episodes({1: 30, 2: 40})
        for row in long_rows:
            row['absolute_number'] = row['episode_number'] + (30 if row['season_number'] == 2 else 0)
        catalog = dict(seasons=[1, 2], episodes=long_rows)
        arc = [dict(path=f'Anime - {n:03d} - [G].mkv') for n in range(35, 46)]
        found = resolve_season('Anime - Arco 03 [035-045]', '', files=arc, names=['Anime'], **catalog)
        self.assertEqual((found.number, found.start, found.end, found.reason), (2, 5, 15, 'arco_por_rango'))
        self.assertEqual(resolve_season('Anime - Arco 03 [035-046]', '', files=arc, names=['Anime'], **catalog).number, -1)
        self.assertEqual(resolve_season('Otra Cosa - Arco 03', '', files=arc, names=['Anime'], **catalog).number, -1)
        crossing = [dict(path=f'Anime - {n:03d}.mkv') for n in range(25, 36)]
        self.assertEqual(resolve_season('Anime - Arco 02', '', files=crossing, names=['Anime'], **catalog).number, -1)
        ambiguous = [dict(path=f'Anime - {n:02d}.mkv') for n in range(1, 13)]
        self.assertEqual(resolve_season('Anime', '', files=ambiguous, names=['Anime'], **catalog).number, -1)

    # ------------------------------------------------------------
    # Un arco con rango declarado en el título y sin lista de archivos (vista previa
    # o ficha aún sin raspar) no tiene vídeos con los que contrastar el rango: se
    # abstiene en lugar de fallar al calcular el mínimo de una lista vacía.
    # ------------------------------------------------------------
    def test_declared_arc_range_without_files(self):
        rows = episodes({1: 30, 2: 40})
        for row in rows:
            row['absolute_number'] = row['episode_number'] + (30 if row['season_number'] == 2 else 0)
        catalog = dict(seasons=[1, 2], episodes=rows)
        for files in (None, []):
            found = resolve_season('Anime - Arco 03 [035-045]', '', files=files, names=['Anime'], **catalog)
            self.assertEqual(found.number, -1)

    # ------------------------------------------------------------
    # Hilo raíz del árbol del foro acredita S1 (o su primer bloque) si el año
    # de la obra coincide con el estreno de S1 y el título no declara temporada; con
    # año lejano o ausente, o sin raíz, se abstiene.
    # ------------------------------------------------------------
    def test_forum_root_first_season(self):
        rows = episodes({1: 25, 2: 12})
        for row in rows:
            row['air_date'] = '2022-04-09' if row['season_number'] == 1 else '2023-10-07'
            if row['season_number'] == 1 and row['episode_number'] in (12, 25):
                row['finale_type'] = 'midseason' if row['episode_number'] == 12 else 'season'
        catalog = dict(seasons=[1, 2], episodes=rows)
        found = resolve_season('Anime', '', files=files(12), forum_root=True, work_year=2022, **catalog)
        self.assertEqual((found.number, found.start, found.end, found.reason), (1, 1, 12, 'foro_raiz_del_arbol'))
        full = resolve_season('Anime', '', files=files(25, extras=['Anime NCOP.mkv']), forum_root=True,
                              work_year=2022, **catalog)
        self.assertEqual((full.number, full.start), (1, None))
        # Un spin-off corto bajo la raíz (2 vídeos) no es un rango de S1.
        self.assertEqual(resolve_season('Anime-tan', '', files=files(2), forum_root=True, work_year=2022,
                                        **catalog).number, -1)
        # Cour reiniciado sin «Parte N» más un especial: ambiguo, no se publica.
        restarted = [dict(path=f'Anime S2 - {n:02d}.mkv') for n in range(1, 7)] + [dict(path='Anime S2 - 01.5.mkv')]
        rows2 = episodes({1: 12, 2: 12})
        for row in rows2:
            if row['season_number'] == 2 and row['episode_number'] in (6, 12):
                row['finale_type'] = 'midseason' if row['episode_number'] == 6 else 'season'
        self.assertEqual(resolve_season('Anime Season 2', '', files=restarted, seasons=[1, 2], episodes=rows2).number, -1)
        for root, year in ((False, 2022), (True, 2025), (True, None)):
            self.assertEqual(resolve_season('Anime', '', files=files(12), forum_root=root, work_year=year,
                                            **catalog).number, -1)
        # La temporada declarada en el título manda sobre la raíz del foro.
        declared = resolve_season('Anime 2nd Season', '', files=files(12), forum_root=True, work_year=2022, **catalog)
        self.assertEqual((declared.number, declared.reason), (2, 'evidencia_contrastada'))

    # ------------------------------------------------------------
    # Un vídeo único sin marca de especial se publica como el episodio S00 cuyo
    # título nombra; sin coincidencia sigue sin temporada.
    # ------------------------------------------------------------
    def test_single_video_named_special(self):
        rows = episodes({1: 12, 0: 2})
        rows[-2]['title'], rows[-1]['title'] = 'Road to Hero', 'Otra Historia Distinta'
        catalog = dict(seasons=[0, 1], episodes=rows)
        found = resolve_season('Anime: Road to Hero', '', files=[dict(path='Anime - Road to Hero [BD].mkv')],
                               names=['Anime'], **catalog)
        self.assertEqual((found.number, found.start, found.reason), (0, 1, 'especial_con_episodio'))
        other = resolve_season('Anime: Una Película Nueva', '', files=[dict(path='Anime - Nueva [BD].mkv')],
                               names=['Anime'], **catalog)
        self.assertEqual(other.number, -1)

    # ------------------------------------------------------------
    # Una temporada emitida lejos del año de la obra del foro no se acredita
    # (spin-off con su propia S01 del mismo tamaño); dentro de ±1 año sí.
    # ------------------------------------------------------------
    def test_work_year_far_from_season_is_rejected(self):
        rows = episodes({1: 13, 2: 25})
        for row in rows:
            row['air_date'] = '2016-04-03' if row['season_number'] == 1 else '2017-04-01'
        catalog = dict(seasons=[1, 2], episodes=rows)
        spin = [dict(path=f'Anime.Spin.S01E{n:02d}.mkv') for n in range(1, 14)]
        found = resolve_season('Anime: Spin', '', files=spin, work_year=2025, **catalog)
        self.assertEqual((found.number, found.reason), (-1, 'año_de_obra_incompatible'))
        self.assertEqual(resolve_season('Anime', '', files=spin, work_year=2017, **catalog).number, 1)
        self.assertEqual(resolve_season('Anime', '', files=spin, **catalog).number, 1)
