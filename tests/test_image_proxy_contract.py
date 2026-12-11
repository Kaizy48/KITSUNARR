import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.responses import FileResponse
from sqlmodel import Session, SQLModel, create_engine

from api.ui import torrents as torrents_api
from core.database.models import TorrentCache, Series


TEST_PNG_BYTES = b"\x89PNG\r\n\x1a\nKITSUNARR-proxy-test"


class ChunkedAsyncStream(httpx.AsyncByteStream):
    # ------------------------------------------------------------
    # Prepara un stream HTTPX asíncrono a partir de chunks de memoria. Recibe una
    # lista de bytes, no devuelve valor y guarda una tupla más el estado de cierre;
    # no hace red ni disco y solo puede propagar errores de iteración de la entrada.
    # Depende del contrato AsyncByteStream usado por MockTransport.
    # ------------------------------------------------------------
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = tuple(chunks)
        self.closed = False

    # ------------------------------------------------------------
    # Itera los chunks configurados para simular un cuerpo HTTP sin Content-Length.
    # Recibe solo self, produce bytes en orden y no muta datos externos ni hace I/O;
    # la cancelación del consumidor se propaga. Depende de la tupla creada en init.
    # ------------------------------------------------------------
    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

    # ------------------------------------------------------------
    # Marca el stream simulado como cerrado cuando HTTPX termina la respuesta.
    # Recibe solo self, devuelve None y muta únicamente el flag local; no hace I/O
    # ni lanza errores esperados. Permite comprobar el lifecycle del context manager.
    # ------------------------------------------------------------
    async def aclose(self) -> None:
        self.closed = True


class ImageProxyContractTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Crea una factoría AsyncClient conectada a un MockTransport. Recibe el
    # transporte, devuelve un callable y no hace red ni conserva credenciales;
    # reenvía la configuración de producción y propaga errores de HTTPX. Depende
    # de capturar la clase real antes de aplicar patch sobre el módulo probado.
    # ------------------------------------------------------------
    def _client_factory(self, transport: httpx.MockTransport):
        real_client = httpx.AsyncClient

        # ------------------------------------------------------------
        # Construye un AsyncClient real con transporte en memoria. Recibe los kwargs
        # de producción, devuelve el cliente y no muta el mapping ni hace red; una
        # opción incompatible propaga TypeError. Depende de real_client y transport.
        # ------------------------------------------------------------
        def factory(**kwargs):
            return real_client(transport=transport, **kwargs)

        return factory

    # ------------------------------------------------------------
    # Comprueba que una respuesta corresponde al PNG local seguro. Recibe Response,
    # devuelve None y solo ejecuta asserts en memoria; los fallos de contrato se
    # propagan como AssertionError. Depende de FileResponse y DEFAULT_POSTER_PATH.
    # ------------------------------------------------------------
    def _assert_local_fallback(self, response) -> None:
        self.assertIsInstance(response, FileResponse)
        self.assertEqual(str(response.path), torrents_api.DEFAULT_POSTER_PATH)
        self.assertEqual(response.media_type, "image/png")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")

    # ------------------------------------------------------------
    # Verifica que esquema no HTTPS, host ajeno/subdominio Union no autorizado,
    # credenciales, puerto, fragmento y controles C0 se rechazan antes de abrir
    # cliente o leer cookie. No recibe entradas ni hace red/DB; devuelve None tras
    # asserts y usa subtests, patch y proxy_poster. Errores se propagan.
    # ------------------------------------------------------------
    async def test_rejects_untrusted_or_credentialed_urls_before_network(self) -> None:
        invalid_urls = (
            "http://galeria.unionfansub.com/poster.png",
            "https://untrusted.invalid/poster.png",
            "https://extra.unionfansub.com/poster.png",
            "https://evilthetvdb.com/poster.png",
            "https://user:password@galeria.unionfansub.com/poster.png",
            "https://galeria.unionfansub.com:443/poster.png",
            "https://galeria.unionfansub.com/poster.png#fragment",
            "https://galeria.unionfansub.com/poster\x00.png",
        )

        with (
            patch.object(torrents_api.httpx, "AsyncClient") as client_class,
            patch.object(
                torrents_api,
                "_load_unionfansub_image_proxy_cookie",
            ) as cookie_loader,
        ):
            for url in invalid_urls:
                with self.subTest(url=url):
                    response = await torrents_api.proxy_poster(url)
                    self._assert_local_fallback(response)

        client_class.assert_not_called()
        cookie_loader.assert_not_called()

    # ------------------------------------------------------------
    # Sirve un PNG válido desde galeria Union y devuelve None tras comprobar bytes,
    # MIME, nosniff, Referer y cookie exclusiva del tracker. No hace red/DB ni usa
    # secretos reales; MockTransport y un loader parcheado aíslan el flujo. Una
    # petición/cabecera o respuesta inesperada falla mediante asserts.
    # ------------------------------------------------------------
    async def test_valid_union_image_is_streamed_with_cookie(self) -> None:
        observed_requests = []

        # ------------------------------------------------------------
        # Recibe la petición HTTPX allowlisted y devuelve un PNG en memoria. Registra
        # la request y valida cookie/Referer sin red ni mutaciones externas; una
        # cabecera inesperada propaga AssertionError. Depende de TEST_PNG_BYTES.
        # ------------------------------------------------------------
        def handler(request: httpx.Request) -> httpx.Response:
            observed_requests.append(request)
            self.assertEqual(request.url.host, "galeria.unionfansub.com")
            self.assertEqual(request.headers.get("cookie"), "mybbuser=test-cookie")
            self.assertEqual(request.headers.get("referer"), "https://foro.unionfansub.com/")
            self.assertEqual(request.headers.get("accept-encoding"), "identity")
            return httpx.Response(
                200,
                stream=ChunkedAsyncStream([TEST_PNG_BYTES]),
                headers={"content-type": "Image/PNG; charset=binary"},
            )

        transport = httpx.MockTransport(handler)
        with (
            patch.object(
                torrents_api.httpx,
                "AsyncClient",
                side_effect=self._client_factory(transport),
            ),
            patch.object(
                torrents_api,
                "_load_unionfansub_image_proxy_cookie",
                return_value="mybbuser=test-cookie",
            ),
        ):
            response = await torrents_api.proxy_poster(
                "https://galeria.unionfansub.com/poster.png"
            )

        self.assertEqual(len(observed_requests), 1)
        self.assertNotIsInstance(response, FileResponse)
        self.assertEqual(response.body, TEST_PNG_BYTES)
        self.assertEqual(response.media_type, "image/png")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")

    # ------------------------------------------------------------
    # Simula un redirect permitido Union -> subdominio TheTVDB y devuelve None tras
    # demostrar que la cookie solo viaja en el salto Union y se elimina antes del
    # segundo request. No hace red/DB ni usa secretos; MockTransport registra ambas
    # peticiones. Errores de redirect, cabecera o MIME fallan los asserts.
    # ------------------------------------------------------------
    async def test_union_cookie_is_removed_before_tvdb_redirect(self) -> None:
        observed = []

        # ------------------------------------------------------------
        # Devuelve un redirect desde galeria y una imagen WebP desde TheTVDB. Recibe
        # requests, registra host/cookie y no hace I/O; rutas inesperadas fallan.
        # Depende de la allowlist y del clear explícito del cookie jar del cliente.
        # ------------------------------------------------------------
        def handler(request: httpx.Request) -> httpx.Response:
            observed.append((request.url.host, request.headers.get("cookie")))
            if request.url.host == "galeria.unionfansub.com":
                return httpx.Response(
                    302,
                    headers={
                        "location": "https://artworks.thetvdb.com/banners/show.webp",
                        "set-cookie": "mybbuser=remote-cookie; Domain=.unionfansub.com",
                    },
                )
            if request.url.host == "artworks.thetvdb.com":
                return httpx.Response(
                    200,
                    stream=ChunkedAsyncStream([b"RIFF-test-WEBP"]),
                    headers={"content-type": "image/webp"},
                )
            self.fail(f"Host inesperado: {request.url.host}")

        transport = httpx.MockTransport(handler)
        with (
            patch.object(
                torrents_api.httpx,
                "AsyncClient",
                side_effect=self._client_factory(transport),
            ),
            patch.object(
                torrents_api,
                "_load_unionfansub_image_proxy_cookie",
                return_value="mybbuser=test-cookie",
            ),
        ):
            response = await torrents_api.proxy_poster(
                "https://galeria.unionfansub.com/start.webp"
            )

        self.assertEqual(observed, [
            ("galeria.unionfansub.com", "mybbuser=test-cookie"),
            ("artworks.thetvdb.com", None),
        ])
        self.assertEqual(response.body, b"RIFF-test-WEBP")
        self.assertEqual(response.media_type, "image/webp")

    # ------------------------------------------------------------
    # Simula un redirect desde Union hacia un host ajeno y devuelve None tras
    # comprobar fallback y que el destino nunca se solicita. No hace red/DB;
    # MockTransport guarda el único host observado y una cookie de prueba aislada.
    # Errores de validación o requests adicionales fallan los asserts.
    # ------------------------------------------------------------
    async def test_external_redirect_is_rejected_before_following(self) -> None:
        requested_hosts = []

        # ------------------------------------------------------------
        # Recibe solo la petición inicial y responde con Location externo. Registra
        # el host y no hace I/O; cualquier petición al destino ajeno falla el test.
        # Depende de la validación manual de redirects del proxy.
        # ------------------------------------------------------------
        def handler(request: httpx.Request) -> httpx.Response:
            requested_hosts.append(request.url.host)
            if request.url.host != "foro.unionfansub.com":
                self.fail(f"Se siguió un destino no permitido: {request.url}")
            return httpx.Response(
                302,
                headers={"location": "https://untrusted.invalid/stolen.png"},
            )

        transport = httpx.MockTransport(handler)
        with (
            patch.object(
                torrents_api.httpx,
                "AsyncClient",
                side_effect=self._client_factory(transport),
            ),
            patch.object(
                torrents_api,
                "_load_unionfansub_image_proxy_cookie",
                return_value="mybbuser=test-cookie",
            ),
        ):
            response = await torrents_api.proxy_poster(
                "https://foro.unionfansub.com/image/start.png"
            )

        self._assert_local_fallback(response)
        self.assertEqual(requested_hosts, ["foro.unionfansub.com"])

    # ------------------------------------------------------------
    # Genera cuatro respuestas redirect internas y devuelve None tras comprobar que
    # el proxy sigue como máximo tres saltos. No hace red/DB; MockTransport cuenta
    # requests y usa Locations relativos. Un cuarto salto seguido o un conteo
    # distinto falla los asserts. Depende de IMAGE_PROXY_MAX_REDIRECTS.
    # ------------------------------------------------------------
    async def test_redirect_chain_is_capped_at_three_hops(self) -> None:
        requested_paths = []

        # ------------------------------------------------------------
        # Recibe cada GET de la cadena, registra path y devuelve el siguiente Location
        # relativo. No hace I/O externo ni produce cuerpo; path inesperado falla.
        # Depende del formato /redirect-N usado por el test.
        # ------------------------------------------------------------
        def handler(request: httpx.Request) -> httpx.Response:
            requested_paths.append(request.url.path)
            current = int(request.url.path.rsplit("-", 1)[-1])
            return httpx.Response(302, headers={"location": f"/redirect-{current + 1}"})

        transport = httpx.MockTransport(handler)
        with (
            patch.object(
                torrents_api.httpx,
                "AsyncClient",
                side_effect=self._client_factory(transport),
            ),
            patch.object(
                torrents_api,
                "_load_unionfansub_image_proxy_cookie",
                return_value="mybbuser=test-cookie",
            ),
        ):
            response = await torrents_api.proxy_poster(
                "https://torrent.unionfansub.com/redirect-0"
            )

        self._assert_local_fallback(response)
        self.assertEqual(requested_paths, [
            "/redirect-0",
            "/redirect-1",
            "/redirect-2",
            "/redirect-3",
        ])

    # ------------------------------------------------------------
    # Devuelve HTML, SVG y una imagen con codificación HTTP y retorna None tras
    # comprobar que todos terminan en fallback. No hace red/DB; MockTransport
    # selecciona cabeceras por path y la cookie está parcheada. Aceptar contenido
    # activo o descomprimir antes del límite falla. Depende de MIME/encoding cerrados.
    # ------------------------------------------------------------
    async def test_rejects_non_image_and_svg_media_types(self) -> None:
        # ------------------------------------------------------------
        # Recibe una URL /html o /svg y devuelve contenido activo con su MIME. No
        # hace I/O ni muta estado; cualquier otro path falla. Depende de MockTransport.
        # ------------------------------------------------------------
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/html":
                return httpx.Response(
                    200,
                    content=b"<script>alert(1)</script>",
                    headers={"content-type": "text/html"},
                )
            if request.url.path == "/svg":
                return httpx.Response(
                    200,
                    content=b"<svg xmlns='http://www.w3.org/2000/svg'/>",
                    headers={"content-type": "image/svg+xml"},
                )
            if request.url.path == "/compressed":
                return httpx.Response(
                    200,
                    stream=ChunkedAsyncStream([b"compressed-body"]),
                    headers={
                        "content-type": "image/png",
                        "content-encoding": "gzip",
                    },
                )
            self.fail(f"Path inesperado: {request.url.path}")

        transport = httpx.MockTransport(handler)
        with (
            patch.object(
                torrents_api.httpx,
                "AsyncClient",
                side_effect=self._client_factory(transport),
            ),
            patch.object(
                torrents_api,
                "_load_unionfansub_image_proxy_cookie",
                return_value="mybbuser=test-cookie",
            ),
        ):
            html_response = await torrents_api.proxy_poster(
                "https://torrent.unionfansub.com/html"
            )
            svg_response = await torrents_api.proxy_poster(
                "https://torrent.unionfansub.com/svg"
            )
            compressed_response = await torrents_api.proxy_poster(
                "https://torrent.unionfansub.com/compressed"
            )

        self._assert_local_fallback(html_response)
        self._assert_local_fallback(svg_response)
        self._assert_local_fallback(compressed_response)

    # ------------------------------------------------------------
    # Prueba el rechazo temprano por Content-Length y el límite real de un stream
    # sin longitud. No recibe entradas ni hace red/DB; reduce el cap a ocho bytes,
    # usa streams controlados y devuelve None tras comprobar fallback/cierre. Un
    # cuerpo sobredimensionado aceptado o un recurso sin cerrar falla los asserts.
    # ------------------------------------------------------------
    async def test_declared_and_decoded_size_limits_return_fallback(self) -> None:
        streams = {
            "/declared": ChunkedAsyncStream([b"not-read"]),
            "/decoded": ChunkedAsyncStream([b"12345", b"6789"]),
        }

        # ------------------------------------------------------------
        # Recibe /declared o /decoded y devuelve un stream de memoria. Solo el
        # primero anuncia nueve bytes; no hace I/O y un path ajeno falla. Depende
        # de ChunkedAsyncStream y del cap reducido mediante patch.
        # ------------------------------------------------------------
        def handler(request: httpx.Request) -> httpx.Response:
            stream = streams.get(request.url.path)
            if stream is None:
                self.fail(f"Path inesperado: {request.url.path}")
            headers = {"content-type": "image/png"}
            if request.url.path == "/declared":
                headers["content-length"] = "9"
            return httpx.Response(200, headers=headers, stream=stream)

        transport = httpx.MockTransport(handler)
        with (
            patch.object(
                torrents_api.httpx,
                "AsyncClient",
                side_effect=self._client_factory(transport),
            ),
            patch.object(
                torrents_api,
                "_load_unionfansub_image_proxy_cookie",
                return_value="mybbuser=test-cookie",
            ),
            patch.object(torrents_api, "IMAGE_PROXY_MAX_DECODED_BYTES", 8),
        ):
            declared_response = await torrents_api.proxy_poster(
                "https://torrent.unionfansub.com/declared"
            )
            decoded_response = await torrents_api.proxy_poster(
                "https://torrent.unionfansub.com/decoded"
            )

        self._assert_local_fallback(declared_response)
        self._assert_local_fallback(decoded_response)
        self.assertTrue(streams["/declared"].closed)
        self.assertTrue(streams["/decoded"].closed)

    # ------------------------------------------------------------
    # Simula un fallo de transporte en un host permitido y devuelve None tras
    # comprobar el fallback local. No hace red/DB; MockTransport eleva ConnectError
    # y la cookie es de prueba. Si el error escapa o se devuelve contenido remoto,
    # fallan los asserts. Depende del manejo general de errores del handler.
    # ------------------------------------------------------------
    async def test_transport_error_returns_local_fallback(self) -> None:
        # ------------------------------------------------------------
        # Recibe una request y eleva ConnectError ligada a ella. No hace red ni
        # mutaciones; siempre falla de forma controlada. Depende de httpx.
        # ------------------------------------------------------------
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("simulated", request=request)

        transport = httpx.MockTransport(handler)
        with (
            patch.object(
                torrents_api.httpx,
                "AsyncClient",
                side_effect=self._client_factory(transport),
            ),
            patch.object(
                torrents_api,
                "_load_unionfansub_image_proxy_cookie",
                return_value="mybbuser=test-cookie",
            ),
        ):
            response = await torrents_api.proxy_poster(
                "https://torrent.unionfansub.com/error.png"
            )

        self._assert_local_fallback(response)


class TorrentDetailExposureContractTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Serializa una ficha con download_url y devuelve None tras comprobar que el
    # DTO WebUI la elimina aunque conserve campos funcionales. No hace red/DB ni
    # usa credenciales reales; crea solo modelos en memoria. Los fallos de
    # serialización o exposición se propagan. Depende de _enrich_torrent_for_ui.
    # ------------------------------------------------------------
    async def test_ui_dto_excludes_download_url(self) -> None:
        torrent = TorrentCache(
            guid="UNF-safe-dto",
            original_title="Título original",
            enriched_title="Título enriquecido",
            download_url="https://kitsunarr.invalid/api/download/UNF-safe-dto_base?apikey=test",
        )

        payload = torrents_api._enrich_torrent_for_ui(torrent)

        self.assertNotIn("download_url", payload)
        self.assertEqual(payload["guid"], "UNF-safe-dto")

    # ------------------------------------------------------------
    # Crea una DB temporal con torrent y ficha TVDB, llama al detalle y devuelve
    # None tras verificar exactamente los cinco metadatos TVDB seguros y la
    # ausencia de download_url/campos descriptivos. Hace solo I/O SQLite temporal,
    # sin red ni secretos, y dispone el engine al terminar. Depende de SQLModel,
    # get_torrent_detail y del lookup TVDB cuando info_hash es None.
    # ------------------------------------------------------------
    async def test_detail_exposes_only_safe_tvdb_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "image-proxy-contract.db"
            test_engine = create_engine(
                f"sqlite:///{database_path}",
                connect_args={"check_same_thread": False},
            )
            SQLModel.metadata.create_all(test_engine)
            with Session(test_engine) as session:
                from datetime import date, datetime
                session.add(Series(id=1, tvdb_id=12345, title='Original Series',
                    origin='sonarr_library', sonarr_series_id=7, in_sonarr_library=True,
                    identity_verified_at=datetime(2026, 1, 1), first_aired=date(2024, 4, 1),
                    status='Continuing', aliases=['Alias no expuesto'], overview='Sinopsis no expuesta'))
                session.commit()
                session.add(TorrentCache(
                    guid="UNF-safe-detail",
                    original_title="Título original",
                    enriched_title="Título enriquecido",
                    tvdb_id="12345",
                    series_id=1, identification_status="ready",
                    download_url=(
                        "https://kitsunarr.invalid/api/download/"
                        "UNF-safe-detail_base?apikey=test"
                    ),
                ))
                session.commit()

            with patch.object(torrents_api, "engine", test_engine):
                result = await torrents_api.get_torrent_detail("UNF-safe-detail")

            self.assertTrue(result["success"])
            torrent_payload = result["torrent"]
            self.assertNotIn("download_url", torrent_payload)
            self.assertIsNone(torrent_payload["tvdb_series_name_es"])
            self.assertEqual(
                torrent_payload["tvdb_series_name_original"],
                "Original Series",
            )
            self.assertEqual(torrent_payload["tvdb_first_aired"].isoformat(), "2024-04-01")
            self.assertEqual(torrent_payload["tvdb_series_status"], "Continuing")
            self.assertNotIn("tvdb_aliases", torrent_payload)
            self.assertNotIn("tvdb_overview_es", torrent_payload)
            self.assertNotIn("tvdb_banner_path", torrent_payload)
            test_engine.dispose()


if __name__ == "__main__":
    unittest.main()
