"""Contratos de cierre beta: datos portables, audio, especiales y feed efímero."""

import ast
import asyncio
import copy
import hashlib
import json
from pathlib import Path
import signal
from types import SimpleNamespace
import unittest
from xml.etree import ElementTree as ET
from unittest.mock import patch

import httpx
from sqlalchemy import inspect
from sqlmodel import Session, select

from core.app.catalog_format import COLLECTIONS, CatalogFormatError, canonical_bytes, decode_catalog, encode_catalog
from core.database.models import TorrentCache, TorrentCandidatePool, Series, SystemConfig
from services.metadata.season_resolution import audio_only, audio_only_snapshot, alias_seasons
from services.metadata.identity import identity_title
from services.metadata.specials import matching_specials, special_subtitle
from services.metadata.search_jobs import SearchJobs
from tests.database.test_m2_portability import sample_catalog
from tests import test_registration_rss as rss
from tests import test_forum_refinement as forum
import api.torznab.torznab as torznab


class DeploymentHardeningTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Envía solicitudes ASGI locales al reinicio con sesión ausente o simulada.
    # Stubs de sesión, JWT y cierre impiden escribir SQLite o terminar procesos.
    # ------------------------------------------------------------
    async def test_restart_requires_an_admin_session(self):
        import main
        from api.ui import system

        with (
            patch.object(main, "Session") as sessions,
            patch.object(main.jwt, "decode", return_value={"sub": "operador-simulado"}),
            patch.object(system, "force_restart") as shutdown,
        ):
            session = sessions.return_value.__enter__.return_value
            session.exec.return_value.first.return_value = SimpleNamespace(admin_password_hash=True)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://app.test") as client:
                denied = await client.post("/api/ui/system/restart")
                self.assertEqual(denied.status_code, 401)
                shutdown.assert_not_called()

                client.cookies.set("kitsunarr_session", "sesion-simulada")
                allowed = await client.post("/api/ui/system/restart")
                self.assertTrue(allowed.json()["success"])
                shutdown.assert_called_once_with()

    # ------------------------------------------------------------
    # Comprueba la señal que recibe el supervisor. Simula espera y envío para
    # que la prueba nunca termine el intérprete ni otro proceso.
    # ------------------------------------------------------------
    def test_restart_requests_a_graceful_shutdown(self):
        from api.ui import system

        with patch.object(system.time, "sleep"), patch.object(system.os, "kill") as send_signal:
            system.force_restart()
        send_signal.assert_called_once_with(system.os.getpid(), signal.SIGTERM)

    # ------------------------------------------------------------
    # Inspecciona el arranque fuente y el CMD real de Docker. El contrato exige
    # que ambos desactiven el registro de accesos y que la imagen copie su licencia.
    # Solo lee archivos versionados y analiza AST/JSON, sin arrancar Uvicorn.
    # ------------------------------------------------------------
    def test_source_and_docker_disable_uvicorn_access_logging(self):
        root = Path(__file__).resolve().parents[1]
        source = ast.parse((root / "main.py").read_text(encoding="utf-8"))
        run = next(node for node in ast.walk(source) if isinstance(node, ast.Call)
                   and isinstance(node.func, ast.Attribute) and node.func.attr == "run"
                   and isinstance(node.func.value, ast.Name) and node.func.value.id == "uvicorn")
        access_log = next(keyword.value for keyword in run.keywords if keyword.arg == "access_log")
        self.assertIs(access_log.value, False)

        dockerfile = (root / "dockerfile").read_text(encoding="utf-8").splitlines()
        command = json.loads(next(line.removeprefix("CMD ") for line in dockerfile if line.startswith("CMD ")))
        self.assertIn("--no-access-log", command)
        self.assertIn("COPY main.py VERSION LICENSE.txt ./", dockerfile)
        self.assertNotIn("COPY . .", dockerfile)


