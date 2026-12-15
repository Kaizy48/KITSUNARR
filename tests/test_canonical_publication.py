"""Publicación canónica y relectura coherente, sin modificar snapshots/manuales."""

import asyncio
from datetime import datetime
import json
import shutil
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from fastapi import FastAPI, Response
import httpx
from sqlmodel import Session

import api.ui.torrents as ui
import api.torznab.torznab as torznab
from core.database.models import Series, TorrentCache
from core.app.indexers.base import SearchResults
from services.metadata.publication import compose_publication_title, canonical_display_title, sonarr_parser_title
from services.metadata.search_jobs import SearchJobs
from services.metadata.search import SearchContext, matches_search
from services.metadata.title_filter import title_match
from tests import test_identity_flow_m5 as fixtures
from tests import test_progressive_ingestion as ingestion

PREFIX = '[Union Fansub | RedLineSP] '
CANONICAL = 'The Quintessential Quintuplets'
NS = {'tz': 'http://torznab.com/schemas/2015/feed'}


class CanonicalFormatTests(unittest.TestCase):
    # El XML del ejemplo de #28 conserva temporada, audio y tamaño, quita la
    # dimensión no estándar y convierte la etiqueta legacy de subs. Sin red/DB.
    def test_issue_28_release_filter_and_sonarr_parser_title(self):
        name = 'Darling in the FranXX'
        self.assertFalse(title_match(name, 'My Dress-Up Darling Season 2')[0])
        context = SearchContext(tvdb_id=337017, season=1, episode=1)
        self.assertFalse(matches_search({'parsed_season': 2, 'original_title': name}, context))
        self.assertFalse(matches_search({'confirmed_tvdb_id': 403089, 'original_title': name}, context))
        original = PREFIX + name
        enriched = original + ' [H.264, 1440x810 (Blu-ray)] [Audio: Japonés, AAC] [Subs: Español (Castellano)] [MKV]'
        title = compose_publication_title(original, enriched, 337017, 1, canonical=name)
        pack = {'guid': 'example', 'size_bytes': 2**30, 'original_title': original, 'title': title,
                'confirmed_tvdb_id': 337017, 'tvdb_id': '337017', 'parsed_season': 1}
        self.assertTrue(matches_search(pack, context))
        item = ET.fromstring(torznab.generate_torznab_xml([pack], '')).find('./channel/item')
        sent = item.findtext('title')
        self.assertIn(name + ' S01 [tvdb-337017]', sent)
        self.assertIn('[Audio: Japanese, AAC]', sent)
        self.assertIn('[Subs: SUBESPCAST]', sent)
        self.assertIn('Blu-ray', sent)
        for discarded in ('1440x810', 'Castellano'):
            self.assertNotIn(discarded, sent)
        self.assertIn('[Subs: Español (Castellano)]', title)
        self.assertEqual(item.find('enclosure').get('length'), str(2**30))

    # ------------------------------------------------------------
    # Formatea subtítulos de snapshot y fallbacks legacy, tolera corrupción y
    # separa idiomas de audio. Comprueba deduplicación, solo lista conocida y
    # ausencia de marcadores cuando se declaran vacíos. Puro y sin servicios.
    # ------------------------------------------------------------
    def test_subtitle_projection_uses_observed_metadata_and_legacy_fallbacks(self):
        original = PREFIX + 'Anime [S01] [Audio: Japonés, AAC] [MKV Softsubs]'
        previous = original + ' [Subs: Español (Castellano)] [Subtítulos: Alemán]'
        cases = (
            (previous, {'technical': {'subtitles': '  Latino, INGLÉS, inglés, Ruso, unknown, Español  '}},
             ['Subs: Italiano'], '[Subs: SUBESPLAT, SUBENG, SUBRUS, SUBESP]'),
            (previous, '{invalid', '["Subs: Alemán", "Audio: Japonés", "Subs: Italiano"]',
             '[Subs: SUBDEU, SUBITA]'),
            (previous, None, None, '[Subs: SUBESPCAST, SUBDEU]'),
            (previous, {'technical': {'subtitles': ''}}, None, ''),
            (original, '{"technical":{"subtitles":"-, Desconocido"}}', None, ''),
            (original, {'technical': {'subtitles': 'Catalán, Francés, Japonés, Portugués'}},
             None, '[Subs: SUBCAT, SUBFRA, SUBJPN, SUBPOR]'),
        )
        for title, metadata, tags, expected in cases:
            with self.subTest(expected=expected):
                sent = sonarr_parser_title(title, tracker_metadata=metadata, tags=tags)
                self.assertEqual(sent, ' '.join(
                    (original.replace('Japonés', 'Japanese'), expected)).strip())
                self.assertEqual(sonarr_parser_title(sent), sent)

    # ------------------------------------------------------------
    # Canónico solo con ID acreditado y válido; TVDB/S independientes. Conserva
    # fansub, técnica rara y S00/años; títulos originales no se modifican. Puro.
    # ------------------------------------------------------------
    def test_title_states_and_technical_blocks(self):
        original = PREFIX + 'Go-Toubun no Hanayome 2'
        source = original + ' [HEVC] [Audio: Japonés] [Subs: Español] [OGM]'
        technical = ' [HEVC] [Audio: Japonés] [Subs: Español] [OGM]'
        for identifier in (None, '355966'):
            for season in (-1, None, 0, 2, 2025):
                with self.subTest(identifier=identifier, season=season):
                    expected = PREFIX + (CANONICAL if identifier else 'Go-Toubun no Hanayome 2')
                    expected += f' S{season:02d}' if season is not None and season >= 0 else ''
                    expected += ' [tvdb-355966]' if identifier else ''
                    self.assertEqual(compose_publication_title(original, source, identifier, season,
                        canonical=CANONICAL), expected + technical)
        for identifier in (False, 0, -1, 'invalid', 1.5):
            self.assertNotIn(CANONICAL, compose_publication_title(original, source, identifier, canonical=CANONICAL))
        self.assertEqual(original, PREFIX + 'Go-Toubun no Hanayome 2')

    # ------------------------------------------------------------
    # La temporada va suelta tras el nombre y antes de [tvdb-N]. Con [Snn] al
    # final, Sonarr 4.0.20 leía 100/365/467 o «Part 2» como episodio absoluto
    # (barrido 2026-11-28). Nombres y fansubs con cifras conservan su texto. Puro.
    # ------------------------------------------------------------
    def test_season_marker_follows_name_for_sonarr_anime_parser(self):
        cases = (('The 100 Girlfriends Who Really, Really, Really, Really, REALLY Love You', 432050, 1),
                 ('365 Days to the Wedding', 433584, 1), ('86 EIGHTY-SIX', 378609, 2))
        for name, identifier, season in cases:
            with self.subTest(name=name):
                title = compose_publication_title('[Union Fansub | Yokosuka-467] ' + name,
                    '[Union Fansub | Yokosuka-467] ' + name + ' [H.264, 1080p (Web)] [MKV]', identifier, season,
                    canonical=name)
                self.assertEqual(title, f'[Union Fansub | Yokosuka-467] {name} S{season:02d} '
                                 f'[tvdb-{identifier}] [H.264, 1080p (Web)] [MKV]')
                self.assertNotIn('[S0', title)

    # ------------------------------------------------------------
    # Parte de temporada: rango multiepisodio con la E repetida (`S01E13-E25`), un
    # episodio suelto `S00E04`; un rango roto se ignora y queda la temporada. El XML
    # anuncia los episodios del rango y la búsqueda compara el episodio pedido con él.
    # ------------------------------------------------------------
    def test_season_part_publication_and_search(self):
        title = compose_publication_title(PREFIX + 'Alias', PREFIX + 'Alias [MKV]', 405920, 1,
                                          canonical='SPY x FAMILY', episodes=(13, 25))
        self.assertEqual(title, PREFIX + 'SPY x FAMILY S01E13-E25 [tvdb-405920] [MKV]')
        self.assertEqual(canonical_display_title('SPY x FAMILY', 0, (4, 4)), 'SPY x FAMILY S00E04')
        for broken in ((25, 13), (13,), ('13', 25), None):
            self.assertEqual(canonical_display_title('Serie', 1, broken), 'Serie S01')
        row = dict(guid='x', size_bytes=4096, original_title=PREFIX + 'Alias Part 2', title=title,
                   parsed_season=1, covered_episodes=[13, 25], tvdb_id='405920', confirmed_tvdb_id=405920,
                   normalization_status='ready', season_evaluated=True)
        item = ET.fromstring(torznab.generate_torznab_xml([row], '')).find('./channel/item')
        values = [(node.get('name'), node.get('value')) for node in item.findall('tz:attr', NS)]
        self.assertEqual([value for key, value in values if key == 'episode'], [str(i) for i in range(13, 26)])
        self.assertTrue(matches_search(row, SearchContext(tvdb_id=405920, season=1, episode=13)))
        self.assertFalse(matches_search(row, SearchContext(tvdb_id=405920, season=1, episode=1)))
        self.assertTrue(matches_search(row, SearchContext(tvdb_id=405920, season=1)))

    # ------------------------------------------------------------
    # Corchetes legítimos, Unicode y delimitadores HTML/XML del nombre oficial
    # no se eliminan ni ejecutan; marcadores obsoletos se sustituyen una sola vez.
    # Sin snapshot utilizable, canónico acreditado sigue siendo publicable.
    # ------------------------------------------------------------
    # Bloques de vídeo sucios (rangos por resolución, varias resoluciones pegadas, DAR,
    # `1280*720`) se reducen a `CÓDEC, NNNp (Origen)` para que Sonarr no los lea como
    # episodios absolutos; los bloques limpios conservan la adaptación previa. Toda
    # dimensión pasa a NNNp (también erratas) y el origen «Web» se publica como WEB-DL.
    # ------------------------------------------------------------
    def test_messy_video_blocks_collapse_for_sonarr(self):
        cases = {
            '[H.264, 001-167: 656x480167-265: 864x480266-366: 1280x720 (Web)]': '[H.264, 720p (WEB-DL)]',
            '[H.264, 1-79: 48080-500: 1080 (Web)]': '[H.264, 1080p (WEB-DL)]',
            '[H.264, 704x480 (DVD) (001-053) (4:3)712x480 (DVD) (054-151) (16:9)1920x1080 (BD) (Blu-ray)]':
                '[H.264, 1080p (Blu-ray)]',
            '[H.264, 704x480 (DAR: 704x528) (DVD)]': '[H.264, 480p (DVD)]',
            '[H.264, 1280*720 (Blu-ray)]': '[H.264, 720p (Blu-ray)]',
            '[H.264, 1920x1080p (Web)]': '[H.264, 1080p (WEB-DL)]',
            '[H.264, 1920x1080 (Blu-ray)]': '[H.264, 1080p (Blu-ray)]',
            '[H.264, 720x480 (DVD)]': '[H.264, 480p (DVD)]',
            '[H.264, 192x1080 (Web)]': '[H.264, 1080p (WEB-DL)]',
            '[H.264, 1920x180 (Web)]': '[H.264, 1080p (WEB-DL)]',
            '[H.264, 1280x1720 (Web)]': '[H.264, 720p (WEB-DL)]',
            '[H.264, 1920x816 (Blu-ray)]': '[H.264, 1080p (Blu-ray)]',
            '[H.264, 1440x810 (Web)]': '[H.264, 720p (WEB-DL)]',
            '[H.264, 999x999 (Web)]': '[H.264, (WEB-DL)]',
            '[H.264, (Web)]': '[H.264, (WEB-DL)]',
            '[HEVC, 3840x2160 (Blu-ray4K)]': '[HEVC, 2160p (Blu-ray 4K)]',
            '[Web]': '[Web]',
            '[Black Clover - Arco 04] [040-051]': '[Black Clover - Arco 04] [040-051]',
        }
        for block, expected in cases.items():
            with self.subTest(block=block):
                self.assertEqual(sonarr_parser_title('Anime S01 ' + block), 'Anime S01 ' + expected)

    # ------------------------------------------------------------
    def test_legitimate_brackets_and_generated_markers(self):
        canonical = '[Oshi no Ko] & Café ]]><script>alert(1)</script>'
        title = compose_publication_title(PREFIX + 'Alias [tvdb-999] [S99]',
            PREFIX + 'Alias [tvdb-999] [S99] [MKV]', 123, 0, canonical=canonical)
        self.assertEqual(title, PREFIX + canonical + ' S00 [tvdb-123] [MKV]')
        self.assertEqual(canonical_display_title(canonical, 0), canonical + ' S00')
        xml = torznab.generate_torznab_xml([dict(guid='x', title=title, size_bytes=4096)], '')
        self.assertEqual(ET.fromstring(xml).findtext('./channel/item/title'), title)
        self.assertEqual(compose_publication_title('', '', 123, canonical='Official'), 'Official [tvdb-123]')

    # ------------------------------------------------------------
    # Canonizar no elimina atributos de episodios/rangos explícitos del snapshot.
    # Tampoco se extraen episodios falsos de un nombre oficial con E99.
    # ------------------------------------------------------------
    def test_xml_numbers_come_from_snapshot_and_current_season(self):
        row = dict(guid='x', size_bytes=4096, original_title=PREFIX + 'Alias S01E01-E12',
            title=PREFIX + 'Official E99 [tvdb-123] [S02]', parsed_season=2, tvdb_id='123')
        item = ET.fromstring(torznab.generate_torznab_xml([row], '')).find('./channel/item')
        values = [(node.get('name'), node.get('value')) for node in item.findall('tz:attr', NS)]
        self.assertIn(('season', '2'), values)
        self.assertEqual([value for key, value in values if key == 'episode'], [str(i) for i in range(1, 13)])
        self.assertNotIn(('episode', '99'), values)

    # ------------------------------------------------------------
    # Node/DOM controlado verifica títulos, filtros, storage de GUIDs, restauración
    # actual sin tracker y carrera contra búsqueda nueva. Sin navegador ni red real.
    # ------------------------------------------------------------
    @unittest.skipUnless(shutil.which('node'), 'Node necesario para el contrato JavaScript.')
    def test_frontend_canonical_and_saved_search_contract(self):
        result = subprocess.run(['node', 'tests/fixtures/canonical_publication.cjs'],
            capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class CanonicalDTOTests(unittest.IsolatedAsyncioTestCase):
    # Solo fixture SQL/cliente aislados; no hereda sus tests ni consulta servicios.
    asyncSetUp = fixtures.IdentityFlowTests.asyncSetUp

    # Pausa HTTP durante un reproceso determinista. El XML de la misma fila
    # conserva su decisión mientras se calcula y después. Una edición posterior
    # invalida la temporada antes de resolver de nuevo. No ejecuta IA ni red.
    async def test_issue_36_published_season_stays_during_recheck(self):
        from core.app.catalog_io import catalog_session
        from services.metadata.changes import inputs, invalidate_inputs
        with catalog_session(self.engine, write=True) as session:
            row = session.get(TorrentCache, 'a')
            row.original_title = row.enriched_title = 'Anime S01'
            row.size_bytes = 4096
            session.add(row)
        await self.runner.process(['a'])
        entered, release = asyncio.Event(), asyncio.Event()
        episodes = self.remote.get_episodes.return_value

        # Detiene únicamente la lectura de episodios y devuelve su fixture.
        async def wait_for_release(_):
            entered.set()
            await release.wait()
            return episodes

        self.remote.get_episodes.side_effect = wait_for_release
        task = asyncio.create_task(self.runner.process(['a']))
        with patch.object(torznab, 'engine', self.engine):
            try:
                await asyncio.wait_for(entered.wait(), 3)
                during, = torznab._refresh_torznab_results([{'guid': 'a'}])
                self.assertEqual((during['tvdb_id'], during['parsed_season']), ('101', 1))
                self.assertIn(' S01 [tvdb-101]', torznab.generate_torznab_xml([during], 'Anime'))
            finally:
                release.set()
                await task
            final, = torznab._refresh_torznab_results([{'guid': 'a'}])
            self.assertEqual((final['tvdb_id'], final['parsed_season']), ('101', 1))
            with catalog_session(self.engine, write=True) as session:
                row = session.get(TorrentCache, 'a')
                before = inputs(row)
                row.original_title = 'Otro título'
                invalidate_inputs(session, row, before)
            edited, = torznab._refresh_torznab_results([{'guid': 'a'}])
            self.assertIsNone(edited['tvdb_id'])
            self.assertEqual(edited['parsed_season'], -1)

    # ------------------------------------------------------------
    # Crea autoridad sintética para probar proyección, no identificación. Vincula
    # filas ya existentes y conserva título manual/snapshot; nunca hay HTTP.
    # ------------------------------------------------------------
    def link(self, *, imported=False):
        with Session(self.engine) as session:
            series = Series(tvdb_id=355966, title=CANONICAL, origin='imported' if imported else 'sonarr_library',
                sonarr_series_id=None if imported else 7, in_sonarr_library=None if imported else True,
                identity_verified_at=None if imported else datetime(2026, 1, 1))
            session.add(series)
            session.flush()
            for guid in ('a', 'b'):
                row = session.get(TorrentCache, guid)
                row.original_title = PREFIX + 'Go-Toubun no Hanayome 2'
                row.enriched_title = row.original_title + ' [HEVC] [MKV]'
                row.tracker_title = 'Go-Toubun no Hanayome 2'
                row.size_bytes = 4096
                row.series_id = series.id
                row.identification_status = 'ready'
                row.normalization_status = 'ready'
                row.normalization_source = 'manual'
                row.normalized_title = 'Título personal intacto'
                row.normalization_updated_at = datetime(2026, 1, 1)
                row.parsed_season = 2
                session.add(row)
            session.commit()
            return series.id

    # ------------------------------------------------------------
    # API detalle, lector UI y lector XML usan mismo canónico actual; cambiar
    # Series.title se refleja sin rehidratar ni reidentificar el torrent. Read-only.
    # ------------------------------------------------------------
    async def test_canonical_reloads_and_preserves_manual_snapshot(self):
        series_id = self.link()
        with patch.object(ui, 'engine', self.engine), patch.object(torznab, 'engine', self.engine):
            with Session(self.engine) as session:
                before = session.get(TorrentCache, 'a').model_dump()
            detail = (await ui.get_torrent_detail('a'))['torrent']
            self.assertEqual(detail['canonical_title'], CANONICAL)
            self.assertEqual(detail['display_title'], CANONICAL + ' S02')
            self.assertEqual(detail['ai_translated_title'], 'Título personal intacto')
            self.assertIn(PREFIX + CANONICAL, detail['publication_title'])
            with Session(self.engine) as session:
                series = session.get(Series, series_id)
                series.title = '[Nuevo] Nombre oficial'
                session.add(series)
                session.commit()
            ui_rows = ui._refresh_interactive_search_results(['a'])
            xml_rows = torznab._refresh_torznab_results([{'guid': 'a', 'title': 'Obsoleto'}])
            self.assertEqual(ui_rows[0]['display_title'], '[Nuevo] Nombre oficial S02')
            self.assertIn('[Nuevo] Nombre oficial', xml_rows[0]['title'])
            self.assertEqual(ui_rows[0]['publication_title'], xml_rows[0]['title'])
            with Session(self.engine) as session:
                self.assertEqual(session.get(TorrentCache, 'a').model_dump(), before)

    # ------------------------------------------------------------
    # Detalle y RSS coinciden sobre el mismo GUID con tags originales, manuales
    # y borrados. Verifica conservación de técnica legible y título de origen,
    # y equivalencia al escapar XML. Usa SQLite de prueba y dos lectores reales.
    # ------------------------------------------------------------
    async def test_detail_and_torznab_share_exact_title_after_subtitle_edits(self):
        self.link()
        with patch.object(ui, 'engine', self.engine), patch.object(torznab, 'engine', self.engine):
            with Session(self.engine) as session:
                row = session.get(TorrentCache, 'a')
                row.enriched_title += ' [Audio: Japonés] [Subs: Español (Castellano)]'
                row.tracker_metadata_json = json.dumps({'technical': {'subtitles': 'Castellano'}})
                row.tags = json.dumps(['Subs: Español (Castellano)'])
                series = session.get(Series, row.series_id)
                series.title = CANONICAL + '\x00 ]]>'
                session.add_all([row, series])
                session.commit()
            for override, expected in ((None, 'SUBESPCAST'), ('["Subs: Inglés"]', 'SUBENG'), ('[]', None)):
                with self.subTest(override=override):
                    with Session(self.engine) as session:
                        row = session.get(TorrentCache, 'a')
                        row.tags_override = override
                        session.add(row)
                        session.commit()
                    detail = (await ui.get_torrent_detail('a'))['torrent']
                    results = torznab._refresh_torznab_results([{'guid': 'a'}])
                    xml = torznab.generate_torznab_xml(results, '')
                    published = ET.fromstring(xml).findtext('./channel/item/title')
                    self.assertEqual(detail['torznab_title'], published)
                    self.assertIn('[Audio: Japanese]', published)
                    self.assertIn(']]>', published)
                    self.assertNotIn('\x00', published)
                    if expected:
                        self.assertIn(f'[Subs: {expected}]', published)
                    else:
                        self.assertNotIn('[Subs:', published)
                    self.assertIn('[Subs: Español (Castellano)]', detail['publication_title'])
                    self.assertEqual(detail['tags'], override or detail['tracker_tags'])

    # ------------------------------------------------------------
    # Importado y desvínculo explícito no publican canónico/ID antiguo. Manual de
    # normalización se conserva en su campo, sin convertirse en identidad nueva.
    # ------------------------------------------------------------
    async def test_imported_or_unlinked_does_not_publish_canonical(self):
        self.link(imported=True)
        with patch.object(ui, 'engine', self.engine), patch.object(torznab, 'engine', self.engine):
            imported = ui._refresh_interactive_search_results(['a'])[0]
            self.assertIsNone(imported['canonical_title'])
            self.assertNotIn('[tvdb-', imported['publication_title'])
            with Session(self.engine) as session:
                session.flush()
                row = session.get(TorrentCache, 'a')
                row.series_id = None
                row.identity_source = 'manual'
                row.identification_status = 'not_found'
                row.tvdb_id = '999'
                row.tvdb_status = 'Listo'
                session.add(row)
                session.commit()
            unlinked = (await ui.get_torrent_detail('a'))['torrent']
            self.assertIsNone(unlinked['canonical_title'])
            self.assertIsNone(unlinked['tvdb_id'])
            self.assertNotIn('[tvdb-', unlinked['publication_title'])
            self.assertIn('Go-Toubun', unlinked['publication_title'])

    # ------------------------------------------------------------
    # API de restauración lee estado actual por lotes, deduplica/omite borrados y
    # no consulta tracker/qB. Rechaza bodies inválidos antes de leer SQL.
    # ------------------------------------------------------------
    async def test_cached_search_api_is_read_only_bounded_and_current(self):
        self.link()
        app = FastAPI()
        app.include_router(ui.router)
        with patch.object(ui, 'engine', self.engine), patch.object(ui.indexer_manager, 'get_indexer') as tracker, \
                patch.object(ui, 'get_torrent_telemetry') as telemetry:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                response = await client.post('/api/ui/search/cached', json={'guids': ['a', 'missing', 'a']})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers['cache-control'], 'no-store')
                rows = response.json()['results']
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['canonical_title'], CANONICAL)
                self.assertNotIn('download_url', rows[0])
                for body in ({'guids': ['a'] * 201}, {'guids': [1]}, {'guids': ['']}, {'guids': ['a' * 501]}):
                    invalid = await client.post('/api/ui/search/cached', json=body)
                    self.assertEqual(invalid.status_code, 422)
            tracker.assert_not_called()
            telemetry.assert_not_called()

    # ------------------------------------------------------------
    # Una ventana de paginación conserva GUIDs, no nombres. Página posterior
    # relee canónico cambiado sin arrancar otra búsqueda ni perder el marcador ID.
    # Producer bloqueado/cliente simulados; SQL real y cierre drena el trabajo.
    # ------------------------------------------------------------
    async def test_pagination_window_uses_current_canonical_title(self):
        series_id = self.link()
        jobs, release = SearchJobs(), asyncio.Event()
        self.addAsyncCleanup(jobs.close)
        calls = []

        # ------------------------------------------------------------
        # Entrega dos cache hits y mantiene búsqueda activa después de responder.
        # ------------------------------------------------------------
        async def search(query, cookie, **options):
            calls.append(query)
            rows = []
            for guid in ('a', 'b'):
                row = {'guid': guid, 'scraped_from_tracker': False}
                await options['on_result'](row)
                rows.append(row)
            await release.wait()
            return SearchResults(rows)

        indexer = SimpleNamespace(supports_progressive_results=True, search_for_context=search)
        app = SimpleNamespace(state=SimpleNamespace(search_jobs=jobs))
        with Session(self.engine) as session:
            from core.database.models import IndexerConfig
            session.add(IndexerConfig(identifier='unionfansub', name='Union Fansub'))
            session.commit()
        with patch.object(torznab, 'engine', self.engine), patch.object(torznab, 'SEARCH_SECONDS', .1), \
                patch.object(torznab.indexer_manager, 'get_indexer', return_value=indexer):
            first = await torznab.torznab_endpoint(SimpleNamespace(query_params={'q': 'Anime', 'limit': '1'},
                base_url='http://test/', app=app))
            self.assertIn(CANONICAL, ET.fromstring(first.body).findtext('./channel/item/title'))
            task = next(iter(jobs._jobs.values())).task
            with Session(self.engine) as session:
                series = session.get(Series, series_id)
                series.title = 'Nuevo nombre principal'
                session.add(series)
                session.commit()
            second = await torznab.torznab_endpoint(SimpleNamespace(
                query_params={'q': 'Anime', 'limit': '1', 'offset': '1'}, base_url='http://test/', app=app))
            self.assertEqual(len(calls), 1)
            self.assertIn('Nuevo nombre principal S02 [tvdb-355966]', ET.fromstring(second.body).findtext('./channel/item/title'))
            release.set()
            await task


