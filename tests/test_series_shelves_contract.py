import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class SeriesShelvesContractTests(unittest.TestCase):
    # ------------------------------------------------------------
    # La estantería de cada temporada se divide en sub-estanterías (temporada completa, Parte N);
    # especiales con y sin episodio comparten estantería y el audio externo va aparte. Solo
    # lectura del JavaScript; fija el helper puro, los sub-bloques y su uso en renderShelves.
    # ------------------------------------------------------------
    def test_shelves_use_grouping_helper(self):
        source = (ROOT / "static/js/views/series.js").read_text(encoding="utf-8")
        self.assertIn("function groupTorrentsForShelves(torrents)", source)
        self.assertIn("const groups = groupTorrentsForShelves(torrents);", source)
        self.assertIn("function createShelfElement(titleHtml, torrentsList, iconClass, colorClass, blocks = null)", source)
        for label in ("Temporada completa", "Parte ${index + 1}", "Sin episodio", "Audio externo", "Sin Temporada Identificada"):
            with self.subTest(label=label):
                self.assertIn(label, source)

    # ------------------------------------------------------------
    # Ejecuta groupTorrentsForShelves con Node (si está disponible): el audio va aparte aunque
    # tenga temporada, S00 se divide por episodio, las partes se ordenan por rango y una ficha
    # de varias temporadas entra en el tramo de cada una. Usa seasonSpansLabel de utils.js.
    # ------------------------------------------------------------
    @unittest.skipUnless(shutil.which("node"), "Node necesario para el contrato JavaScript.")
    def test_grouping_runs_in_node(self):
        utils = (ROOT / "static/js/core/utils.js").read_text(encoding="utf-8")
        view = (ROOT / "static/js/views/series.js").read_text(encoding="utf-8")
        pick = lambda text, name: re.search(r"function " + name + r"\(.*?\n}\n", text, re.S).group(0)
        rows = [
            dict(guid="full", parsed_season=2, covered_episodes=None),
            dict(guid="p2", parsed_season=2, covered_episodes=[13, 24]),
            dict(guid="p1", parsed_season=2, covered_episodes=[1, 12]),
            dict(guid="sp", parsed_season=0, covered_episodes=[4, 4]),
            dict(guid="sp?", parsed_season=0, covered_episodes=None),
            dict(guid="aud", parsed_season=1, covered_episodes=None, audio_only=True),
            dict(guid="unk", parsed_season=None),
            dict(guid="multi", parsed_season=-1, covered_episodes=None, season_spans=[
                dict(season=1, start=20, end=35, full=False), dict(season=2, start=1, end=24, full=True)]),
        ]
        script = (pick(utils, "normalizeSeasonNumber") + pick(utils, "seasonSpansLabel")
                  + pick(view, "groupTorrentsForShelves")) + f"""
const g = groupTorrentsForShelves({json.dumps(rows)});
const ids = list => list.map(t => t.guid);
console.log(JSON.stringify({{seasons: g.seasons.map(e => [e.season, ids(e.full), e.parts.map(p => [p.start, p.end, ids(p.items)])]),
  specials: ids(g.specials), pending: ids(g.specialsPending), audio: ids(g.audio), unknown: ids(g.unidentified)}}));"""
        out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=30).stdout)
        self.assertEqual(out, {"seasons": [[1, [], [[20, 35, ["multi"]]]],
                                           [2, ["full", "multi"], [[1, 12, ["p1"]], [13, 24, ["p2"]]]]],
                               "specials": ["sp"], "pending": ["sp?"], "audio": ["aud"], "unknown": ["unk"]})


if __name__ == "__main__":
    unittest.main()
