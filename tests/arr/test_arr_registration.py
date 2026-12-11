"""Registro Arr con transporte simulado: no accede a servidores ni secretos."""

import copy
import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from services.arr import manager


class RegistrationTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Distingue auth/endpoint/cuota y validación de URL interna o clave KITSUNARR.
    # Solo MockTransport; los cuerpos hostiles jamás se reflejan en diagnóstico.
    # ------------------------------------------------------------
    async def test_registration_diagnostic_codes(self):
        for status, expected in ((401,"auth"),(403,"auth"),(404,"protocol"),(429,"rate_limited"),(502,"unavailable")):
            # ------------------------------------------------------------
            # Simula rechazo de lectura inicial, sin efectuar mutación remota.
            # ------------------------------------------------------------
            def reject(request):
                return httpx.Response(status, text="SECRET_REMOTE")
            with patch.object(self, "respond", side_effect=reject):
                self.assertEqual((await self.register())["code"], expected)
        for field, expected in (("BaseUrl","internal_url_unreachable"),("fields.ApiPath","internal_url_unreachable"),("ApiKey","indexer_key"),("Name","indexer_rejected")):
            # ------------------------------------------------------------
            # La lista vacía permite alta, que falla con validación controlada.
            # ------------------------------------------------------------
            def validation(request):
                if request.method == "GET":
                    return httpx.Response(200, json=[])
                return httpx.Response(400, json=[{"propertyName":field,"errorMessage":"SECRET_REMOTE","attemptedValue":"SECRET_REMOTE"}])
            with patch.object(self, "respond", side_effect=validation):
                self.assertEqual((await self.register())["code"], expected)

    # ------------------------------------------------------------
    # Sustituye exclusivamente transporte de clientes por HTTP en memoria y
    # elimina espera de reconciliación. Registra cleanup de todos los patches.
    # Fixtures inventadas; ninguna credencial o persistencia real es accesible.
    # ------------------------------------------------------------
    async def asyncSetUp(self):
        self.rows, self.requests = [], []
        self.mode = "success"
        self.mask_secrets = False
        original = httpx.AsyncClient

        # Construye cliente HTTPX normal con transporte local; el manager posee
        # su cierre. Comprueba aislamiento de proxies/redirecciones del registro.
        def client(**kwargs):
            self.assertFalse(kwargs["trust_env"])
            self.assertFalse(kwargs["follow_redirects"])
            return original(**kwargs, transport=httpx.MockTransport(self.respond))

        for replacement in (patch.object(manager.httpx, "AsyncClient", side_effect=client),
                            patch.object(manager.asyncio, "sleep", new_callable=AsyncMock)):
            replacement.start()
            self.addCleanup(replacement.stop)

    # ------------------------------------------------------------
    # Simula lista/alta/actualización y errores antes/después de guardar. Devuelve
    # Response o lanza timeout; solo muta fixtures y cuenta peticiones en memoria.
    # Secretos fake en cuerpos de error comprueban que no se reflejan en salida.
    # ------------------------------------------------------------
    def respond(self, request):
        self.requests.append((request.method, request.url.path))
        self.assertEqual(request.headers["X-Api-Key"], "arr-test-key")
        if request.method == "GET":
            if self.mode == "read_failure":
                return httpx.Response(500, text="apiKey=SECRET_REMOTE")
            rows = copy.deepcopy(self.rows)
            if self.mask_secrets:
                for row in rows:
                    for field in row.get("fields", []):
                        if field["name"] == "apiKey":
                            field["value"] = "********"
            return httpx.Response(200, json=rows)
        payload = json.loads(request.content)
        if self.mode in ("success", "applied_timeout", "applied_500"):
            self.rows = [{**copy.deepcopy(payload), "id": payload.get("id", 7)}]
        if self.mode in ("timeout", "applied_timeout"):
            raise httpx.ReadTimeout("apiKey=SECRET_REMOTE", request=request)
        if self.mode in ("rejected", "applied_500"):
            return httpx.Response(400 if self.mode == "rejected" else 500, text="apiKey=SECRET_REMOTE")
        return httpx.Response(200, json={"id": 7})

    # ------------------------------------------------------------
    # Ejecuta registro real del manager con valores ficticios y comprueba salida
    # sin secretos. Devuelve dict para asserts; no toca DB ni crea red real.
    # ------------------------------------------------------------
    async def register(self, app="sonarr"):
        result = await manager.sync_indexer_to_arr(app, "http://arr.test/api/v3", "arr-test-key",
                                                   "http://kitsunarr.test:4080", "kitsunarr-test-key")
        for secret in ("SECRET_REMOTE", "arr-test-key", "kitsunarr-test-key"):
            self.assertNotIn(secret, json.dumps(result))
        return result

    # ------------------------------------------------------------
    # Comprueba alta y actualización con GET posterior; no duplica y preserva
    # campos ajenos del indexador al actualizar. Datos exclusivamente sintéticos.
    # ------------------------------------------------------------
    async def test_create_update_confirm_and_preserve_unmanaged_fields(self):
        self.assertTrue((await self.register())["success"])
        self.rows[0]["tags"] = [9]
        self.rows[0]["fields"].append({"name": "minimumSeeders", "value": 3})
        self.assertTrue((await self.register())["success"])
        self.assertEqual(len(self.rows), 1)
        self.assertEqual(self.rows[0]["tags"], [9])
        self.assertIn({"name": "minimumSeeders", "value": 3}, self.rows[0]["fields"])
        self.assertEqual([method for method, _ in self.requests], ["GET", "POST", "GET", "GET", "PUT", "GET"])

    # ------------------------------------------------------------
    # Reproduce falso positivo original: PUT falla y registro antiguo permanece.
    # Ni HTTP 400 ni timeout pueden declarar éxito por mera existencia.
    # ------------------------------------------------------------
    async def test_old_indexer_does_not_confirm_failed_update(self):
        await self.register()
        for mode in ("rejected", "timeout"):
            self.mode = mode
            self.rows[0]["fields"][0]["value"] = "http://old.test"
            self.assertFalse((await self.register())["success"])

    # ------------------------------------------------------------
    # Timeout/5xx después de commit remoto se reconcilian comparando campos.
    # Usa alta y actualización simuladas; nunca reenvía una segunda escritura.
    # ------------------------------------------------------------
    async def test_ambiguous_write_only_succeeds_with_matching_values(self):
        for mode in ("applied_timeout", "applied_500"):
            self.rows, self.requests, self.mode = [], [], mode
            self.assertTrue((await self.register())["success"])
            self.assertEqual(sum(method == "POST" for method, _ in self.requests), 1)
            self.assertTrue((await self.register())["success"])
            self.assertEqual(sum(method == "PUT" for method, _ in self.requests), 1)

    # ------------------------------------------------------------
    # Un 2xx sin persistir campos no es confirmación. Cambia exclusivamente clave
    # en origen simulado para exigir comparación de credencial, sin publicarla.
    # ------------------------------------------------------------
    async def test_success_status_without_correct_saved_key_is_failure(self):
        await self.register()
        self.rows[0]["fields"][2]["value"] = "old-key"
        self.mode = "ignored_write"
        self.assertFalse((await self.register())["success"])

    # ------------------------------------------------------------
    # Sonarr oculta apiKey al leer: 2xx más GET visible confirma alta/update.
    # Timeout/5xx con máscara quedan sin confirmar, incluso si hubo persistencia;
    # no inventa conocimiento del secreto ni reenvía la escritura automáticamente.
    # ------------------------------------------------------------
    async def test_masked_key_requires_write_acknowledgement(self):
        self.mask_secrets = True
        self.assertTrue((await self.register())["success"])
        self.assertTrue((await self.register())["success"])
        for mode in ("applied_timeout", "applied_500"):
            self.mode = mode
            self.assertFalse((await self.register())["success"])
        self.mode = "ignored_write"
        self.rows[0]["fields"][0]["value"] = "http://old.test"
        self.assertFalse((await self.register())["success"])

    # ------------------------------------------------------------
    # Fallo de lectura inicial no intenta reconciliar ni escribir, aunque pudiese
    # existir registro previo. El cuerpo remoto no aparece en error público.
    # ------------------------------------------------------------
    async def test_initial_read_failure_has_no_write_or_reconciliation(self):
        self.mode = "read_failure"
        self.assertFalse((await self.register())["success"])
        self.assertEqual(self.requests, [("GET", "/api/v3/indexer")])

    # ------------------------------------------------------------
    # Coincidencias múltiples o nombre ocupado por otro proveedor fallan cerrado
    # antes de POST/PUT. No se elimina ni se escoge arbitrariamente un registro.
    # ------------------------------------------------------------
    async def test_ambiguous_or_foreign_provider_is_not_overwritten(self):
        await self.register()
        self.rows.append({**copy.deepcopy(self.rows[0]), "id": 8})
        self.requests = []
        self.assertFalse((await self.register())["success"])
        self.assertEqual(len(self.requests), 1)
        self.rows = [{"id": 8, "name": "KITSUNARR", "implementation": "Other"}]
        self.requests = []
        self.assertFalse((await self.register())["success"])
        self.assertEqual(len(self.requests), 1)

    # ------------------------------------------------------------
    # Radarr mantiene categorías propias con confirmación por valores; tipo
    # desconocido/config URL peligrosa se rechaza antes de crear cliente/red.
    # ------------------------------------------------------------
    async def test_radarr_and_invalid_configuration(self):
        self.assertTrue((await self.register("radarr"))["success"])
        fields = {field["name"]: field["value"] for field in self.rows[0]["fields"]}
        self.assertEqual(fields["categories"], [2000, 2030, 2040, 2045])
        self.assertNotIn("animeCategories", fields)
        self.requests = []
        self.assertFalse((await self.register("unknown"))["success"])
        result = await manager.sync_indexer_to_arr("sonarr", "http://169.254.169.254", "key", "http://local", "key")
        self.assertFalse(result["success"])
        self.assertEqual(self.requests, [])

    # ------------------------------------------------------------
    # El comparador rechaza máscaras y valores falsos; admite categorías en
    # distinto orden. Función pura, sin exponer claves ni tocar transporte.
    # ------------------------------------------------------------
    async def test_confirmation_compares_fields_and_identity(self):
        await self.register()
        expected = copy.deepcopy(self.rows[0])
        self.rows[0]["fields"][3]["value"].reverse()
        self.assertTrue(manager._indexer_matches(self.rows[0], expected, 7))
        self.assertFalse(manager._indexer_matches(self.rows[0], expected, 8))
        for field, value in (("apiKey", "********"), ("apiPath", "/wrong"), ("animeStandardFormatSearch", True)):
            actual = copy.deepcopy(expected)
            next(row for row in actual["fields"] if row["name"] == field)["value"] = value
            self.assertFalse(manager._indexer_matches(actual, expected, 7))

    # ------------------------------------------------------------
    # Registro en vuelo rechaza una segunda orden sin cola; cancelación libera
    # slot y permite otra operación. Solo coroutines/Event locales, sin HTTP.
    # ------------------------------------------------------------
    async def test_concurrent_registration_and_cancellation_release_slot(self):
        started, release = asyncio.Event(), asyncio.Event()

        # ------------------------------------------------------------
        # Señala entrada y espera autorización del test; no retiene recursos DB.
        # ------------------------------------------------------------
        async def pending(*args):
            started.set()
            await release.wait()
            return {"success": True}

        with patch.object(manager, "_sync_indexer_to_arr", side_effect=pending):
            task = asyncio.create_task(self.register())
            try:
                await asyncio.wait_for(started.wait(), timeout=2)
                self.assertFalse((await self.register())["success"])
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                release.set()
        self.assertFalse(manager._sync_lock.locked())
        self.assertTrue((await self.register())["success"])

    # ------------------------------------------------------------
    # Deadline global agota una operación suspendida y libera el slot; no usa
    # sleeps reales, claves o servidor. El error público sigue siendo cerrado.
    # ------------------------------------------------------------
    async def test_deadline_releases_slot(self):
        # ------------------------------------------------------------
        # Suspensión hasta cancelación del deadline, sin I/O ni trabajo huérfano.
        # ------------------------------------------------------------
        async def blocked(*args):
            await asyncio.Event().wait()

        with patch.object(manager, "SYNC_DEADLINE", 0), patch.object(manager, "_sync_indexer_to_arr", side_effect=blocked):
            self.assertFalse((await self.register())["success"])
        self.assertFalse(manager._sync_lock.locked())
