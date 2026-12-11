import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
HOSTILE_PAYLOAD = '\"><img src=x onerror=alert(1)>'


class FrontendSecurityContractTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Objetivo: impedir que tags, errores, GUID, títulos o fansubs controlados por
    # tracker recuperen interpolaciones HTML o handlers inline en las estanterías.
    # Entradas: ninguna; lee series.js y usa HOSTILE_PAYLOAD como caso de amenaza.
    # Salida: ninguna; las aserciones fijan escape y rutas codificadas.
    # Efectos: solo lectura del repositorio, sin ejecutar JavaScript ni tocar DOM.
    # Errores: FileNotFoundError, UnicodeError y AssertionError se propagan.
    # Dependencias: ROOT, HOSTILE_PAYLOAD, pathlib.Path y unittest.
    # ------------------------------------------------------------
    def test_series_renderer_contains_hostile_tracker_values(self):
        source = (ROOT / 'static/js/views/series.js').read_text(encoding='utf-8')
        tags_renderer = source[
            source.index('function renderCardTags'):
            source.index('/*\n * BLOQUE CARGA DE SERIE')
        ]
        shelf_renderer = source[
            source.index('function createShelfElement'):
            source.index('/*\n * BLOQUE ACCIONES DE SERIE')
        ]

        self.assertIn('const safeTag = escapeHtml(tag)', tags_renderer)
        self.assertIn('const safeError = escapeHtml(data.error', source)
        self.assertIn("const safeError = escapeHtml(e?.message", source)
        self.assertIn('const safeGuid = escapeHtml(t.guid)', shelf_renderer)
        self.assertIn("const encodedGuid = encodeURIComponent(String(t.guid ?? ''))", shelf_renderer)
        self.assertIn('const safeDisplayName = escapeHtml(displayName)', shelf_renderer)
        self.assertIn('const safeFansubName = escapeHtml(fansubName)', shelf_renderer)
        self.assertIn('const safePosterUrl = escapeHtml(posterUrl)', shelf_renderer)

        unsafe_fragments = (
            'title="${tag}"',
            '> ${tag}</span>',
            '/cache/torrent/${t.guid}',
            '/cache/edit/${t.guid}',
            "openEditModal('${t.guid}')",
            '<img src="${posterUrl}"',
            'title="${displayName}"',
            '> ${displayName}',
            '> ${fansubName}',
        )
        for fragment in unsafe_fragments:
            with self.subTest(payload=HOSTILE_PAYLOAD, fragment=fragment):
                self.assertNotIn(fragment, tags_renderer + shelf_renderer)

    # ------------------------------------------------------------
    # Objetivo: verificar que nombres, alias e identificadores TVDB hostiles solo
    # llegan a nodos de texto y que la selección no genera JavaScript inline.
    # Entradas: ninguna; lee edit_torrent.js y modela HOSTILE_PAYLOAD remoto.
    # Salida: ninguna; falla si createOmniboxItem vuelve a interpolar HTML.
    # Efectos: solo lectura, sin consultar TVDB ni modificar el formulario.
    # Errores: errores de lectura/aserción se propagan.
    # Dependencias: ROOT, HOSTILE_PAYLOAD, pathlib.Path y unittest.
    # ------------------------------------------------------------
    def test_tvdb_omnibox_contains_hostile_remote_values(self):
        source = (ROOT / 'static/js/views/edit_torrent.js').read_text(encoding='utf-8')
        renderer = source[
            source.index('function createOmniboxItem'):
            source.index('function extractShowAliases')
        ]

        self.assertIn('title.textContent = String(', renderer)
        self.assertIn('metadata.textContent =', renderer)
        self.assertIn('document.createTextNode(', renderer)
        self.assertIn("addEventListener('click', function handleOmniboxItemClick", renderer)
        for forbidden in ('innerHTML', '.onclick', '<div', '<span'):
            with self.subTest(payload=HOSTILE_PAYLOAD, forbidden=forbidden):
                self.assertNotIn(forbidden, renderer)

    # ------------------------------------------------------------
    # Objetivo: asegurar que proveedor, modelo, respuesta y títulos IA hostiles se
    # presentan como texto y nunca se concatenan en innerHTML de la terminal/lista.
    # Entradas: ninguna; lee ai_lab.js con HOSTILE_PAYLOAD como modelo de ataque.
    # Salida: ninguna; las aserciones fijan sinks de texto y clases cerradas.
    # Efectos: solo lectura, sin hacer ping ni seleccionar torrents reales.
    # Errores: errores de lectura/aserción se propagan.
    # Dependencias: ROOT, HOSTILE_PAYLOAD, pathlib.Path y unittest.
    # ------------------------------------------------------------
    def test_ai_widgets_contain_hostile_provider_and_result_values(self):
        source = (ROOT / 'static/js/views/ai_lab.js').read_text(encoding='utf-8')
        ping_renderer = source[
            source.index('function appendAIPingLine'):
            source.index('/*\n * Carga las fichas torrent')
        ]
        dropdown_renderer = source[
            source.index('function renderAITestDropdown'):
            source.index('function filterAITestDropdown')
        ]

        self.assertIn("line.textContent = String(message ?? '')", ping_renderer)
        self.assertIn('term.replaceChildren()', ping_renderer)
        self.assertNotIn('term.innerHTML', ping_renderer)
        self.assertNotIn('${data.result}', ping_renderer)
        self.assertNotIn('${data.error}', ping_renderer)
        self.assertIn('title.textContent = String(', dropdown_renderer)
        self.assertIn('statusBadge.textContent = String(t.ai_status)', dropdown_renderer)
        self.assertIn('const statusStyles = {', dropdown_renderer)
        self.assertIn('JSON.stringify(buildTorrentPosterUrl(t))', source)
        self.assertNotIn('innerHTML', dropdown_renderer)
        self.assertNotIn('.onclick', dropdown_renderer)
        self.assertNotIn('${t.enriched_title}', dropdown_renderer)

    # ------------------------------------------------------------
    # Objetivo: impedir XSS si qBittorrent o una ficha local devuelve nombres,
    # GUID o hashes con HOSTILE_PAYLOAD en los desplegables de emparejamiento.
    # Entradas: ninguna; lee torrent_lab.js como contrato estático.
    # Salida: ninguna; fija textContent y listeners sin código generado.
    # Efectos: solo lectura, sin conexión a qBittorrent ni cambios de vínculo.
    # Errores: errores de lectura/aserción se propagan.
    # Dependencias: ROOT, HOSTILE_PAYLOAD, pathlib.Path y unittest.
    # ------------------------------------------------------------
    def test_torrent_pairing_dropdowns_contain_hostile_names_and_ids(self):
        source = (ROOT / 'static/js/views/torrent_lab.js').read_text(encoding='utf-8')
        renderers = source[
            source.index('function renderKitDropdown'):
            source.index('function filterKitDropdown')
        ]

        self.assertIn('title.textContent = String(', renderers)
        self.assertIn("guid.textContent = String(t.guid ?? 'GUID desconocido')", renderers)
        self.assertIn("name.textContent = String(t.name || 'Torrent sin nombre')", renderers)
        self.assertIn("infoHash.textContent = String(t.info_hash ?? 'Hash desconocido')", renderers)
        self.assertIn("addEventListener('click', function handleKitTorrentClick", renderers)
        self.assertIn("addEventListener('click', function handleQbTorrentClick", renderers)
        self.assertIn('JSON.stringify(buildTorrentPosterUrl(t))', source)
        for forbidden in (
            'innerHTML',
            '.onclick',
            '${t.enriched_title}',
            '${t.guid}',
            '${t.name}',
            '${t.info_hash}',
        ):
            with self.subTest(payload=HOSTILE_PAYLOAD, forbidden=forbidden):
                self.assertNotIn(forbidden, renderers)


if __name__ == '__main__':
    unittest.main()
