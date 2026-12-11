import asyncio
import base64
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI

from api.ui import updates as updates_api
from services.updates import github_updates


MAIN_SHA = "a" * 40
DEVELOP_SHA = "b" * 40
LOCAL_SHA = "c" * 40


# ------------------------------------------------------------
# Fabrica la respuesta oficial mínima de una rama. Recibe rama, SHA, mensaje y
# URL opcional, devuelve un dict aislado sin I/O; permite que los tests cubran el
# parser real sin llamar a GitHub ni usar secretos.
# ------------------------------------------------------------
def build_branch_payload(branch: str, sha: str, message: str, url: str | None = None) -> dict:
    return {
        "name": branch,
        "commit": {
            "sha": sha,
            "html_url": url or f"https://github.com/Kaizy48/KITSUNARR/commit/{sha}",
            "commit": {
                "message": message,
                "committer": {"date": "2026-09-01T10:30:00Z"},
            },
        },
    }


# ------------------------------------------------------------
# Fabrica una release pública mínima. Recibe tag y cuerpo, devuelve un dict sin
# red/estado global que reproduce los campos consumidos por el checker.
# ------------------------------------------------------------
def build_release_payload(tag: str = "v0.6.0", body: str = "Cambios estables") -> dict:
    return {
        "tag_name": tag,
        "name": f"KITSUNARR {tag}",
        "body": body,
        "published_at": "2026-09-01T11:00:00Z",
        "html_url": f"https://github.com/Kaizy48/KITSUNARR/releases/tag/{tag}",
    }


# ------------------------------------------------------------
# Representa un VERSION ficticio con el formato base64 de la API de GitHub.
# Devuelve un diccionario para MockTransport, sin archivos ni red.
# ------------------------------------------------------------
def build_version_payload(version: str) -> dict:
    return {"encoding": "base64", "content": base64.b64encode(f"{version}\n".encode()).decode()}


# ------------------------------------------------------------
# Crea un AsyncClient aislado sobre MockTransport. Recibe handler síncrono y
# devuelve cliente que el test debe cerrar; no toca Internet y conserva base_url
# para que el servicio use exactamente sus paths relativos de producción.
# ------------------------------------------------------------
def build_mock_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=github_updates.GITHUB_API_BASE_URL,
        transport=httpx.MockTransport(handler),
    )


