"""Sonarr API v3: fixtures sintéticas, ningún socket ni dato de una instancia."""

import asyncio
import json
import unittest
from unittest.mock import patch

import httpx

from services.arr import sonarr_client as api

SERIES = {
    "id": 12, "tvdbId": 123456, "tmdbId": 0, "imdbId": "tt1234",
    "title": "Serie de prueba", "overview": "Sinopsis", "status": "continuing",
    "firstAired": "2020-01-01T00:00:00Z", "path": "/private/library",
    "originalLanguage": {"id": 8, "name": "Japanese"},
    "alternateTitles": [{"title": "試験"}, {"title": "Alias"}],
    "images": [{"coverType": "poster", "url": "/sonarr/MediaCover/12/poster.jpg?lastWrite=123"}],
    "seasons": [{"seasonNumber": 0}, {"seasonNumber": 1, "images": [
        {"coverType": "poster", "url": "https://art.example/season.jpg"}]}],
}
EPISODE = {
    "id": 45, "seriesId": 12, "tvdbId": 90001, "seasonNumber": 0,
    "episodeNumber": 1, "absoluteEpisodeNumber": None, "sceneSeasonNumber": 0,
    "sceneEpisodeNumber": None, "sceneAbsoluteEpisodeNumber": 0,
    "title": "Especial", "airDate": "2020-01-02", "episodeFile": {"path": "/private/file"},
}
STATUS = {"appName": "Sonarr", "version": "4.0.16.2944", "appData": "/private/config"}


class Stream(httpx.AsyncByteStream):
    # ------------------------------------------------------------
    # Guarda chunks sintéticos y marca de cierre; no abre I/O. Opción failure
    # simula cancelación/error durante lectura para comprobar finally del cliente.
    # ------------------------------------------------------------
    def __init__(self, chunks, failure=None):
        self.chunks, self.failure, self.closed = chunks, failure, False

    # ------------------------------------------------------------
    # Entrega chunks en memoria o propaga fallo programado. Cede el loop para
    # verificar deadline/concurrencia sin esperar tiempo real ni abrir sockets.
    # ------------------------------------------------------------
    async def __aiter__(self):
        for chunk in self.chunks:
            await asyncio.sleep(0)
            yield chunk
        if self.failure:
            raise self.failure

    # ------------------------------------------------------------
    # Marca liberación observable del stream; no recursos reales ni errores.
    # ------------------------------------------------------------
    async def aclose(self):
        self.closed = True


class ClientTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Prepara cola de respuestas y MockTransport reutilizable. Cada prueba cierra
    # cliente por cleanup async; ningún engine, secreto global o red es importado.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        self.responses, self.requests, self.streams = [], [], []
        self.client = api.SonarrClient("http://sonarr.test:8989/sonarr/api/v3/", "test-secret",
                                       transport=httpx.MockTransport(self.respond))
        self.addAsyncCleanup(self.client.aclose)

    # ------------------------------------------------------------
    # Captura request simulada y consume respuesta/exception preparada por test.
    # Cola vacía falla deliberadamente: detecta reintentos/redirects no previstos.
    # ------------------------------------------------------------
    async def respond(self, request):
        self.requests.append(request)
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    # ------------------------------------------------------------
    # Crea respuesta JSON/bytes con stream no preconsumido, MIME/headers opcionales.
    # Devuelve stream para aserciones de cierre, sin red ni archivos.
    # ------------------------------------------------------------
    def queue(self, data=None, *, raw=None, status=200, mime="application/json", headers=None, failure=None):
        stream = Stream([raw if raw is not None else json.dumps(data).encode()], failure)
        self.streams.append(stream)
        self.responses.append(httpx.Response(status, stream=stream, headers={"Content-Type": mime, **(headers or {})}))
        return stream

    # ------------------------------------------------------------
    # Ejecuta awaitable y exige error seguro/tipado sin clave ni cuerpo remoto.
    # Comprueba cierre de cada stream recibido; no silencia aserciones.
    # ------------------------------------------------------------
    async def error(self, code, operation):
        with self.assertRaises(api.SonarrError) as raised:
            await operation
        self.assertEqual(raised.exception.code, code)
        self.assertNotIn("test-secret", str(raised.exception))
        self.assertTrue(all(stream.closed for stream in self.streams))
        return raised.exception

    # ------------------------------------------------------------
    # Verifica status mínimo, subruta, método/header y pool reutilizado sin cookie.
    # Dos GET no modifican Sonarr ni propagan Set-Cookie o API key en URL.
    # ------------------------------------------------------------
    async def test_status_credentials_and_cookie_isolation(self):
        for _ in range(2):
            self.queue(STATUS, headers={"Set-Cookie": "session=secret; Path=/"})
            result = await self.client.get_status()
            self.assertEqual(result.version, "4.0.16.2944")
            self.assertNotIn("private", repr(result))
        for request in self.requests:
            self.assertEqual(request.method, "GET")
            self.assertEqual(str(request.url), "http://sonarr.test:8989/sonarr/api/v3/system/status")
            self.assertEqual(request.headers["X-Api-Key"], "test-secret")
            self.assertNotIn("cookie", request.headers)
            self.assertEqual(request.headers["accept-encoding"], "identity")
        self.assertTrue(all(stream.closed for stream in self.streams))

    # ------------------------------------------------------------
    # Proyecta biblioteca y temporadas S00, ignora paths e idioma no demostrado.
    # Conversión a PK local explícita demuestra separación del ID Sonarr.
    # ------------------------------------------------------------
    async def test_library_projection_and_seasons(self):
        self.queue([SERIES])
        result = (await self.client.list_series())[0]
        self.assertEqual(result.series.tvdb_id, 123456)
        self.assertEqual(result.series.sonarr_series_id, 12)
        self.assertEqual(result.series.origin, "sonarr_library")
        self.assertIsNone(result.series.overview_language)
        self.assertIsNone(result.series.episodes_synced_at)
        self.assertEqual(result.series.aliases, ["試験", "Alias"])
        self.assertEqual(result.seasons[0].season_number, 0)
        self.assertEqual(result.seasons[1].to_local(77).series_id, 77)
        self.assertIn("art.example", result.seasons[1].poster_url)
        self.assertNotIn("private", result.model_dump_json())
        self.assertEqual(self.requests[0].url.params["includeSeasonImages"], "true")

    # ------------------------------------------------------------
    # Lookup codifica término sin acreditar biblioteca aunque respuesta tenga ID.
    # No solicita includeSeasonImages (controlador lookup no lo ofrece).
    # ------------------------------------------------------------
    async def test_lookup_not_membership(self):
        self.queue([SERIES])
        item = (await self.client.lookup_series("tvdb:123456 & alias"))[0]
        self.assertIsNone(item.series.sonarr_series_id)
        self.assertFalse(item.series.in_sonarr_library)
        self.assertEqual(item.series.origin, "sonarr_lookup")
        self.assertEqual(dict(self.requests[0].url.params), {"term": "tvdb:123456 & alias"})

    # ------------------------------------------------------------
    # Distingue ID externo/interno y ausencia válida de error; no fallback lookup.
    # Respuestas que no corresponden al ID consultado fallan íntegramente.
    # ------------------------------------------------------------
    async def test_series_id_scopes_and_absence(self):
        self.queue([SERIES])
        self.assertEqual((await self.client.get_series_by_tvdb_id(123456)).series.sonarr_series_id, 12)
        self.assertEqual(self.requests[-1].url.params["tvdbId"], "123456")
        self.queue([])
        self.assertIsNone(await self.client.get_series_by_tvdb_id(9))
        self.queue(SERIES)
        self.assertEqual((await self.client.get_series(12)).series.tvdb_id, 123456)
        self.assertTrue(self.requests[-1].url.path.endswith("/series/12"))
        self.queue([SERIES])
        await self.error("protocol", self.client.get_series_by_tvdb_id(999))
        self.queue(SERIES)
        await self.error("protocol", self.client.get_series(999))

    # ------------------------------------------------------------
    # Episodios conservan ceros/NULL y tvdbId externo propio, no seriesId.
    # Devuelve DTO M1 solo con PK local indicada, sin datos del fichero.
    # ------------------------------------------------------------
    async def test_episode_projection(self):
        self.queue([EPISODE])
        result = (await self.client.get_episodes(12))[0]
        local = result.to_local(77)
        self.assertEqual((local.series_id, local.sonarr_episode_id, local.tvdb_episode_id), (77, 45, 90001))
        self.assertEqual((local.season_number, local.scene_season_number, local.scene_absolute_number), (0, 0, 0))
        self.assertIsNone(local.absolute_number)
        self.assertIsNone(local.scene_episode_number)
        self.assertNotIn("private", local.model_dump_json())
        self.assertEqual(dict(self.requests[-1].url.params), {"seriesId": "12"})
        self.queue([])
        self.assertEqual(await self.client.get_episodes(12), [])

    # ------------------------------------------------------------
    # Dataset inválido no se devuelve parcial: scope, tipos, fechas, duplicados.
    # Cada variante usa su propia respuesta simulada y exige protocol seguro.
    # ------------------------------------------------------------
    async def test_invalid_episode_datasets(self):
        for change in ({"seriesId": 13}, {"id": True}, {"seasonNumber": -1},
                       {"episodeNumber": "1"}, {"tvdbId": False}, {"airDate": "ayer"}):
            self.queue([dict(EPISODE, **change)])
            await self.error("protocol", self.client.get_episodes(12))
        for rows in ([EPISODE, EPISODE], [EPISODE, dict(EPISODE, id=46, episodeNumber=2)], None, {}):
            self.queue(rows)
            await self.error("protocol", self.client.get_episodes(12))

    # ------------------------------------------------------------
    # Series rechazan ID/título/alias/temporada inválidos y duplicados, sin perder
    # control por listas NULL o cuerpos de tipo incorrecto. No hay persistencia.
    # ------------------------------------------------------------
    async def test_invalid_series_datasets(self):
        for change in ({"id": 0}, {"tvdbId": "12"}, {"title": " "}, {"tmdbId": True},
                       {"alternateTitles": [{"title": ""}]}, {"seasons": [{"seasonNumber": -1}]},
                       {"seasons": [{"seasonNumber": 1}, {"seasonNumber": 1}]},
                       {"seasons": [{"seasonNumber": 2**31}]}):
            self.queue([dict(SERIES, **change)])
            await self.error("protocol", self.client.list_series())
        for data in ([SERIES, SERIES], None, {}, [None], [SERIES] * 5001):
            self.queue(data)
            await self.error("protocol", self.client.list_series())

    # ------------------------------------------------------------
    # Regresión del lookup real Re:Zero: candidatos como re:View usan años como
    # temporadas. No rechaza todo el resultado ni recorta numeración/episodios;
    # conserva validación estricta Int32 y S00, sin red real ni datos privados.
    # ------------------------------------------------------------
    async def test_year_numbered_seasons_in_lookup_and_episodes(self):
        self.queue([SERIES, dict(SERIES, tvdbId=317175, title="re:View",
                                seasons=[{"seasonNumber": 0}, {"seasonNumber": 2016}])])
        rows = await self.client.lookup_series("Re:Zero")
        self.assertEqual([s.season_number for s in rows[1].seasons], [0, 2016])
        self.queue([dict(EPISODE, seasonNumber=2016, sceneSeasonNumber=2016)])
        episode = (await self.client.get_episodes(12))[0].to_local(77)
        self.assertEqual((episode.season_number, episode.scene_season_number), (2016, 2016))

    # ------------------------------------------------------------
    # Status exige identidad Sonarr y major cubierto; nunca confunde Radarr/HTML
    # o versión desconocida con prueba de conectividad satisfactoria.
    # ------------------------------------------------------------
    async def test_status_contract(self):
        for data, code in (({}, "protocol"), ({**STATUS, "appName": "Radarr"}, "protocol"),
                           ({**STATUS, "version": "5.0.0"}, "unsupported"),
                           ({**STATUS, "version": "4.0\nsecret"}, "protocol")):
            self.queue(data)
            await self.error(code, self.client.get_status())

    # ------------------------------------------------------------
    # Todos los fallos HTTP son cerrados/sin eco; redirect ni siquiera se sigue
    # al mismo host y no hay retry automático ante 429/503.
    # ------------------------------------------------------------
    async def test_http_failures_and_redirects(self):
        for status, code in ((401, "auth"), (403, "auth"), (404, "not_found"), (429, "rate_limited"),
                             (500, "unavailable"), (503, "unavailable"), (400, "http"), (204, "http"),
                             (301, "redirect"), (302, "redirect"), (307, "redirect"), (308, "redirect")):
            self.queue(raw=b"test-secret", status=status, headers={"Location": "https://evil.test/", "Retry-After": "120"})
            error = await self.error(code, self.client.get_status())
            self.assertEqual(error.status, status)
            if status == 429:
                self.assertEqual(error.retry_after, 120)
        self.assertEqual(len(self.requests), 12)

    # ------------------------------------------------------------
    # Network timeout y conexión caída se traducen sin reflejar excepciones.
    # MockTransport los lanza antes de Response; no quedan recursos abiertos.
    # ------------------------------------------------------------
    async def test_transport_errors(self):
        for error, code in ((httpx.ReadTimeout("test-secret"), "timeout"),
                            (httpx.ConnectError("test-secret"), "unavailable")):
            self.responses.append(error)
            await self.error(code, self.client.get_status())

    # ------------------------------------------------------------
    # Lote concurrente reutiliza cliente, cierra respuestas y no comparte clave
    # con otra instancia de cliente. Transporte simulado, sin DNS/sockets.
    # ------------------------------------------------------------
    async def test_concurrent_calls_and_separate_client_keys(self):
        for _ in range(4):
            self.queue(STATUS)
        results = await asyncio.gather(*(self.client.get_status() for _ in range(4)))
        self.assertEqual(len(results), 4)
        self.assertTrue(all(stream.closed for stream in self.streams))
        async with api.SonarrClient("https://other.test", "other-key", transport=httpx.MockTransport(self.respond)) as other:
            self.queue(STATUS)
            await other.get_status()
        for request in self.requests[:-1]:
            self.assertEqual(request.headers["X-Api-Key"], "test-secret")
            self.assertEqual(request.url.host, "sonarr.test")
        self.assertEqual(self.requests[-1].headers["X-Api-Key"], "other-key")
        self.assertEqual(self.requests[-1].url.host, "other.test")

    # ------------------------------------------------------------
    # Parser rechaza HTML, MIME erróneo, UTF-8 roto, duplicados, NaN/exponentes
    # infinitos y JSON profundo antes de normalizar DTOs. Payloads sintéticos.
    # ------------------------------------------------------------
    async def test_json_rejections(self):
        for raw, mime in ((b"<html>login</html>", "text/html"), (b"\xff", "application/json"),
                          (b'{"x":1,"x":2}', "application/json"), (b'{"x":NaN}', "application/json"),
                          (b'{"x":1e999}', "application/json"), (b"[" * 25 + b"0" + b"]" * 25, "application/json"),
                          (b"{", "application/json")):
            self.queue(raw=raw, mime=mime)
            await self.error("protocol", self.client.get_status())

    # ------------------------------------------------------------
    # Límites declarados/reales y compresión inesperada cierran stream incluso
    # cuando se aborta antes de leer. Usa límite pequeño local, no buffers enormes.
    # ------------------------------------------------------------
    async def test_size_limits_and_compression(self):
        for headers, code in (({"Content-Length": "99"}, "too_large"), ({"Content-Length": "bad"}, "too_large"),
                              ({"Content-Encoding": "gzip"}, "protocol"), ({}, "too_large")):
            self.queue(raw=b"0123456789", headers=headers)
            await self.error(code, self.client._read("/api/v3/system/status", limit=5))

    # ------------------------------------------------------------
    # Cancelación durante stream se propaga y libera Response/cliente; deadline
    # global termina sin espera real y da error timeout, no lista vacía.
    # ------------------------------------------------------------
    async def test_cancellation_deadline_and_close(self):
        stream = self.queue(STATUS, failure=asyncio.CancelledError())
        with self.assertRaises(asyncio.CancelledError):
            async with self.client:
                await self.client.get_status()
        self.assertTrue(stream.closed)
        self.assertTrue(self.client._client.is_closed)
        self.assertEqual(self.client._key, "")
        async with api.SonarrClient("http://sonarr.test", "test-secret", transport=httpx.MockTransport(self.respond)) as client:
            self.queue(STATUS)
            with patch.object(api, "DEADLINE", 0):
                await self.error("timeout", client.get_status())

    # ------------------------------------------------------------
    # MediaCover solo admite ID/filename cerrado. MIME/firma raster, 404 y rutas
    # maliciosas no generan peticiones arbitrarias ni fallback a CDN TVDB.
    # ------------------------------------------------------------
    async def test_media_cover(self):
        for raw, mime, name in ((b"\xff\xd8\xfffake", "image/jpeg", "poster.jpg"),
                                (b"\x89PNG\r\n\x1a\nfake", "image/png", "banner.png"),
                                (b"GIF89afake", "image/gif", "fanart.gif")):
            self.queue(raw=raw, mime=mime)
            result = await self.client.get_media_cover(12, name)
            self.assertEqual(result.content, raw)
            self.assertTrue(self.requests[-1].url.path.endswith("/mediacover/12/" + name))
        for filename in ("../poster.jpg", "https://evil.test/a.jpg", "poster.svg", "poster.jpg?apikey=secret"):
            await self.error("configuration", self.client.get_media_cover(12, filename))
        self.assertEqual(len(self.requests), 3)
        self.queue(raw=b"<svg/>", mime="image/svg+xml")
        await self.error("protocol", self.client.get_media_cover(12))
        self.queue(status=404)
        await self.error("not_found", self.client.get_media_cover(12))

    # ------------------------------------------------------------
    # Referencias se validan sin descargarlas: locales con subruta, proxy y HTTPS
    # solo metadata; secretos/URL relativa arbitraria/javascript se descartan.
    # ------------------------------------------------------------
    async def test_artwork_references_are_not_fetches(self):
        for value in ("javascript:alert(1)", "//evil.test/a", "/other/poster.jpg", "/MediaCover/12/poster.jpg",
                      "https://user:secret@evil.test/a", "https://evil.test/a?apikey=secret"):
            self.assertIsNone(self.client.artwork_reference(value))
        for value in ("/sonarr/MediaCover/12/poster.jpg?lastWrite=123", "https://art.example/a.jpg",
                      "/sonarr/MediaCoverProxy/" + "a" * 64 + "/poster.jpg"):
            self.assertEqual(self.client.artwork_reference(value), value)
        self.assertEqual(self.requests, [])

    # ------------------------------------------------------------
    # IDs y término de caller inválidos fallan antes de red. Configuración no
    # devuelve ValueError/Pydantic con valores sensibles al consumidor.
    # ------------------------------------------------------------
    async def test_invalid_inputs_no_network(self):
        for value in (True, "12", 0, -1):
            await self.error("configuration", self.client.get_series(value))
            await self.error("configuration", self.client.get_series_by_tvdb_id(value))
            await self.error("configuration", self.client.get_episodes(value))
            await self.error("configuration", self.client.get_media_cover(value))
        for term in ("", "x\n", "x" * 501):
            await self.error("configuration", self.client.lookup_series(term))
        self.assertEqual(self.requests, [])


