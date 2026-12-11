import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import ValidationError
from sqlalchemy import delete, inspect, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, select

from core.database.catalog import add_catalog_record, apply_identity_decision, apply_normalization_decision
from core.database.connection import create_sqlite_engine
from core.database.models import (
    Episode, Season, Series, SystemConfig, TorrentCache, TorrentSeriesCandidate,
)
from services.metadata.contracts import (
    CandidateData, EpisodeBatch, EpisodeData, IdentityDecision,
    NormalizationDecision, SeasonData, SeriesData, WorkState,
)


class CatalogDatabaseTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Crea una DB en directorio temporal propio con FKs y registra liberación
    # de engine/directorio incluso ante fallo. No importa configuración, secretos
    # ni servicios remotos; errores de DDL/tempfile fallan la prueba.
    # ------------------------------------------------------------
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="kitsunarr-m1-")
        self.addCleanup(directory.cleanup)
        self.engine = create_sqlite_engine(Path(directory.name) / "catalog.db")
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)

    # ------------------------------------------------------------
    # Inserta maestro importado o verificado en la Session temporal recibida y
    # devuelve la fila con ID. Usa el mismo contrato/escritura que M1, sin commit
    # ni red; propaga ValidationError/IntegrityError a la prueba.
    # ------------------------------------------------------------
    def series(self, session, tvdb_id=42, verified=False):
        return add_catalog_record(session, SeriesData(
            tvdb_id=tvdb_id, title="Serie de prueba",
            origin="sonarr_library" if verified else "imported",
            sonarr_series_id=tvdb_id + 100 if verified else None,
            in_sonarr_library=True if verified else None,
            identity_verified_at=datetime(2026, 9, 22) if verified else None,
        ))

    # ------------------------------------------------------------
    # Añade ficha de tracker mínima a la sesión efímera y devuelve ORM. No cambia
    # fixtures ni servicios; flush/constraints se propagan, commit es del caller.
    # ------------------------------------------------------------
    def torrent(self, session, guid="UNF-test"):
        row = TorrentCache(guid=guid, original_title="Ficha", enriched_title="Ficha")
        session.add(row)
        session.flush()
        return row

    # ------------------------------------------------------------
    # Ejecuta una escritura SQL inválida contra DB efímera, exige IntegrityError
    # y revierte al salir. No deja cambios; depende de engine.begin y asserts.
    # ------------------------------------------------------------
    def rejects(self, statement):
        with self.assertRaises(IntegrityError), self.engine.begin() as connection:
            connection.execute(statement)

    # ------------------------------------------------------------
    # Verifica creación íntegra de tablas e índices en DB nueva; sin entradas,
    # solo introspección SQL local. Errores/reflexión o asserts fallan.
    # ------------------------------------------------------------
    def test_clean_schema_and_indexes(self):
        schema = inspect(self.engine)
        self.assertTrue({"series", "season", "episode", "torrent_series_candidate"} <= set(schema.get_table_names()))
        self.assertIn("ix_torrent_identity_queue", {index["name"] for index in schema.get_indexes("torrentcache")})
        with Session(self.engine) as session:
            config = SystemConfig(api_key="fake")
            session.add(config)
            session.commit()

    # ------------------------------------------------------------
    # Mantiene dos conexiones físicas a la vez y luego renueva pool; las tres
    # deben tener FKs. Solo lee PRAGMA y libera conexiones/engine; asserts fallan.
    # ------------------------------------------------------------
    def test_foreign_keys_on_every_connection_including_reconnect(self):
        with self.engine.connect() as first, self.engine.connect() as second:
            self.assertIsNot(first.connection.driver_connection, second.connection.driver_connection)
            for connection in (first, second):
                self.assertEqual(connection.exec_driver_sql("PRAGMA foreign_keys").scalar(), 1)
        self.engine.dispose()
        with self.engine.connect() as third:
            self.assertEqual(third.exec_driver_sql("PRAGMA foreign_keys").scalar(), 1)

    # ------------------------------------------------------------
    # Comprueba rechazo explícito del engine legacy sin FKs. DB en memoria propia,
    # sin tocar runtime; RuntimeError esperado evita escribir relaciones débiles.
    # ------------------------------------------------------------
    def test_catalog_refuses_unprepared_legacy_connection(self):
        engine = create_sqlite_engine(":memory:", enforce_foreign_keys=False)
        self.addCleanup(engine.dispose)
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session, self.assertRaises(RuntimeError):
            self.series(session)

    # ------------------------------------------------------------
    # Comprueba unicidad de TVDB/ID Sonarr y admite varios NULL internos. Usa
    # datos inventados y rollback por caso; no busca series reales.
    # ------------------------------------------------------------
    def test_series_identity_uniqueness_and_nullable_sonarr(self):
        with Session(self.engine) as session:
            self.series(session)
            self.series(session, 43)
            self.series(session, 44, verified=True)
            session.commit()
        self.rejects(Series.__table__.insert().values(tvdb_id=42, title="Duplicada"))
        self.rejects(Series.__table__.insert().values(
            tvdb_id=99, title="Duplicada", sonarr_series_id=144,
            origin="sonarr_library", in_sonarr_library=True,
            identity_verified_at=datetime(2026, 9, 22),
        ))

    # ------------------------------------------------------------
    # Verifica que ni SQL directo convierte una importación en identidad validada.
    # Escribe solo DB efímera; IntegrityError esperado y rollback por subcaso.
    # ------------------------------------------------------------
    def test_database_rejects_false_authority_and_invalid_ids(self):
        for fields in (
            {"sonarr_series_id": 7}, {"identity_verified_at": datetime(2026, 9, 22)},
            {"origin": "sonarr_library"}, {"origin": "sonarr_lookup", "identity_verified_at": datetime(2026, 9, 22)},
            {"tvdb_id": -1}, {"title": " "}, {"origin": "untrusted"},
        ):
            with self.subTest(fields=fields):
                self.rejects(Series.__table__.insert().values({"tvdb_id": 42, "title": "Serie", **fields}))

    # ------------------------------------------------------------
    # Preserva S00, -1 únicamente en torrent y numeración absoluta/escena nullable
    # o cero. Persiste/recarga datos efímeros y rechaza temporadas/episodios ajenos.
    # Errores de constraints/asserts son el criterio de aceptación.
    # ------------------------------------------------------------
    def test_season_zero_unknown_and_episode_numbering(self):
        with Session(self.engine) as session:
            series = self.series(session)
            add_catalog_record(session, SeasonData(series_id=series.id, season_number=0))
            episode = add_catalog_record(session, EpisodeData(
                series_id=series.id, season_number=0, episode_number=1,
                absolute_number=None, scene_episode_number=0,
            ))
            torrent = self.torrent(session)
            session.commit()
            self.assertEqual(torrent.parsed_season, -1)
            self.assertIsNone(episode.absolute_number)
            self.assertEqual(episode.scene_episode_number, 0)
            identifier = series.id
        self.rejects(Season.__table__.insert().values(series_id=identifier, season_number=-1))
        self.rejects(Season.__table__.insert().values(series_id=identifier, season_number=0))
        self.rejects(Episode.__table__.insert().values(series_id=identifier, season_number=1, episode_number=1))
        self.rejects(Episode.__table__.insert().values(series_id=identifier, season_number=0, episode_number=1))

    # ------------------------------------------------------------
    # Verifica cascada de candidatos al borrar una ficha, no borrado del maestro.
    # Opera con SQL directo como haría un endpoint, solo en DB temporal; asserts.
    # ------------------------------------------------------------
    def test_torrent_delete_cascades_only_candidates(self):
        with Session(self.engine) as session:
            series = self.series(session)
            torrent = self.torrent(session)
            add_catalog_record(session, CandidateData(torrent_guid=torrent.guid, series_id=series.id, input_revision=0))
            session.execute(delete(TorrentCache).where(TorrentCache.guid == torrent.guid))
            session.commit()
            self.assertEqual(session.exec(select(TorrentSeriesCandidate)).all(), [])
            self.assertIsNotNone(session.get(Series, series.id))

    # ------------------------------------------------------------
    # Intenta borrar maestro vinculado (RESTRICT), luego desvincula expresamente
    # y comprueba limpieza de temporadas/episodios/arte. No hay operación remota;
    # errores/asserts se propagan y la primera transacción se revierte.
    # ------------------------------------------------------------
    def test_linked_series_restrict_then_explicit_unlink_and_cascade(self):
        with Session(self.engine) as session:
            series = self.series(session, verified=True)
            self.torrent(session)
            add_catalog_record(session, SeasonData(series_id=series.id, season_number=0))
            add_catalog_record(session, EpisodeData(series_id=series.id, season_number=0, episode_number=1))
            apply_identity_decision(session, "UNF-test", IdentityDecision(series_id=series.id, source="manual", input_revision=0))
            identifier = series.id
            session.commit()
        self.rejects(delete(Series).where(Series.id == identifier))
        with Session(self.engine) as session:
            apply_identity_decision(session, "UNF-test", IdentityDecision(series_id=None, source="manual", input_revision=0))
            session.execute(delete(Series).where(Series.id == identifier))
            session.commit()
            for model in (Season, Episode):
                self.assertEqual(session.exec(select(model)).all(), [])
            self.assertIsNotNone(session.get(TorrentCache, "UNF-test"))

    # ------------------------------------------------------------
    # Verifica FK del catálogo en candidatos, selección final y scope del arte.
    # Cada SQL inválido hace rollback efímero; no toca tracker/Sonarr/archivos.
    # ------------------------------------------------------------
    def test_orphan_links_and_wrong_season_are_rejected(self):
        with Session(self.engine) as session:
            series = self.series(session)
            self.torrent(session)
            identifier = series.id
            session.commit()
        self.rejects(TorrentSeriesCandidate.__table__.insert().values(torrent_guid="missing", series_id=identifier))
        self.rejects(TorrentSeriesCandidate.__table__.insert().values(torrent_guid="UNF-test", series_id=999))
        self.rejects(update(TorrentCache).values(series_id=999))



    # ------------------------------------------------------------
    # Confirma que un resultado automático/importado tardío no revierte un
    # desvínculo manual confirmado en otra sesión. Dos transacciones cortas,
    # sin red, simulan el orden de finalización real y asserts verifican estado.
    # ------------------------------------------------------------
    def test_manual_unlink_wins_over_late_automatic_or_imported_result(self):
        with Session(self.engine) as session:
            series = self.series(session, verified=True)
            identifier = series.id
            self.torrent(session)
            session.commit()
        with Session(self.engine) as user_session:
            self.assertTrue(apply_identity_decision(user_session, "UNF-test", IdentityDecision(series_id=None, source="manual", input_revision=0)))
            user_session.commit()
        with Session(self.engine) as worker_session:
            for source in ("automatic", "imported"):
                self.assertFalse(apply_identity_decision(worker_session, "UNF-test", IdentityDecision(series_id=identifier, source=source, input_revision=0)))
            torrent = worker_session.get(TorrentCache, "UNF-test")
            self.assertIsNone(torrent.series_id)
            self.assertEqual(torrent.identification_status, "not_found")
            self.assertEqual(torrent.identity_source, "manual")

    # ------------------------------------------------------------
    # Rechaza una decisión calculada para otra revisión y comprueba que un
    # candidato importado no se vuelve ready. Solo DB temporal; sin llamadas ni
    # modificaciones al snapshot, errores/asserts se propagan.
    # ------------------------------------------------------------
    def test_revision_and_imported_authority(self):
        with Session(self.engine) as session:
            series = self.series(session)
            torrent = self.torrent(session)
            self.assertFalse(apply_identity_decision(session, torrent.guid, IdentityDecision(series_id=series.id, source="automatic", input_revision=1)))
            self.assertTrue(apply_identity_decision(session, torrent.guid, IdentityDecision(series_id=series.id, source="imported", input_revision=0)))
            session.refresh(torrent)
            self.assertEqual(torrent.identification_status, "blocked")
            with self.assertRaises(ValueError):
                apply_identity_decision(session, torrent.guid, IdentityDecision(series_id=999, source="manual", input_revision=0))

    # ------------------------------------------------------------
    # Incluso sobre maestro ya validado, importar una asociación torrent no
    # acredita que ese contenido pertenezca a la serie. Solo escribe DB temporal,
    # sin I/O externo; assert exige revisión antes de marcar identificación ready.
    # ------------------------------------------------------------
    def test_imported_decision_does_not_inherit_series_verification(self):
        with Session(self.engine) as session:
            series = self.series(session, verified=True)
            torrent = self.torrent(session)
            apply_identity_decision(session, torrent.guid, IdentityDecision(series_id=series.id, source="imported", input_revision=0))
            session.refresh(torrent)
            self.assertEqual(torrent.identification_status, "blocked")
            apply_identity_decision(session, torrent.guid, IdentityDecision(series_id=series.id, source="manual", input_revision=0))
            session.refresh(torrent)
            self.assertEqual(torrent.identification_status, "ready")

    # ------------------------------------------------------------
    # Comprueba propiedad manual de normalización y separación del tracker/qB.
    # Recibe nada, usa ficha efímera con cero real y campos desconocidos; asserts.
    # ------------------------------------------------------------
    def test_normalization_preserves_ownership_and_other_domains(self):
        with Session(self.engine) as session:
            torrent = self.torrent(session)
            torrent.description_override = "Descripción manual"
            torrent.tracker_seeders = 0
            torrent.progress = 0.5
            session.flush()
            manual = NormalizationDecision(normalized_title="Especial", parsed_season=0, source="manual")
            self.assertTrue(apply_normalization_decision(session, torrent.guid, manual))
            auto = NormalizationDecision(normalized_title="Otro", parsed_season=1, source="automatic")
            self.assertFalse(apply_normalization_decision(session, torrent.guid, auto))
            session.refresh(torrent)
            self.assertEqual(torrent.normalized_title, "Especial")
            self.assertEqual(torrent.parsed_season, 0)
            self.assertEqual(torrent.enriched_title, "Ficha")
            self.assertEqual(torrent.description_override, "Descripción manual")
            self.assertEqual(torrent.tracker_seeders, 0)
            self.assertIsNone(torrent.tracker_leechers)
            self.assertIsNone(torrent.size_bytes)
            self.assertEqual(torrent.progress, 0.5)

    # ------------------------------------------------------------
    # Fuerza error de constraint tras varias escrituras: no hay commits internos
    # y el rollback elimina todo el lote. Solo transacción efímera y asserts.
    # ------------------------------------------------------------
    def test_caller_transaction_rolls_back_whole_operation(self):
        with Session(self.engine) as session:
            with self.assertRaises(IntegrityError), session.begin():
                series = self.series(session)
                add_catalog_record(session, SeasonData(series_id=series.id, season_number=1))
                add_catalog_record(session, SeasonData(series_id=series.id, season_number=1))
            self.assertEqual(session.exec(select(Series)).all(), [])
            self.assertEqual(session.exec(select(Season)).all(), [])

    # ------------------------------------------------------------
    # Verifica revalidación de DTO mutado/model_construct antes de persistir.
    # Evita confiar en que el constructor ORM valide; solo DB de prueba/asserts.
    # ------------------------------------------------------------
    def test_bypassed_or_mutated_contract_is_revalidated(self):
        with Session(self.engine) as session:
            data = SeriesData(tvdb_id=42, title="Serie")
            data.tvdb_id = -1
            with self.assertRaises(ValidationError):
                add_catalog_record(session, data)
            with self.assertRaises(ValidationError):
                add_catalog_record(session, SeriesData.model_construct(tvdb_id=42, title=""))
            self.assertEqual(session.exec(select(Series)).all(), [])

    # ------------------------------------------------------------
    # Comprueba estados cerrados, rango Int32 de temporada y reintentos coherentes
    # aun usando SQL directo; temporadas por año ya no exceden el contrato.
    # No arranca workers: cada escritura inválida revierte su transacción local.
    # ------------------------------------------------------------
    def test_work_states_enforced_in_database(self):
        with Session(self.engine) as session:
            self.torrent(session)
            session.commit()
        for values in (
            {"parsed_season": -2}, {"parsed_season": 2**31},
            {"identification_status": "inventado"}, {"identification_status": "ready"},
            {"identification_attempt_count": -1}, {"identity_input_revision": -1},
            {"identification_status": "transient_error"},
            {"normalization_status": "not_found", "normalization_next_retry_at": datetime(2026, 9, 22)},
        ):
            with self.subTest(values=values):
                self.rejects(update(TorrentCache).values(**values))


class CatalogContractTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Rechaza IDs no enteros positivos, campos secretos y paths del SeriesResource.
    # DTO en memoria, sin DB/red; ValidationError es el resultado esperado.
    # ------------------------------------------------------------
    def test_strict_ids_and_extra_fields(self):
        for fields in ({"tvdb_id": 0}, {"tvdb_id": True}, {"tvdb_id": "42"}, {"path": "/library"}, {"api_key": "fake"}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                SeriesData.model_validate({"tvdb_id": 42, "title": "Serie", **fields})

    # ------------------------------------------------------------
    # Comprueba los tres orígenes válidos y rechazo de importación acreditada.
    # No consulta Sonarr: el cliente M3 será responsable de aportar evidencia.
    # ------------------------------------------------------------
    def test_authority_contract(self):
        imported = SeriesData(tvdb_id=42, title="Serie")
        self.assertIsNone(imported.in_sonarr_library)
        lookup = SeriesData(tvdb_id=42, title="Serie", origin="sonarr_lookup", in_sonarr_library=False, identity_verified_at=datetime.now(timezone.utc))
        self.assertIsNone(lookup.sonarr_series_id)
        with self.assertRaises(ValidationError):
            SeriesData(tvdb_id=42, title="Serie", sonarr_series_id=99)
        with self.assertRaises(ValidationError):
            SeriesData(tvdb_id=42, title="Serie", origin="sonarr_library")

    # ------------------------------------------------------------
    # Normaliza offset a UTC sin inventar español y limita listas de aliases.
    # Datos sintéticos en memoria; solo errores de validación y asserts.
    # ------------------------------------------------------------
    def test_dates_languages_and_payload_limits(self):
        date = datetime(2026, 9, 22, 10, tzinfo=timezone(timedelta(hours=2)))
        row = SeriesData(tvdb_id=42, title="Serie", origin="sonarr_lookup", in_sonarr_library=False, identity_verified_at=date)
        self.assertEqual(row.identity_verified_at, datetime(2026, 9, 22, 8))
        self.assertIsNone(row.overview_language)
        with self.assertRaises(ValidationError):
            SeriesData(tvdb_id=42, title="Serie", aliases=["Alias"] * 201)

    # ------------------------------------------------------------
    # Valida datasets completos antes de persistir: mismo ámbito, números/IDs
    # únicos y temporada correcta. No borra episodios existentes ni hace I/O.
    # ------------------------------------------------------------
    def test_episode_dataset_validation(self):
        first = EpisodeData(series_id=1, season_number=0, episode_number=1, sonarr_episode_id=7)
        EpisodeBatch(series_id=1, episodes=[first])
        for second in (
            first,
            EpisodeData(series_id=2, season_number=0, episode_number=2),
            EpisodeData(series_id=1, season_number=1, episode_number=1, sonarr_episode_id=7),
        ):
            with self.subTest(second=second), self.assertRaises(ValidationError):
                EpisodeBatch(series_id=1, episodes=[first, second])
        with self.assertRaises(ValidationError):
            SeasonData(series_id=1, season_number=-1)

    # ------------------------------------------------------------
    # Comprueba distinción entre omitir y enviar null explícito, y límites de la
    # temporada normalizada. DTOs puros; ValidationError/asserts fallan el test.
    # ------------------------------------------------------------
    def test_explicit_unlink_and_normalization_unknown(self):
        with self.assertRaises(ValidationError):
            IdentityDecision(source="manual", input_revision=0)
        self.assertIsNone(IdentityDecision(series_id=None, source="manual", input_revision=0).series_id)
        self.assertEqual(NormalizationDecision(normalized_title=None, parsed_season=-1, source="manual").parsed_season, -1)
        with self.assertRaises(ValidationError):
            NormalizationDecision(normalized_title="Serie", parsed_season=-2, source="manual")

    # ------------------------------------------------------------
    # Verifica terminal sin reintento y error transitorio con fecha obligatoria.
    # No ejecuta scheduler/worker ni espera; usa contratos puros y asserts.
    # ------------------------------------------------------------
    def test_terminal_and_retry_contract(self):
        self.assertIsNone(WorkState(status="not_found").next_retry_at)
        with self.assertRaises(ValidationError):
            WorkState(status="transient_error")
        with self.assertRaises(ValidationError):
            WorkState(status="ready", next_retry_at=datetime.now(timezone.utc))
        state = WorkState(status="transient_error", attempt_count=1, next_retry_at=datetime.now(timezone.utc))
        self.assertIsNone(state.next_retry_at.tzinfo)