class GithubUpdateCheckerContractTests(unittest.IsolatedAsyncioTestCase):
    # ------------------------------------------------------------
    # Reinicia los cuatro slots O(1) antes de cada prueba. No recibe ni devuelve
    # datos, no hace red y evita que TTL/backoff de un caso contamine el siguiente.
    # ------------------------------------------------------------
    def setUp(self):
        github_updates._reset_update_cache_for_tests()

    # ------------------------------------------------------------
    # Verifica el flujo feliz main/develop/release, ausencia de Authorization,
    # comparación por VERSION y censura de un marcador sintético. El cliente
    # MockTransport se cierra al salir, con las cuatro llamadas simuladas.
    # ------------------------------------------------------------
    async def test_fetches_public_main_develop_release_and_builds_notices(self):
        calls = []

        # ------------------------------------------------------------
        # Responde por path con fixtures oficiales mínimas. Recibe Request,
        # devuelve Response y registra headers para confirmar que no existe token.
        # ------------------------------------------------------------
        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            if request.url.path.endswith("/branches/main"):
                return httpx.Response(
                    200,
                    json=build_branch_payload("main", MAIN_SHA, "feat: estable"),
                    headers={"ETag": '"main-v1"'},
                )
            if request.url.path.endswith("/branches/develop"):
                return httpx.Response(
                    200,
                    json=build_branch_payload(
                        "develop",
                        DEVELOP_SHA,
                        "# Experimental\n\n- apikey=marcador-de-prueba",
                    ),
                    headers={"ETag": '"develop-v1"'},
                )
            if request.url.path.endswith("/contents/VERSION"):
                version = {MAIN_SHA: "0.6.0", DEVELOP_SHA: "0.7.0"}[request.url.params["ref"]]
                return httpx.Response(200, json=build_version_payload(version))
            return httpx.Response(
                200,
                json=build_release_payload(),
                headers={"ETag": '"release-v1"'},
            )

        identity = {
            "version": "0.5.0",
            "sha": LOCAL_SHA,
            "short_sha": LOCAL_SHA[:8],
            "channel": "main",
        }
        async with build_mock_client(handler) as client:
            with patch.object(github_updates, "get_build_identity", return_value=identity):
                result = await github_updates.get_update_status(client)

        self.assertEqual(result["cache_status"], "fresh")
        self.assertTrue(result["main"]["available"])
        self.assertEqual(result["main"]["source"], "release")
        self.assertEqual(result["main"]["tag"], "v0.6.0")
        self.assertEqual(result["main"]["display_url"], "https://github.com/Kaizy48/KITSUNARR/releases/tag/v0.6.0")
        self.assertEqual(result["main"]["display_format"], "plain")
        self.assertFalse(result["main"]["display_truncated"])
        self.assertFalse(result["develop"]["available"])
        self.assertEqual(result["develop"]["identity"], DEVELOP_SHA)
        self.assertEqual(result["develop"]["display_format"], "markdown")
        self.assertIn("# Experimental\n\n- apikey=***", result["develop"]["message"])
        self.assertNotIn("marcador-de-prueba", result["develop"]["message"])
        self.assertEqual(len(calls), 4)
        self.assertTrue(all("authorization" not in request.headers for request in calls))

    # ------------------------------------------------------------
    # Comprueba que release y commit conservan estructura Markdown y comunican
    # truncado sin interpretar HTML. No hace red ni muta caché; usa los parsers
    # puros con límites de producción y secretos sintéticos.
    # ------------------------------------------------------------
    def test_release_and_commit_preserve_bounded_markdown_contract(self):
        release = github_updates._parse_release(
            build_release_payload(
                body="# Novedades\n\n- **Seguro**\n- token=oculto\n\n<script>alert(1)</script>"
            )
        )
        branch = github_updates._parse_branch(
            build_branch_payload(
                "develop",
                DEVELOP_SHA,
                "## Desarrollo\n\n1. Cambio\n2. Otro cambio",
            ),
            "develop",
        )

        self.assertEqual(release["message_format"], "markdown")
        self.assertIn("# Novedades\n\n- **Seguro**", release["message"])
        self.assertIn("token=***", release["message"])
        self.assertIn("<script>alert(1)</script>", release["message"])
        self.assertFalse(release["message_truncated"])
        self.assertEqual(branch["message_format"], "markdown")
        self.assertIn("## Desarrollo\n\n1. Cambio", branch["message"])

        text, truncated = github_updates._sanitize_remote_markdown(
            "# Extenso\n" + ("x" * 1000),
            max_chars=128,
        )
        self.assertEqual(len(text), 128)
        self.assertTrue(text.endswith("…"))
        self.assertTrue(truncated)

    # ------------------------------------------------------------
    # Comprueba que un commit main posterior sin release nueva no reutiliza el
    # tag ni el texto de una release antigua. No hace red; construye el snapshot
    # puro bajo identidad main y comprueba el enlace al listado de releases.
    # ------------------------------------------------------------
    def test_main_version_links_to_releases_until_notes_exist(self):
        main_branch = github_updates._parse_branch(
            build_branch_payload("main", MAIN_SHA, "feat: cambio todavía sin tag"),
            "main",
        )
        develop_branch = github_updates._parse_branch(
            build_branch_payload("develop", DEVELOP_SHA, "feat: develop"),
            "develop",
        )
        main_branch["version"] = "0.6.1"
        release = github_updates._parse_release(build_release_payload(tag="v0.5.0"))
        identity = {
            "version": "0.5.0",
            "sha": LOCAL_SHA,
            "short_sha": LOCAL_SHA[:8],
            "channel": "main",
        }
        with patch.object(github_updates, "get_build_identity", return_value=identity):
            result = github_updates._build_update_snapshot(
                main_branch,
                develop_branch,
                release,
            )

        self.assertTrue(result["main"]["available"])
        self.assertEqual(result["main"]["source"], "branch")
        self.assertEqual(result["main"]["identity"], "v0.6.1")
        self.assertEqual(result["main"]["tag"], "")
        self.assertEqual(result["main"]["display_url"], "https://github.com/Kaizy48/KITSUNARR/releases")

    # ------------------------------------------------------------
    # Ambas ramas con igual VERSION y commits distintos quedan sin avisos. Usa
    # un snapshot puro, sin red, para probar que la cifra prevalece sobre el SHA.
    # ------------------------------------------------------------
    def test_matching_versions_do_not_report_updates_for_different_commits(self):
        main_branch = github_updates._parse_branch(
            build_branch_payload("main", MAIN_SHA, "main ya instalada"),
            "main",
        )
        develop_branch = github_updates._parse_branch(
            build_branch_payload("develop", DEVELOP_SHA, "develop ya instalada"),
            "develop",
        )
        main_branch["version"] = develop_branch["version"] = "0.5.0"
        release = github_updates._parse_release(build_release_payload(tag="v0.5.0"))
        identity = {
            "version": "0.5.0",
            "sha": LOCAL_SHA,
            "short_sha": LOCAL_SHA[:8],
            "channel": "main",
        }
        with patch.object(github_updates, "get_build_identity", return_value=identity):
            result = github_updates._build_update_snapshot(
                main_branch,
                develop_branch,
                release,
            )

        self.assertFalse(result["main"]["available"])
        self.assertFalse(result["develop"]["available"])
        self.assertFalse(result["develop"]["comparison_available"])

    # Compara builds develop con el mismo VERSION y varios SHA. El snapshot
    # puro usa identidad simulada y debe ocultar avisos tras instalar el commit.
    def test_develop_updates_follow_build_sha(self):
        main = {"version": "0.6.1", "sha": MAIN_SHA}
        develop = {"sha": DEVELOP_SHA, "message": "Corrección del tracker"}
        for installed, available in ((LOCAL_SHA, True), (DEVELOP_SHA, False), ("", False)):
            with self.subTest(installed=installed):
                identity = {"version": "0.6.0", "sha": installed, "channel": "develop"}
                with patch.object(github_updates, "get_build_identity", return_value=identity):
                    result = github_updates._build_update_snapshot(main, develop, None)
                self.assertFalse(result["main"]["available"])
                self.assertEqual(result["develop"]["available"], available)
                self.assertEqual(result["develop"]["identity"], DEVELOP_SHA)
                self.assertEqual(result["develop"]["display_message"], develop["message"])

    # ------------------------------------------------------------
    # Simula una ejecución local/source que no incorpora SHA. Recibe ramas más
    # recientes pero una release de igual versión y devuelve un snapshot sin
    # falsos positivos; no hace red ni toca environment real. La comparación
    # develop debe declararse indisponible hasta disponer de identidad de build.
    # ------------------------------------------------------------
    def test_source_build_without_sha_does_not_report_branch_updates(self):
        main_branch = github_updates._parse_branch(
            build_branch_payload("main", MAIN_SHA, "main remota"),
            "main",
        )
        develop_branch = github_updates._parse_branch(
            build_branch_payload("develop", DEVELOP_SHA, "develop remota"),
            "develop",
        )
        release = github_updates._parse_release(build_release_payload(tag="v0.5.0"))
        identity = {
            "version": "0.5.0",
            "sha": "",
            "short_sha": "",
            "channel": "source",
        }
        with patch.object(github_updates, "get_build_identity", return_value=identity):
            result = github_updates._build_update_snapshot(
                main_branch,
                develop_branch,
                release,
            )

        self.assertFalse(result["main"]["available"])
        self.assertFalse(result["develop"]["available"])
        self.assertFalse(result["develop"]["comparison_available"])

    # ------------------------------------------------------------
    # Comprueba con GitHub simulado que un build desde fuente detecta cambios
    # de VERSION en main e ignora la numeración experimental,
    # aunque la release publicada sea anterior al VERSION de main.
    # ------------------------------------------------------------
    async def test_source_compares_only_main_version(self):
        identity = {"version": "0.6.0", "sha": "", "short_sha": "", "channel": "source"}
        for main_version, develop_version, available in (
            ("0.7.0", "0.6.0", (True, False)),
            ("0.6.0", "0.7.0", (False, False)),
            ("0.6.0", "0.5.1", (False, False)),
        ):
            with self.subTest(main=main_version, develop=develop_version):
                github_updates._reset_update_cache_for_tests()

                # El stub ofrece VERSION en ambas ramas y una release anterior. Cada caso
                # entrega solo objetos ficticios mediante el transporte inyectado.
                def handler(request):
                    if request.url.path.endswith("/branches/main"):
                        return httpx.Response(200, json=build_branch_payload("main", MAIN_SHA, "Notas de main"))
                    if request.url.path.endswith("/branches/develop"):
                        return httpx.Response(200, json=build_branch_payload("develop", DEVELOP_SHA, "Notas de develop"))
                    if request.url.path.endswith("/contents/VERSION"):
                        versions = {MAIN_SHA: main_version, DEVELOP_SHA: develop_version}
                        return httpx.Response(200, json=build_version_payload(versions[request.url.params["ref"]]))
                    return httpx.Response(200, json=build_release_payload("v0.5.1"))

                async with build_mock_client(handler) as client:
                    with patch.object(github_updates, "get_build_identity", return_value=identity):
                        result = await github_updates.get_update_status(client)
                self.assertEqual((result["main"]["available"], result["develop"]["available"]), available)
                self.assertEqual((result["main"]["version"], result["develop"]["version"]), (main_version, ""))
                self.assertEqual(result["main"]["source"], "branch")
                self.assertEqual(result["main"]["display_format"], "plain")
                self.assertEqual(result["develop"]["display_message"], "Notas de develop")

    # ------------------------------------------------------------
    # VERSION ausente se representa con una cadena vacía. Respuestas incompatibles se
    # clasifican como fallo de protocolo en vez de fabricar una versión remota.
    # ------------------------------------------------------------
    def test_branch_version_file_is_bounded_and_requires_semver(self):
        self.assertEqual(github_updates._parse_version_file(None), "")
        self.assertEqual(github_updates._parse_version_file(build_version_payload("0.6.0")), "0.6.0")
        for payload in (build_version_payload("fecha"), build_version_payload("0.6.0\n0.7.0"),
                        {"encoding": "base64", "content": "!"}, {"encoding": "base64", "content": "x" * 257}):
            with self.subTest(payload=payload):
                with self.assertRaisesRegex(github_updates.GitHubUpdateFetchError, "invalid_version_file"):
                    github_updates._parse_version_file(payload)

    # ------------------------------------------------------------
    # Demuestra que entradas concurrentes de varias páginas comparten un único
    # refresh bajo Lock. No recibe datos externos; seis callers deben producir
    # solo cuatro requests, una por endpoint, y todos reciben snapshot fresh.
    # ------------------------------------------------------------
    async def test_concurrent_callers_share_one_bounded_refresh(self):
        call_count = 0

        # ------------------------------------------------------------
        # Cuenta llamadas y entrega ramas/release válidas. Recibe Request y devuelve
        # Response inmediata; no muta nada salvo el contador local de la prueba.
        # ------------------------------------------------------------
        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            if request.url.path.endswith("/branches/main"):
                return httpx.Response(200, json=build_branch_payload("main", MAIN_SHA, "main"))
            if request.url.path.endswith("/branches/develop"):
                return httpx.Response(200, json=build_branch_payload("develop", DEVELOP_SHA, "develop"))
            if request.url.path.endswith("/contents/VERSION"):
                return httpx.Response(404)
            return httpx.Response(200, json=build_release_payload())

        async with build_mock_client(handler) as client:
            results = await asyncio.gather(
                *[github_updates.get_update_status(client) for _index in range(6)]
            )

        self.assertEqual(call_count, 4)
        self.assertTrue(all(item["cache_status"] == "fresh" for item in results))

    # ------------------------------------------------------------
    # Comprueba conditional GET por ETag después de expirar TTL. El segundo ciclo
    # devuelve 304 para los cuatro endpoints y debe reconstruir el mismo payload
    # sin aumentar el estado más allá de cuatro slots.
    # ------------------------------------------------------------
    async def test_conditional_get_reuses_four_cached_endpoint_payloads(self):
        call_count = 0

        # ------------------------------------------------------------
        # Devuelve 200+ETag primero y 304 cuando recibe If-None-Match. Recibe
        # Request, devuelve Response y valida cada clave según el path solicitado.
        # ------------------------------------------------------------
        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            if request.url.path.endswith("/branches/main"):
                key = "main"
                payload = build_branch_payload("main", MAIN_SHA, "main estable")
            elif request.url.path.endswith("/branches/develop"):
                key = "develop"
                payload = build_branch_payload("develop", DEVELOP_SHA, "develop nuevo")
            elif request.url.path.endswith("/contents/VERSION"):
                key = request.url.params["ref"]
                payload = build_version_payload("0.6.0" if key == MAIN_SHA else "0.7.0")
            else:
                key = "release"
                payload = build_release_payload()
            etag = f'"{key}-v1"'
            if request.headers.get("if-none-match") == etag:
                return httpx.Response(304)
            return httpx.Response(200, json=payload, headers={"ETag": etag})

        async with build_mock_client(handler) as client:
            first = await github_updates.get_update_status(client)
            github_updates._update_cache_state.fresh_until = 0.0
            second = await github_updates.get_update_status(client)

        self.assertEqual(call_count, 8)
        self.assertEqual(first["main"]["sha"], second["main"]["sha"])
        self.assertEqual(second["cache_status"], "fresh")
        self.assertEqual(len(github_updates._update_cache_state.endpoint_payloads), 4)

    # ------------------------------------------------------------
    # Verifica stale-if-error y que el backoff evita una segunda ráfaga. Primero
    # llena caché, después simula 503; el siguiente caller reutiliza stale sin
    # efectuar red y conserva los datos remotos anteriores.
    # ------------------------------------------------------------
    async def test_failure_serves_stale_and_backoff_prevents_repoll(self):
        # ------------------------------------------------------------
        # Entrega el snapshot inicial válido. Recibe Request y devuelve Response
        # por endpoint sin efectos externos.
        # ------------------------------------------------------------
        def success_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/branches/main"):
                return httpx.Response(200, json=build_branch_payload("main", MAIN_SHA, "main"))
            if request.url.path.endswith("/branches/develop"):
                return httpx.Response(200, json=build_branch_payload("develop", DEVELOP_SHA, "develop"))
            if request.url.path.endswith("/contents/VERSION"):
                return httpx.Response(404)
            return httpx.Response(200, json=build_release_payload())

        failure_calls = 0

        # ------------------------------------------------------------
        # Simula una caída GitHub. Recibe Request, incrementa contador y devuelve
        # 503 sin body sensible; el servicio debe abortar la secuencia en main.
        # ------------------------------------------------------------
        def failure_handler(request: httpx.Request) -> httpx.Response:
            nonlocal failure_calls
            failure_calls += 1
            return httpx.Response(503, json={"message": "down"})

        async with build_mock_client(success_handler) as success_client:
            await github_updates.get_update_status(success_client)
        github_updates._update_cache_state.fresh_until = 0.0
        async with build_mock_client(failure_handler) as failure_client:
            stale = await github_updates.get_update_status(failure_client)
            backoff = await github_updates.get_update_status(failure_client)

        self.assertEqual(stale["cache_status"], "stale")
        self.assertEqual(backoff["cache_status"], "stale")
        self.assertEqual(stale["main"]["sha"], MAIN_SHA)
        self.assertEqual(failure_calls, 1)

    # ------------------------------------------------------------
    # Comprueba un 429 inicial con Retry-After. Sin caché debe responder contrato
    # unavailable genérico y la segunda llamada inmediata no vuelve a tocar red.
    # ------------------------------------------------------------
    async def test_rate_limit_without_cache_returns_safe_unavailable_contract(self):
        call_count = 0

        # ------------------------------------------------------------
        # Devuelve rate limit con espera explícita. Recibe Request, devuelve 429 y
        # no incluye credenciales; solo el contador local cambia.
        # ------------------------------------------------------------
        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            return httpx.Response(429, headers={"Retry-After": "120"})

        async with build_mock_client(handler) as client:
            first = await github_updates.get_update_status(client)
            second = await github_updates.get_update_status(client)

        self.assertFalse(first["success"])
        self.assertEqual(first["cache_status"], "unavailable")
        self.assertFalse(second["main"]["available"])
        self.assertEqual(call_count, 1)
        self.assertGreater(github_updates._update_cache_state.retry_after, 0)

    # ------------------------------------------------------------
    # Asegura que una URL ajena de commit se elimina aunque el resto de la rama
    # sea válido. No hace red; llama directamente al parser que protege el DTO.
    # ------------------------------------------------------------
    def test_remote_links_are_confined_to_repository(self):
        payload = build_branch_payload(
            "develop",
            DEVELOP_SHA,
            "cambio seguro",
            url="https://evil.example/Kaizy48/KITSUNARR/commit/test",
        )
        parsed = github_updates._parse_branch(payload, "develop")
        self.assertIsNone(parsed["url"])
        self.assertIsNone(
            github_updates._safe_github_html_url(
                "https://github.com:puerto/Kaizy48/KITSUNARR/commit/test"
            )
        )

    # ------------------------------------------------------------
    # Rechaza una respuesta cuyo tamaño declarado supera el máximo antes de
    # parsearla o retenerla. No usa red real; MockTransport devuelve JSON mínimo
    # con Content-Length sintético y el servicio produce unavailable con backoff.
    # ------------------------------------------------------------
    async def test_oversized_github_payload_is_not_cached(self):
        call_count = 0

        # ------------------------------------------------------------
        # Simula el primer endpoint con longitud excesiva. Recibe Request,
        # devuelve Response local y solo incrementa el contador de la prueba.
        # ------------------------------------------------------------
        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            return httpx.Response(
                200,
                content=b"{}",
                headers={
                    "Content-Type": "application/json",
                    "Content-Length": str(github_updates.UPDATE_RESPONSE_MAX_BYTES + 1),
                },
            )

        async with build_mock_client(handler) as client:
            result = await github_updates.get_update_status(client)

        self.assertFalse(result["success"])
        self.assertEqual(result["cache_status"], "unavailable")
        self.assertEqual(call_count, 1)
        self.assertEqual(github_updates._update_cache_state.endpoint_payloads, {})

    # ------------------------------------------------------------
    # Rechaza también un stream chunked que no anuncia Content-Length. No recibe
    # datos externos ni conserva el cuerpo; MockTransport entrega un byte por
    # encima del máximo y el lector incremental debe abortar/cerrar la respuesta,
    # dejar la caché vacía y activar el contrato unavailable. Depende del límite
    # real de _request_github_json, no solo de la validación de cabeceras.
    # ------------------------------------------------------------
    async def test_oversized_chunked_github_payload_is_stopped_while_streaming(self):
        call_count = 0

        # ------------------------------------------------------------
        # Simula un servidor sin longitud declarada. Recibe Request, devuelve un
        # cuerpo chunked local sobredimensionado y solo incrementa el contador;
        # no abre red ni introduce datos sensibles.
        # ------------------------------------------------------------
        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            return httpx.Response(
                200,
                content=b"x" * (github_updates.UPDATE_RESPONSE_MAX_BYTES + 1),
                headers={"Transfer-Encoding": "chunked"},
            )

        async with build_mock_client(handler) as client:
            result = await github_updates.get_update_status(client)

        self.assertFalse(result["success"])
        self.assertEqual(result["reason"], "payload_too_large")
        self.assertEqual(call_count, 1)
        self.assertEqual(github_updates._update_cache_state.endpoint_payloads, {})

    # ------------------------------------------------------------
    # Recorre el endpoint real mediante ASGITransport. Recibe un snapshot seguro
    # mockeado, devuelve HTTP 200 con el mismo contrato JSON y cabeceras no-store;
    # no abre sockets ni consulta GitHub. Depende de FastAPI, router updates y
    # AsyncMock, y falla si la ruta o su política de caché dejan de estar activas.
    # ------------------------------------------------------------
    async def test_update_endpoint_returns_no_store_snapshot_contract(self):
        payload = {
            "success": True,
            "cache_status": "fresh",
            "checked_at": "2026-09-02T10:30:00+00:00",
            "current": {
                "version": "0.5.0",
                "sha": LOCAL_SHA,
                "short_sha": LOCAL_SHA[:8],
                "channel": "main",
            },
            "main": {"available": False, "identity": LOCAL_SHA},
            "develop": {
                "available": False,
                "comparison_available": True,
                "identity": LOCAL_SHA,
            },
        }
        app = FastAPI()
        app.include_router(updates_api.router)
        transport = httpx.ASGITransport(app=app)
        with patch.object(
            updates_api,
            "get_update_status",
            new=AsyncMock(return_value=payload),
        ) as checker:
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                response = await client.get("/api/ui/updates")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), payload)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        checker.assert_awaited_once_with()


if __name__ == "__main__":
    unittest.main()