class ConfigurationTests(unittest.TestCase):
    # ------------------------------------------------------------
    # URLs LAN/subruta válidas se normalizan sin red. Rechaza credenciales en URL,
    # metadata IP, rutas escapadas, IP alternativa, protocolos y puertos inválidos.
    # ------------------------------------------------------------
    def test_urls(self):
        for value, expected in (("http://localhost:8989/", "http://localhost:8989"),
                                ("https://sonarr.test/base/api", "https://sonarr.test/base"),
                                ("http://192.168.1.2:8989/api/v3", "http://192.168.1.2:8989"),
                                ("http://[::1]:8989", "http://[::1]:8989")):
            self.assertEqual(api.normalize_sonarr_url(value), expected)
        for value in ("ftp://host", "http://user:test-secret@host", "http://host?apikey=test-secret",
                      "http://host/#x", "http://host/%2e%2e", "http://host/../api", "http://host:99999",
                      "http://169.254.169.254", "http://metadata.google.internal", "http://0.0.0.0",
                      "http://2852039166", "http://0xa9.0xfe.0xa9.0xfe", "http://169.254.43518"):
            with self.assertRaises(api.SonarrError) as raised:
                api.normalize_sonarr_url(value)
            self.assertNotIn("test-secret", str(raised.exception))

    # ------------------------------------------------------------
    # API keys inválidas jamás entran en headers. Retry-After acotado/malformado
    # no bloquea el loop ni refleja respuestas remotas; funciones puras.
    # ------------------------------------------------------------
    def test_keys_and_retry_after(self):
        for value in ("", "********", "a\r\nb", "x" * 257):
            with self.assertRaises(api.SonarrError):
                api.validate_api_key(value)
        self.assertEqual(api.retry_delay("999999"), 3600)
        self.assertEqual(api.retry_delay("0"), 1)
        self.assertEqual(api.retry_delay("Wed, 21 Oct 2015 07:28:00 GMT"), 1)
        self.assertEqual(api.retry_delay("invalid"), 60)
