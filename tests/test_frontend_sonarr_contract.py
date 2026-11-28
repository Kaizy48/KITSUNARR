"""Contrato WebUI de acciones Sonarr y ejecución JS offline opcional con Node."""

import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SonarrFrontendTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Comprueba plantilla: acciones explícitas, estética y estado accesible,
    # sin link directo a URL configurable. Lee solo fuentes locales.
    # ------------------------------------------------------------
    def test_template_actions_and_accessible_status(self):
        source = (ROOT / "templates/views/config.html").read_text()
        for action in ("test", "register"):
            self.assertIn(f"sonarrAction('{action}')", source)
        self.assertIn('id="sonarr_connection_status" class="settings-help" role="status" aria-live="polite"', source)
        self.assertNotIn("syncApp('sonarr')", source)
        self.assertNotIn('href="{{ sys_config.sonarr_url }}"', source)
        self.assertIn('id="settings_save_all"', source)
        self.assertIn("btn-primary glow-yellow", source)

    # ------------------------------------------------------------
    # Ejecuta fixture Node sin red ni paquetes adicionales; captura stdout/stderr
    # sintéticos y limita proceso a 15 s. Skip explícito si no hay Node instalado.
    # ------------------------------------------------------------
    @unittest.skipUnless(shutil.which("node"), "Node necesario para prueba de comportamiento JS")
    def test_javascript_action_behavior(self):
        result = subprocess.run(["node", "tests/fixtures/sonarr_config_ui.cjs"], cwd=ROOT,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
