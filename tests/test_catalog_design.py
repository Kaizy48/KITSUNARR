"""Recursos y estructura de la WebUI TVDB, sin modificar biblioteca torrent."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs

from bs4 import BeautifulSoup
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
import httpx

from api.ui.views import router
from core.app import web_assets


class AssetVersionTests(unittest.TestCase):
    # La misma versión es estable; cambiar CSS incluso con igual longitud genera
    # otra URL. No necesita navegador ni DB; solo archivos temporales propios.
    def test_content_version_changes_with_asset(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(web_assets, 'STATIC_DIR', Path(folder)):
            asset = Path(folder) / 'test.css'
            asset.write_text('.a{color:red}')
            first = web_assets.asset_version('test.css')
            self.assertEqual(web_assets.asset_version('/test.css'), first)
            asset.write_text('.a{color:tan}')
            self.assertNotEqual(web_assets.asset_version('test.css'), first)

    # Referencias de plantilla jamás permiten leer fuera de static ni secretos.
    # Solo valida rutas: no crea archivos ni abre conexiones externas.
    def test_asset_paths_are_confined(self):
        for path in ('../secrets/secrets.xml', '../../outside.css', '/img/a.png'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                web_assets.asset_version(path)


class CatalogLayoutTests(unittest.IsolatedAsyncioTestCase):
    # App mínima con plantillas y assets reales, sin workers ni llamadas remotas.
    # El cliente ASGI se cierra explícitamente; no lee configuración del usuario.
    async def asyncSetUp(self):
        app = FastAPI()
        app.include_router(router)
        app.mount('/static', StaticFiles(directory='static'), name='static')
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test')
        self.addAsyncCleanup(self.client.aclose)

    # Render servido incluye CSS nuevo con huella y tres zonas semánticas; la
    # respuesta estática contiene el grid, no una URL rota o un estilo en caché.
    async def test_metadata_layout_loads_its_versioned_styles(self):
        response = await self.client.get('/library/259646')
        soup = BeautifulSoup(response.text, 'html.parser')
        for selector in ('.catalog-series-art', '.catalog-series-info', '.catalog-series-seasons'):
            self.assertIsNotNone(soup.select_one(selector))
        self.assertIsNone(soup.find(id='catalog_detail_banner'))
        self.assertEqual(len(soup.select('#catalog_detail_poster')), 1)
        link = next(link for link in soup.select('link[rel="stylesheet"]') if '/css/catalog.css' in link['href'])
        version = parse_qs(urlsplit(link['href']).query)['v'][0]
        self.assertRegex(version, r'^[a-f0-9]{16}$')
        css = await self.client.get(link['href'])
        self.assertEqual(css.status_code, 200)
        self.assertIn('grid-template-columns:', css.text)
        self.assertIn('container: catalog / inline-size', css.text)

    # Los nuevos recursos se sirven solo en páginas de metadatos; caché mantiene
    # sus estilos/scripts originales. Póster TVDB navega a la página, sin modal.
    async def test_catalog_assets_are_not_added_to_torrent_library(self):
        library = (await self.client.get('/library')).text
        cache = (await self.client.get('/cache')).text
        for resource in ('css/catalog_posters.css', 'js/views/catalog_posters.js'):
            self.assertIn(resource, library)
            self.assertNotIn(resource, cache)
        self.assertNotIn('css/catalog.css', cache)
        self.assertNotIn('catalog_detail_dialog', library)