class PortableV2Tests(unittest.TestCase):
    # Archivo v1 inventado conserva checksum de TODAS las listas; conversión
    # descarta únicamente colecciones ajenas a v2 tras comprobar límites/conteos.
    def test_v1_original_integrity_before_discard(self):
        payload = json.loads(encode_catalog(sample_catalog()))
        self.assertEqual(payload['format_version'], 2)
        self.assertEqual(set(payload['data']), set(COLLECTIONS))
        payload['format_version'] = 1
        payload['data']['retired_auxiliary'] = [{'external_id': 123, 'title': 'Dato retirado'}]
        payload['counts']['retired_auxiliary'] = 1
        payload['checksum'] = hashlib.sha256(canonical_bytes({k: v for k, v in payload.items() if k != 'checksum'})).hexdigest()
        converted = decode_catalog(canonical_bytes(payload))
        self.assertEqual(converted.torrents[0].guid, 'UNF-test')
        self.assertEqual(set(converted.model_dump()), set(COLLECTIONS))
        payload['data']['retired_auxiliary'][0]['title'] = 'Corrompido'
        with self.assertRaisesRegex(CatalogFormatError, 'checksum'):
            decode_catalog(canonical_bytes(payload))

    # V2 no acepta listas desconocidas ni un v1 con conteos falsos aunque firme;
    # comprueba integridad de estructura en memoria, sin SQLite ni servicios.
    def test_unknown_v2_and_forged_v1_counts(self):
        for version in (1, 2):
            payload = json.loads(encode_catalog(sample_catalog()))
            payload['format_version'] = version
            payload['data']['retired_auxiliary'] = [{}]
            if version == 2:
                payload['counts']['retired_auxiliary'] = 1
            payload['checksum'] = hashlib.sha256(canonical_bytes({k: v for k, v in payload.items() if k != 'checksum'})).hexdigest()
            with self.assertRaises(CatalogFormatError):
                decode_catalog(canonical_bytes(payload))


class MediaEligibilityTests(unittest.TestCase):
    # Archivos observados solo audio se distinguen de ausencia/corrupción/archivo
    # comprimido y de listas con vídeo. No consulta multimedia ni descarta datos.
    def test_positive_audio_only(self):
        self.assertTrue(audio_only([{'path': '01.mka'}, {'path': 'extra.ass'}, {'path': 'cover.jpg'}]))
        for files in (None, [], [{'path': 'pack.zip'}], [{'path': '01.mka'}, {'path': 'pack.7z'}], [{'path': '01.mka'}, {'path': '02.mkv'}], [{}]):
            self.assertFalse(audio_only(files))
        self.assertFalse(audio_only_snapshot('not-json'))
        self.assertFalse(audio_only_snapshot(None))

    # La exclusión se aplica también al publicador XML directo. Un audio mantiene
    # identidad/temporada descriptiva en su DTO; no se altera la entrada recibida.
    def test_xml_excludes_audio_without_mutation(self):
        row = dict(guid='UNF-audio', title='Anime S02', tvdb_id='123', parsed_season=2,
                   size_bytes=4096, file_entries_json='[{"path":"01.mka"}]')
        before = copy.deepcopy(row)
        self.assertEqual(ET.fromstring(torznab.generate_torznab_xml([row], '')).findall('.//item'), [])
        self.assertEqual(row, before)
        self.assertEqual(identity_title('Kanojo Okarishimasu 3rd Season (Audio latino externo)'), 'Kanojo Okarishimasu')

    # El mismo marcador de temporada admite ordinal inglés o etiqueta Season,
    # pero un alias base nunca prueba S02 ni se mezclan números distintos.
    def test_equivalent_scoped_season_spellings(self):
        aliases = [dict(title='ReZero kara Hajimeru Isekai Seikatsu (Season 2)', season_number=None, scene_season_number=2)]
        self.assertEqual(alias_seasons('ReZero kara Hajimeru Isekai Seikatsu 2nd Season', aliases, {0, 1, 2}, []), {2})
        self.assertEqual(alias_seasons('ReZero kara Hajimeru Isekai Seikatsu', aliases, {0, 1, 2}, []), set())
        self.assertEqual(alias_seasons('ReZero kara Hajimeru Isekai Seikatsu Season 3', aliases, {0, 1, 2, 3}, []), set())


