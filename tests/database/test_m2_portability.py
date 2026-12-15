"""Contrato portable sobre SQLite efímera: sin engine global ni servicios."""

import copy
import hashlib
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import event
from sqlmodel import Session, SQLModel, select

from core.app.catalog_format import (
    COLLECTIONS, CatalogFormatError, canonical_bytes, decode_catalog, encode_catalog, strict_loads,
)
from core.app.catalog_io import catalog_session, export_catalog, import_catalog, prepare_import
from core.database.connection import create_sqlite_engine
from core.database.catalog import apply_identity_decision, apply_normalization_decision
from services.metadata.contracts import IdentityDecision, NormalizationDecision
from core.database.models import (
    Episode, Season, Series, TorrentCache, TorrentSeriesCandidate,
)


# ------------------------------------------------------------
# Devuelve datos inventados completos con S00, NULL, overrides, capturas y
# numeraciones. Cada llamada crea colecciones propias, sin I/O ni datos reales.
# encode_catalog valida esta muestra antes de su uso por las pruebas.
# ------------------------------------------------------------
def sample_catalog():
    return {
        "series": [{"tvdb_id": 42, "title": "Serie ficticia", "aliases": ["名前"], "overview": "Sinopsis", "overview_language": "es"}],
        "seasons": [{"tvdb_id": 42, "season_number": 0, "title": "Especiales"}],
        "episodes": [{"tvdb_id": 42, "season_number": 0, "episode_number": 1, "tvdb_episode_id": 4201,
                      "absolute_number": None, "scene_episode_number": 0, "title": "Especial"}],
        "torrents": [{
            "guid": "UNF-test", "source_guid": "UNF-test", "original_title": "名前", "enriched_title": "Ficha",
            "first_seen_at": "2026-09-01T12:00:00+02:00", "last_scraped_at": "2026-09-22T00:00:00Z",
            "published_at": "2020-01-01T00:00:00Z", "size_bytes": 5209240670, "scrape_revision": 2,
            "description_override": "Descripción manual", "parsed_season": 0, "tracker_seeders": 0,
            "tracker_freeleech": False, "tags_override": '["1080p", "Japonés"]',
            "screenshots_json": '[{"thumbnail_url":"https://example.invalid/small.jpg","gallery_url":"https://example.invalid/large.jpg","alt":"Captura"}]',
            "tracker_metadata_json": '{"video_codec":"HEVC","width":1920}',
            "file_entries_json": '[{"path":"sub/episodio.mkv","size_bytes":0},{"path":"extra.txt","size_bytes":null}]',
            "raw_filenames": '["sub/episodio.mkv","extra.txt"]', "rename_mapping": '{"sub/episodio.mkv":"Serie S00E01.mkv"}',
            "tvdb_id": 42, "identity_source": "manual", "normalization_source": "manual",
            "normalized_title": "Serie S00E01", "ai_translated_title": "Serie S00E01", "ai_status": "Manual",
        }],
        "candidates": [{"torrent_guid": "UNF-test", "tvdb_id": 42}],

    }


# ------------------------------------------------------------
# Recalcula checksum de un sobre modificado para probar contrato, no corrupción.
# Devuelve bytes canónicos y no toca archivos; usa misma receta pública SHA-256.
# ------------------------------------------------------------
def resign(payload):
    payload.pop("checksum", None)
    payload["checksum"] = hashlib.sha256(canonical_bytes(payload)).hexdigest()
    return canonical_bytes(payload)


class CatalogFormatTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Comprueba round-trip puro, Unicode y offset UTC explícito; asserts locales.
    # Sin DB ni red; cualquier error de encode/decode hace fallar la prueba.
    # ------------------------------------------------------------
    def test_round_trip_and_explicit_utc(self):
        raw = encode_catalog(sample_catalog())
        torrent = decode_catalog(raw).torrents[0]
        self.assertEqual(torrent.first_seen_at, datetime(2026, 9, 1, 10))
        self.assertEqual(json.loads(raw)["data"]["torrents"][0]["first_seen_at"], "2026-09-01T10:00:00+00:00")
        self.assertEqual(torrent.tracker_seeders, 0)
        self.assertFalse(torrent.tracker_freeleech)
        self.assertEqual(torrent.original_title, "名前")

    # ------------------------------------------------------------
    # Rechaza sintaxis, codificación, duplicados, constantes y profundidad antes
    # de abrir DB. Solo bytes sintéticos; CatalogFormatError es el resultado.
    # ------------------------------------------------------------
    def test_malformed_json(self):
        for raw in (b'{"a":1,"a":2}', b'NaN', b'Infinity', b'\xff', b'[] garbage', b'[' * 25 + b']' * 25):
            with self.subTest(raw=raw), self.assertRaises(CatalogFormatError):
                strict_loads(raw)

    # ------------------------------------------------------------
    # Límites de cuerpo y salida se prueban reducidos por patch para no reservar
    # bloques grandes. No toca límites reales fuera del contexto ni archivos.
    # ------------------------------------------------------------
    def test_byte_limits(self):
        with patch("core.app.catalog_format.MAX_BYTES", 20):
            with self.assertRaises(CatalogFormatError):
                strict_loads(b" " * 21)
            with self.assertRaises(CatalogFormatError):
                encode_catalog(sample_catalog())

    # ------------------------------------------------------------
    # Distingue versión exacta, checksum, tipo, conteos y campos desconocidos.
    # Firma de nuevo cuando interesa la validación semántica; sin persistencia.
    # ------------------------------------------------------------
    def test_envelope_validation(self):
        original = json.loads(encode_catalog(sample_catalog()))
        for field, value in (("format_version", 3), ("format_version", True), ("type", "other"),
                             ("counts", {}), ("extra", "unknown")):
            payload = {**copy.deepcopy(original), field: value}
            with self.subTest(field=field, value=value), self.assertRaises(CatalogFormatError):
                decode_catalog(resign(payload))
        original["data"]["torrents"][0]["enriched_title"] = "Changed"
        with self.assertRaisesRegex(CatalogFormatError, "checksum"):
            decode_catalog(canonical_bytes(original))

    # ------------------------------------------------------------
    # Valida referencias/uniques y scopes antes de SQLite mediante mutaciones
    # aisladas del fixture. No hay I/O; cada caso debe fallar cerrado.
    # ------------------------------------------------------------
    def test_reference_and_duplicate_validation(self):
        for name in COLLECTIONS:
            data = sample_catalog()
            data[name].append(copy.deepcopy(data[name][0]))
            with self.subTest(duplicate=name), self.assertRaises(CatalogFormatError):
                encode_catalog(data)
        for name in ("series", "seasons", "torrents"):
            data = sample_catalog()
            data[name] = []
            with self.subTest(missing=name), self.assertRaises(CatalogFormatError):
                encode_catalog(data)

    # ------------------------------------------------------------
    # Impide coerciones peligrosas, tamaños centinela, temporada inválida y
    # estructuras JSON incompatibles con el snapshot. Solo valida en memoria.
    # ------------------------------------------------------------
    def test_torrent_types_and_json_columns(self):
        for key, value in (
            ("size_bytes", True), ("size_bytes", 1), ("size_bytes", "500"), ("parsed_season", -2),
            ("first_seen_at", 0), ("first_seen_at", "12345"),
            ("tvdb_id", "42"), ("screenshots_json", '["url"]'), ("file_entries_json", '[{"path":"x","size_bytes":-1}]'),
            ("raw_filenames", '[1]'), ("tags", '[{}]'), ("rename_mapping", '{"x":false}'),
            ("tracker_metadata_json", '{"x":1e309}'), ("description", "\ud800"),
        ):
            data = sample_catalog()
            data["torrents"][0][key] = value
            with self.subTest(key=key), self.assertRaises(CatalogFormatError):
                encode_catalog(data)

    # ------------------------------------------------------------
    # Claves/URLs sensibles se rechazan, también dentro del JSON serializado.
    # No accede a secretos reales; valores ficticios solo para validación pura.
    # ------------------------------------------------------------
    def test_sensitive_content_rejected(self):
        for key, value in (("forum_url", "https://example.invalid/?apikey=fake"),
                           ("poster_url", "http://user:fake@example.invalid/x"),
                           ("tracker_metadata_json", '{"token":"fake"}')):
            data = sample_catalog()
            data["torrents"][0][key] = value
            with self.subTest(key=key), self.assertRaises(CatalogFormatError):
                encode_catalog(data)

    # ------------------------------------------------------------
    # Verifica límites globales y por colección con patches/entradas pequeñas;
    # no persiste ni asigna un catálogo enorme. Fallos se propagan como asserts.
    # ------------------------------------------------------------
    def test_record_limits(self):
        with patch("core.app.catalog_format.MAX_RECORDS", 4), self.assertRaises(CatalogFormatError):
            encode_catalog(sample_catalog())
        data = sample_catalog()
        data["series"][0]["aliases"] = ["Alias"] * 201
        with self.assertRaises(CatalogFormatError):
            encode_catalog(data)

    # ------------------------------------------------------------
    # Lee fixture sintético del sobre 0.6.0 y lo adapta sin motor/credenciales.
    # Conserva datos conocidos; ID ausente crea maestro importado mínimo.
    # ------------------------------------------------------------
    def test_legacy_fixture_and_missing_master(self):
        raw = (Path(__file__).parent / "fixtures" / "legacy_060.json").read_bytes()
        package, source = prepare_import(raw)
        self.assertEqual(source, "legacy_0.6.0")
        self.assertEqual(package.torrents[0].identity_source, "manual")
        self.assertEqual(package.seasons[0].season_number, 0)
        self.assertEqual(package.series[0].title, "Serie ficticia")
        payload = json.loads(raw)
        for name in ("shows", "episodes", "candidates"):
            payload[name] = []
            payload["counts"][name] = 0
        payload["type"] = "torrents_only"
        package, _ = prepare_import(canonical_bytes(payload))
        self.assertEqual(package.series[0].tvdb_id, 42)
        self.assertEqual(package.series[0].title, "TVDB 42")

    # ------------------------------------------------------------
    # Rechaza otros formatos y conteos legacy inconsistentes antes de escribir.
    # Lee solo fixture público sintético; prueba la frontera prepare_import.
    # ------------------------------------------------------------
    def test_legacy_unknown_version_and_bad_counts(self):
        original = json.loads((Path(__file__).parent / "fixtures" / "legacy_060.json").read_bytes())
        for key, value in (("version", "0.5.0"), ("counts", {}), ("torrents", [None]), ("type", "mystery")):
            with self.subTest(key=key), self.assertRaises(CatalogFormatError):
                prepare_import(canonical_bytes({**original, key: value}))

    # ------------------------------------------------------------
    # Reproduce temporada histórica NULL/omitida sin alterar el fixture origen.
    # Solo legacy admite esa adaptación; S00/positivos/años se conservan y tipos
    # inválidos siguen rechazándose. No DB/red, usa prepare_import real.
    # ------------------------------------------------------------
    def test_legacy_unknown_season_normalized_without_coercion(self):
        original = json.loads((Path(__file__).parent / "fixtures" / "legacy_060.json").read_bytes())
        for value in (None, -1, 0, 2, 999, 2016, 2**31 - 1):
            payload = copy.deepcopy(original)
            payload["torrents"][0]["parsed_season"] = value
            with self.subTest(value=value):
                package, _ = prepare_import(canonical_bytes(payload))
                self.assertEqual(package.torrents[0].parsed_season, -1 if value is None else value)
                self.assertIs(payload["torrents"][0]["parsed_season"], value)
        payload = copy.deepcopy(original)
        payload["torrents"][0].pop("parsed_season", None)
        self.assertEqual(prepare_import(canonical_bytes(payload))[0].torrents[0].parsed_season, -1)
        for value in (True, False, "0", "", 0.0, -2, 2**31):
            payload = copy.deepcopy(original)
            payload["torrents"][0]["parsed_season"] = value
            with self.subTest(value=value), self.assertRaises(CatalogFormatError):
                prepare_import(canonical_bytes(payload))

    # ------------------------------------------------------------
    # Impide relajar el contrato nativo al corregir legacy: NULL, bool/string y
    # float no son temporadas enteras. Firma válida aísla la causa semántica.
    # No escribe ni hace red; decode_catalog debe rechazar el paquete entero.
    # ------------------------------------------------------------
    def test_native_season_remains_strict(self):
        for value in (None, True, "0", 0.0):
            payload = json.loads(encode_catalog(sample_catalog()))
            payload["data"]["torrents"][0]["parsed_season"] = value
            with self.subTest(value=value), self.assertRaises(CatalogFormatError):
                decode_catalog(resign(payload))

    # ------------------------------------------------------------
    # Los centinelas legacy 0/1 son enteros: bool/float no deben convertirse
    # silenciosamente a tamaño desconocido. Valida en memoria, sin DB ni red.
    # ------------------------------------------------------------
    def test_legacy_size_sentinels_do_not_coerce_boolean_or_float(self):
        original = json.loads((Path(__file__).parent / "fixtures" / "legacy_060.json").read_bytes())
        for value in (0, 1):
            payload = copy.deepcopy(original)
            payload["torrents"][0]["size_bytes"] = value
            self.assertIsNone(prepare_import(canonical_bytes(payload))[0].torrents[0].size_bytes)
        for value in (True, False, 0.0, 1.0):
            payload = copy.deepcopy(original)
            payload["torrents"][0]["size_bytes"] = value
            with self.subTest(value=value), self.assertRaises(CatalogFormatError):
                prepare_import(canonical_bytes(payload))


class CatalogPersistenceTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Crea DB propia con esquema completo y FKs; registra cierre antes de borrar
    # el directorio temporal. No importa engine runtime ni abre datos del usuario.
    # ------------------------------------------------------------
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="kitsunarr-m2-")
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "catalog.db"
        self.engine = create_sqlite_engine(self.path)
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)

    # ------------------------------------------------------------
    # Importa/exporta todas las colecciones y compara contenido normalizado;
    # verifica S00/NULL, overrides, estado no acreditado y qB reiniciado.
    # Solo toca DB temporal; sockets prohibidos durante ambas operaciones.
    # ------------------------------------------------------------
    def test_full_round_trip_offline(self):
        raw = encode_catalog(sample_catalog())
        with patch("socket.socket.connect", side_effect=AssertionError("Red no permitida")):
            result = import_catalog(self.engine, raw)
            exported = decode_catalog(export_catalog(self.engine))
        self.assertEqual(result["added"], {key: 1 for key in COLLECTIONS})
        self.assertFalse(result["rehydration_started"])
        self.assertEqual(exported, decode_catalog(raw))
        with Session(self.engine) as session:
            row = session.get(TorrentCache, "UNF-test")
            self.assertEqual(row.identification_status, "blocked")
            self.assertEqual(row.identity_source, "manual")
            self.assertFalse(row.exists_in_client)
            self.assertEqual(row.download_url, "/api/download/UNF-test_base")
            series = session.exec(select(Series)).one()
            self.assertEqual(series.origin, "imported")
            self.assertIsNone(series.sonarr_series_id)
            self.assertIsNone(series.identity_verified_at)

    # ------------------------------------------------------------
    # IDs locales se reconstruyen aun cuando difieren del origen. Selección
    # manual NULL se conserva y no cae al vínculo TVDB legacy; sin red.
    # ------------------------------------------------------------
    def test_local_ids_remapped_and_manual_unlink(self):
        with Session(self.engine) as session:
            session.add(Series(tvdb_id=123, title="Preexistente", id=90))
            session.commit()
        import_catalog(self.engine, encode_catalog(sample_catalog()))
        with Session(self.engine) as session:
            row = session.get(TorrentCache, "UNF-test")
            self.assertGreater(row.series_id, 90)
            session.flush()
            row.series_id = None
            row.identification_status = "not_found"
            row.tvdb_id = "42"
            session.add(row)
            session.commit()
        self.assertIsNone(decode_catalog(export_catalog(self.engine)).torrents[0].tvdb_id)

    # ------------------------------------------------------------
    # Una decisión neutral explícita vacía no puede resucitar vínculo/título
    # legacy al exportar ni tras restaurar. Usa writers del catálogo y round-trip en
    # DBs efímeras; conserva campos legacy intactos para exponer el fallback.
    # ------------------------------------------------------------
    def test_explicit_neutral_clear_does_not_revive_legacy(self):
        with Session(self.engine) as session:
            session.flush()
            session.add(TorrentCache(guid="UNF-clear", original_title="Ficha", enriched_title="Ficha",
                                    tvdb_id="42", ai_translated_title="Título anterior", ai_status="Listo"))
            session.commit()
            self.assertTrue(apply_identity_decision(session, "UNF-clear",
                            IdentityDecision(series_id=None, source="automatic", input_revision=0)))
            self.assertTrue(apply_normalization_decision(session, "UNF-clear",
                            NormalizationDecision(normalized_title=None, parsed_season=-1, source="automatic")))
            session.commit()
        raw = export_catalog(self.engine)
        torrent = decode_catalog(raw).torrents[0]
        self.assertIsNone(torrent.tvdb_id)
        self.assertIsNone(torrent.normalized_title)
        restored = create_sqlite_engine(self.path.parent / "restored.db")
        self.addCleanup(restored.dispose)
        SQLModel.metadata.create_all(restored)
        import_catalog(restored, raw)
        again = decode_catalog(export_catalog(restored)).torrents[0]
        self.assertIsNone(again.tvdb_id)
        self.assertIsNone(again.normalized_title)

    # ------------------------------------------------------------
    # Import repetido es idempotente y no pisa correcciones manuales. Inspecciona
    # SQL para exigir cero INSERT/UPDATE/DELETE en segunda pasada; solo DB propia.
    # ------------------------------------------------------------
    def test_repeat_preserves_manual_and_no_writes(self):
        raw = encode_catalog(sample_catalog())
        import_catalog(self.engine, raw)
        with Session(self.engine) as session:
            row = session.get(TorrentCache, "UNF-test")
            row.description_override = "Corregida"
            session.add(row)
            session.commit()
        writes = []

        # ------------------------------------------------------------
        # Recoge únicamente DML en la conexión temporal; no altera SQL ni
        # valores.
        # ------------------------------------------------------------
        def collect(connection, cursor, statement, parameters, context, executemany):
            if statement.lstrip().split()[0].upper() in ("INSERT", "UPDATE", "DELETE"):
                writes.append(statement)

        event.listen(self.engine, "before_cursor_execute", collect)
        try:
            result = import_catalog(self.engine, raw)
        finally:
            event.remove(self.engine, "before_cursor_execute", collect)
        self.assertEqual(writes, [])
        self.assertEqual(sum(result["added"].values()), 0)
        self.assertEqual(len(result["conflicts"]), 5)
        with Session(self.engine) as session:
            self.assertEqual(session.get(TorrentCache, "UNF-test").description_override, "Corregida")

    # ------------------------------------------------------------
    # Un fallo tras insertar maestros/fichas revierte toda la transacción. Se
    # fuerza colisión externa de episodio contra datos válidos del destino.
    # No mocks de commit: se verifica persistencia real temporal tras el error.
    # ------------------------------------------------------------
    def test_mid_import_failure_rolls_back_every_insert(self):
        with Session(self.engine) as session:
            series = Series(tvdb_id=99, title="Otra serie")
            session.add(series)
            session.flush()
            session.add(Season(series_id=series.id, season_number=1))
            session.flush()
            session.add(Episode(series_id=series.id, season_number=1, episode_number=1, tvdb_episode_id=4201))
            session.commit()
        with self.assertRaises(CatalogFormatError):
            import_catalog(self.engine, encode_catalog(sample_catalog()))
        with Session(self.engine) as session:
            self.assertEqual([row.tvdb_id for row in session.exec(select(Series))], [99])
            self.assertIsNone(session.get(TorrentCache, "UNF-test"))
            self.assertEqual(len(session.exec(select(Season)).all()), 1)

    # ------------------------------------------------------------
    # Fichero inválido se rechaza incluso antes de pedir una conexión. No hace
    # SQL/red; el mock permite detectar cualquier acceso prematuro a DB.
    # ------------------------------------------------------------
    def test_invalid_package_never_opens_database(self):
        with patch.object(self.engine, "connect", side_effect=AssertionError("Acceso prematuro")):
            with self.assertRaises(CatalogFormatError):
                import_catalog(self.engine, b'{"type":"torrent_catalog","format_version":999}')

    # ------------------------------------------------------------
    # Import habilita FKs en su conexión y restaura la política legacy después
    # de éxito o rollback. No cambia globales; segunda factoría sobre DB temporal.
    # ------------------------------------------------------------
    def test_foreign_key_enforcement_is_scoped(self):
        engine = create_sqlite_engine(self.path, enforce_foreign_keys=False)
        self.addCleanup(engine.dispose)
        with catalog_session(engine, write=True) as session:
            self.assertEqual(session.connection().exec_driver_sql("PRAGMA foreign_keys").scalar(), 1)
        with self.assertRaises(RuntimeError), catalog_session(engine, write=True):
            raise RuntimeError("Simulated")
        with engine.connect() as connection:
            self.assertEqual(connection.exec_driver_sql("PRAGMA foreign_keys").scalar(), 0)
        result = import_catalog(engine, encode_catalog(sample_catalog()))
        self.assertEqual(result["added"]["torrents"], 1)

    # ------------------------------------------------------------
    # Dos hilos/conexiones importan a la vez; BEGIN IMMEDIATE serializa consulta
    # e inserción. Uno añade y otro conserva sin duplicados. Threads siempre
    # terminan dentro del executor; DB/sockets ajenos no participan.
    # ------------------------------------------------------------
    def test_concurrent_imports_do_not_duplicate(self):
        barrier = threading.Barrier(2, timeout=5)
        raw = encode_catalog(sample_catalog())

        # ------------------------------------------------------------
        # Espera el otro hilo y devuelve informe de importación local acotada.
        # ------------------------------------------------------------
        def run():
            barrier.wait()
            return import_catalog(self.engine, raw)

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(run) for _ in range(2)]
            results = [future.result(timeout=10) for future in futures]
        self.assertEqual(sorted(result["added"]["torrents"] for result in results), [0, 1])



    # ------------------------------------------------------------
    # Export no copia credenciales de URL de descarga, telemetría ni IDs Sonarr
    # locales. Pendientes y manuales se incluyen sin filtros; datos inventados.
    # ------------------------------------------------------------
    def test_export_excludes_runtime_fields_and_includes_pending(self):
        import_catalog(self.engine, encode_catalog(sample_catalog()))
        with Session(self.engine) as session:
            row = session.get(TorrentCache, "UNF-test")
            row.download_url = "http://local/api/download/x?apikey=FAKE_SECRET"
            row.exists_in_client = True
            row.progress = 0.8
            session.add(row)
            session.add(TorrentCache(guid="UNF-pending", original_title="Pending", enriched_title="Pending"))
            series = session.exec(select(Series)).one()
            series.origin = "sonarr_library"
            series.sonarr_series_id = 900
            series.in_sonarr_library = True
            series.identity_verified_at = datetime(2026, 9, 22)
            session.add(series)
            session.commit()
        raw = export_catalog(self.engine)
        self.assertNotIn(b"FAKE_SECRET", raw)
        for key in ("download_url", "progress", "sonarr_series_id", "identity_verified_at", "series_id"):
            self.assertNotIn('"' + key + '"', raw.decode())
        self.assertEqual(len(decode_catalog(raw).torrents), 2)

    # ------------------------------------------------------------
    # Export adapta maestro y ficha legacy sin exigir migración de filas. La
    # selección manual de origen se conserva sin inventar ID local Sonarr.
    # ------------------------------------------------------------
    def test_export_reads_legacy_without_writing_it(self):
        with Session(self.engine) as session:
            session.flush()
            session.add(TorrentCache(guid="UNF-old", tvdb_id="42", tvdb_status="Manual",
                                    original_title="Old", enriched_title="Old", ai_status="Manual", ai_translated_title="Manual title"))
            session.commit()
        data = decode_catalog(export_catalog(self.engine))
        self.assertEqual(data.torrents[0].identity_source, "automatic")
        self.assertEqual(data.torrents[0].normalization_source, "automatic")
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(Series)).all(), [])

    # ------------------------------------------------------------
    # Presupuesto acumulado detiene lectura de origen antes de materializar
    # todo el catálogo. Reduce límite, exige error y reutiliza engine después;
    # no afecta presupuesto real ni conexiones del runtime.
    # ------------------------------------------------------------
    def test_export_bounds_source_materialization(self):
        import_catalog(self.engine, encode_catalog(sample_catalog()))
        with patch("core.app.catalog_io.MAX_BYTES", 20), self.assertRaises(CatalogFormatError):
            export_catalog(self.engine)
        self.assertEqual(len(decode_catalog(export_catalog(self.engine)).torrents), 1)

    # ------------------------------------------------------------
    # Más de cien duplicados mantiene conteos exactos sin informe ilimitado.
    # Solo registra fichas mínimas sintéticas en la base efímera de la prueba.
    # ------------------------------------------------------------
    def test_conflict_report_is_bounded(self):
        data = {"torrents": [{"guid": f"UNF-{number}", "original_title": "X", "enriched_title": "X",
                              "first_seen_at": "2026-01-01T00:00:00Z"} for number in range(101)]}
        raw = encode_catalog(data)
        import_catalog(self.engine, raw)
        result = import_catalog(self.engine, raw)
        self.assertEqual(result["skipped"]["torrents"], 101)
        self.assertEqual(len(result["conflicts"]), 100)
        self.assertTrue(result["conflicts_truncated"])
