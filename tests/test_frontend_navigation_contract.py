import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class FrontendNavigationContractTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Objetivo: verificar que el shell conserva todas sus rutas y expone controles
    # semánticos para alternar, cerrar y reconocer la página activa.
    # Entradas: ninguna; lee templates/base.html como UTF-8.
    # Salida: ninguna; las aserciones fijan el contrato de plantilla compartida.
    # Efectos: solo lectura del repositorio, sin modificar DOM ni archivos.
    # Errores: FileNotFoundError, UnicodeError y AssertionError se propagan.
    # Dependencias: ROOT, pathlib.Path y unittest.
    # ------------------------------------------------------------
    def test_base_exposes_accessible_navigation_without_losing_routes(self):
        template = (ROOT / 'templates/base.html').read_text(encoding='utf-8')

        expected_routes = (
            '/indexers',
            '/search',
            '/recent',
            '/cache',
            '/series_search',
            '/library',
            '/ai',
            '/events',
            '/config',
        )
        for route in expected_routes:
            with self.subTest(route=route):
                self.assertGreaterEqual(template.count(f'href="{route}"'), 1)
        self.assertNotIn('href="/torrent_lab"', template)

        self.assertIn('id="app_sidebar"', template)
        self.assertIn('aria-label="Navegación principal"', template)
        self.assertIn('id="sidebar_toggle"', template)
        self.assertIn('aria-controls="app_sidebar"', template)
        self.assertIn('id="sidebar_mobile_close"', template)
        self.assertIn('id="sidebar_backdrop"', template)
        self.assertIn('aria-current="page"', template)
        self.assertEqual(template.count('class="sidebar-label"'), len(expected_routes))
        self.assertIn('onclick="handleLogout()" aria-label="Cerrar sesión de Admin"', template)
        self.assertNotIn('<div class="flex items-center space-x-3 cursor-pointer group" onclick="handleLogout()">', template)
        self.assertNotIn('Modificado/', template)

    # ------------------------------------------------------------
    # Objetivo: fijar anchos, breakpoint, overlay y movimiento reducido del CSS
    # propio sin volver a depender del ancho rígido de Tailwind.
    # Entradas: ninguna; lee navigation.css y base.html como UTF-8.
    # Salida: ninguna; falla si desaparece cualquier estado visual requerido.
    # Efectos: solo lectura del repositorio.
    # Errores: FileNotFoundError, UnicodeError y AssertionError se propagan.
    # Dependencias: ROOT, pathlib.Path y unittest.
    # ------------------------------------------------------------
    def test_navigation_css_defines_desktop_rail_and_mobile_drawer(self):
        css = (ROOT / 'static/css/navigation.css').read_text(encoding='utf-8')
        template = (ROOT / 'templates/base.html').read_text(encoding='utf-8')

        self.assertIn('--sidebar-expanded-width: 16rem', css)
        self.assertIn('--sidebar-collapsed-width: 4.75rem', css)
        self.assertIn('body.sidebar-collapsed #app_sidebar', css)
        self.assertIn('@media (max-width: 1023px)', css)
        self.assertIn('transform: translateX(-101%)', css)
        self.assertIn('body.sidebar-mobile-open #app_sidebar', css)
        self.assertIn('body.sidebar-mobile-open .sidebar-backdrop', css)
        self.assertIn('border-radius: 0', css)
        self.assertIn('border-left: 0', css)
        self.assertIn('@media (prefers-reduced-motion: reduce)', css)
        self.assertNotIn('w-64 k-panel', template)

        base_style_position = template.index("path='css/style.css'")
        navigation_style_position = template.index("path='css/navigation.css'")
        self.assertLess(base_style_position, navigation_style_position)

    # ------------------------------------------------------------
    # Objetivo: comprobar que el controlador separa preferencia de escritorio y
    # drawer móvil, protege el foco y notifica el cambio de anchura a las fichas.
    # Entradas: ninguna; lee navigation.js y base.html como UTF-8.
    # Salida: ninguna; las aserciones describen el lifecycle exigido.
    # Efectos: solo lectura, sin ejecutar JavaScript ni tocar localStorage real.
    # Errores: FileNotFoundError, UnicodeError y AssertionError se propagan.
    # Dependencias: ROOT, pathlib.Path y unittest.
    # ------------------------------------------------------------
    def test_navigation_script_persists_only_desktop_and_guards_mobile_focus(self):
        source = (ROOT / 'static/js/core/navigation.js').read_text(encoding='utf-8')
        template = (ROOT / 'templates/base.html').read_text(encoding='utf-8')

        self.assertIn("const SIDEBAR_STORAGE_KEY = 'kitsunarr_sidebar_collapsed'", source)
        self.assertIn("window.localStorage.setItem(SIDEBAR_STORAGE_KEY", source)
        self.assertIn("const mobileMedia = window.matchMedia(MOBILE_MEDIA_QUERY)", source)
        self.assertIn("elements.sidebar.inert = !mobileOpen", source)
        self.assertIn("elements.main.inert = mobileOpen", source)
        self.assertIn("elements.sidebar.setAttribute('aria-hidden', String(!mobileOpen))", source)
        self.assertIn("event.key !== 'Escape'", source)
        self.assertIn('focusWithoutScroll(elements.mobileClose)', source)
        self.assertIn('focusWithoutScroll(focusTarget)', source)
        self.assertIn("event.propertyName !== 'width'", source)
        self.assertIn('refreshPosterLayoutAfterNavigationChange()', source)
        self.assertNotIn('innerHTML', source)
        self.assertNotIn('onclick', source)

        utils_position = template.index("path='js/core/utils.js'")
        navigation_position = template.index("path='js/core/navigation.js'")
        tags_position = template.index("path='js/core/tags.js'")
        self.assertLess(utils_position, navigation_position)
        self.assertLess(navigation_position, tags_position)
        self.assertEqual(template.count("path='js/core/navigation.js'"), 1)


if __name__ == '__main__':
    unittest.main()
