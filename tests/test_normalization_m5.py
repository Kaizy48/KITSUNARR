"""Normalización y carreras entre sesiones, con SQLite temporal sin red."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sqlmodel import SQLModel, Session

from core.database.connection import create_sqlite_engine
from core.database.catalog import apply_normalization_decision
from core.database.models import TorrentCache
from services.metadata.contracts import NormalizationDecision
from services.metadata.normalization import normalize_release
from services.metadata.normalization_store import prepare_normalization, commit_normalization


class NormalizationRulesTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Marcadores sin ambigüedad, S00, episodio y numeración anual; no requiere
    # IA/Sonarr ni asume equivalencia entre temporada tracker y Sonarr.
    # ------------------------------------------------------------
    def test_explicit_seasons(self):
        for title, expected in (("Anime S00", 0), ("Anime S02E03-12", 2),
                ("Anime Season 2", 2), ("Anime Temporada: 3", 3),
                ("Anime S2026", 2026), ("Anime S2147483647", 2147483647)):
            with self.subTest(title=title):
                result = normalize_release(title)
                self.assertEqual(result.decision.parsed_season, expected)
                self.assertFalse(result.needs_review)

    # ------------------------------------------------------------
    # OVA, especiales, número de secuela, episodio/resolución/año y narrativa
    # no son temporada explícita. Desconocida no se convierte en S01/S00.
    # ------------------------------------------------------------
    def test_absence_does_not_invent_seasons(self):
        for title in ("Anime OVA", "Anime Especiales", "Anime 2", "Anime [1080p]",
                      "Anime 2026", "Anime E03", "Anime [12 episodios]"):
            with self.subTest(title=title):
                result = normalize_release(title, "Tras la temporada 1 comienza esta historia.")
                self.assertEqual(result.decision.parsed_season, -1)
                self.assertFalse(result.needs_review)

    # ------------------------------------------------------------
    # Solo etiquetas completas en descripción; contradicción con título necesita
    # revisión. Repetir la misma evidencia no crea un conflicto artificial.
    # ------------------------------------------------------------
    def test_description_labels_and_conflicts(self):
        self.assertEqual(normalize_release("Anime", "Sinopsis\nTemporada: 2\nFin").decision.parsed_season, 2)
        self.assertEqual(normalize_release("Anime", "Temporada: 2 de otra serie").decision.parsed_season, -1)
        self.assertFalse(normalize_release("Anime S02", "Season: 2").needs_review)
        result = normalize_release("Anime S02", "Temporada: 1")
        self.assertTrue(result.season.conflict)
        self.assertEqual(result.decision.parsed_season, -1)

    # ------------------------------------------------------------
    # Rangos conservan extremos como diagnóstico sin declarar solo S01; no
    # enumeran Int32. El contrato singular de DB no representa un rango completo.
    # ------------------------------------------------------------
    def test_ranges_are_not_collapsed(self):
        for title in ("Anime S01-S03", "Anime Season 1-3", "Anime temporada 1–3"):
            result = normalize_release(title)
            self.assertEqual((result.season.start, result.season.end), (1, 3))
            self.assertTrue(result.needs_review)
            self.assertEqual(result.decision.parsed_season, -1)
        self.assertTrue(normalize_release("Anime S00-S2147483647").needs_review)

    # ------------------------------------------------------------
    # Evidencia conflictiva/invertida/fuera de Int32/saturada falla cerrada,
    # no elige primer marcador ni recorta un entero excesivo a prefijo válido.
    # ------------------------------------------------------------
    def test_invalid_or_excessive_evidence(self):
        for title, description in (("Anime S03-S01", ""), ("Anime S01 S02", ""),
                ("Anime S2147483648", ""), ("Anime S1-S999999999999", ""),
                ("Anime", "Season: 1\n" * 65)):
            result = normalize_release(title, description)
            self.assertTrue(result.season.conflict)
            self.assertTrue(result.needs_review)
            self.assertEqual(result.decision.parsed_season, -1)

    # ------------------------------------------------------------
    # Limpieza preserva técnica/fansub/Unicode/números; solo retira identificadores
    # TVDB y espacios redundantes. Ningún texto libre acredita identidad.
    # ------------------------------------------------------------
    def test_title_cleaning_is_conservative(self):
        result = normalize_release("  東京  2\t[Dual Fansub] [1080p] [tvdb-123] tvdb:456 ")
        self.assertEqual(result.decision.normalized_title, "東京 2 [Dual Fansub] [1080p]")
        self.assertIsNone(normalize_release(" [TVDB:1] ").decision.normalized_title)
        self.assertTrue(normalize_release("").needs_review)

    # ------------------------------------------------------------
    # Inputs inválidos fallan sin truncado de evidencia ni excepción con el
    # payload. Se comprueban límites exactos, controles y tipos ajenos a str.
    # ------------------------------------------------------------
    def test_input_limits(self):
        for title, desc in ((None, ""), ("x" * 501, ""), ("Anime", "x" * 50001),
                            ("Anime\x00", ""), ("Anime", "\ud800"), ("Anime", None)):
            with self.assertRaises(ValueError):
                normalize_release(title, desc)
        self.assertEqual(len(normalize_release("x" * 500, "x" * 50000).decision.normalized_title), 500)


class NormalizationStoreTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Crea DB limpia sin configuración ni credenciales; registra cleanup de
    # engine antes de fixtures. Datos ficticios para comprobar ownership completo.
    # ------------------------------------------------------------
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="kitsunarr-normalization-")
        self.addCleanup(folder.cleanup)
        self.engine = create_sqlite_engine(Path(folder.name) / "test.db")
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(TorrentCache(guid="test", original_title="Anime S02", enriched_title="Original",
                description="Temporada: 2", size_bytes=5209240670, info_hash="a" * 40,
                identity_source="manual", identification_status="not_found", is_batch=True))
            session.commit()

    # ------------------------------------------------------------
    # Lee copia completa y cierra sesión antes de comparar o modificar en tests.
    # ------------------------------------------------------------
    def row(self):
        with Session(self.engine) as session:
            return session.get(TorrentCache, "test").model_dump()

    # ------------------------------------------------------------
    # Simula writer concurrente con commit independiente; no servicios externos.
    # ------------------------------------------------------------
    def edit(self, **values):
        with Session(self.engine) as session:
            row = session.get(TorrentCache, "test")
            for name, value in values.items():
                setattr(row, name, value)
            session.add(row)
            session.commit()

    # ------------------------------------------------------------
    # Manual de identidad NO protege normalización automática. Sin Sonarr/IA
    # configurado persiste y conserva todo salvo las seis columnas de su dominio.
    # ------------------------------------------------------------
    def test_offline_independent_ownership(self):
        before = self.row()
        snapshot = prepare_normalization(self.engine, "test")
        self.assertTrue(commit_normalization(self.engine, snapshot))
        after = self.row()
        self.assertEqual(after["parsed_season"], 2)
        self.assertEqual(after["normalization_status"], "ready")
        allowed = {"normalized_title", "parsed_season", "normalization_source", "normalization_status",
                   "normalization_updated_at", "normalization_attempt_count", "normalization_next_retry_at"}
        self.assertEqual({k: v for k, v in before.items() if k not in allowed},
                         {k: v for k, v in after.items() if k not in allowed})
        self.assertFalse(commit_normalization(self.engine, snapshot))

    # ------------------------------------------------------------
    # Una decisión manual durante el cálculo domina incluso si su título es None.
    # Valida la guarda SQL entre sesiones y el helper del catálogo; no se libera propiedad.
    # ------------------------------------------------------------
    def test_manual_edit_wins_inflight(self):
        snapshot = prepare_normalization(self.engine, "test")
        with Session(self.engine) as session:
            apply_normalization_decision(session, "test", NormalizationDecision(
                normalized_title=None, parsed_season=0, source="manual"))
            session.commit()
        self.assertFalse(commit_normalization(self.engine, snapshot))
        self.assertFalse(commit_normalization(self.engine, prepare_normalization(self.engine, "test")))
        self.assertEqual(self.row()["parsed_season"], 0)

    # ------------------------------------------------------------
    # Edición o nueva revisión invalidan staging, incluso sin modificar fuente.
    # Cambiar frescura o telemetría ajenas no descarta un cálculo válido.
    # ------------------------------------------------------------
    def test_input_revision_and_telemetry_guards(self):
        for values in ({"original_title": "Anime S03"}, {"description_override": ""},
                       {"identity_input_revision": 1}, {"normalization_status": "blocked"}):
            snapshot = prepare_normalization(self.engine, "test")
            self.edit(**values)
            self.assertFalse(commit_normalization(self.engine, snapshot))
        snapshot = prepare_normalization(self.engine, "test")
        self.edit(progress=0.25, tracker_seeders=12)
        self.assertTrue(commit_normalization(self.engine, snapshot))
        self.assertEqual(self.row()["progress"], 0.25)

    # ------------------------------------------------------------
    # Override vacío impide recuperar temporada de descripción remota; rangos y
    # vacío terminan blocked, con lote anterior preservado y sin reintento tácito.
    # ------------------------------------------------------------
    def test_override_and_terminal_review(self):
        self.edit(original_title="Anime", description_override="")
        self.assertTrue(commit_normalization(self.engine, prepare_normalization(self.engine, "test")))
        self.assertEqual(self.row()["parsed_season"], -1)
        for title in ("Anime S01-S03", ""):
            self.edit(original_title=title)
            self.assertTrue(commit_normalization(self.engine, prepare_normalization(self.engine, "test")))
            self.assertEqual(self.row()["normalization_status"], "blocked")
            self.assertTrue(self.row()["is_batch"])

    # ------------------------------------------------------------
    # Borrado concurrente no resucita ficha y fallo posterior al UPDATE revierte
    # la transacción entera. Excepciones no se convierten en éxito parcial.
    # ------------------------------------------------------------
    def test_rollback_and_missing(self):
        snapshot = prepare_normalization(self.engine, "test")
        before = self.row()
        # ------------------------------------------------------------
        # Inyecta fallo tras escritura del catálogo para verificar rollback del caller.
        # ------------------------------------------------------------
        def fail_after_update(*args):
            apply_normalization_decision(*args)
            raise RuntimeError("fallo de prueba")
        with patch("services.metadata.normalization_store.apply_normalization_decision", side_effect=fail_after_update):
            with self.assertRaises(RuntimeError):
                commit_normalization(self.engine, snapshot)
        self.assertEqual(self.row(), before)
        with Session(self.engine) as session:
            session.delete(session.get(TorrentCache, "test"))
            session.commit()
        self.assertFalse(commit_normalization(self.engine, snapshot))
        self.assertIsNone(prepare_normalization(self.engine, "test"))
