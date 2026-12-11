import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class FrontendLogsContractTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Objetivo: fijar los controles visibles de severidad, componente, búsqueda y
    # resumen accesible. Entradas: plantilla events.html. Salida: ninguna; los
    # asserts preservan IDs y semántica. Efectos: solo lectura. Errores: I/O o
    # AssertionError. Dependencias: pathlib y unittest.
    # ------------------------------------------------------------
    def test_events_template_exposes_structured_filters_and_summary(self):
        template = (ROOT / "templates/views/events.html").read_text(encoding="utf-8")

        for level in ("", "INFO", "WARNING", "ERROR", "CRITICAL"):
            with self.subTest(level=level or "ALL"):
                self.assertIn(f'data-log-level="{level}"', template)
        for element_id in (
            "log_count_all",
            "log_count_info",
            "log_count_warning",
            "log_count_error",
            "log_category_filter",
            "log_search_filter",
            "logs_refresh_status",
            "logs_visible_count",
            "btn_refresh_logs",
            "btn_clear_logs",
            "btn_export_logs",
            "log-console",
        ):
            with self.subTest(element_id=element_id):
                self.assertIn(f'id="{element_id}"', template)

        self.assertIn('role="log"', template)
        self.assertIn('aria-live="polite"', template)
        self.assertIn('aria-pressed="true"', template)
        self.assertIn("path='css/events.css'", template)
        self.assertIn("path='js/views/events.js'", template)

    # ------------------------------------------------------------
    # Objetivo: impedir inyección HTML al representar mensajes/categorías del log.
    # Entradas: events.js como texto. Salida: ninguna; fija sinks DOM seguros.
    # Efectos: solo lectura. Errores: I/O o AssertionError. Dependencias: pathlib.
    # ------------------------------------------------------------
    def test_renderer_uses_text_nodes_instead_of_html_sinks(self):
        source = (ROOT / "static/js/views/events.js").read_text(encoding="utf-8")

        self.assertIn("function createLogEventRow(event)", source)
        self.assertIn("message.textContent =", source)
        self.assertIn("categoryBadge.textContent =", source)
        self.assertIn("document.createTextNode", source)
        self.assertIn("replaceChildren()", source)
        self.assertNotIn("innerHTML", source)
        self.assertNotIn("insertAdjacentHTML", source)
        self.assertNotIn("document.write", source)
        self.assertNotRegex(source, r"\beval\s*\(")

    # ------------------------------------------------------------
    # Objetivo: garantizar polling encadenado con guard de concurrencia en vez de
    # intervalos solapables. Entradas: events.js. Salida: ninguna; comprueba el
    # lifecycle de timeout/finally. Efectos: solo lectura. Errores: AssertionError.
    # Dependencias: re y pathlib.
    # ------------------------------------------------------------
    def test_polling_is_chained_guarded_and_cleaned_up(self):
        source = (ROOT / "static/js/views/events.js").read_text(encoding="utf-8")

        self.assertNotRegex(source, r"\bsetInterval\s*\(")
        self.assertIn("inFlight: false", source)
        self.assertIn("if (logViewState.inFlight) return", source)
        self.assertIn("logViewState.inFlight = true", source)
        self.assertIn("logViewState.inFlight = false", source)
        self.assertIn("function scheduleLogRefresh", source)
        self.assertIn("window.setTimeout(() =>", source)
        self.assertIn("window.clearTimeout(logViewState.refreshTimer)", source)
        self.assertRegex(
            source,
            re.compile(r"finally\s*\{\s*logViewState\.inFlight = false;\s*scheduleLogRefresh\(\);", re.S),
        )
        self.assertIn("window.addEventListener('beforeunload'", source)

    # ------------------------------------------------------------
    # Objetivo: fijar consultas HTTP filtradas, control explícito de estados y
    # borrado por DELETE. Entradas: events.js. Salida: ninguna; valida el contrato
    # textual con el backend. Efectos: solo lectura, sin realizar red. Errores:
    # AssertionError. Dependencias: pathlib.
    # ------------------------------------------------------------
    def test_http_contract_handles_filters_status_and_delete(self):
        source = (ROOT / "static/js/views/events.js").read_text(encoding="utf-8")

        self.assertIn("new URLSearchParams({ limit: '300' })", source)
        self.assertIn("params.set('level', logViewState.level)", source)
        self.assertIn("params.set('category', logViewState.category)", source)
        self.assertIn("params.set('query', logViewState.query)", source)
        self.assertIn("fetch(buildLogRequestUrl(), { headers: { Accept: 'application/json' } })", source)
        self.assertIn("response.status === 401", source)
        self.assertIn("!response.ok", source)
        self.assertIn("Array.isArray(data.events)", source)
        self.assertIn("fetch('/api/ui/logs', { method: 'DELETE' })", source)
        self.assertIn("!data.success", source)

    # ------------------------------------------------------------
    # Objetivo: fijar el aviso previo y la descarga Blob del diagnóstico seguro.
    # Entradas: events.js y plantilla como texto. Salida: ninguna; comprueba
    # redacción anunciada, guard, MIME, ObjectURL y revocación. Efectos: solo
    # lectura. Errores: I/O o AssertionError. Dependencias: pathlib/unittest.
    # ------------------------------------------------------------
    def test_export_flow_warns_about_redaction_and_downloads_a_safe_blob(self):
        source = (ROOT / "static/js/views/events.js").read_text(encoding="utf-8")
        template = (ROOT / "templates/views/events.html").read_text(encoding="utf-8")

        self.assertIn('id="btn_export_logs"', template)
        self.assertIn("function exportSafeLogs()", source)
        self.assertIn("exportInFlight: false", source)
        self.assertIn("if (logViewState.exportInFlight) return", source)
        self.assertIn("direcciones IPv4/IPv6", source)
        self.assertIn("API keys", source)
        self.assertIn("cabeceras Authorization", source)
        self.assertIn("cookies", source)
        self.assertIn("Revisa manualmente", source)
        self.assertIn("fetch('/api/ui/logs/export'", source)
        self.assertIn("headers: { Accept: 'text/plain' }", source)
        self.assertIn("cache: 'no-store'", source)
        self.assertIn("contentType.startsWith('text/plain')", source)
        self.assertIn("await response.blob()", source)
        self.assertIn("URL.createObjectURL(payload)", source)
        self.assertIn("URL.revokeObjectURL(downloadUrl)", source)
        self.assertIn("button.setAttribute('aria-busy', 'true')", source)
        self.assertIn("button.removeAttribute('aria-busy')", source)
        self.assertIn("addEventListener('click', exportSafeLogs)", source)
        self.assertNotIn("FileResponse", source)

    # ------------------------------------------------------------
    # Objetivo: conservar la estética morado/amarillo y adaptación móvil de la
    # consola. Entradas: events.css. Salida: ninguna; verifica tokens y breakpoints
    # principales. Efectos: solo lectura. Errores: I/O o AssertionError.
    # Dependencias: pathlib y unittest.
    # ------------------------------------------------------------
    def test_events_css_keeps_kitsunarr_palette_and_responsive_layout(self):
        css = (ROOT / "static/css/events.css").read_text(encoding="utf-8")

        self.assertIn("var(--accent-yellow)", css)
        self.assertIn("rgba(168, 85, 247", css)
        self.assertIn(".events-export-button", css)
        self.assertIn("background: var(--accent-yellow)", css)
        self.assertIn(".event-row[data-level='WARNING']", css)
        self.assertIn(".event-row[data-level='CRITICAL']", css)
        self.assertIn("@media (max-width: 700px)", css)
        self.assertIn("overflow: auto", css)


if __name__ == "__main__":
    unittest.main()
