"""Arte aislado: orígenes, políticas, recursos y rutas. Sin servicios reales."""

import asyncio
from datetime import datetime
import hashlib
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from sqlalchemy.exc import IntegrityError
from sqlmodel import SQLModel, Session

from core.database.connection import create_sqlite_engine
from core.database.models import SystemConfig, Series, Season, TorrentCache, IndexerConfig
from services.artwork.images import Image, fetch_tracker_image, tracker_url
from services.artwork.cache import ArtworkCache
from services.artwork.resolver import ArtworkResolver, read_plan, read_mode, save_mode
from services.arr.sonarr_client import SonarrClient, SonarrError, media_cover_path
from api.ui import artwork

PNG = Image(b'\x89PNG\r\n\x1a\nsynthetic-artwork', 'image/png')


class Stream(httpx.AsyncByteStream):
    # ------------------------------------------------------------
    # Stream sintético observable, sin socket ni archivo. Se usa para asegurar
    # que la respuesta se cierre al terminar, rechazar o cancelar transporte.
    # ------------------------------------------------------------
    def __init__(self, content):
        self.content = content
        self.closed = False

    # ------------------------------------------------------------
    # Emite payload sintético crudo; sin descodificación implícita de HTTPX.
    # ------------------------------------------------------------
    async def __aiter__(self):
        yield self.content

    # ------------------------------------------------------------
    # Marca cierre observable, sin recursos reales adicionales.
    # ------------------------------------------------------------
    async def aclose(self):
        self.closed = True


class ImageTransportTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Rutas locales/subruta/proxy válidas; rechaza imágenes de otro ID, URLs
    # remotas, credenciales, traversal y queries no documentadas antes de HTTP.
    # ------------------------------------------------------------
    async def test_sonarr_reference_boundary(self):
        base = 'http://sonarr.test/sub'
        self.assertEqual(media_cover_path(base, '/sub/MediaCover/7/poster.jpg?lastWrite=123', 7), '/api/v3/mediacover/7/poster.jpg')
        proxy = '/MediaCoverProxy/' + 'a' * 64 + '/poster.jpg'
        self.assertEqual(media_cover_path(base, '/sub' + proxy), proxy)
        for reference in ('https://artworks.thetvdb.com/a.jpg', '//attacker/a.jpg', '/sub/MediaCover/8/poster.jpg',
                          '/sub/MediaCover/7/../secrets.xml', '/sub/MediaCover/7/%2e%2e.jpg',
                          '/sub/MediaCover/7/poster.jpg?apikey=secret', '/MediaCover/7/poster.jpg', 'http://[bad'):
            with self.subTest(reference=reference), self.assertRaises(SonarrError):
                media_cover_path(base, reference, 7)

    # ------------------------------------------------------------
    # La clave solo llega al host Sonarr configurado; proxy conserva subruta,
    # no sigue redirect y devuelve raster validado. Mock cierra cada stream.
    # ------------------------------------------------------------
    async def test_sonarr_proxy_stream_and_secret_isolation(self):
        requests, streams = [], []
        # ------------------------------------------------------------
        # Transporte sintético registra destino/cabeceras sin red.
        # ------------------------------------------------------------
        def respond(request):
            requests.append(request)
            stream = Stream(PNG.content); streams.append(stream)
            return httpx.Response(200, headers={'Content-Type': PNG.media_type}, stream=stream)
        async with SonarrClient('http://sonarr.test/sub', 'private-key', transport=httpx.MockTransport(respond)) as client:
            image = await client.get_artwork('/sub/MediaCoverProxy/' + 'a' * 64 + '/poster.png')
        self.assertEqual(image, PNG)
        self.assertEqual(requests[0].url.host, 'sonarr.test')
        self.assertTrue(requests[0].url.path.startswith('/sub/MediaCoverProxy/'))
        self.assertEqual(requests[0].headers['X-Api-Key'], 'private-key')
        self.assertTrue(all(stream.closed for stream in streams))

    # ------------------------------------------------------------
    # Tracker válido recibe solo cookie, jamás key Sonarr. Un redirect externo
    # se rechaza antes de enviar otra solicitud, incluso si promete ser imagen.
    # ------------------------------------------------------------
    async def test_tracker_redirect_cannot_forward_credentials(self):
        calls = []
        stream = Stream(b'')
        # ------------------------------------------------------------
        # Simula redirect hostil y captura el único envío permitido.
        # ------------------------------------------------------------
        def respond(request):
            calls.append(request)
            return httpx.Response(302, headers={'Location': 'https://attacker.test/a.png'}, stream=stream)
        result = await fetch_tracker_image('https://foro.unionfansub.com/a.png', 'cookie-secret', transport=httpx.MockTransport(respond))
        self.assertIsNone(result)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].headers['cookie'], 'cookie-secret')
        self.assertNotIn('x-api-key', calls[0].headers)
        self.assertTrue(stream.closed)

    # ------------------------------------------------------------
    # Rasters, compresión, tamaño declarado, HTML y SVG son frontera de proxy.
    # Se verifica lectura/cierre y que destinos ilegales no hagan HTTP.
    # ------------------------------------------------------------
    async def test_tracker_payload_validation(self):
        for headers, content, success in (({'Content-Type': 'image/png'}, PNG.content, True),
                ({'Content-Type': 'image/png'}, b'<script/>', False),
                ({'Content-Type': 'image/svg+xml'}, b'<svg/>', False),
                ({'Content-Type': 'image/png', 'Content-Encoding': 'gzip'}, PNG.content, False),
                ({'Content-Type': 'image/png', 'Content-Length': str(13 * 1024 * 1024)}, PNG.content, False)):
            stream = Stream(content)
            # ------------------------------------------------------------
            # Respuesta programada de subcaso; no descomprime ni abre red.
            # ------------------------------------------------------------
            def respond(request):
                return httpx.Response(200, headers=headers, stream=stream)
            result = await fetch_tracker_image('https://galeria.unionfansub.com/a.png', transport=httpx.MockTransport(respond))
            self.assertEqual(result is not None, success)
            self.assertTrue(stream.closed)
        for url in ('http://foro.unionfansub.com/a.png', 'https://foro.unionfansub.com.attacker/a.png',
                    'https://u:p@foro.unionfansub.com/a.png', 'https://foro.unionfansub.com/a.png?apikey=secret'):
            self.assertIsNone(tracker_url(url))

    # ------------------------------------------------------------
    # Un nombre con llaves sigue siendo válido tras validarlo dos veces, como hacen el
    # plan y la descarga, y se pide codificado. Transporte simulado, sin red.
    # ------------------------------------------------------------
    async def test_tracker_name_with_braces(self):
        requested = []
        # ------------------------------------------------------------
        # Anota la ruta pedida y devuelve una imagen válida.
        # ------------------------------------------------------------
        def respond(request):
            requested.append(request.url.raw_path)
            return httpx.Response(200, headers={'Content-Type': 'image/png'}, stream=Stream(PNG.content))
        url = tracker_url('https://galeria.unionfansub.com/img/a_{1}.png')
        self.assertIsNotNone(await fetch_tracker_image(url, transport=httpx.MockTransport(respond)))
        self.assertEqual(requested, [b'/img/a_%7B1%7D.png'])


class CacheTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Cada caso usa directorio privado y reloj controlado; no persistencia real.
    # La instancia no crea tareas propias, solo locks fijos/caché acotada.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix='artwork-m7-')
        self.addCleanup(self.folder.cleanup)
        self.now = [0.0]
        # ------------------------------------------------------------
        # Reloj de TTL/backoff determinista, no espera wall-clock.
        # ------------------------------------------------------------
        def clock():
            return self.now[0]
        self.cache = ArtworkCache(self.folder.name, clock=clock)
        self.key = hashlib.sha256(b'asset').hexdigest()
        self.loader = AsyncMock(return_value=PNG)

    # ------------------------------------------------------------
    # requests nunca crea disco/RAM positiva y repite HTTP bajo demanda.
    # ------------------------------------------------------------
    async def test_requests_keeps_no_binary_cache(self):
        for _ in range(2):
            self.assertEqual(await self.cache.get(self.key, 'requests', self.loader), PNG)
        self.assertEqual(self.loader.await_count, 2)
        self.assertFalse(self.cache.memory)
        self.assertFalse(list(Path(self.folder.name).iterdir()))

    # ------------------------------------------------------------
    # Caché temporal coalesce ráfagas del mismo asset, vence y nunca crea disco.
    # ------------------------------------------------------------
    async def test_memory_single_fetch_and_expiration(self):
        results = await asyncio.gather(*(self.cache.get(self.key, 'cache', self.loader) for _ in range(12)))
        self.assertTrue(all(image == PNG for image in results))
        self.loader.assert_awaited_once()
        self.now[0] = 301
        await self.cache.get(self.key, 'cache', self.loader)
        self.assertEqual(self.loader.await_count, 2)
        self.assertFalse(list(Path(self.folder.name).iterdir()))

    # ------------------------------------------------------------
    # Download sobrevive nueva instancia sin red; requests ignora disco previo.
    # No se borra caché persistente al limpiar memoria/cambiar modo.
    # ------------------------------------------------------------
    async def test_disk_reuse_and_requests_bypass(self):
        await self.cache.get(self.key, 'download', self.loader)
        second = ArtworkCache(self.folder.name)
        self.loader.reset_mock()
        self.assertEqual(await second.get(self.key, 'download', self.loader), PNG)
        self.loader.assert_not_awaited()
        second.clear()
        await second.get(self.key, 'requests', self.loader)
        self.loader.assert_awaited_once()
        self.assertEqual(second.read_disk(self.key), PNG)

    # ------------------------------------------------------------
    # Checksum detecta contenido corrupto con firma válida; siguiente petición
    # descarga y sustituye. Nunca guarda logo/ausencia como éxito permanente.
    # ------------------------------------------------------------
    async def test_corrupt_disk_rebuilds(self):
        await self.cache.get(self.key, 'download', self.loader)
        path = self.cache.folder() / (self.key + '.art')
        path.write_bytes(path.read_bytes() + b'corruption')
        self.cache.clear()
        self.assertIsNone(self.cache.read_disk(self.key))
        await self.cache.get(self.key, 'download', self.loader)
        self.assertEqual(self.loader.await_count, 2)
        self.assertEqual(self.cache.read_disk(self.key), PNG)

    # ------------------------------------------------------------
    # Fallos tienen TTL y cardinalidad; al vencer puede recuperarse la imagen.
    # No guarda binarios ni registro ilimitado al recorrer GUIDs diferentes.
    # ------------------------------------------------------------
    async def test_failures_bounded_and_recovery(self):
        self.loader.return_value = None
        for i in range(270):
            await self.cache.get(hashlib.sha256(str(i).encode()).hexdigest(), 'cache', self.loader)
        self.assertEqual(len(self.cache.failures), 256)
        key = hashlib.sha256(b'269').hexdigest()
        await self.cache.get(key, 'cache', self.loader)
        self.assertEqual(self.loader.await_count, 270)
        self.now[0] = 61
        self.loader.return_value = PNG
        self.assertEqual(await self.cache.get(key, 'cache', self.loader), PNG)

    # ------------------------------------------------------------
    # Límites de memoria/disco expulsan únicamente assets propios. Archivo
    # ajeno se conserva. Presupuestos pequeños permiten fixture sin gran RAM.
    # ------------------------------------------------------------
    async def test_memory_and_disk_limits(self):
        unrelated = self.cache.folder(create=True) / 'notes.txt'
        unrelated.write_text('keep', encoding='utf8')
        with patch('services.artwork.cache.MEMORY_BYTES', len(PNG.content) * 2), patch('services.artwork.cache.DISK_BYTES', 600):
            for i in range(10):
                await self.cache.get(hashlib.sha256(str(i).encode()).hexdigest(), 'download', self.loader)
            self.assertLessEqual(self.cache.bytes_used, len(PNG.content) * 2)
            self.assertLessEqual(sum(p.stat().st_size for p in self.cache.folder().glob('*.art')), 600)
        self.assertFalse(list(self.cache.folder().glob('.pending-*')))
        self.assertEqual(unrelated.read_text(encoding='utf8'), 'keep')

    # ------------------------------------------------------------
    # Symlink de directorio no permite crear subcarpetas fuera de DATA;
    # excepciones de disco no filtran destinos.
    # ------------------------------------------------------------
    async def test_symlinks_are_not_followed(self):
        with tempfile.TemporaryDirectory(prefix='artwork-outside-') as outside:
            (Path(self.folder.name) / 'media').symlink_to(outside, target_is_directory=True)
            await self.cache.get(self.key, 'download', self.loader)
            self.assertEqual(list(Path(outside).iterdir()), [])
            self.assertIsNone(self.cache.read_disk(self.key))

    # ------------------------------------------------------------
    # Archivo symlink no se lee, incluso apuntando a un asset válido; renovación
    # sustituye el enlace sin sobrescribir destino. Todo dentro del fixture.
    # ------------------------------------------------------------
    async def test_file_symlink_is_replaced_without_touching_target(self):
        await self.cache.get(self.key, 'download', self.loader)
        original = self.cache.folder() / (self.key + '.art')
        other_key = hashlib.sha256(b'other').hexdigest()
        link = self.cache.folder() / (other_key + '.art')
        original_bytes = original.read_bytes()
        link.symlink_to(original)
        self.assertIsNone(self.cache.read_disk(other_key))
        await self.cache.get(other_key, 'download', self.loader)
        self.assertFalse(link.is_symlink())
        self.assertEqual(original.read_bytes(), original_bytes)

    # ------------------------------------------------------------
    # Vencimiento disco renueva en lugar de servir un binario antiguo. Un medio
    # no escribible no bloquea servir bytes; pruebas sin cambiar permisos reales.
    # ------------------------------------------------------------
    async def test_disk_expiration_and_write_failure(self):
        await self.cache.get(self.key, 'download', self.loader)
        path = self.cache.folder() / (self.key + '.art')
        os.utime(path, (1, 1))
        self.cache.clear()
        self.assertIsNone(self.cache.read_disk(self.key))
        with patch('services.artwork.cache.tempfile.mkstemp', side_effect=OSError('readonly')):
            self.assertEqual(await self.cache.get(self.key, 'download', self.loader), PNG)
        self.assertEqual(self.loader.await_count, 2)
        self.assertIsNone(self.cache.read_disk(self.key))

    # ------------------------------------------------------------
    # Cambiar política durante HTTP impide repoblar RAM/disco desde el loader
    # anterior. El caller decide si sirve el resultado con revalidación de plan.
    # ------------------------------------------------------------
    async def test_clear_during_load_does_not_repopulate(self):
        # ------------------------------------------------------------
        # Simula invalidación mientras la respuesta aún no ha sido procesada.
        # ------------------------------------------------------------
        async def invalidating():
            self.cache.clear()
            return PNG
        self.assertEqual(await self.cache.get(self.key, 'download', invalidating), PNG)
        self.assertFalse(self.cache.memory)
        self.assertFalse(list(Path(self.folder.name).iterdir()))

    # ------------------------------------------------------------
    # Ocho claves en stripes distintos nunca superan cuatro fetch remotos.
    # Barrera/evento con timeout evita sleeps y deja tareas drenadas en finally.
    # ------------------------------------------------------------
    async def test_remote_concurrency_is_bounded(self):
        active = peak = 0
        entered, release = asyncio.Event(), asyncio.Event()
        # ------------------------------------------------------------
        # Mantiene I/O sintético abierto hasta que hay cuatro llamadas activas.
        # ------------------------------------------------------------
        async def blocked():
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            if active == 4:
                entered.set()
            try:
                await release.wait()
                return PNG
            finally:
                active -= 1
        tasks = [asyncio.create_task(self.cache.get(f'{i:02x}' + 'a' * 62, 'cache', blocked)) for i in range(8)]
        try:
            await asyncio.wait_for(entered.wait(), 2)
            self.assertEqual(active, 4)
        finally:
            release.set()
            await asyncio.gather(*tasks)
        self.assertEqual(peak, 4)

    # ------------------------------------------------------------
    # Cancelación libera slot/lock y no abandona loader; siguiente llamada puede
    # completar. No se crea historial/task por petición.
    # ------------------------------------------------------------
    async def test_cancellation_releases_slot(self):
        entered, closed = asyncio.Event(), asyncio.Event()
        # ------------------------------------------------------------
        # Simula I/O cancelable y hace observable su cierre.
        # ------------------------------------------------------------
        async def blocked():
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                closed.set()
        task = asyncio.create_task(self.cache.get(self.key, 'cache', blocked))
        await entered.wait(); task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(closed.is_set())
        self.assertEqual(await self.cache.get(self.key, 'cache', self.loader), PNG)


class ResolverTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # DB nueva con biblioteca/temporadas y una ficha ready; factory Sonarr y
    # tracker simulados comprueban que HTTP nunca retenga Session SQL.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix='m7-resolver-')
        self.addCleanup(self.folder.cleanup)
        self.engine = create_sqlite_engine(Path(self.folder.name) / 'test.db')
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            session.add(SystemConfig(api_key='local-test', sonarr_url='http://sonarr.test/sub', sonarr_key='private-key'))
            session.add(Series(id=1, tvdb_id=101, sonarr_series_id=7, title='Anime', origin='sonarr_library',
                in_sonarr_library=True, identity_verified_at=datetime(2026, 1, 1), poster_url='/sub/MediaCover/7/poster.jpg'))
            session.commit()
            session.add(Season(series_id=1, season_number=0, poster_url='/sub/MediaCover/7/season0.jpg'))
            session.add(TorrentCache(guid='UNF-1', original_title='Anime', enriched_title='Anime', series_id=1,
                identification_status='ready', normalization_status='ready', parsed_season=0,
                poster_url='https://foro.unionfansub.com/tracker.png'))
            session.add(IndexerConfig(identifier='unionfansub', name='UF', cookie_string='cookie-secret'))
            session.commit()
        self.client = AsyncMock()
        self.client.__aenter__.return_value = self.client
        self.client.get_series.return_value = SimpleNamespace(series=SimpleNamespace(tvdb_id=101))
        self.client.get_artwork.side_effect = self.image
        self.tracker = AsyncMock(return_value=PNG)
        self.resolver = ArtworkResolver(self.engine, self.folder.name, sonarr_factory=self.factory, tracker_fetch=self.tracker)

    # ------------------------------------------------------------
    # Factory de cliente simulado con credenciales exactas; no revela secretos.
    # ------------------------------------------------------------
    def factory(self, url, key):
        self.assertEqual(key, 'private-key')
        return self.client

    # ------------------------------------------------------------
    # Fetch simulado inspecciona frontera DB/HTTP y devuelve raster sintético.
    # ------------------------------------------------------------
    async def image(self, reference, **kwargs):
        self.assertEqual(self.engine.pool.checkedout(), 0)
        return PNG

    # ------------------------------------------------------------
    # S00 no es desconocida: prefiere su imagen y repeticiones reutilizan bytes.
    # Proveedor/ámbito efectivos salen sin URL ni secretos.
    # ------------------------------------------------------------
    async def test_specials_and_cache(self):
        result = await self.resolver.resolve(guid='UNF-1')
        self.assertEqual(result, (PNG, 'sonarr', True, 'cache'))
        self.client.get_artwork.assert_awaited_once_with('/sub/MediaCover/7/season0.jpg', expected_series_id=7)
        await self.resolver.resolve(guid='UNF-1')
        self.assertEqual(self.client.get_artwork.await_count, 1)
        self.tracker.assert_not_awaited()

    # ------------------------------------------------------------
    # Temporada desconocida usa general. HTTPS TVDB no se descarga directamente;
    # si falla específica sigue general y después tracker sin mezclar claves.
    # ------------------------------------------------------------
    async def test_unknown_and_remote_season_fallback(self):
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-1'); row.parsed_season = -1
            session.add(row); session.commit()
        result = await self.resolver.resolve(guid='UNF-1')
        self.assertFalse(result[2])
        self.client.get_artwork.assert_awaited_once_with('/sub/MediaCover/7/poster.jpg', expected_series_id=7)
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-1'); row.parsed_season = 0
            season = session.get(Season, (1, 0)); season.poster_url = 'https://artworks.thetvdb.com/season.jpg'
            session.add(row); session.add(season); session.commit()
        plan = read_plan(self.engine, guid='UNF-1')
        self.assertFalse(any('thetvdb.com' in item.reference for item in plan.candidates))

    # ------------------------------------------------------------
    # Un fallo real de imagen debe llegar al tracker; identidad Sonarr reciclada
    # tampoco autoriza descargar portada de otra serie. Sin registro de logo.
    # ------------------------------------------------------------
    async def test_failure_and_recycled_id_fallback(self):
        self.client.get_artwork.side_effect = SonarrError('not_found')
        result = await self.resolver.resolve(guid='UNF-1')
        self.assertEqual(result[1], 'tracker')
        self.tracker.assert_awaited_once_with('https://foro.unionfansub.com/tracker.png', 'cookie-secret')
        self.resolver.cache.clear(); self.client.get_artwork.reset_mock()
        self.client.get_series.return_value = SimpleNamespace(series=SimpleNamespace(tvdb_id=999))
        result = await self.resolver.resolve(guid='UNF-1')
        self.assertEqual(result[1], 'tracker')
        self.client.get_artwork.assert_not_awaited()

    # ------------------------------------------------------------
    # Borrado durante I/O no devuelve una imagen de una ficha ya inexistente.
    # Revalidación del plan descarta sin resucitar ni escribir catálogo.
    # ------------------------------------------------------------
    async def test_deleted_target_during_fetch(self):
        # ------------------------------------------------------------
        # Simula cambio concurrente dentro de SQL temporal, no borra datos
        # reales.
        # ------------------------------------------------------------
        async def deleting(reference, **kwargs):
            with Session(self.engine) as session:
                session.delete(session.get(TorrentCache, 'UNF-1')); session.commit()
            return PNG
        self.client.get_artwork.side_effect = deleting
        self.assertIsNone(await self.resolver.resolve(guid='UNF-1'))

    # ------------------------------------------------------------
    # Guardado concurrente de modo descarta el resultado del plan anterior y
    # limpia RAM; siguiente solicitud aplica modo nuevo sin resucitar la caché.
    # ------------------------------------------------------------
    async def test_policy_changed_during_fetch(self):
        # ------------------------------------------------------------
        # Simula POST settings durante HTTP con DB efímera y sin sesiones vivas.
        # ------------------------------------------------------------
        async def changing(reference, **kwargs):
            save_mode(self.engine, 'requests')
            self.resolver.cache.clear()
            return PNG
        self.client.get_artwork.side_effect = changing
        self.assertIsNone(await self.resolver.resolve(guid='UNF-1'))
        self.assertFalse(self.resolver.cache.memory)
        self.client.get_artwork.side_effect = self.image
        result = await self.resolver.resolve(guid='UNF-1')
        self.assertEqual(result[3], 'requests')

    # ------------------------------------------------------------
    # Referencia corrupta no interrumpe el resolvedor: descarta la específica
    # inválida y usa general Sonarr, sin HTTP al destino mal formado.
    # ------------------------------------------------------------
    async def test_invalid_season_reference_falls_back(self):
        with Session(self.engine) as session:
            season = session.get(Season, (1, 0)); season.poster_url = 'http://[bad'
            session.add(season); session.commit()
        result = await self.resolver.resolve(guid='UNF-1')
        self.assertEqual(result, (PNG, 'sonarr', False, 'cache'))
        self.client.get_artwork.assert_awaited_once_with('/sub/MediaCover/7/poster.jpg', expected_series_id=7)

    # ------------------------------------------------------------
    # Middleware real exige sesión en imágenes y política; una API key no da
    # permiso WebUI. No ejecuta lifespan ni consulta proveedores/DB original.
    # ------------------------------------------------------------
    async def test_routes_require_web_session(self):
        import main
        app = FastAPI(); app.include_router(artwork.router)
        app.middleware('http')(main.security_middleware)
        with patch.object(main, 'engine', self.engine):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
                for method, path in (('GET', 'settings'), ('POST', 'settings'), ('GET', 'torrent/UNF-1/poster'), ('GET', 'series/101/poster')):
                    response = await client.request(method, '/api/ui/artwork/' + path + '?apikey=local-test')
                    self.assertEqual(response.status_code, 401)
        self.client.get_artwork.assert_not_awaited()

    # ------------------------------------------------------------
    # Identidad pendiente no hereda póster Sonarr aunque conserve series_id.
    # Sin candidato válido devuelve None para que API sirva logo no-store.
    # ------------------------------------------------------------
    async def test_pending_identity_and_no_image(self):
        with Session(self.engine) as session:
            row = session.get(TorrentCache, 'UNF-1'); row.identification_status = 'pending'
            row.poster_url = None; session.add(row); session.commit()
        self.assertIsNone(await self.resolver.resolve(guid='UNF-1'))
        self.client.get_artwork.assert_not_awaited()
        self.tracker.assert_not_awaited()

    # ------------------------------------------------------------
    # Maestro sin torrent directo usa póster vinculado de forma determinista;
    # referencias remotas importadas no convierten datos ajenos en permiso HTTP.
    # ------------------------------------------------------------
    async def test_series_tracker_and_imported_master(self):
        self.client.get_artwork.side_effect = SonarrError('not_found')
        result = await self.resolver.resolve(tvdb_id=101, kind='banner')
        self.assertEqual(result[1], 'tracker')
        with Session(self.engine) as session:
            row = session.get(Series, 1); row.origin = 'imported'; row.sonarr_series_id = None
            row.identity_verified_at = None; row.in_sonarr_library = None
            session.add(row); session.commit()
        self.assertIsNone(await self.resolver.resolve(tvdb_id=101))

    # ------------------------------------------------------------
    # Nuevo esquema valida modo, persiste sin secretos y rechaza valor libre.
    # Configuración no forma parte del contrato portable; DB original no se abre.
    # ------------------------------------------------------------
    async def test_settings_persistence_and_constraint(self):
        self.assertEqual(read_mode(self.engine), 'cache')
        self.assertTrue(save_mode(self.engine, 'download'))
        self.assertEqual(read_mode(self.engine), 'download')
        with self.assertRaises(ValueError):
            save_mode(self.engine, 'invalid')
        with Session(self.engine) as session:
            row = session.get(SystemConfig, 1); row.artwork_mode = 'invalid'; session.add(row)
            with self.assertRaises(IntegrityError):
                session.commit()

    # ------------------------------------------------------------
    # Rutas ASGI reales: política cerrada, bytes/headers y rangos temporada.
    # Esta app aislada prueba handlers, no sustituye auth global de producción.
    # ------------------------------------------------------------
    async def test_http_routes_settings_and_headers(self):
        app = FastAPI(); app.include_router(artwork.router)
        app.state.artwork_resolver = self.resolver
        with patch.object(artwork, 'engine', self.engine):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url='http://test') as client:
                settings = await client.get('/api/ui/artwork/settings')
                self.assertEqual(settings.json(), {'success': True, 'mode': 'cache'})
                bad = await client.post('/api/ui/artwork/settings', json={'mode': 'other'})
                self.assertEqual(bad.status_code, 422)
                saved = await client.post('/api/ui/artwork/settings', json={'mode': 'requests'})
                self.assertTrue(saved.json()['success'])
                image = await client.get('/api/ui/artwork/torrent/UNF-1/poster')
                self.assertEqual(image.content, PNG.content)
                self.assertEqual(image.headers['x-kitsunarr-artwork-scope'], 'season')
                self.assertIn('no-store', image.headers['cache-control'])
                self.assertNotIn('private-key', str(image.headers))
                invalid = await client.get('/api/ui/artwork/series/101/poster?season=-2')
                self.assertEqual(invalid.status_code, 422)
                logo = await client.get('/api/ui/artwork/torrent/unknown/poster')
                self.assertEqual(logo.status_code, 200)
                self.assertIn('no-store', logo.headers['cache-control'])
