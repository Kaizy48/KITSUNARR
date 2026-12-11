import logging
import tempfile
import unittest
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from unittest.mock import patch

import dotenv
from fastapi import HTTPException


# Evita cargar el .env real durante estas pruebas: todos los valores sensibles
# usados más abajo son cadenas sintéticas y aisladas del entorno del usuario.
with patch.object(dotenv, "load_dotenv", return_value=False):
    from api.ui import logs as logs_api
    from core.app.logger import (
        LOG_BACKUP_COUNT,
        LOG_CATEGORIES,
        LOG_FILE,
        LOG_MAX_BYTES,
        KitsunarrLogFilter,
        KitsunarrLogFormatter,
        infer_log_category,
        logger,
        normalize_log_category,
        sanitize_log_export_text,
        sanitize_log_text,
        sanitize_multiline_text,
    )


ROOT = Path(__file__).resolve().parents[1]


# ------------------------------------------------------------
# Ejecuta inline una función síncrona usada por endpoints asíncronos. Recibe el
# callable y argumentos, devuelve su resultado sin thread ni I/O adicional y
# deja propagar errores. Los tests la inyectan porque el executor asyncio del
# sandbox de Python 3.14 no finaliza, mientras los helpers se prueban aparte.
# ------------------------------------------------------------
async def _run_sync_inline(callable_obj, *args, **kwargs):
    return callable_obj(*args, **kwargs)


class LogSafetyContractTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Objetivo: comprobar que la defensa central elimina ANSI, saltos y secretos
    # comunes antes de escribir un evento. Entradas: payload local sintético con
    # credenciales falsas. Salida: ninguna; los asserts fijan el texto seguro.
    # Efectos: no hace I/O ni consulta configuración real. Errores: AssertionError
    # se propaga. Dependencias: sanitize_log_text y unittest.
    # ------------------------------------------------------------
    def test_sanitizer_redacts_secrets_and_flattens_control_characters(self):
        unsafe = (
            "\x1b[31mGET https://example.test/api?apikey=query-secret&token=token-secret\x1b[0m\r\n"
            "Authorization: Bearer bearer-secret; password=pass-secret; cookie=session-secret "
            "{\"api_key\": \"json-secret\"}"
        )

        sanitized = sanitize_log_text(unsafe)

        for secret in (
            "query-secret",
            "token-secret",
            "bearer-secret",
            "pass-secret",
            "session-secret",
            "json-secret",
        ):
            with self.subTest(secret=secret):
                self.assertNotIn(secret, sanitized)
        self.assertNotIn("\x1b", sanitized)
        self.assertNotIn("\n", sanitized)
        self.assertNotIn("\r", sanitized)
        self.assertGreaterEqual(sanitized.count("***"), 3)

    # ------------------------------------------------------------
    # Objetivo: cubrir credenciales que pueden aparecer como cabecera, nombre
    # genérico, query codificada, userinfo o token sin etiqueta. Entradas: textos
    # sintéticos aislados. Salida: ninguna; exige que cada sentinel desaparezca.
    # Efectos: ninguno. Errores: AssertionError. Dependencias: sanitizer central.
    # ------------------------------------------------------------
    def test_sanitizer_covers_headers_encoded_queries_userinfo_and_token_shapes(self):
        cases = {
            "basic-secret": "Authorization: Basic basic-secret status=401",
            "proxy-secret": "Proxy-Authorization: Bearer proxy-secret",
            "header-secret": "X-Api-Key: header-secret",
            "cookie-one": "Cookie: SID=cookie-one; QBT_SID_8080=cookie-two",
            "cookie-two": "Set-Cookie: SID=cookie-two; HttpOnly",
            "plain-token": "token=plain-token",
            "client-secret": "client_secret='client-secret'",
            "encoded-secret": "https://example.test/?x=1%26refresh_token%3Dencoded-secret%26ok%3D1",
            "userinfo-secret": "https://admin:userinfo-secret@example.test/api",
            "jwt-secret": "eyJabcdefgh.abcdefghijk.jwt-secret-abcdefgh",
            "fernet-secret": f"gAAAAA{'f' * 24}fernet-secret",
        }

        for sentinel, unsafe in cases.items():
            with self.subTest(sentinel=sentinel):
                self.assertNotIn(sentinel, sanitize_log_text(unsafe))

        cookie_result = sanitize_log_text(
            "Cookie: SID=cookie-one; QBT_SID_8080=cookie-two"
        )
        self.assertEqual(cookie_result, "Cookie: ***")

    # ------------------------------------------------------------
    # Objetivo: fijar el límite superior de mensajes para que respuestas externas
    # no crezcan sin control. Entradas: texto sintético y límite pequeño. Salida:
    # ninguna; comprueba truncado determinista. Efectos: ninguno. Errores:
    # AssertionError se propaga. Dependencias: sanitize_log_text.
    # ------------------------------------------------------------
    def test_sanitizer_bounds_oversized_messages(self):
        sanitized = sanitize_log_text("x" * 1000, max_chars=128)

        self.assertEqual(len(sanitized), 128)
        self.assertTrue(sanitized.endswith("…"))

    # ------------------------------------------------------------
    # Objetivo: comprobar el saneado específico de Markdown remoto. Entradas:
    # títulos/listas/código con controles y secretos sintéticos. Salida: ninguna;
    # exige conservar estructura, redacción y límite. Efectos: ninguno. Errores:
    # AssertionError. Dependencias: sanitize_multiline_text compartido con updates.
    # ------------------------------------------------------------
    def test_multiline_sanitizer_preserves_markdown_and_redacts_secrets(self):
        unsafe = (
            "# Cambios\r\n\r\n"
            "- Primer punto\n"
            "- token=super-secreto\n\n"
            "```text\n    valor\tseguro\n```\x00"
        )

        sanitized = sanitize_multiline_text(unsafe, max_chars=512)

        self.assertIn("# Cambios\n\n- Primer punto", sanitized)
        self.assertIn("token=***", sanitized)
        self.assertNotIn("super-secreto", sanitized)
        self.assertIn("```text\n    valor    seguro\n```", sanitized)
        self.assertNotIn("\x00", sanitized)

        bounded = sanitize_multiline_text("# Largo\n" + ("x" * 1000), max_chars=128)
        self.assertEqual(len(bounded), 128)
        self.assertTrue(bounded.endswith("…"))

    # ------------------------------------------------------------
    # Objetivo: validar la censura exportable de IPv4/IPv6 reales sin confundir
    # timestamps ni candidatos inválidos. Entradas: direcciones públicas,
    # privadas, loopback, scope, puerto e IPv4-mapped. Salida: ninguna; comprueba
    # placeholders. Efectos: ninguno. Errores: AssertionError. Dependencias:
    # sanitize_log_export_text e ipaddress usado internamente.
    # ------------------------------------------------------------
    def test_export_sanitizer_redacts_valid_ipv4_ipv6_and_preserves_invalid_tokens(self):
        valid_addresses = (
            "127.0.0.1",
            "192.168.1.25:8080",
            "8.8.8.8:53",
            "::1",
            "2001:db8::1",
            "[2001:db8:85a3::8a2e:370:7334]:8989",
            "fe80::1%eth0",
            "::ffff:192.0.2.128",
        )

        for address in valid_addresses:
            with self.subTest(address=address):
                sanitized = sanitize_log_export_text(f"Destino {address} listo")
                self.assertNotIn(address, sanitized)
                self.assertIn("[IP-CENSURADA]", sanitized)

        preserved = sanitize_log_export_text(
            "Versión 2026-09-01 a las 10:11:12; candidato 999.999.999.999"
        )
        self.assertIn("2026-09-01", preserved)
        self.assertIn("10:11:12", preserved)
        self.assertIn("999.999.999.999", preserved)

    # ------------------------------------------------------------
    # Objetivo: comprobar el vocabulario cerrado y la inferencia de categorías
    # para etiquetas históricas y rutas de módulos. Entradas: nombres y paths
    # sintéticos. Salida: ninguna; los asserts fijan aliases/fallback. Efectos:
    # ninguno. Errores: AssertionError. Dependencias: helpers del logger.
    # ------------------------------------------------------------
    def test_categories_are_closed_normalized_and_inferred(self):
        self.assertEqual(normalize_log_category("qbit"), "QBITTORRENT")
        self.assertEqual(normalize_log_category("Sonarr"), "SONARR")
        self.assertEqual(normalize_log_category("valor inventado"), "GENERAL")
        self.assertEqual(infer_log_category("[TVDB] Sincronización completada"), "TVDB")
        self.assertEqual(
            infer_log_category("Respuesta recibida", "/app/services/arr/manager.py"),
            "ARR",
        )
        self.assertEqual(
            infer_log_category("Imagen guardada", "/app/services/artwork/tvdb_artwork.py"),
            "ARTWORK",
        )
        self.assertEqual(infer_log_category("Evento sin contexto", "/tmp/unknown.py"), "GENERAL")
        self.assertIn("SECURITY", LOG_CATEGORIES)

    # ------------------------------------------------------------
    # Objetivo: verificar que Filter y Formatter aplican categoría explícita y
    # saneado también a mensajes interpolados. Entradas: LogRecord local con una
    # clave falsa. Salida: ninguna; valida línea parseable. Efectos: solo muta el
    # registro en memoria. Errores: AssertionError. Dependencias: logging y clases
    # KitsunarrLogFilter/KitsunarrLogFormatter.
    # ------------------------------------------------------------
    def test_filter_and_formatter_emit_one_safe_structured_line(self):
        record = logging.LogRecord(
            name="contract",
            level=logging.WARNING,
            pathname="/app/unknown.py",
            lineno=12,
            msg="Fallo remoto api_key=%s\nsegunda línea",
            args=("synthetic-secret",),
            exc_info=None,
        )
        record.category = "auth"
        safe_filter = KitsunarrLogFilter()
        formatter = KitsunarrLogFormatter(
            "%(asctime)s - [%(levelname)s] - [%(kitsunarr_category)s] - %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )

        self.assertTrue(safe_filter.filter(record))
        rendered = formatter.format(record)

        self.assertIn("[WARNING] - [AUTH]", rendered)
        self.assertNotIn("synthetic-secret", rendered)
        self.assertNotIn("\n", rendered)
        self.assertIn("api_key=***", rendered)

    # ------------------------------------------------------------
    # Objetivo: garantizar que un registro filtrado por fichero y consola no
    # cambia de categoría cuando la primera pasada ya retiró sus tags legacy.
    # Entradas: LogRecord local con CACHE+REHYDRATE. Salida: ninguna; compara la
    # categoría tras dos filtros. Efectos: muta solo el registro en memoria.
    # Errores: AssertionError. Dependencias: KitsunarrLogFilter.
    # ------------------------------------------------------------
    def test_filter_is_idempotent_across_multiple_handlers(self):
        record = logging.LogRecord(
            name="contract",
            level=logging.WARNING,
            pathname="/app/api/ui/torrents.py",
            lineno=12,
            msg="[CACHE] [REHYDRATE] Detención solicitada",
            args=(),
            exc_info=None,
        )
        safe_filter = KitsunarrLogFilter()

        self.assertTrue(safe_filter.filter(record))
        self.assertEqual(record.kitsunarr_category, "REHYDRATE")
        self.assertTrue(safe_filter.filter(record))
        self.assertEqual(record.kitsunarr_category, "REHYDRATE")
        self.assertNotIn("[REHYDRATE]", record.getMessage())


class LogParserContractTests(unittest.TestCase):
    # ------------------------------------------------------------
    # Objetivo: aceptar tanto el formato estructurado nuevo como el formato
    # histórico, manteniendo severidad/categoría seguras. Entradas: líneas locales
    # sintéticas. Salida: ninguna; compara dicts parseados. Efectos: ninguno.
    # Errores: AssertionError. Dependencias: logs_api._parse_log_line.
    # ------------------------------------------------------------
    def test_parser_supports_structured_and_legacy_lines(self):
        structured = logs_api._parse_log_line(
            "2026-09-01 10:11:12 - [WARNING] - [TVDB] - Temporada sin imagen"
        )
        legacy = logs_api._parse_log_line(
            "2026-09-01 10:11:13 - [ERROR] - [qBittorrent] Cliente no disponible"
        )

        self.assertEqual(
            structured,
            {
                "timestamp": "2026-09-01 10:11:12",
                "level": "WARNING",
                "category": "TVDB",
                "message": "Temporada sin imagen",
            },
        )
        self.assertEqual(legacy["level"], "ERROR")
        self.assertEqual(legacy["category"], "QBITTORRENT")
        self.assertIn("Cliente no disponible", legacy["message"])
        self.assertIsNone(logs_api._parse_log_line("línea sin cabecera"))

    # ------------------------------------------------------------
    # Objetivo: comprobar que lectura acotada agrupa continuaciones legacy sin
    # exponer controles o claves. Entradas: archivo temporal sintético. Salida:
    # ninguna; valida eventos cronológicos. Efectos: crea y elimina un temporal.
    # Errores: I/O temporal o AssertionError. Dependencias: tempfile y parser.
    # ------------------------------------------------------------
    def test_reader_groups_legacy_continuations_and_sanitizes_them(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "kitsunarr.log"
            log_path.write_text(
                "2026-09-01 10:00:00 - [INFO] - Inicio\n"
                "detalle api_key=fake-secret\x1b[31m\n"
                "2026-09-01 10:00:01 - [ERROR] - [ARR] Fallo controlado\n",
                encoding="utf-8",
            )

            events = logs_api._read_log_events(log_path)

        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["category"], "GENERAL")
        self.assertIn("detalle api_key=***", events[0]["message"])
        self.assertNotIn("fake-secret", events[0]["message"])
        self.assertNotIn("\x1b", events[0]["message"])
        self.assertEqual(events[1]["category"], "ARR")

    # ------------------------------------------------------------
    # Objetivo: fijar filtros combinables, búsqueda sin distinguir mayúsculas y
    # límite aplicado sobre los eventos más recientes. Entradas: lista local de
    # eventos. Salida: ninguna; compara subconjuntos. Efectos: no muta la lista.
    # Errores: AssertionError. Dependencias: logs_api._filter_log_events.
    # ------------------------------------------------------------
    def test_filters_combine_level_category_query_and_tail_limit(self):
        events = [
            {"timestamp": "1", "level": "INFO", "category": "TVDB", "message": "Inicio"},
            {"timestamp": "2", "level": "ERROR", "category": "SONARR", "message": "Sonarr caído"},
            {"timestamp": "3", "level": "ERROR", "category": "SONARR", "message": "SONARR recuperado"},
            {"timestamp": "4", "level": "WARNING", "category": "TVDB", "message": "Sin portada"},
        ]
        original = [dict(event) for event in events]

        combined = logs_api._filter_log_events(
            events,
            level="error",
            category="sonarr",
            query="sonarr",
            limit=1,
        )
        invalid_filters = logs_api._filter_log_events(
            events,
            level="inventado",
            category="inventado",
            limit=2,
        )

        self.assertEqual([event["timestamp"] for event in combined], ["3"])
        self.assertEqual([event["timestamp"] for event in invalid_filters], ["3", "4"])
        self.assertEqual(events, original)


class LogEndpointAndRotationContractTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Objetivo: verificar el contrato del endpoint con filtros, contadores globales
    # y texto compatible. Entradas: log temporal y argumentos directos. Salida:
    # ninguna; valida el dict HTTP serializable. Efectos: temporal y thread local.
    # Errores: I/O temporal o AssertionError. Dependencias: get_logs y mock.patch.
    # ------------------------------------------------------------
    async def test_get_logs_returns_structured_filtered_payload_and_counts(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "kitsunarr.log"
            log_path.write_text(
                "2026-09-01 09:00:00 - [INFO] - [TVDB] - Sincronizando ficha\n"
                "2026-09-01 09:00:01 - [ERROR] - [ARR] - Sonarr no responde\n"
                "2026-09-01 09:00:02 - [ERROR] - [TVDB] - TVDB no responde\n",
                encoding="utf-8",
            )
            with (
                patch.object(logs_api, "LOG_FILE", str(log_path)),
                patch.object(logs_api.asyncio, "to_thread", new=_run_sync_inline),
            ):
                payload = await logs_api.get_logs(
                    level="ERROR",
                    category="TVDB",
                    query="responde",
                    limit=10,
                )

        self.assertTrue(payload["success"])
        self.assertEqual(payload["total"], 1)
        self.assertEqual(payload["events"][0]["category"], "TVDB")
        self.assertEqual(payload["counts"]["INFO"], 1)
        self.assertEqual(payload["counts"]["ERROR"], 2)
        self.assertEqual(payload["available_categories"], ["TVDB", "ARR"])
        self.assertIn("[ERROR] - [TVDB]", payload["logs"])

    # ------------------------------------------------------------
    # Objetivo: comprobar que el diagnóstico usa solo backups fijos, respeta el
    # orden oldest→activo y vuelve a censurar históricos. Entradas: ficheros
    # temporales con secretos/IP sintéticos. Salida: ninguna; inspecciona bytes.
    # Efectos: crea/elimina temporales y sustituye handlers durante el bloque.
    # Errores: I/O temporal o AssertionError. Dependencias: builder de exportación.
    # ------------------------------------------------------------
    async def test_safe_export_uses_fixed_rotations_order_and_redacts_every_source(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "kitsunarr.log"
            Path(f"{log_path}.3").write_text(
                "2026-09-01 09:00:00 - [INFO] - [SYSTEM] - oldest 10.0.0.3\n",
                encoding="utf-8",
            )
            Path(f"{log_path}.1").write_text(
                "2026-09-01 09:00:01 - [WARNING] - [AUTH] - token=rotated-secret\n",
                encoding="utf-8",
            )
            Path(f"{log_path}.4").write_text("must-not-export", encoding="utf-8")
            (Path(temp_dir) / "other.log").write_text("also-not-exported", encoding="utf-8")
            log_path.write_text(
                "2026-09-01 09:00:02 - [ERROR] - [ARR] - "
                "[2001:db8::1]:8989 Authorization:\n"
                "Basic active-secret\n",
                encoding="utf-8",
            )
            generated_at = datetime(2026, 9, 1, 12, 30, tzinfo=timezone.utc)
            with patch.object(logs_api.logger, "handlers", []):
                exported = logs_api._build_safe_log_export(log_path, generated_at).decode("utf-8")

        self.assertIn("Registro de diagnóstico censurado", exported)
        self.assertIn("Revisa manualmente", exported)
        self.assertNotIn("10.0.0.3", exported)
        self.assertNotIn("2001:db8::1", exported)
        self.assertNotIn("rotated-secret", exported)
        self.assertNotIn("active-secret", exported)
        self.assertNotIn("must-not-export", exported)
        self.assertNotIn("also-not-exported", exported)
        self.assertLess(exported.index("kitsunarr.log.3"), exported.index("kitsunarr.log.1"))
        self.assertLess(exported.index("kitsunarr.log.1"), exported.index("kitsunarr.log ---"))

    # ------------------------------------------------------------
    # Objetivo: fijar status, MIME, attachment y cabeceras anti-caché del endpoint
    # sin tocar el log real. Entradas: log temporal sintético. Salida: ninguna;
    # valida Response y nombre ASCII. Efectos: temporal/thread. Errores: I/O o
    # AssertionError. Dependencias: export_logs y patch de LOG_FILE/handlers.
    # ------------------------------------------------------------
    async def test_export_endpoint_returns_new_plaintext_attachment_with_safe_headers(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            log_path = Path(temp_dir) / "kitsunarr.log"
            log_path.write_text(
                "2026-09-01 09:00:00 - [INFO] - [SYSTEM] - Inicio local\n",
                encoding="utf-8",
            )
            with (
                patch.object(logs_api, "LOG_FILE", str(log_path)),
                patch.object(logs_api.logger, "handlers", []),
                patch.object(logs_api.asyncio, "to_thread", new=_run_sync_inline),
            ):
                response = await logs_api.export_logs()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.headers["content-type"].startswith("text/plain"))
        self.assertRegex(
            response.headers["content-disposition"],
            r'^attachment; filename="kitsunarr-diagnostico-\d{8}T\d{6}Z\.log"$',
        )
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        self.assertEqual(response.headers["pragma"], "no-cache")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertIn(b"Registro de diagn\xc3\xb3stico censurado", response.body)

    # ------------------------------------------------------------
    # Objetivo: garantizar que un fallo de snapshot no revela path/excepción al
    # cliente. Entradas: OSError sintético. Salida: ninguna; valida HTTP 500 y
    # detalle fijo. Efectos: sustituye to_thread/logger.error temporalmente.
    # Errores: AssertionError. Dependencias: HTTPException y mock.patch.
    # ------------------------------------------------------------
    async def test_export_endpoint_returns_generic_error_without_sensitive_details(self):
        with (
            patch.object(logs_api.asyncio, "to_thread", side_effect=OSError("/secret/path")),
            patch.object(logs_api.logger, "error") as mocked_log,
        ):
            with self.assertRaises(HTTPException) as captured:
                await logs_api.export_logs()

        self.assertEqual(captured.exception.status_code, 500)
        self.assertEqual(
            captured.exception.detail,
            "No se pudo preparar la exportación de eventos.",
        )
        logged_args = " ".join(str(item) for item in mocked_log.call_args.args)
        self.assertNotIn("/secret/path", logged_args)

    # ------------------------------------------------------------
    # Objetivo: impedir handlers duplicados y conservar una única política de
    # rotación sin propagación al logger raíz. Entradas: configuración importada.
    # Salida: ninguna; fija límites y handler activo. Efectos: solo inspección.
    # Errores: AssertionError. Dependencias: logger y RotatingFileHandler.
    # ------------------------------------------------------------
    async def test_logger_uses_one_rotating_file_handler_without_propagation(self):
        rotating_handlers = [
            handler for handler in logger.handlers if isinstance(handler, RotatingFileHandler)
        ]

        self.assertFalse(logger.propagate)
        self.assertEqual(len(rotating_handlers), 1)
        self.assertEqual(rotating_handlers[0].maxBytes, LOG_MAX_BYTES)
        self.assertEqual(rotating_handlers[0].backupCount, LOG_BACKUP_COUNT)
        self.assertEqual(Path(rotating_handlers[0].baseFilename).resolve(), Path(LOG_FILE).resolve())

        source = (ROOT / "core/app/logger.py").read_text(encoding="utf-8")
        self.assertEqual(source.count("file_handler = RotatingFileHandler("), 1)
        self.assertNotIn("os.path.getsize(LOG_FILE)", source)


if __name__ == "__main__":
    unittest.main()
