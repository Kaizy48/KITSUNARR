import re
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class FrontendUpdateContractTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Lee los tres recursos del aviso antes de cada prueba. No recibe ni devuelve
    # datos; hace solo I/O local de fixtures versionadas y no modifica workspace.
    # ------------------------------------------------------------
    def setUp(self):
        self.template = (ROOT / "templates/base.html").read_text(encoding="utf-8")
        self.script = (ROOT / "static/js/core/updates.js").read_text(encoding="utf-8")
        self.utils = (ROOT / "static/js/core/utils.js").read_text(encoding="utf-8")
        self.styles = (ROOT / "static/css/style.css").read_text(encoding="utf-8")
        self.marked = (ROOT / "static/vendor/marked/marked.umd.js").read_text(encoding="utf-8")
        self.dompurify = (ROOT / "static/vendor/dompurify/purify.min.js").read_text(encoding="utf-8")

    # ------------------------------------------------------------
    # Confirma un único modal accesible y el botón develop separado del logout.
    # No recibe datos externos ni ejecuta navegador; inspecciona el shell estático.
    # ------------------------------------------------------------
    def test_shell_exposes_accessible_shared_modal_and_develop_indicator(self):
        self.assertEqual(self.template.count('id="updateVersionModal"'), 1)
        self.assertIn('id="develop_update_indicator"', self.template)
        self.assertIn('aria-haspopup="dialog"', self.template)
        self.assertIn('role="dialog"', self.template)
        self.assertIn('aria-modal="true"', self.template)
        self.assertIn('id="update_modal_message" class="update-version-message update-markdown-content"', self.template)
        self.assertIn("js/core/updates.js", self.template)
        indicator_position = self.template.index('id="develop_update_indicator"')
        logout_position = self.template.index('onclick="handleLogout()"')
        self.assertLess(indicator_position, logout_position)

    # ------------------------------------------------------------
    # Verifica que el browser solo consulta la API local y nunca GitHub directo.
    # También confirma que el checker legacy salió de utils para evitar doble red.
    # ------------------------------------------------------------
    def test_browser_uses_local_endpoint_without_legacy_direct_checker(self):
        self.assertIn("fetch('/api/ui/updates'", self.script)
        self.assertNotIn("api.github.com", self.script)
        self.assertNotIn("releases/latest", self.script)
        self.assertNotIn("checkGithubUpdateNotice", self.utils)
        self.assertNotIn("GITHUB_REPO", self.utils)
        self.assertNotIn("APP_VERSION", self.utils)

    # ------------------------------------------------------------
    # Fija el comportamiento solicitado: main se encola automáticamente una vez
    # por identidad y develop solo abre al pulsar su indicador. Inspección estática
    # sin modificar localStorage real.
    # ------------------------------------------------------------
    def test_main_is_automatic_and_develop_is_click_to_open(self):
        self.assertIn("UPDATE_MAIN_SEEN_KEY", self.script)
        self.assertIn("enqueueUpdateNotice(mainNotice)", self.script)
        self.assertIn("function openDevelopUpdateNotice()", self.script)
        self.assertIn(
            "addEventListener('click', openDevelopUpdateNotice)",
            self.script,
        )
        self.assertNotIn("enqueueUpdateNotice(developNotice)", self.script)

    # ------------------------------------------------------------
    # Ejecuta el script real con datos inventados y DOM mínimo. Verifica el
    # mensaje/versiones y el disparo correcto en los tres estados del panel.
    # ------------------------------------------------------------
    @unittest.skipUnless(shutil.which("node"), "Node necesario para verificar los avisos.")
    def test_version_notices_behavior(self):
        result = subprocess.run(["node", "tests/fixtures/update_notices.cjs"], cwd=ROOT,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    # ------------------------------------------------------------
    # Comprueba defensa DOM/URL: campos simples y fallback usan textContent, el
    # footer se restringe a GitHub y Markdown entra como fragmento DOMPurify sin
    # innerHTML/window.open. Solo inspecciona código y assets locales versionados.
    # ------------------------------------------------------------
    def test_remote_content_uses_text_content_and_validated_github_links(self):
        self.assertIn("node.textContent", self.script)
        self.assertIn("window.DOMPurify.sanitize", self.script)
        self.assertIn("RETURN_DOM_FRAGMENT: true", self.script)
        self.assertIn("SANITIZE_NAMED_PROPS: true", self.script)
        self.assertIn("node.replaceChildren(fragment)", self.script)
        self.assertIn("parsed.protocol !== 'https:'", self.script)
        self.assertIn("parsed.hostname.toLowerCase() !== 'github.com'", self.script)
        self.assertIn("/Kaizy48/KITSUNARR/", self.script)
        self.assertNotIn("innerHTML", self.script)
        self.assertNotIn("window.open", self.script)
        self.assertRegex(self.template, re.compile(r'rel="noopener noreferrer"'))

    # ------------------------------------------------------------
    # Fija el alcance solicitado: los dos canales usan Markdown local saneado,
    # HTML/imágenes remotos se neutralizan y la bienvenida sigue en texto plano.
    # No ejecuta navegador ni red; valida contrato, orden de scripts y versiones.
    # ------------------------------------------------------------
    def test_markdown_is_local_scoped_and_enabled_for_main_and_develop(self):
        marked_path = "vendor/marked/marked.umd.js"
        dompurify_path = "vendor/dompurify/purify.min.js"
        self.assertIn(marked_path, self.template)
        self.assertIn(dompurify_path, self.template)
        self.assertLess(self.template.index(marked_path), self.template.index(dompurify_path))
        self.assertLess(self.template.index(dompurify_path), self.template.index("js/core/updates.js"))
        self.assertIn("marked v18.0.7", self.marked)
        self.assertIn("DOMPurify 3.4.15", self.dompurify)
        self.assertIn("notice?.kind === 'main' || notice?.kind === 'develop'", self.script)
        self.assertIn("messageFormat: String(remote.display_format || 'markdown')", self.script)
        self.assertIn("messageFormat: 'plain'", self.script)
        self.assertIn("renderer.html = renderUpdateRawHtmlToken", self.script)
        self.assertIn("renderer.image = renderUpdateImageToken", self.script)
        self.assertIn("ALLOWED_TAGS: UPDATE_MARKDOWN_ALLOWED_TAGS", self.script)
        self.assertIn("ALLOW_DATA_ATTR: false", self.script)
        self.assertIn("getSafeUpdateMarkdownUrl", self.script)

    # ------------------------------------------------------------
    # Confirma tipografía tipo README encapsulada bajo el contenedor de updates.
    # No renderiza CSS; exige títulos, listas, código, citas, tablas y truncado,
    # evitando selectores markdown globales que alteren el resto de la WebUI.
    # ------------------------------------------------------------
    def test_markdown_readme_styles_are_scoped_to_update_modal(self):
        for selector in (
            ".update-version-modal .update-markdown-content h1",
            ".update-version-modal .update-markdown-content ul",
            ".update-version-modal .update-markdown-content blockquote",
            ".update-version-modal .update-markdown-content pre code",
            ".update-version-modal .update-markdown-content table",
            ".update-version-modal .update-markdown-truncated",
        ):
            with self.subTest(selector=selector):
                self.assertIn(selector, self.styles)
        self.assertNotRegex(self.styles, re.compile(r"(?m)^\s*(?:h1|h2|blockquote|pre|table)\s*\{"))

    # ------------------------------------------------------------
    # Confirma identidad morado/amarillo, pulso visible y alternativa sin animar
    # para usuarios con movimiento reducido. Solo inspecciona CSS local.
    # ------------------------------------------------------------
    def test_visual_contract_preserves_palette_and_reduced_motion(self):
        self.assertIn(".develop-update-indicator", self.styles)
        self.assertIn("develop-update-pulse", self.styles)
        self.assertIn("#ffd700", self.styles)
        self.assertIn("rgba(84, 35, 128", self.styles)
        self.assertIn("@media (prefers-reduced-motion: reduce)", self.styles)
        reduced_block = self.styles.rsplit("@media (prefers-reduced-motion: reduce)", 1)[1]
        self.assertIn("animation: none", reduced_block)

    # ------------------------------------------------------------
    # Verifica que el modal serializa avisos y confina teclado sin condiciones de
    # carrera: cola acotada, guard active y Escape/Tab/foco restaurado.
    # ------------------------------------------------------------
    def test_modal_queue_and_keyboard_contract_avoid_notice_races(self):
        self.assertIn("queue.length < 3", self.script)
        self.assertIn("if (updateNoticeState.active", self.script)
        self.assertIn("event.key === 'Escape'", self.script)
        self.assertIn("event.key !== 'Tab'", self.script)
        self.assertIn("if (!updateNoticeState.lastFocused?.isConnected)", self.script)
        self.assertIn("updateNoticeState.lastFocused.focus()", self.script)


if __name__ == "__main__":
    unittest.main()
