import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class FrontendConfirmationModalContractTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Verifica que título/mensaje no confiables se asignen como texto y que una
    # confirmación nueva resuelva la anterior. No ejecuta navegador ni muta el
    # workspace; inspecciona el helper compartido y falla con AssertionError.
    # ------------------------------------------------------------
    def test_app_confirm_uses_safe_dom_and_single_active_promise(self):
        source = (ROOT / "static/js/core/utils.js").read_text(encoding="utf-8")

        self.assertIn("const appConfirmState", source)
        self.assertIn("appConfirmState.cancelActive(false)", source)
        self.assertIn("titleNode.textContent =", source)
        self.assertIn("messageNode.textContent =", source)
        self.assertIn("if (settled) return", source)
        self.assertIn("appConfirmState.cancelActive = null", source)
        self.assertNotIn("<h2 class=\"text-white font-bold text-lg\">${title}</h2>", source)
        self.assertNotIn("leading-relaxed\">${message}</p>", source)

    # ------------------------------------------------------------
    # Conserva semántica y lifecycle accesibles del modal. No recibe datos ni
    # realiza I/O salvo leer utils.js; fija diálogo, Escape/Tab, retirada de
    # listeners y restauración de foco mediante aserciones estáticas.
    # ------------------------------------------------------------
    def test_app_confirm_traps_keyboard_and_restores_focus(self):
        source = (ROOT / "static/js/core/utils.js").read_text(encoding="utf-8")

        self.assertIn("dialog.setAttribute('role', 'dialog')", source)
        self.assertIn("dialog.setAttribute('aria-modal', 'true')", source)
        self.assertIn("event.key === 'Escape'", source)
        self.assertIn("event.key !== 'Tab'", source)
        self.assertIn("document.removeEventListener('keydown', onKeydown)", source)
        self.assertIn("previouslyFocused?.isConnected", source)
        self.assertIn("acceptButton.focus()", source)


if __name__ == "__main__":
    unittest.main()
