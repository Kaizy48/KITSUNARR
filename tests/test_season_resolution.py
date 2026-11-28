"""Regresiones de raíces, evidencia de temporada y relaciones sin rastreo."""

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
from services.metadata.catalog_store import store_series, replace_episodes
from services.metadata.identity import IdentityCandidate, progressive_identity, rank_variants
from services.metadata.normalization import normalize_release
from services.metadata.normalization_store import prepare_normalization, commit_normalization
from services.metadata.season_resolution import resolve_season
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
    # Única S01 con13vídeos permite Campione; S00 no impide episodios normales,
    # pero ausencia de vídeos o cantidad incompatible no inventa la temporada.
    # ------------------------------------------------------------
    def test_single_season_and_media_count(self):
        for known in ([1], [0, 1]):
            result = resolve_season('Campione!', '', seasons=known, episodes=episodes({1: 13, 0: 2}), files=files(13))
            self.assertEqual(result.number, 1)
        for observed in (None, [], files(12), files(13, extension='mka')):
            self.assertEqual(resolve_season('Campione!', '', seasons=[1], episodes=episodes({1: 13}), files=observed).number, -1)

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
    # GATE2no tiene equivalencia scene2en catálogo real; ReZeroPart2es parcial.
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
    # OP/EDse reconocen por nombre; vídeos desconocidos sobrantes y OVA/23β
    # no se ignoran como si fuesen extras cosméticos. No mezcla S00conS01.
    # ------------------------------------------------------------
    def test_extras_and_mixed_specials(self):
        catalog = dict(seasons=[0, 1], episodes=episodes({1: 12, 0: 2}))
        result = resolve_season('Anime S01', '', files=files(12, extras=['NCOP.mkv', 'NCED.mp4', 'sub.ass']), **catalog)
        self.assertEqual((result.number, result.extras), (1, 2))
        for extra in ('unknown.mkv', 'Anime OVA.mkv', 'Anime 23 β.mkv'):
            result = resolve_season('Anime S01', '', files=files(12, extras=[extra]), **catalog)
            self.assertEqual(result.number, -1)
            self.assertTrue(result.review)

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
