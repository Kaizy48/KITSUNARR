"""Regresiones con datos sintéticos equivalentes a la muestra del tracker."""

import asyncio
from datetime import date, datetime
import json
from pathlib import Path
import tempfile
import unittest
import httpx
from unittest.mock import AsyncMock, patch

from bs4 import BeautifulSoup
from sqlmodel import Session, SQLModel, select

from core.app.indexers.forum import forum_observation
from core.app.indexers.unionfansub import UnionFansubIndexer
from core.database.connection import create_sqlite_engine
from core.database.models import (TorrentCache, Series, Season, Episode, SeriesSeasonAlias,
                                  TorrentForumEvidence, SystemConfig, SpecialRuntime)
from services.metadata.forum_resolution import apply_forum, valid_evidence
from services.metadata.metadata_wait import MetadataProgress
from services.metadata.presentation import torrent_projection
from services.metadata.season_resolution import video_evidence
from services.metadata.search import SearchContext, matches_search, effective_season_range
from tests import test_season_resolution as season
from tests import test_identity_flow_m5 as flow


# ------------------------------------------------------------
# Observación pública sintética de hilo/torrents/aristas. No cookies ni red;
# cada prueba decide datos presentes y no mezcla información derivada.
# ------------------------------------------------------------
def forum(tid, ids, *, others=(), sequel=(), year=None, count=None):
    result = dict(version=1, verified=True, url=f'https://foro.unionfansub.com/showthread.php?tid={tid}',
                  title='Anime', torrent_ids=ids, relations=[dict(kind='otros fansubs', thread_id=n, title='Fansub')
                      for n in others] + [dict(kind='secuela', thread_id=n, title=t) for n, t in sequel])
    if year is not None:
        result['work_year'] = year
    if count is not None:
        result['episode_count'] = count
    return result


class FileAndPublicationTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Checksums reales abreviados del corpus no son ED/OP, incluidas7cifras y
    # coincidencia al inicio/mitad/final. Extras genuinos siguen separados.
    # ------------------------------------------------------------
    def test_crc_corpus_and_real_extras(self):
        checksums = ['ED307746', '28510ED9', '47BEF1ED', '90662ED7', 'F90ED35D',
                     'ED770E26', 'AA051ED9', '86ED75AB', 'CB9AD3ED', '62ED1DA',
                     'F0ED7B17', 'C10ED64D', '324EF8ED', '3162ED6E', '013D83ED']
        paths = [dict(path=f'Anime - {n:02d} [{value}].mkv') for n, value in enumerate(checksums, 1)]
        regular, extras, _, _ = video_evidence(paths + [dict(path='Anime NCED02.mkv'), dict(path='Anime OP2.mp4')])
        self.assertEqual((len(regular), len(extras)), (15, 2))
        self.assertEqual(len(video_evidence([dict(path='Anime S01E12 - Ending.mkv')])[0]), 1)
        self.assertEqual(len(video_evidence([dict(path='Anime - 12 - Ending.mkv')])[0]), 1)

    # ------------------------------------------------------------
    # Filtro/XML comparten decisión: rechazado no reviveS02; automáticoS01
    # corrige títuloS02; legacy conserva rango y manual conservaS00. El XML omite S00 sin
    # episodio acreditado y publica S00 con su episodio.
    # ------------------------------------------------------------
    def test_effective_season_matrix_and_xml(self):
        from api.torznab.torznab import generate_torznab_xml
        from xml.etree import ElementTree as ET
        for parsed, status, evaluated, expected in ((-1, 'blocked', True, None),
                (-1, 'ready', True, None), (1, 'ready', True, (1, 1)),
                (-1, None, False, (2, 2)), (0, 'ready', True, (0, 0))):
            item = dict(guid='UNF-1', original_title='Anime 2nd Season', title='Anime', size_bytes=4096,
                parsed_season=parsed, normalization_status=status, season_evaluated=evaluated)
            self.assertEqual(effective_season_range(item), expected)
            self.assertEqual(matches_search(item, SearchContext(season=1)), expected is None or expected == (1, 1))
            attrs = ET.fromstring(generate_torznab_xml([item], '')).findall('.//{http://torznab.com/schemas/2015/feed}attr')
            published = [int(node.get('value')) for node in attrs if node.get('name') == 'season']
            # Un especial S00 sin episodio acreditado no se publica: Sonarr lo leería como todos.
            self.assertEqual(published, [expected[0]] if expected and expected[0] != 0 else [])
        special = dict(guid='UNF-2', original_title='Anime OVA', title='Anime', size_bytes=4096, parsed_season=0,
                       normalization_status='ready', season_evaluated=True, covered_episodes=[4, 4])
        attrs = ET.fromstring(generate_torznab_xml([special], '')).findall('.//{http://torznab.com/schemas/2015/feed}attr')
        self.assertEqual([(n.get('name'), n.get('value')) for n in attrs if n.get('name') in ('season', 'episode')],
                         [('season', '0'), ('episode', '4')])

    # ------------------------------------------------------------
    # Vacío autenticado alternativo no requiere tabla. Login/markup desconocido
    # con texto parecido continúa rechazado, sin peticiones remotas.
    # ------------------------------------------------------------
    def test_authenticated_empty_contract(self):
        indexer = UnionFansubIndexer()
        empty = '<a href="browse.php">Browse</a><a href="logout.php">Exit</a><h2>Sin resultados</h2>'
        self.assertTrue(indexer._is_authenticated_tracker_page(empty))
        self.assertFalse(indexer._is_authenticated_tracker_page(empty.replace('<a href="logout.php">Exit</a>', '')))
        self.assertFalse(indexer._is_authenticated_tracker_page(empty + '<input type="password">'))

    # ------------------------------------------------------------
    # Captura año/episodios de campos exactos del primer post, no de un mensaje
    # de reply ni de fechas de publicación; pertenencia es obligatoria.
    # ------------------------------------------------------------
    def test_forum_year_episode_fields(self):
        html = '''<div class="post_body"><a href="https://torrent.unionfansub.com/details.php?id=1">Torrent</a>
        <div><strong>Año:</strong> 2025</div><div><strong>Episodios:</strong> 12</div></div>
        <div class="post_body"><strong>Año:</strong>2030</div>'''
        data = forum_observation(BeautifulSoup(html, 'lxml'), 'https://foro.unionfansub.com/showthread.php?tid=100', '1')
        self.assertEqual((data['work_year'], data['episode_count']), (2025, 12))
        html = html.replace('<div><strong>Año:</strong> 2025</div>', '<span class="produccion">2025</span>')
        html = html.replace('<div><strong>Episodios:</strong> 12</div>', '<span class="episodios">12</span>')
        data = forum_observation(BeautifulSoup(html, 'lxml'), 'https://foro.unionfansub.com/showthread.php?tid=100', '1')
        self.assertEqual((data['work_year'], data['episode_count']), (2025, 12))

    # ------------------------------------------------------------
    # La duración se guarda en minutos en sus formas habituales; rangos, notas o textos
    # sin unidad no se interpretan y el resto de la observación se conserva.
    # ------------------------------------------------------------
    def test_forum_declared_minutes(self):
        for text, expected in (('24 min', 24), ('24 min. por episodio', 24), ('24 min/ep', 24), ('1 h 35 min', 95),
                               ('1 hora y 47 minutos', 107), ('2 h', 120), ('3-5 min', None), ('24', None),
                               ('24 min (OVA 30 min)', None), ('0 min', None), ('', None)):
            html = f'''<div class="post_body"><a href="https://torrent.unionfansub.com/details.php?id=1">Torrent</a>
            <div><strong>Duración: </strong>{text}</div><span class="produccion">2025</span></div>'''
            data = forum_observation(BeautifulSoup(html, 'lxml'), 'https://foro.unionfansub.com/showthread.php?tid=100', '1')
            with self.subTest(text=text):
                self.assertEqual((data.get('episode_minutes'), data['work_year']), (expected, 2025))


class ForumPersistenceTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Esquema vacío/FKs activas y catálogo acreditado con dos temporadas iguales;
    # no sockets ni datos de usuario. Se eliminan todas las conexiones al acabar.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory(prefix='kitsunarr-forum-')
        self.addCleanup(folder.cleanup)
        self.engine = create_sqlite_engine(Path(folder.name) / 'test.db')
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(Series(id=1, tvdb_id=100, sonarr_series_id=7, title='Anime', aliases=['Anime'],
                origin='sonarr_library', in_sonarr_library=True, identity_verified_at=datetime.now(),
                metadata_synced_at=datetime.now(), episodes_synced_at=datetime.now(), first_aired=date(2025, 4, 5)))
            session.commit()
            session.add_all([Season(series_id=1, season_number=n) for n in (1, 2)])
            session.commit()
            session.add_all([Episode(series_id=1, season_number=s, episode_number=n)
                for s in (1, 2) for n in range(1, 13)])
            session.add(SeriesSeasonAlias(series_id=1, position=0, title='Anime II', scene_season_number=2))
            session.commit()
        self.add_row(1, forum(100, [1], others=[200]), ready=True, number_season=1)
        self.add_row(2, forum(200, [2], others=[100]))

    # ------------------------------------------------------------
    # Inserta ficha propia del hilo sintético, archivos observados y estado según
    # prueba. No utiliza campos legacy para acreditar decisiones.
    # ------------------------------------------------------------
    def add_row(self, number, observed, *, ready=False, season_files=12, number_season=-1, **options):
        parsed = options.pop('number', number_season)
        with Session(self.engine) as session:
            session.add(TorrentCache(guid=f'UNF-{number}', tracker_title='Nombre traducido',
                original_title='Nombre traducido', enriched_title='Nombre traducido',
                forum_url=observed['url'], tracker_metadata_json=json.dumps({'forum': observed}),
                file_entries_json=json.dumps(season.files(season_files)), size_bytes=4096,
                series_id=1 if ready else None, identification_status='ready' if ready else 'pending',
                identity_updated_at=datetime.now() if ready else None,
                parsed_season=parsed, normalization_status='ready' if ready else 'pending',
                normalization_updated_at=datetime.now() if ready else None, **options))
            session.commit()

    # ------------------------------------------------------------
    # Otrofansub puede tener nombre traducido sin alias; hereda identidad yS01
    # con archivos completos. La evidencia se separa del snapshot sin alterarlo.
    # ------------------------------------------------------------
    async def test_equivalence_and_snapshot_preserved(self):
        with Session(self.engine) as session:
            before = session.get(TorrentCache, 'UNF-2').tracker_metadata_json
        self.assertTrue(apply_forum(self.engine, 'UNF-2'))
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-2')
            self.assertEqual((row.series_id, row.parsed_season, row.identification_status), (1, 1, 'ready'))
            self.assertEqual(row.tracker_metadata_json, before)
            self.assertTrue(valid_evidence(session, row))
            self.assertTrue(session.get(TorrentForumEvidence, row.guid).inferred_identity)
        self.assertFalse(apply_forum(self.engine, 'UNF-1'))
        self.assertFalse(apply_forum(self.engine, 'UNF-2'))

    # ------------------------------------------------------------
    # La equivalencia del foro pasa el año de la obra a la resolución propia:
    # otro fansub cuya obra es de un año lejano a la emisión de S1 no hereda S1.
    # ------------------------------------------------------------
    async def test_equivalence_respects_work_year(self):
        with Session(self.engine) as session:
            for row in session.exec(select(Episode)).all():
                row.air_date = date(2016, 4, 3) if row.season_number == 1 else date(2017, 4, 1)
                session.add(row)
            session.commit()
        self.add_row(3, forum(300, [3], others=[100], year=2025))
        self.assertFalse(apply_forum(self.engine, 'UNF-3'))
        self.add_row(4, forum(400, [4], others=[100], year=2016))
        self.assertTrue(apply_forum(self.engine, 'UNF-4'))

    # ------------------------------------------------------------
    # Un especial no se hereda entre torrents de un mismo hilo, y una herencia guardada así
    # deja de valer. Desde el hilo de otro fansub sí, pero solo para un vídeo.
    # ------------------------------------------------------------
    async def test_special_is_not_inherited_inside_thread(self):
        with Session(self.engine) as session:
            session.add(Season(series_id=1, season_number=0)); session.commit()
            session.add_all([Episode(series_id=1, season_number=0, episode_number=n, title=title, air_date=date(year, 6, 1))
                             for n, title, year in ((1, 'First Snow Night', 2019), (2, 'Summer Beach Trip', 2022))])
            session.add_all([SpecialRuntime(series_id=1, episode_number=n, minutes=90) for n in (1, 2)])
            session.commit()
        self.add_row(5, forum(500, [5, 6, 7]), ready=True, season_files=1, number_season=0)
        self.add_row(6, forum(500, [5, 6, 7]), season_files=1)
        self.add_row(7, forum(500, [5, 6, 7]), season_files=6)
        self.add_row(8, forum(600, [8], others=[500]) | {'work_year': 2022, 'episode_count': 1, 'episode_minutes': 92},
                     season_files=1)
        self.add_row(9, forum(700, [9], others=[500]), season_files=6)
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-5')
            row.original_title = 'Anime OVA'
            session.add(row); session.commit()
        self.assertEqual([apply_forum(self.engine, f'UNF-{n}') for n in (6, 7, 8, 9)], [False, False, True, False])
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-8')
            self.assertEqual((row.series_id, row.parsed_season, row.covered_episode_start), (1, 0, 2))
            self.assertTrue(valid_evidence(session, row))
            evidence = session.get(TorrentForumEvidence, 'UNF-8')
            evidence.reason = 'mismo_hilo'
            session.add(evidence); session.commit()
            self.assertFalse(valid_evidence(session, row))

    # ------------------------------------------------------------
    # Edición del ancla invalida inmediatamente presentación; no resucita ID/S
    # al borrarla por FK. La ficha queda pendiente de revalidación independiente.
    # ------------------------------------------------------------
    async def test_anchor_edit_and_delete_invalidate_publication(self):
        self.assertTrue(apply_forum(self.engine, 'UNF-2'))
        with Session(self.engine) as session:
            anchor = session.get(TorrentCache, 'UNF-1')
            anchor.parsed_season = 2
            session.add(anchor); session.commit()
            row = session.get(TorrentCache, 'UNF-2')
            self.assertFalse(valid_evidence(session, row))
            dto = torrent_projection(row, session)
            self.assertIsNone(dto['tvdb_id'])
            self.assertEqual(dto['parsed_season'], -1)
            session.delete(anchor); session.commit()
            session.expire_all()
            self.assertIsNotNone(session.get(TorrentForumEvidence, 'UNF-2'))
            self.assertIsNone(torrent_projection(session.get(TorrentCache, 'UNF-2'), session)['tvdb_id'])

    # ------------------------------------------------------------
    # Audio, cour parcial, contradicción de título y propiedades manuales no se
    # convierten en temporadas completas mediante un enlace fuerte del foro.
    # ------------------------------------------------------------
    async def test_part_audio_contradiction_and_manual_protection(self):
        for number, attributes in ((3, dict(file_entries_json=json.dumps(season.files(12, extension='mka')))),
                                   (4, dict(file_entries_json=json.dumps(season.files(6)))),
                                   (5, dict(original_title='Anime S02')),
                                   (6, dict(normalization_source='manual', parsed_season=-1)),
                                   (7, dict(identity_source='manual'))):
            self.add_row(number, forum(200, [number], others=[100]))
            with Session(self.engine) as session:
                row = session.get(TorrentCache, f'UNF-{number}')
                for name, value in attributes.items():
                    setattr(row, name, value)
                session.add(row); session.commit()
            self.assertFalse(apply_forum(self.engine, f'UNF-{number}'))

    # ------------------------------------------------------------
    # Ausencia de precuela no basta. Año+cantidad+scope oficialIIconfirmanS01;
    # un año de subida distinto o material parcial no satisfacen evidencia.
    # ------------------------------------------------------------
    async def test_dated_first_season_requires_positive_evidence(self):
        for number, year, count, expected in ((8, None, 12, False), (9, 2026, 12, False),
                                              (10, 2025, 12, True), (11, 2025, 6, False)):
            self.add_row(number, forum(300 + number, [number], sequel=[(999, 'Anime II')], year=year, count=count),
                         ready=True, number_season=-1)
            self.assertEqual(apply_forum(self.engine, f'UNF-{number}'), expected)
            if expected:
                with Session(self.engine) as session:
                    row = session.get(TorrentCache, f'UNF-{number}')
                    self.assertEqual(row.parsed_season, 1)
                    self.assertTrue(valid_evidence(session, row))

    # ------------------------------------------------------------
    # Árbol de relaciones: el ancla S01 tiene una secuela y ese hilo tiene una
    # precuela. La secuela ocupa el bloque siguiente de Sonarr (S02 completa, o su
    # primera parte si hay finaleType de mitad de temporada). Ramas, recuentos
    # distintos, hilos de un episodio y anclas editadas no acreditan nada.
    # ------------------------------------------------------------
    async def test_sequel_tree_takes_next_sonarr_block(self):
        # Guarda la observación del foro en la ficha UNF-<number>.
        def link(number, observed):
            with Session(self.engine) as session:
                row = session.get(TorrentCache, f'UNF-{number}')
                row.tracker_metadata_json = json.dumps({'forum': observed})
                session.add(row); session.commit()
        # Prepara la ficha de un hilo secuela con sus precuelas, recuento y archivos.
        def sequel(tid, number, *, prequels=(100,), count=12, files=12):
            observed = forum(tid, [number], count=count)
            observed['relations'] += [dict(kind='precuela', thread_id=n, title='Anime') for n in prequels]
            self.add_row(number, observed, ready=True, season_files=files, number_season=-1)
            with Session(self.engine) as session:
                row = session.get(TorrentCache, f'UNF-{number}')
                row.normalization_status = 'pending'
                session.add(row); session.commit()
        anchor = forum(100, [1], others=[200], sequel=[(500, 'Anime')])
        link(1, anchor)
        for number, options in ((21, dict(prequels=(100, 101))), (22, dict(count=6)), (23, dict(count=1, files=1))):
            sequel(500, number, **options)
            self.assertFalse(apply_forum(self.engine, f'UNF-{number}'), number)
        sequel(500, 20)
        self.assertTrue(apply_forum(self.engine, 'UNF-20'))
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-20')
            self.assertEqual((row.parsed_season, row.covered_episode_start), (2, None))
            self.assertEqual(session.get(TorrentForumEvidence, 'UNF-20').reason, 'foro_secuela_por_bloques')
            self.assertTrue(valid_evidence(session, row))
            first = session.get(TorrentCache, 'UNF-1')
            first.tracker_metadata_json = json.dumps({'forum': forum(100, [1], others=[200], sequel=[(500, 'A'), (501, 'B')])})
            session.add(first); session.commit()
            self.assertFalse(valid_evidence(session, row))
        link(1, anchor)
        with Session(self.engine) as session:
            session.add(Episode(series_id=1, season_number=2, episode_number=99))  # fuerza otro catálogo
            middle = session.exec(select(Episode).where(Episode.season_number == 2, Episode.episode_number == 6)).one()
            middle.finale_type = 'midseason'
            session.add(middle); session.commit()
        sequel(500, 24, count=6, files=6)
        self.assertTrue(apply_forum(self.engine, 'UNF-24'))
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-24')
            self.assertEqual((row.parsed_season, row.covered_episode_start, row.covered_episode_end), (2, 1, 6))

    # ------------------------------------------------------------
    # Consumidor HTTP espera commit real y limpia prioridad; terminal desconocido
    # no espera y deadline agotado no ejecuta SQL ni reinicia worker.
    # ------------------------------------------------------------
    async def test_wait_commit_terminal_and_deadline(self):
        progress = MetadataProgress()
        task = asyncio.create_task(progress.wait(self.engine, ['UNF-2'], asyncio.get_running_loop().time() + 1,
            paused=(
                # ------------------------------------------------------------
                # Sonda de prueba sin entradas: indica que el worker no está
                # pausado. No consulta configuración ni cambia estado; permite
                # recorrer el flujo activo del supervisor.
                # ------------------------------------------------------------
                lambda: False
            ), configured=(
                # ------------------------------------------------------------
                # Sonda de prueba: acepta el engine recibido como configurado,
                # sin leer credenciales ni abrir conexiones; permite probar
                # únicamente la espera de metadatos.
                # ------------------------------------------------------------
                lambda engine: True
            ), reserve=0, maximum=.5))
        while not progress.interests:
            await asyncio.sleep(0)
        self.assertIn('UNF-2', progress.preferred())
        self.assertTrue(apply_forum(self.engine, 'UNF-2'))
        progress.notify()
        self.assertEqual(await task, 0)
        self.assertFalse(progress.interests)
        self.assertEqual(await progress.wait(self.engine, ['UNF-2'], 0,
            paused=(
                # ------------------------------------------------------------
                # Sonda de prueba sin entradas: indica que el worker no está
                # pausado. No consulta configuración ni cambia estado; permite
                # recorrer el flujo activo del supervisor.
                # ------------------------------------------------------------
                lambda: False
            ), configured=(
                # ------------------------------------------------------------
                # Sonda de prueba: acepta el engine recibido como configurado,
                # sin leer credenciales ni abrir conexiones; permite probar
                # únicamente la espera de metadatos.
                # ------------------------------------------------------------
                lambda engine: True
            )), 0)

    # ------------------------------------------------------------
    # Cancelar HTTP retira interés sin detener ninguna otra tarea; backoff futuro
    # y pausa no provocan esperas de temporada desconocida ni reset de estados.
    # ------------------------------------------------------------
    async def test_wait_cancel_pause_and_timeout_cleanup(self):
        progress = MetadataProgress()
        task = asyncio.create_task(progress.wait(self.engine, ['UNF-2'], asyncio.get_running_loop().time() + 20,
            paused=(
                # ------------------------------------------------------------
                # Sonda de prueba sin entradas: indica que el worker no está
                # pausado. No consulta configuración ni cambia estado; permite
                # recorrer el flujo activo del supervisor.
                # ------------------------------------------------------------
                lambda: False
            ), configured=(
                # ------------------------------------------------------------
                # Sonda de prueba: acepta el engine recibido como configurado,
                # sin leer credenciales ni abrir conexiones; permite probar
                # únicamente la espera de metadatos.
                # ------------------------------------------------------------
                lambda engine: True
            )))
        while not progress.interests:
            await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(progress.interests)
        self.assertEqual(await progress.wait(self.engine, ['UNF-2'], asyncio.get_running_loop().time() + 20,
            paused=(
                # ------------------------------------------------------------
                # Sonda de prueba sin entradas: solicita detener/pausar el
                # procesamiento antes de avanzar. No produce I/O ni modifica el
                # estado persistente.
                # ------------------------------------------------------------
                lambda: True
            ), configured=(
                # ------------------------------------------------------------
                # Sonda de prueba: acepta el engine recibido como configurado,
                # sin leer credenciales ni abrir conexiones; permite probar
                # únicamente la espera de metadatos.
                # ------------------------------------------------------------
                lambda engine: True
            )), 0)
        await progress.wait(self.engine, ['UNF-2'], asyncio.get_running_loop().time() + 1,
            paused=(
                # ------------------------------------------------------------
                # Sonda de prueba sin entradas: indica que el worker no está
                # pausado. No consulta configuración ni cambia estado; permite
                # recorrer el flujo activo del supervisor.
                # ------------------------------------------------------------
                lambda: False
            ), configured=(
                # ------------------------------------------------------------
                # Sonda de prueba: acepta el engine recibido como configurado,
                # sin leer credenciales ni abrir conexiones; permite probar
                # únicamente la espera de metadatos.
                # ------------------------------------------------------------
                lambda engine: True
            ), maximum=.01, reserve=0)
        self.assertFalse(progress.interests)

    # ------------------------------------------------------------
    # La procedencia local no viaja como autoridad. Exportar conserva snapshots;
    # importar en DBvacía conserva aristas pero exige nueva verificación remota.
    # ------------------------------------------------------------
    async def test_import_does_not_accredit_forum_or_derived_decision(self):
        from core.app.catalog_io import export_catalog, import_catalog
        self.assertTrue(apply_forum(self.engine, 'UNF-2'))
        raw = export_catalog(self.engine)
        with tempfile.TemporaryDirectory() as folder:
            other = create_sqlite_engine(Path(folder) / 'restored.db')
            try:
                SQLModel.metadata.create_all(other)
                import_catalog(other, raw)
                with Session(other) as session:
                    row = session.get(TorrentCache, 'UNF-2')
                    observed = json.loads(row.tracker_metadata_json)['forum']
                    self.assertFalse(observed['verified'])
                    self.assertEqual(observed['relations'][0]['thread_id'], 100)
                    self.assertFalse(session.exec(select(TorrentForumEvidence)).all())
                    self.assertIsNone(torrent_projection(row, session)['tvdb_id'])
            finally:
                other.dispose()

    # ------------------------------------------------------------
    # Revalidación por señal reabre derivadas después de modificar el catálogo;
    # no reinicia fichas independientes ni queda publicando temporadas obsoletas.
    # ------------------------------------------------------------
    async def test_catalog_change_requeues_only_derived(self):
        from services.metadata.forum_resolution import revalidate_derived
        self.assertTrue(apply_forum(self.engine, 'UNF-2'))
        with Session(self.engine) as session:
            episode = session.exec(select(Episode).where(Episode.season_number == 1)).first()
            episode.title = 'Título actualizado'
            session.add(episode); session.commit()
        self.assertEqual(revalidate_derived(self.engine), 1)
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-2')
            self.assertEqual((row.identification_status, row.normalization_status, row.parsed_season), ('pending', 'pending', -1))
            self.assertEqual(session.get(TorrentCache, 'UNF-1').identification_status, 'ready')

    # ------------------------------------------------------------
    # Recomendaciones aditivas cambian revisión de hipótesis pero no identidad ni
    # snapshot. No invalidan temporalmente el ancla o su derivada al publicar.
    # Una edición real de temporada sí invalida y justifica espera del worker.
    # ------------------------------------------------------------
    async def test_query_revision_does_not_invalidate_but_edit_does(self):
        from services.metadata.metadata_wait import eligible_guids
        self.assertTrue(apply_forum(self.engine, 'UNF-2'))
        with Session(self.engine) as session:
            for guid in ('UNF-1', 'UNF-2'):
                row = session.get(TorrentCache, guid)
                row.identity_input_revision += 1
                session.add(row)
            session.commit()
            self.assertTrue(valid_evidence(session, session.get(TorrentCache, 'UNF-2')))
        self.assertFalse(eligible_guids(self.engine, ['UNF-2']))
        with Session(self.engine) as session:
            anchor = session.get(TorrentCache, 'UNF-1')
            anchor.parsed_season = 2
            session.add(anchor); session.commit()
        self.assertEqual(eligible_guids(self.engine, ['UNF-2']), {'UNF-2'})

    # ------------------------------------------------------------
    # Fichas traducidas del foro se incluyen solo para ID inequívoco y tracker
    # activo; deduplica y deja de acreditarlas inmediatamente tras editar ancla.
    # ------------------------------------------------------------
    async def test_torznab_includes_only_current_forum_matches(self):
        from api.torznab import torznab
        self.assertTrue(apply_forum(self.engine, 'UNF-2'))
        with patch.object(torznab, 'engine', self.engine):
            include = torznab._include_forum_results
            self.assertEqual(include([], 100, ['unionfansub']), [{'guid': 'UNF-2'}])
            self.assertEqual(include([], None, ['unionfansub']), [])
            self.assertEqual(include([], 100, ['other']), [])
            self.assertEqual(include([{'guid': 'UNF-2'}], 100, ['unionfansub']), [{'guid': 'UNF-2'}])
            with Session(self.engine) as session:
                anchor = session.get(TorrentCache, 'UNF-1')
                anchor.parsed_season = 2
                session.add(anchor); session.commit()
            self.assertEqual(include([], 100, ['unionfansub']), [])

    # ------------------------------------------------------------
    # Con el tracker caído, la reserva de caché devuelve las fichas listas de la
    # serie pedida por TVDB en trackers activos; sin ID no añade nada.
    # ------------------------------------------------------------
    async def test_torznab_cached_results_when_tracker_down(self):
        from api.torznab import torznab
        self.assertTrue(apply_forum(self.engine, 'UNF-2'))
        with patch.object(torznab, 'engine', self.engine):
            include = torznab._include_cached_results
            self.assertEqual({row['guid'] for row in include([], 100, ['unionfansub'])}, {'UNF-1', 'UNF-2'})
            self.assertEqual(include([], None, ['unionfansub']), [])
            self.assertEqual(include([], 100, ['other']), [])
            self.assertEqual(len(include([{'guid': 'UNF-1'}], 100, ['unionfansub'])), 2)

    # ------------------------------------------------------------
    # Renormalizar conserva hint válido; actualizar solo contadores/frescura no
    # invalida procedencia, mientras un cambio real de archivos sí lo hace.
    # ------------------------------------------------------------
    async def test_renormalization_preserves_valid_hint(self):
        from services.metadata.normalization_store import prepare_normalization, commit_normalization
        self.assertTrue(apply_forum(self.engine, 'UNF-2'))
        self.assertTrue(commit_normalization(self.engine, prepare_normalization(self.engine, 'UNF-2')))
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-2')
            self.assertEqual(row.parsed_season, 1)
            data = json.loads(row.tracker_metadata_json)
            data['grabs'] = 999
            row.tracker_metadata_json = json.dumps(data)
            row.last_scraped_at = datetime.now()
            session.add(row); session.commit()
            self.assertTrue(valid_evidence(session, row))
            row.file_entries_json = json.dumps(season.files(6))
            session.add(row); session.commit()
            self.assertFalse(valid_evidence(session, row))

    # ------------------------------------------------------------
    # Exploración descubre dosIDs de un hilo y vuelve al origen sin ciclos. Una
    # segunda vuelta usa SQL, no rehidrata. No se guarda ficha cuya URL observada
    # valida cada ficha; clientes HTTP quedan en contexto del job.
    # ------------------------------------------------------------
    async def test_discovery_new_cards_dedup_and_shared_group(self):
        from core.app.encrypt import encrypt_secret
        from core.database.models import IndexerConfig
        from services.metadata.forum_discovery import ForumDiscovery
        source = forum(100, [1], others=[300])
        target = forum(300, [3, 4], others=[100])
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-1')
            row.tracker_metadata_json = json.dumps({'forum': source})
            session.add(row)
            session.add(IndexerConfig(identifier='unionfansub', name='Union Fansub', cookie_string=encrypt_secret('fake')))
            session.commit()
        indexer = AsyncMock()
        # ------------------------------------------------------------
        # Hilo enlazado sintético; el cliente no hace ninguna petición real.
        # ------------------------------------------------------------
        async def poster(url, cookie, **options):
            options['observation'].update(target)
        # ------------------------------------------------------------
        # Simula pipeline de details validado con todos sus datos propios.
        # ------------------------------------------------------------
        async def rehydrate(source_id, cookie, title, **options):
            return dict(source_guid=source_id, original_title='Título traducido', title='Título traducido',
                forum_url=target['url'], tracker_metadata={'version': 1, 'forum': target}, size_bytes=8192,
                file_entries_json=json.dumps(season.files(12)))
        indexer.get_poster.side_effect = poster
        indexer.rehydrate_torrent.side_effect = rehydrate
        job = ForumDiscovery(self.engine, changed=(
            # ------------------------------------------------------------
            # Callback de prueba sin entradas ni efectos: sustituye el aviso al
            # worker, devolviendo None para aislar el descubrimiento de foro de
            # tareas externas.
            # ------------------------------------------------------------
            lambda: None
        ), paused=(
            # ------------------------------------------------------------
            # Sonda de prueba sin entradas: indica que el worker no está pausado.
            # No consulta configuración ni cambia estado; permite recorrer el
            # flujo activo del supervisor.
            # ------------------------------------------------------------
            lambda: False
        ), indexer=indexer)
        await job.explore('UNF-1')
        self.assertEqual(indexer.rehydrate_torrent.await_count, 2)
        await job.explore('UNF-1')
        self.assertEqual(indexer.rehydrate_torrent.await_count, 2)
        self.assertEqual(indexer.get_poster.await_count, 1)
        with Session(self.engine) as session:
            for guid in ('UNF-3', 'UNF-4'):
                row = session.get(TorrentCache, guid)
                self.assertEqual((row.series_id, row.parsed_season), (1, 1))
        await job.close()


class PriorityTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = flow.IdentityFlowTests.asyncSetUp

    # ------------------------------------------------------------
    # Interés llegado mientras un lote ya está en ejecución se aplica entre
    # fichas; alterna cola ordinaria. No llama reset_identity ni política manual.
    # ------------------------------------------------------------
    async def test_priority_changes_between_cards_without_reset(self):
        with Session(self.engine) as session:
            session.add_all([TorrentCache(guid=guid, original_title='Anime', enriched_title='Anime')
                             for guid in ('c', 'd', 'z')])
            session.commit()
        seen = []
        # Representa una decisión confirmada y admite interés durante la primera;
        # estado terminal impide repetir trabajo, con revisión original intacta.
        async def one(guid, **options):
            self.assertFalse(options['manual'])
            with Session(self.engine) as session:
                row = session.get(TorrentCache, guid)
                row.identification_status = 'blocked'; row.normalization_status = 'ready'
                session.add(row); session.commit()
            seen.append(guid)
            if len(seen) == 1:
                self.runner.progress.interests['http'] = ('z',)
            return 'processed'
        with patch.object(self.runner, '_one', side_effect=one), patch.object(flow.store, 'reset_identity') as reset:
            await self.runner.process()
        self.assertEqual(seen, ['a', 'b', 'z', 'c', 'd'])
        reset.assert_not_called()


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Audio/vídeo del mismo primer post comparten GET y portada; la caché no
    # valida un GUID ajeno. No peticiones reales ni propiedad del cliente prestado.
    # ------------------------------------------------------------
    async def test_same_thread_one_get_and_guid_guard(self):
        url = 'https://foro.unionfansub.com/showthread.php?tid=100'
        html = '''<div class="post_body"><a href="https://torrent.unionfansub.com/details.php?id=1">Video</a>
        <a href="https://torrent.unionfansub.com/details.php?id=2">Audio</a>
        <div class="portada"><img src="https://galeria.unionfansub.com/poster.jpg"></div></div>'''
        response = httpx.Response(200, text=html, request=httpx.Request('GET', url))
        cache, indexer, client = {}, UnionFansubIndexer(), AsyncMock()
        with patch('core.app.indexers.unionfansub.paced_get', new=AsyncMock(return_value=response)) as get:
            for guid in ('1', '2'):
                observed = {}
                self.assertEqual(await indexer.get_poster(url, 'fake', client=client, source_guid=guid,
                    observation=observed, forum_cache=cache), 'https://galeria.unionfansub.com/poster.jpg')
                self.assertTrue(observed['verified'])
            self.assertEqual(get.await_count, 1)
            observed = {}
            self.assertIsNone(await indexer.get_poster(url, 'fake', client=client, source_guid='3',
                observation=observed, forum_cache=cache))
            self.assertFalse(observed['verified'])
        client.aclose.assert_not_awaited()

    # ------------------------------------------------------------
    #403corta solo ese hilo; cola/ciclos/cierre no retienen tareas. Otro grupo
    # con el mismo hilo rechazado utiliza cooldown para evitar bombardearlo.
    # ------------------------------------------------------------
    async def test_forbidden_cooldown_and_shutdown(self):
        from services.metadata.forum_discovery import ForumDiscovery
        seed = forum(100, [1], others=[200])
        seed['thread_id'] = 100
        indexer = AsyncMock()
        job = ForumDiscovery(None, changed=(
            # ------------------------------------------------------------
            # Callback de prueba sin entradas ni efectos: sustituye el aviso al
            # worker, devolviendo None para aislar el descubrimiento de foro de
            # tareas externas.
            # ------------------------------------------------------------
            lambda: None
        ), paused=(
            # ------------------------------------------------------------
            # Sonda de prueba sin entradas: indica que el worker no está pausado.
            # No consulta configuración ni cambia estado; permite recorrer el
            # flujo activo del supervisor.
            # ------------------------------------------------------------
            lambda: False
        ), indexer=indexer)
        with patch('services.metadata.forum_discovery.database_call', new=AsyncMock(side_effect=[
                (seed, 'cipher', 'cookie', 0), None, (seed, 'cipher', 'cookie', 0), None])):
            await job.explore('UNF-1')
            await job.explore('UNF-1')
        indexer.get_poster.assert_awaited_once()
        job.start()
        await job.close()
        self.assertIsNone(job.task)
        self.assertFalse(job.pending)