class SpecialEvidenceTests(unittest.TestCase):
    # Casos equivalentes a los fallos observados: película y MissingLink se
    # contrastan solo con S00 del padre y se conserva separación SteinsGate0.
    def test_specials_within_parent_only(self):
        cases = [
            ('The Quintessential Quintuplets Movie', ['The Quintessential Quintuplets'], 'The Quintessential Quintuplets the Movie'),
            ('Steins;Gate: Kyoukaimenjou no Missing Link - Divide By Zero', ['Steins;Gate'], 'Open the Missing Link -Divide by Zero-'),
            ('Steins;Gate: The Movie - Load Region of Déjà Vu', ['Steins;Gate'], 'Steins;Gate the Movie: Load Region of Déjà Vu'),
            ('Re:ZERO -Starting Life in Another World- The Frozen Bond', ['Re:ZERO -Starting Life in Another World-'], 'Frozen Bonds'),
        ]
        for title, names, episode in cases:
            with self.subTest(title=title):
                self.assertEqual(matching_specials(title, names, [dict(season_number=0, episode_number=1, title=episode)]), (1,))
                self.assertEqual(matching_specials(title, ['Different Anime'], [dict(season_number=0, episode_number=1, title=episode)]), ())
        self.assertIsNone(special_subtitle('Steins;Gate 0', ['Steins;Gate']))
        self.assertIsNone(special_subtitle('GATE Keepers', ['GATE']))


class EphemeralRSSProof(unittest.IsolatedAsyncioTestCase):
    setUp = rss.RegistrationRSSEndpointTests.setUp
    resolve = rss.RegistrationRSSEndpointTests.resolve
    scrape = rss.RegistrationRSSEndpointTests.scrape
    rss = rss.RegistrationRSSEndpointTests.rss

    # Usa endpoint y supervisor reales con listado simulado; no hay fichas,
    # candidatos/maestros nuevos ni wake/upsert, pero el feed contiene el ítem.
    async def test_rss_never_persists_or_wakes(self):
        with patch.object(torznab, 'wake_worker') as wake, patch.object(torznab, '_upsert_and_enrich_torznab_result') as write:
            response = await self.rss()
            self.assertEqual(len(ET.fromstring(response.body).findall('.//item')), 1)
            write.assert_not_called()
            wake.assert_not_called()
            with Session(self.engine) as session:
                for model in (TorrentCache, TorrentCandidatePool, Series):
                    self.assertEqual(session.exec(select(model)).all(), [])
                self.assertEqual(session.connection().exec_driver_sql('PRAGMA foreign_keys').scalar(), 1)
        self.release.set()

    # Un audio con tamaño válido no debe despertar RSS antes del primer vídeo:
    # se comprueba el callback de progreso real, sin esperas temporales ni red.
    async def test_audio_does_not_emit_feed_progress(self):
        from core.app.indexers.base import SearchResults
        from services.metadata.search import SearchContext
        emitted = []
        # ------------------------------------------------------------
        # Publica un audio externo y un vídeo válidos mediante consumo normal.
        # ------------------------------------------------------------
        async def scrape(query, cookie, **kwargs):
            for number, extension in ((1, 'mka'), (2, 'mkv')):
                await kwargs['on_result'](dict(guid=f'UNF-{number}', title='Anime', size_bytes=4096,
                    file_entries_json=json.dumps([{'path': '01.' + extension}])))
            return SearchResults()
        # ------------------------------------------------------------
        # Emisor sintético registra únicamente GUIDs que liberarían el feed.
        # ------------------------------------------------------------
        def emit(guid, projection):
            emitted.append(guid)
        with patch.object(self.indexer, 'search_for_context', side_effect=scrape), patch.object(torznab, 'wake_worker') as wake:
            await torznab._collect_torznab_search(SearchContext(),
                [dict(identifier='unionfansub', name='Union Fansub', cookie_string='')],
                'http://test', '', asyncio.get_running_loop().time() + 10, emit, persist=False)
            self.assertEqual(emitted, ['UNF-2'])
            wake.assert_not_called()

    # Esquema limpio sin tablas paralelas antiguas; runtime exige FKs. No se
    # comprueba una DB del usuario ni se realizan cambios de esquema históricos.
    async def test_runtime_integrity_and_catalog_tables(self):
        names = inspect(self.engine).get_table_names()
        self.assertTrue({'series', 'season', 'episode', 'torrentcache'} <= set(names))
        self.assertEqual(len([name for name in names if name.startswith('tvdb')]), 0)
        self.assertEqual(set(SystemConfig.model_fields) & {'tvdb_api_key', 'tvdb_token', 'tvdb_is_enabled'}, set())
        from core.database.engine import engine as runtime_engine
        with runtime_engine.connect() as connection:
            self.assertEqual(connection.exec_driver_sql('PRAGMA foreign_keys').scalar(), 1)

    # Buffer transitorio acotado incluso ante adaptador defectuoso; las ventanas
    # de paginación nunca conservan snapshots completos. close drena todo.
    async def test_transient_job_bound_and_no_window_payload(self):
        jobs = SearchJobs()
        self.addAsyncCleanup(jobs.close)
        # ------------------------------------------------------------
        # Emite más de la capacidad para demostrar poda explícita, no fuga.
        # ------------------------------------------------------------
        async def produce(emit, deadline):
            for number in range(200):
                emit(str(number), {'guid': str(number), 'size_bytes': 4096})
            return False, False
        result = await jobs.collect(b'ephemeral', produce, asyncio.get_running_loop().time() + 2,
            retain_results=True, window_key=b'page')
        self.assertEqual(len(result.results), 128)
        self.assertTrue(result.partial)
        self.assertFalse(jobs._windows)


class ForumAudioAnchorTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = forum.ForumPersistenceTests.asyncSetUp
    add_row = forum.ForumPersistenceTests.add_row

    # Mismo hilo/otrosfansubs no puede heredar una temporada de un audio externo;
    # conserva el ancla y la observación, pero no inventa cobertura de vídeo.
    async def test_audio_anchor_cannot_identify_video_pack(self):
        with Session(self.engine) as session:
            anchor = session.get(TorrentCache, 'UNF-1')
            anchor.file_entries_json = '[{"path":"01.mka"}]'
            session.add(anchor)
            session.commit()
        self.assertFalse(forum.apply_forum(self.engine, 'UNF-2'))
        with Session(self.engine) as session:
            self.assertIsNone(session.get(TorrentCache, 'UNF-2').series_id)
            self.assertIsNotNone(session.get(TorrentCache, 'UNF-1'))

    # Año+recuento+secuela scoped pueden acreditar S01 aunque exista precuela
    # narrativa, solo si su hilo observado coincide con un especial S00. Cambiar
    # esa observación invalida inmediatamente la evidencia derivada, sin worker.
    async def test_first_season_with_catalogued_special_prequel(self):
        from core.database.models import Season, Episode, SeriesSeasonAlias
        from services.metadata.forum_resolution import valid_evidence
        seen = forum.forum(200, [2], sequel=[(400, 'Anime 2nd Season')], year=2025, count=12)
        seen['relations'].append(dict(kind='precuela', thread_id=300, title='Anime The Frozen Bond'))
        predecessor = forum.forum(300, [3], year=2019, count=1)
        predecessor['title'] = 'Anime The Frozen Bond'
        self.add_row(3, predecessor, ready=True, season_files=1)
        with Session(self.engine) as session:
            session.add(Season(series_id=1, season_number=0))
            session.commit()
            session.add(Episode(series_id=1, season_number=0, episode_number=1, title='Frozen Bonds'))
            session.add(SeriesSeasonAlias(series_id=1, position=1, title='Anime (Season 2)', scene_season_number=2))
            row = session.get(TorrentCache, 'UNF-2')
            row.series_id = 1
            row.identification_status = 'ready'
            row.tracker_metadata_json = json.dumps({'forum': seen})
            session.add(row)
            session.commit()
            session.delete(session.get(TorrentCache, 'UNF-1'))
            session.commit()
        self.assertTrue(forum.apply_forum(self.engine, 'UNF-2'))
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-2')
            self.assertEqual(row.parsed_season, 1)
            self.assertTrue(valid_evidence(session, row))
            previous = session.get(TorrentCache, 'UNF-3')
            predecessor['title'] = 'Unrelated Anime Movie'
            previous.tracker_metadata_json = json.dumps({'forum': predecessor})
            session.add(previous)
            session.commit()
            self.assertFalse(valid_evidence(session, session.get(TorrentCache, 'UNF-2')))
