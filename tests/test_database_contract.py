import unittest

from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, create_engine

from core.database.catalog_models import Episode, Season, Series
from core.database.models import TorrentCache
from services.arr.sonarr_contracts import finale_type, parse_episodes
from services.metadata.contracts import NormalizationDecision


class TorrentCacheSchemaTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Sin entradas ni salida, crea/modifica una SQLite efímera y verifica las
    # columnas de una release limpia y que temporada sea obligatoria. Depende de
    # SQLModel/create_engine/inspect; errores SQL o asserts fallan, nunca la DB real.
    # ------------------------------------------------------------
    def test_clean_database_contains_scrape_contract(self):
        test_engine = create_engine("sqlite://")
        self.addCleanup(test_engine.dispose)
        SQLModel.metadata.create_all(test_engine)

        columns = {
            column["name"]: column
            for column in inspect(test_engine).get_columns(TorrentCache.__tablename__)
        }

        expected = {
            "tracker_title",
            "forum_url",
            "screenshots_json",
            "tracker_metadata_json",
            "file_entries_json",
            "published_at",
            "first_seen_at",
            "last_scraped_at",
            "scrape_revision",
            "description_override",
            "tags_override",
            "tracker_freeleech",
            "tracker_seeders",
            "tracker_leechers",
        }
        self.assertTrue(expected.issubset(columns))
        self.assertNotIn("pub_date", columns)
        self.assertTrue(columns["size_bytes"]["nullable"])
        self.assertFalse(columns["parsed_season"]["nullable"])

    # ------------------------------------------------------------
    # Sin entradas ni salida, construye solo en memoria una ficha sin tamaño,
    # freeleech, swarm ni frescura y comprueba None junto al sentinel de temporada.
    # Depende de TorrentCache, no hace I/O y cualquier aserción fallida se propaga.
    # ------------------------------------------------------------
    def test_unknown_remote_values_remain_nullable(self):
        torrent = TorrentCache(
            guid="UNF-test",
            original_title="Ficha de prueba",
            enriched_title="Ficha de prueba",
        )

        self.assertIsNone(torrent.size_bytes)
        self.assertIsNone(torrent.tracker_freeleech)
        self.assertIsNone(torrent.tracker_seeders)
        self.assertIsNone(torrent.tracker_leechers)
        self.assertIsNone(torrent.last_scraped_at)
        self.assertEqual(torrent.parsed_season, -1)
        self.assertIsNone(torrent.covered_episode_start)
        self.assertIsNone(torrent.covered_episode_end)

    # ------------------------------------------------------------
    # Restricción ck_torrent_covered_episodes en SQLite efímera: rango nulo o
    # temporada acreditada con inicio <= fin; un extremo suelto, rango invertido o
    # rango sin temporada fallan. Depende de create_all/Session; nunca la DB real.
    # ------------------------------------------------------------
    def test_covered_episode_range_constraint(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        SQLModel.metadata.create_all(engine)
        valid = [dict(), dict(parsed_season=1, covered_episode_start=13, covered_episode_end=25),
                 dict(parsed_season=0, covered_episode_start=4, covered_episode_end=4)]
        invalid = [dict(parsed_season=1, covered_episode_start=13), dict(parsed_season=1, covered_episode_start=5,
                   covered_episode_end=4), dict(parsed_season=-1, covered_episode_start=1, covered_episode_end=12)]
        for index, values in enumerate(valid + invalid):
            with Session(engine) as session:
                session.add(TorrentCache(guid=f"UNF-{index}", original_title="T", enriched_title="T", **values))
                if values in invalid:
                    with self.assertRaises(IntegrityError):
                        session.commit()
                else:
                    session.commit()


    # ------------------------------------------------------------
    # NormalizationDecision aplica la misma regla que la constraint antes de SQL:
    # rango completo con temporada acreditada; extremo suelto, invertido o sin
    # temporada se rechazan. Puro, sin DB.
    # ------------------------------------------------------------
    def test_normalization_decision_validates_range(self):
        ok = NormalizationDecision(normalized_title='T', parsed_season=1, source='automatic',
                                   covered_episode_start=13, covered_episode_end=25)
        self.assertEqual((ok.covered_episode_start, ok.covered_episode_end), (13, 25))
        for start, end, season in ((13, None, 1), (5, 4, 1), (1, 12, -1)):
            with self.assertRaises(ValueError):
                NormalizationDecision(normalized_title='T', parsed_season=season, source='automatic',
                                      covered_episode_start=start, covered_episode_end=end)


class EpisodeFinaleTests(unittest.TestCase):
    # ------------------------------------------------------------
    # finale_type normaliza la marca finaleType de Sonarr y parse_episodes la
    # proyecta; ausente o desconocida queda en None sin abortar la sincronización.
    # Puro: filas sintéticas, sin red ni SQL.
    # ------------------------------------------------------------
    def test_sonarr_finale_type_projection(self):
        self.assertEqual(finale_type("Midseason"), "midseason")
        self.assertIsNone(finale_type("start"))
        self.assertIsNone(finale_type(None))
        rows = [dict(seriesId=7, id=10 + n, seasonNumber=1, episodeNumber=n, finaleType=value)
                for n, value in ((12, "midseason"), (25, "season"), (13, None), (14, "otra"))]
        parsed = {row.episode_number: row.finale_type for row in parse_episodes(rows, 7)}
        self.assertEqual(parsed, {12: "midseason", 25: "season", 13: None, 14: None})

    # ------------------------------------------------------------
    # ck_episode_finale_type acepta las tres marcas conocidas o NULL y rechaza otro
    # texto. SQLite efímera con serie y temporada mínimas; nunca la DB real.
    # ------------------------------------------------------------
    def test_episode_finale_type_constraint(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session:
            series = Series(tvdb_id=1, title="Serie", origin="imported")
            session.add(series)
            session.flush()
            session.add(Season(series_id=series.id, season_number=1))
            session.add(Episode(series_id=series.id, season_number=1, episode_number=12, finale_type="midseason"))
            session.commit()
            session.add(Episode(series_id=series.id, season_number=1, episode_number=13, finale_type="otra"))
            with self.assertRaises(IntegrityError):
                session.commit()


if __name__ == "__main__":
    unittest.main()
