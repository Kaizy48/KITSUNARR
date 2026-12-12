import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class TorrentDetailViewContractTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Objetivo: impedir que la copia usada como referencia visual entre por Git o
    # por el contexto de una imagen Docker. Entradas: ninguna; lee ambos ignores.
    # Salida: ninguna; los asserts fijan la exclusión de raíz exacta.
    # Efectos: solo lectura, sin borrar ni modificar Modificado.
    # Errores: errores de lectura/aserción se propagan.
    # Dependencias: ROOT, pathlib.Path y unittest.
    # ------------------------------------------------------------
    def test_modified_reference_project_stays_out_of_git_and_docker(self):
        gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")

        self.assertIn("/Modificado/", gitignore)
        self.assertIn("Modificado/", dockerignore)

    # ------------------------------------------------------------
    # Objetivo: fijar que la ficha representa las colecciones tipadas de la rama
    # actual y no importa nombres ni funciones ajenos desde Modificado.
    # Entradas: ninguna; lee plantilla y JavaScript como UTF-8.
    # Salida: ninguna; los asserts definen el contrato de datos de la vista.
    # Efectos: solo lectura del repositorio, sin navegador, DB ni red.
    # Errores: FileNotFoundError, UnicodeError y AssertionError se propagan.
    # Dependencias: ROOT, pathlib.Path y unittest.
    # ------------------------------------------------------------
    def test_detail_uses_current_scraper_contract_only(self):
        template = (
            ROOT / "templates/views/tracker_torrent.html"
        ).read_text(encoding="utf-8")
        source = (
            ROOT / "static/js/views/tracker_torrent.js"
        ).read_text(encoding="utf-8")

        for field_name in (
            "screenshots_json",
            "thumbnail_url",
            "gallery_url",
            "tracker_metadata_json",
            "file_entries_json",
            "size_bytes",
            "tracker_seeders",
            "tracker_leechers",
            "peers_seeds",
            "peers_leechs",
        ):
            with self.subTest(field=field_name):
                self.assertIn(field_name, source)

        self.assertNotIn("screenshot_urls", source)
        self.assertNotIn("is_collection_complete", source)
        self.assertNotIn("regex_preview", template)
        self.assertNotIn("regex_preview", source)
        self.assertNotIn("Modificado/", template)
        self.assertNotIn("Modificado/", source)

    # ------------------------------------------------------------
    # Objetivo: comprobar que la composición contiene portada grande, metadata,
    # descripción, galería accesible, archivos y área qBittorrent diferenciada.
    # Entradas: ninguna; lee la plantilla compartida de ficha.
    # Salida: ninguna; falla si desaparece un panel o semántica requerida.
    # Efectos: solo lectura, sin renderizar Jinja ni modificar archivos.
    # Errores: errores de lectura y aserción se propagan.
    # Dependencias: ROOT, pathlib.Path y unittest.
    # ------------------------------------------------------------
    def test_detail_template_exposes_complete_visual_sections(self):
        template = (
            ROOT / "templates/views/tracker_torrent.html"
        ).read_text(encoding="utf-8")

        required_ids = (
            "detail_poster",
            "detail_ai_title",
            "detail_tracker_title",
            "detail_original_title",
            "detail_enriched_title",
            "detail_fansub",
            "detail_tracker_metadata_heading",
            "detail_technical_section",
            "detail_screenshots_section",
            "detail_screenshots_grid",
            "detail_file_list",
            "detail_client_heading",
            "info_qb_progress_track",
            "info_qb_peers",
            "torrent_screenshot_dialog",
        )
        for element_id in required_ids:
            with self.subTest(element_id=element_id):
                self.assertIn(f'id="{element_id}"', template)

        self.assertIn('role="progressbar"', template)
        self.assertIn('aria-labelledby="torrent_screenshot_title"', template)
        self.assertIn('rel="noopener noreferrer"', template)
        self.assertEqual(template.count("Mandar al cliente"), 1)
        self.assertEqual(template.count("Descargar .torrent"), 1)
        self.assertNotIn("Obtener hash", template)
        self.assertNotIn("btn_calc_hash", template)

    # ------------------------------------------------------------
    # Objetivo: asegurar que texto tracker se inserta de forma segura y que JSON,
    # URLs, nulls y fechas antiguas tienen degradación controlada.
    # Entradas: ninguna; lee el JavaScript como texto.
    # Salida: ninguna; los asserts fijan helpers defensivos y escape del filelist.
    # Efectos: solo lectura, sin ejecutar payloads hostiles.
    # Errores: errores de lectura y aserción se propagan.
    # Dependencias: ROOT, pathlib.Path y unittest.
    # ------------------------------------------------------------
    def test_detail_renderer_keeps_remote_values_in_safe_sinks(self):
        source = (
            ROOT / "static/js/views/tracker_torrent.js"
        ).read_text(encoding="utf-8")

        self.assertIn("element.textContent =", source)
        self.assertIn("function parseDetailJsonArray", source)
        self.assertIn("function parseDetailJsonObject", source)
        self.assertIn("function getSafeExternalUrl", source)
        self.assertIn("const safeFilename = escapeHtml(filename)", source)
        self.assertIn("const safeRenamedName = escapeHtml(renamedName)", source)
        self.assertIn("escapeHtml(tag)", source)
        self.assertIn("torrent.tracker_freeleech === null", source)
        self.assertIn("const season = normalizeSeasonNumber(rawSeason)", source)
        self.assertIn("value === null || value === undefined || value === ''", source)
        self.assertIn("normalized += 'Z'", source)
        self.assertIn("if (proxiedUrl === TORRENT_POSTER_FALLBACK) continue", source)

    # ------------------------------------------------------------
    # Objetivo: fijar que el refresco qB use timeouts encadenados y no mezcle sus
    # pares con las semillas/leechers del tracker.
    # Entradas: ninguna; lee JavaScript y plantilla.
    # Salida: ninguna; falla ante polling solapado o rotulación ambigua.
    # Efectos: solo lectura del repositorio.
    # Errores: errores de lectura y aserción se propagan.
    # Dependencias: ROOT, pathlib.Path y unittest.
    # ------------------------------------------------------------
    def test_qb_polling_is_chained_and_swarm_sources_are_distinct(self):
        source = (
            ROOT / "static/js/views/tracker_torrent.js"
        ).read_text(encoding="utf-8")
        template = (
            ROOT / "templates/views/tracker_torrent.html"
        ).read_text(encoding="utf-8")

        self.assertNotIn("setInterval(", source)
        self.assertIn("window.telemetryRequestInFlight", source)
        self.assertIn("function showTelemetryUnavailable", source)
        self.assertIn("statusBadge.dataset.state = 'error'", source)
        self.assertIn("await fetchTelemetryData(guid)", source)
        self.assertIn("window.setTimeout(fetchCurrentTelemetryData, 5000)", source)
        self.assertIn("Semillas tracker", template)
        self.assertIn("Leechers tracker", template)
        self.assertIn("Pares qB", template)

    # ------------------------------------------------------------
    # Objetivo: verificar que el CSS aplica la paleta morado/amarillo y adapta la
    # ficha, galería y visor a escritorio y móvil con movimiento reducido.
    # Entradas: ninguna; lee style.css como UTF-8.
    # Salida: ninguna; los asserts fijan los selectores visuales principales.
    # Efectos: solo lectura.
    # Errores: errores de lectura y aserción se propagan.
    # Dependencias: ROOT, pathlib.Path y unittest.
    # ------------------------------------------------------------
    def test_detail_css_keeps_kitsunarr_palette_and_responsive_layout(self):
        css = (ROOT / "static/css/style.css").read_text(encoding="utf-8")

        self.assertIn(".torrent-detail-hero", css)
        self.assertIn(".torrent-detail-client", css)
        self.assertIn(".torrent-detail-screenshot-grid", css)
        self.assertIn(".torrent-screenshot-dialog::backdrop", css)
        self.assertIn(".torrent-detail-client-empty.hidden", css)
        self.assertIn(".torrent-toolbar-button.hidden", css)
        self.assertIn("var(--accent-yellow)", css)
        self.assertIn("rgba(45, 27, 78", css)
        self.assertIn("@media (max-width: 640px)", css)
        self.assertIn("@media (prefers-reduced-motion: reduce)", css)

    # ------------------------------------------------------------
    # Audio externo y rango cubierto en la ficha: la plantilla trae la insignia, el renderer la
    # alterna por audio_only y las tarjetas de serie/caché usan audioExternalBadgeHtml.
    # Solo lectura del repositorio.
    # ------------------------------------------------------------
    def test_external_audio_badge_and_season_range_contract(self):
        template = (ROOT / "templates/views/tracker_torrent.html").read_text(encoding="utf-8")
        source = (ROOT / "static/js/views/tracker_torrent.js").read_text(encoding="utf-8")
        self.assertIn('id="detail_audio_badge"', template)
        self.assertIn('id="detail_enriched_label"', template)
        self.assertIn("no se publica: audio externo", source)
        self.assertIn("torrent.audio_only !== true", source)
        self.assertIn("formatDetailSeason(torrent.parsed_season, torrent.covered_episodes", source)
        for view in ("series.js", "cache.js"):
            with self.subTest(view=view):
                self.assertIn("audioExternalBadgeHtml(t)", (ROOT / "static/js/views" / view).read_text(encoding="utf-8"))

    # ------------------------------------------------------------
    # Ejecuta formatDetailSeason con Node (si está disponible): S01, parte SxxEaa-Ebb, S00
    # con y sin episodio, rango roto ignorado y sufijo informativo del audio externo.
    # ------------------------------------------------------------
    @unittest.skipUnless(shutil.which("node"), "Node necesario para el contrato JavaScript.")
    def test_detail_season_label_runs_in_node(self):
        utils = (ROOT / "static/js/core/utils.js").read_text(encoding="utf-8")
        view = (ROOT / "static/js/views/tracker_torrent.js").read_text(encoding="utf-8")
        pick = lambda text, name: re.search(r"function " + name + r"\(.*?\n}\n", text, re.S).group(0)
        script = pick(utils, "normalizeSeasonNumber") + pick(view, "formatDetailSeason") + """
console.log(JSON.stringify([formatDetailSeason(1), formatDetailSeason(2, [13, 24]), formatDetailSeason(0),
  formatDetailSeason(0, [4, 4]), formatDetailSeason(1, [9, 2]), formatDetailSeason(-1),
  formatDetailSeason(2, null, true)]));"""
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=30).stdout
        self.assertEqual(json.loads(out), ["S01", "S02E13-E24", "S00 · Especial sin episodio", "S00E04 · Especial",
                                           "S01", "Desconocida", "S02 · informativa"])


if __name__ == "__main__":
    unittest.main()