class CanonicalDuringSearchTests(unittest.IsolatedAsyncioTestCase):
    # Reutiliza exclusivamente helpers del parser real/HTTP simulado del paso1.
    setUp = ingestion.ProgressiveIngestionTests.setUp
    client_factory = ingestion.ProgressiveIngestionTests.client_factory
    respond = ingestion.ProgressiveIngestionTests.respond
    fast_get = ingestion.ProgressiveIngestionTests.fast_get
    page_rows = ingestion.ProgressiveIngestionTests.page_rows
    has_next = ingestion.ProgressiveIngestionTests.has_next
    optional = ingestion.ProgressiveIngestionTests.optional

    # ------------------------------------------------------------
    # Identidad confirmada por otra tarea durante segunda página: la respuesta
    # final relee canónico. Repite en XML/JSON y comprueba estado persistido original.
    # ------------------------------------------------------------
    async def test_identity_during_scrape_is_visible_in_both_responses(self):
        self.page_count = 2
        for interactive in (False, True):
            with self.subTest(interactive=interactive):
                jobs = SearchJobs()
                self.addAsyncCleanup(jobs.close)

                # Simula solo commit del worker, mientras red de página2 espera;
                # no modifica snapshot y el lector final debe observar este commit.
                async def identify(page):
                    if page != 1:
                        return
                    with Session(self.engine) as session:
                        series = session.get(Series, 1)
                        if series is None:
                            series = Series(id=1, tvdb_id=355966, title=CANONICAL, origin='sonarr_library',
                                sonarr_series_id=7, in_sonarr_library=True, identity_verified_at=datetime(2026, 1, 1))
                            session.add(series)
                            session.flush()
                        row = session.get(TorrentCache, 'UNF-18258')
                        row.series_id = 1
                        row.identification_status = 'ready'
                        session.add(row)
                        session.commit()

                self.page_hook = identify
                request = SimpleNamespace(query_params={'q': ingestion.TITLE}, base_url='http://test/',
                    app=SimpleNamespace(state=SimpleNamespace(search_jobs=jobs)))
                result = await ui.interactive_ui_search(ingestion.TITLE, request) if interactive else await torznab.torznab_endpoint(request)
                if interactive:
                    first = next(row for row in result['results'] if row['guid'] == 'UNF-18258')
                    self.assertEqual(first['canonical_title'], CANONICAL)
                    self.assertIn(CANONICAL + ' [tvdb-355966]', first['publication_title'])
                else:
                    items = ET.fromstring(result.body).findall('./channel/item')
                    first = next(item for item in items if item.findtext('guid') == 'UNF-18258')
                    self.assertIn(CANONICAL + ' [tvdb-355966]', first.findtext('title'))
                    self.assertNotIn(CANONICAL + ' 2', first.findtext('title'))
                with Session(self.engine) as session:
                    self.assertIn(CANONICAL + ' 2', session.get(TorrentCache, 'UNF-18258').original_title)
                    for guid in ('UNF-18258', 'UNF-18259'):
                        session.delete(session.get(TorrentCache, guid))
                    session.commit()
