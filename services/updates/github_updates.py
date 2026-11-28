import asyncio
import base64
import copy
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Mapping
from urllib.parse import urlsplit

import httpx

from core.app.logger import logger, sanitize_log_text, sanitize_multiline_text
from core.app.version import get_build_identity


GITHUB_API_BASE_URL = "https://api.github.com"
GITHUB_REPOSITORY = "Kaizy48/KITSUNARR"
UPDATE_CACHE_TTL_SECONDS = 30 * 60
UPDATE_STALE_TTL_SECONDS = 24 * 60 * 60
UPDATE_BACKOFF_BASE_SECONDS = 60
UPDATE_BACKOFF_MAX_SECONDS = 60 * 60
UPDATE_RATE_LIMIT_MAX_SECONDS = 24 * 60 * 60
UPDATE_MESSAGE_MAX_CHARS = 1800
UPDATE_MARKDOWN_MAX_CHARS = 16000
UPDATE_RESPONSE_MAX_BYTES = 512 * 1024
UPDATE_RESPONSE_CHUNK_BYTES = 64 * 1024
UPDATE_HTTP_TIMEOUT = httpx.Timeout(8.0, connect=4.0)

_GITHUB_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "KITSUNARR-update-checker",
    "Accept-Encoding": "identity",
}
_SHA_RE = re.compile(r"^[0-9a-fA-F]{40,64}$")
_SEMVER_RE = re.compile(
    r"^v?(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"
    r"(?:[-+][0-9A-Za-z.-]+)?$"
)


@dataclass
class _UpdateCacheState:
    payload: dict | None = None
    fresh_until: float = 0.0
    stale_until: float = 0.0
    retry_after: float = 0.0
    failure_count: int = 0
    endpoint_payloads: dict[str, dict | None] = field(default_factory=dict)
    etags: dict[str, str] = field(default_factory=dict)


class GitHubUpdateFetchError(RuntimeError):
    # ------------------------------------------------------------
    # Representa un fallo remoto ya clasificado. Recibe un motivo seguro y una
    # espera mínima, conserva ambos para el backoff y no incorpora URL, body ni
    # headers en el mensaje. No hace I/O; lo consumen get_update_status y tests.
    # ------------------------------------------------------------
    def __init__(self, reason: str, retry_after_seconds: float = 0.0):
        super().__init__(reason)
        self.reason = str(reason or "unknown")[:80]
        self.retry_after_seconds = max(float(retry_after_seconds or 0.0), 0.0)


_update_cache_state = _UpdateCacheState()
_update_cache_lock = asyncio.Lock()


# ------------------------------------------------------------
# Sanea texto procedente de GitHub para mostrarlo en WebUI. Recibe cualquier
# valor y límite, devuelve una sola cadena sin controles ni secretos habituales,
# acotada por el sanitizador central; no hace I/O ni interpreta Markdown/HTML.
# Depende de sanitize_log_text y los callers deben insertarla con textContent.
# ------------------------------------------------------------
def _sanitize_remote_text(value, max_chars: int = UPDATE_MESSAGE_MAX_CHARS) -> str:
    return sanitize_log_text(value, max_chars=max_chars)


# ------------------------------------------------------------
# Sanea Markdown procedente de GitHub sin aplanar su estructura. Recibe valor y
# límite, devuelve texto seguro más indicador de truncado; no interpreta HTML ni
# hace I/O. Depende del saneador multilinea central y se usa solo para cuerpos de
# release/mensajes de commit que el modal renderizará después con allowlist.
# ------------------------------------------------------------
def _sanitize_remote_markdown(
    value,
    max_chars: int = UPDATE_MARKDOWN_MAX_CHARS,
) -> tuple[str, bool]:
    raw_text = str(value if value is not None else "")
    safe_limit = max(128, min(int(max_chars or UPDATE_MARKDOWN_MAX_CHARS), 16000))
    return (
        sanitize_multiline_text(raw_text, max_chars=safe_limit),
        len(raw_text) > safe_limit,
    )


# ------------------------------------------------------------
# Valida un enlace navegable devuelto por GitHub. Recibe cualquier valor y
# devuelve HTTPS de github.com dentro del repositorio KITSUNARR o None; no hace
# red, rechaza credenciales, puertos, fragments y otros hosts. Lo usan los
# parsers de rama/release antes de exponer una URL a la WebUI.
# ------------------------------------------------------------
def _safe_github_html_url(value) -> str | None:
    raw_url = str(value or "").strip()
    try:
        parsed = urlsplit(raw_url)
        if (
            parsed.scheme.lower() != "https"
            or (parsed.hostname or "").lower() != "github.com"
            or parsed.username
            or parsed.password
            or parsed.port is not None
            or parsed.fragment
        ):
            return None
    except ValueError:
        return None
    expected_prefix = f"/{GITHUB_REPOSITORY}/".casefold()
    if not parsed.path.casefold().startswith(expected_prefix):
        return None
    return raw_url


# ------------------------------------------------------------
# Interpreta una versión semántica básica. Recibe tag/string y devuelve la terna
# mayor-menor-parche o None; no hace I/O, ignora sufijos válidos y rechaza texto
# que no sea una versión completa. Es la base de la comparación estable main.
# ------------------------------------------------------------
def _parse_semver(value) -> tuple[int, int, int] | None:
    match = _SEMVER_RE.fullmatch(str(value or "").strip())
    if not match:
        return None
    return (
        int(match.group("major")),
        int(match.group("minor")),
        int(match.group("patch")),
    )


# ------------------------------------------------------------
# Compara una versión remota con la instalada. Recibe dos strings y devuelve
# True solo si ambas son semver válidas y candidate es superior; no modifica
# estado ni lanza por tags inválidos. Depende exclusivamente de _parse_semver.
# ------------------------------------------------------------
def _is_version_greater(candidate, current) -> bool:
    candidate_version = _parse_semver(candidate)
    current_version = _parse_semver(current)
    return bool(
        candidate_version
        and current_version
        and candidate_version > current_version
    )


# ------------------------------------------------------------
# Calcula el siguiente backoff a partir de headers GitHub. Recibe headers,
# número de fallos y epoch UTC opcional; devuelve segundos acotados respetando
# Retry-After o X-RateLimit-Reset y, si faltan, usa exponencial 60..3600 s. No
# duerme ni muta estado; fechas inválidas caen al backoff exponencial.
# ------------------------------------------------------------
def _retry_delay_from_headers(
    headers: Mapping[str, str],
    failure_count: int,
    now_epoch: float | None = None,
) -> float:
    current_epoch = time.time() if now_epoch is None else float(now_epoch)
    retry_after_value = str(headers.get("retry-after", "")).strip()
    if retry_after_value:
        try:
            retry_after_seconds = float(retry_after_value)
        except ValueError:
            try:
                retry_date = parsedate_to_datetime(retry_after_value)
                if retry_date.tzinfo is None:
                    retry_date = retry_date.replace(tzinfo=timezone.utc)
                retry_after_seconds = retry_date.timestamp() - current_epoch
            except (TypeError, ValueError, OverflowError):
                retry_after_seconds = 0.0
        if retry_after_seconds > 0:
            return min(retry_after_seconds, UPDATE_RATE_LIMIT_MAX_SECONDS)

    remaining = str(headers.get("x-ratelimit-remaining", "")).strip()
    reset_value = str(headers.get("x-ratelimit-reset", "")).strip()
    if remaining == "0" and reset_value:
        try:
            reset_delay = float(reset_value) - current_epoch
        except ValueError:
            reset_delay = 0.0
        if reset_delay > 0:
            return min(reset_delay, UPDATE_RATE_LIMIT_MAX_SECONDS)

    exponent = max(0, min(int(failure_count), 10))
    return min(
        UPDATE_BACKOFF_BASE_SECONDS * (2 ** exponent),
        UPDATE_BACKOFF_MAX_SECONDS,
    )


# ------------------------------------------------------------
# Consulta un endpoint GitHub fijo con conditional GET. Recibe cliente, clave de
# uno de los cinco slots, path y si 404 significa ausencia; devuelve JSON dict o
# None, actualiza únicamente ETag/payload acotados y puede lanzar un fallo seguro
# con backoff. Hace I/O por streaming en bloques de 64 KiB, limita el cuerpo a
# 512 KiB antes de retenerlo, nunca usa token ni refleja body/URL en errores y
# depende de la caché global protegida por el lock caller.
# ------------------------------------------------------------
async def _request_github_json(
    client: httpx.AsyncClient,
    endpoint_key: str,
    endpoint_path: str,
    *,
    allow_not_found: bool = False,
) -> dict | None:
    headers = dict(_GITHUB_HEADERS)
    cached_etag = _update_cache_state.etags.get(endpoint_key)
    if cached_etag:
        headers["If-None-Match"] = cached_etag

    try:
        async with client.stream("GET", endpoint_path, headers=headers) as response:
            if response.status_code == 304:
                if endpoint_key not in _update_cache_state.endpoint_payloads:
                    raise GitHubUpdateFetchError("conditional_without_cache")
                return _update_cache_state.endpoint_payloads[endpoint_key]

            if response.status_code == 404 and allow_not_found:
                _update_cache_state.endpoint_payloads[endpoint_key] = None
                _update_cache_state.etags.pop(endpoint_key, None)
                return None

            if response.status_code in (403, 429):
                retry_delay = _retry_delay_from_headers(
                    response.headers,
                    _update_cache_state.failure_count,
                )
                raise GitHubUpdateFetchError(
                    f"rate_limited_{response.status_code}",
                    retry_after_seconds=retry_delay,
                )

            if response.status_code != 200:
                raise GitHubUpdateFetchError(f"http_{response.status_code}")

            declared_length = str(response.headers.get("content-length", "")).strip()
            if declared_length:
                try:
                    if int(declared_length) > UPDATE_RESPONSE_MAX_BYTES:
                        raise GitHubUpdateFetchError("payload_too_large")
                except ValueError as error:
                    raise GitHubUpdateFetchError("invalid_content_length") from error

            body = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=UPDATE_RESPONSE_CHUNK_BYTES):
                if len(body) + len(chunk) > UPDATE_RESPONSE_MAX_BYTES:
                    raise GitHubUpdateFetchError("payload_too_large")
                body.extend(chunk)
    except GitHubUpdateFetchError:
        raise
    except httpx.HTTPError as error:
        raise GitHubUpdateFetchError("transport") from error

    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, ValueError) as error:
        raise GitHubUpdateFetchError("invalid_json") from error
    if not isinstance(payload, dict):
        raise GitHubUpdateFetchError("invalid_payload")

    etag = str(response.headers.get("etag", "")).strip()
    if etag and len(etag) <= 256:
        _update_cache_state.etags[endpoint_key] = etag
    else:
        _update_cache_state.etags.pop(endpoint_key, None)
    _update_cache_state.endpoint_payloads[endpoint_key] = payload
    return payload


# ------------------------------------------------------------
# Normaliza la respuesta oficial Get a branch. Recibe payload y nombre esperado,
# devuelve solo SHA, textos, fecha y URL seguros o lanza invalid_payload; no hace
# I/O ni conserva autores/emails. Depende del esquema GitHub documentado, del
# sanitizador y de la validación estricta de enlaces del repositorio.
# ------------------------------------------------------------
def _parse_branch(payload: dict | None, expected_branch: str) -> dict:
    if not isinstance(payload, dict):
        raise GitHubUpdateFetchError("invalid_branch_payload")
    commit = payload.get("commit")
    commit_details = commit.get("commit") if isinstance(commit, dict) else None
    sha = str(commit.get("sha", "")).strip().lower() if isinstance(commit, dict) else ""
    if not _SHA_RE.fullmatch(sha) or not isinstance(commit_details, dict):
        raise GitHubUpdateFetchError("invalid_branch_payload")

    raw_message = str(commit_details.get("message") or "")
    safe_message, message_truncated = _sanitize_remote_markdown(raw_message)
    first_line = raw_message.splitlines()[0] if raw_message.splitlines() else ""
    committer = commit_details.get("committer")
    author = commit_details.get("author")
    committed_at = ""
    if isinstance(committer, dict):
        committed_at = _sanitize_remote_text(committer.get("date"), max_chars=128)
    if not committed_at and isinstance(author, dict):
        committed_at = _sanitize_remote_text(author.get("date"), max_chars=128)

    return {
        "branch": expected_branch,
        "sha": sha,
        "short_sha": sha[:8],
        "title": _sanitize_remote_text(first_line, max_chars=240) or "Commit sin título",
        "message": safe_message,
        "message_format": "markdown",
        "message_truncated": message_truncated,
        "committed_at": committed_at,
        "url": _safe_github_html_url(commit.get("html_url")),
    }


# ------------------------------------------------------------
# Lee el contenido base64 de VERSION según la API de contenidos de GitHub.
# Devuelve X.Y.Z o vacío si aún no existe en ese commit. Rechaza respuestas
# malformadas o grandes antes de comparar. No consulta red ni muta caché.
# ------------------------------------------------------------
def _parse_version_file(payload: dict | None) -> str:
    if payload is None:
        return ""
    encoded = payload.get("content")
    if payload.get("encoding") != "base64" or not isinstance(encoded, str) or len(encoded) > 256:
        raise GitHubUpdateFetchError("invalid_version_file")
    try:
        version = base64.b64decode("".join(encoded.split()), validate=True).decode("ascii").strip()
    except ValueError as error:
        raise GitHubUpdateFetchError("invalid_version_file") from error
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise GitHubUpdateFetchError("invalid_version_file")
    return version


# ------------------------------------------------------------
# Normaliza la última release publicada. Recibe dict o None por 404 y devuelve
# tag/nombre/cuerpo/fecha/URL seguros o None; no hace I/O, conserva Markdown sin
# interpretarlo y rechaza tags no semánticos. Depende de los saneadores, de
# _parse_semver y del validador GitHub.
# ------------------------------------------------------------
def _parse_release(payload: dict | None) -> dict | None:
    if payload is None:
        return None
    if not isinstance(payload, dict):
        raise GitHubUpdateFetchError("invalid_release_payload")
    tag = _sanitize_remote_text(payload.get("tag_name"), max_chars=128)
    if not _parse_semver(tag):
        raise GitHubUpdateFetchError("invalid_release_tag")
    safe_message, message_truncated = _sanitize_remote_markdown(payload.get("body"))
    return {
        "tag": tag,
        "name": _sanitize_remote_text(payload.get("name"), max_chars=240) or tag,
        "message": safe_message,
        "message_format": "markdown",
        "message_truncated": message_truncated,
        "published_at": _sanitize_remote_text(payload.get("published_at"), max_chars=128),
        "url": _safe_github_html_url(payload.get("html_url")),
    }


# ------------------------------------------------------------
# Construye el contrato local main/develop. Recibe ramas y release ya validadas,
# devuelve avisos frente a la versión instalada sin hacer I/O ni mutar entradas.
# Main compara VERSION y la release estable, que aporta las notas en caso de
# igualdad. Develop compara su VERSION. Solo ramas sin archivo usan SHA de una
# instalación del mismo canal. Depende de get_build_identity y _is_version_greater.
# ------------------------------------------------------------
def _build_update_snapshot(
    main_branch: dict,
    develop_branch: dict,
    release: dict | None,
) -> dict:
    current = get_build_identity()
    installed_version = current["version"]
    installed_sha = current["sha"]
    main_version = main_branch.get("version", "")
    develop_version = develop_branch.get("version", "")
    release_tag = release.get("tag") if release else ""
    release_available = (
        _is_version_greater(release_tag, installed_version)
        and not _is_version_greater(main_version, release_tag)
    )
    main_branch_available = _is_version_greater(main_version, installed_version) or bool(
        not main_version and current["channel"] == "main" and installed_sha
        and main_branch["sha"] != installed_sha
    )
    target_main_version = release_tag.removeprefix("v") if release_available else main_version

    if release_available:
        main_display_message = (
            release.get("message")
            or release.get("name")
            or main_branch.get("message")
        )
        main_display_truncated = bool(
            release.get("message") and release.get("message_truncated")
        )
    else:
        main_display_message = main_branch.get("message")
        main_display_truncated = bool(main_branch.get("message_truncated"))

    develop_legacy_comparison = bool(not develop_version and current["channel"] == "develop" and installed_sha)
    develop_available = _is_version_greater(develop_version, installed_version) or bool(
        develop_legacy_comparison and develop_branch["sha"] != installed_sha
    )

    main_notice = dict(main_branch)
    main_notice.update({
        "available": release_available or main_branch_available,
        "source": "release" if release_available else "branch",
        "identity": f"v{target_main_version}" if target_main_version else main_branch["sha"],
        "version": target_main_version,
        "tag": release_tag if release_available else "",
        "release_name": release.get("name", "") if release_available else "",
        "release_message": release.get("message", "") if release_available else "",
        "release_message_format": release.get("message_format", "markdown") if release_available else "",
        "release_message_truncated": bool(release.get("message_truncated")) if release_available else False,
        "release_published_at": release.get("published_at", "") if release_available else "",
        "release_url": release.get("url") if release_available else None,
        "display_message": main_display_message,
        "display_format": "markdown",
        "display_truncated": main_display_truncated,
        "display_url": (
            release.get("url")
            if release_available and release.get("url")
            else main_branch.get("url")
        ),
    })

    develop_notice = dict(develop_branch)
    develop_notice.update({
        "available": develop_available,
        "comparison_available": bool(develop_version or develop_legacy_comparison),
        "identity": f"v{develop_version}" if develop_version else develop_branch["sha"],
        "version": develop_version,
        "display_message": develop_branch.get("message"),
        "display_format": "markdown",
        "display_truncated": bool(develop_branch.get("message_truncated")),
        "display_url": develop_branch.get("url"),
    })

    return {
        "success": True,
        "cache_status": "fresh",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "current": current,
        "main": main_notice,
        "develop": develop_notice,
    }


# ------------------------------------------------------------
# Ejecuta hasta cinco lecturas GitHub en serie para respetar límites secundarios.
# Recibe cliente abierto y devuelve el snapshot. Lee VERSION en el SHA ya validado
# para que versión y notas pertenezcan al mismo commit. Los 404 de VERSION son
# compatibles con ramas antiguas. Reutiliza ETags y propaga fallos clasificados.
# ------------------------------------------------------------
async def _fetch_update_snapshot(client: httpx.AsyncClient) -> dict:
    main_payload = await _request_github_json(
        client,
        "branch_main",
        f"/repos/{GITHUB_REPOSITORY}/branches/main",
    )
    develop_payload = await _request_github_json(
        client,
        "branch_develop",
        f"/repos/{GITHUB_REPOSITORY}/branches/develop",
    )
    main = _parse_branch(main_payload, "main")
    develop = _parse_branch(develop_payload, "develop")
    for branch in (main, develop):
        payload = await _request_github_json(
            client,
            f"version_{branch['branch']}",
            f"/repos/{GITHUB_REPOSITORY}/contents/VERSION?ref={branch['sha']}",
            allow_not_found=True,
        )
        branch["version"] = _parse_version_file(payload)
    release_payload = await _request_github_json(
        client,
        "latest_release",
        f"/repos/{GITHUB_REPOSITORY}/releases/latest",
        allow_not_found=True,
    )
    return _build_update_snapshot(main, develop, _parse_release(release_payload))


# ------------------------------------------------------------
# Crea una respuesta segura cuando todavía no existe caché utilizable. Recibe un
# motivo interno y devuelve contrato estable con ramas no disponibles, identidad
# local y error genérico; no hace I/O ni expone body, headers o URL remota.
# ------------------------------------------------------------
def _build_unavailable_payload(reason: str) -> dict:
    empty_branch = {
        "available": False,
        "identity": "",
        "sha": "",
        "short_sha": "",
        "version": "",
        "tag": "",
        "title": "",
        "message": "",
        "message_format": "markdown",
        "message_truncated": False,
        "display_message": "",
        "display_format": "markdown",
        "display_truncated": False,
        "display_url": None,
        "committed_at": "",
    }
    return {
        "success": False,
        "cache_status": "unavailable",
        "checked_at": None,
        "current": get_build_identity(),
        "main": {**empty_branch, "branch": "main"},
        "develop": {
            **empty_branch,
            "branch": "develop",
            "comparison_available": False,
        },
        "error": "No se pudo comprobar GitHub en este momento.",
        "reason": str(reason or "unknown")[:80],
    }


# ------------------------------------------------------------
# Copia un snapshot cacheado y añade su estado de frescura. Recibe payload,
# estado fresh/stale y motivo opcional, devuelve una copia profunda para que la
# serialización/callers no muten la caché global; no hace I/O y mantiene memoria
# O(1) porque el contrato contiene solo dos ramas y una release.
# ------------------------------------------------------------
def _decorate_cached_payload(payload: dict, cache_status: str, reason: str = "") -> dict:
    result = copy.deepcopy(payload)
    result["cache_status"] = cache_status
    result["success"] = True
    if cache_status == "stale":
        result["warning"] = "Se muestran los últimos datos disponibles de GitHub."
        result["reason"] = str(reason or "refresh_failed")[:80]
    return result


# ------------------------------------------------------------
# Registra un fallo y decide stale frente a unavailable. Recibe excepción y reloj
# monotónico, actualiza contadores/backoff acotados y devuelve copia de caché si
# no supera 24 h; hace un warning seguro sin URL/body y limpia payload expirado.
# Depende de _retry_delay_from_headers indirectamente mediante la excepción.
# ------------------------------------------------------------
def _register_update_failure(error: GitHubUpdateFetchError, now: float) -> dict:
    _update_cache_state.failure_count = min(_update_cache_state.failure_count + 1, 10)
    fallback_delay = min(
        UPDATE_BACKOFF_BASE_SECONDS * (2 ** (_update_cache_state.failure_count - 1)),
        UPDATE_BACKOFF_MAX_SECONDS,
    )
    delay = max(error.retry_after_seconds, fallback_delay)
    _update_cache_state.retry_after = now + min(delay, UPDATE_RATE_LIMIT_MAX_SECONDS)
    _update_cache_state.fresh_until = 0.0

    logger.warning(
        "No se pudo renovar el aviso de versiones; se aplicará backoff | motivo=%s | reintento_s=%s",
        error.reason,
        int(delay),
        extra={"category": "SYSTEM"},
    )

    if _update_cache_state.payload and now <= _update_cache_state.stale_until:
        return _decorate_cached_payload(
            _update_cache_state.payload,
            "stale",
            error.reason,
        )
    _update_cache_state.payload = None
    _update_cache_state.stale_until = 0.0
    return _build_unavailable_payload(error.reason)


# ------------------------------------------------------------
# Devuelve el estado de actualizaciones para la API UI. Recibe opcionalmente un
# AsyncClient de tests/caller, devuelve fresh, stale o unavailable; consulta red
# solo tras TTL, serializa refresh con un lock O(1), respeta backoff y cierra todo
# cliente propio. Fallos esperados nunca se propagan ni exponen datos remotos.
# ------------------------------------------------------------
async def get_update_status(http_client: httpx.AsyncClient | None = None) -> dict:
    now = time.monotonic()
    if _update_cache_state.payload and now < _update_cache_state.fresh_until:
        return _decorate_cached_payload(_update_cache_state.payload, "fresh")
    if now < _update_cache_state.retry_after:
        if _update_cache_state.payload and now <= _update_cache_state.stale_until:
            return _decorate_cached_payload(
                _update_cache_state.payload,
                "stale",
                "backoff",
            )
        return _build_unavailable_payload("backoff")

    async with _update_cache_lock:
        now = time.monotonic()
        if _update_cache_state.payload and now < _update_cache_state.fresh_until:
            return _decorate_cached_payload(_update_cache_state.payload, "fresh")
        if now < _update_cache_state.retry_after:
            if _update_cache_state.payload and now <= _update_cache_state.stale_until:
                return _decorate_cached_payload(
                    _update_cache_state.payload,
                    "stale",
                    "backoff",
                )
            return _build_unavailable_payload("backoff")

        try:
            if http_client is not None:
                snapshot = await _fetch_update_snapshot(http_client)
            else:
                async with httpx.AsyncClient(
                    base_url=GITHUB_API_BASE_URL,
                    timeout=UPDATE_HTTP_TIMEOUT,
                    follow_redirects=False,
                ) as owned_client:
                    snapshot = await _fetch_update_snapshot(owned_client)
        except GitHubUpdateFetchError as error:
            return _register_update_failure(error, now)
        except Exception:
            return _register_update_failure(
                GitHubUpdateFetchError("unexpected"),
                now,
            )

        _update_cache_state.payload = snapshot
        _update_cache_state.fresh_until = now + UPDATE_CACHE_TTL_SECONDS
        _update_cache_state.stale_until = now + UPDATE_STALE_TTL_SECONDS
        _update_cache_state.retry_after = 0.0
        _update_cache_state.failure_count = 0
        return _decorate_cached_payload(snapshot, "fresh")


# ------------------------------------------------------------
# Reinicia exclusivamente el estado efímero del checker para aislar pruebas. No
# recibe ni devuelve datos, no hace red/archivo y mantiene el mismo Lock global;
# vacía los cinco slots O(1). No está expuesto por API ni debe usarse como acción
# operativa porque la caché se renueva sola mediante TTL/backoff.
# ------------------------------------------------------------
def _reset_update_cache_for_tests() -> None:
    _update_cache_state.payload = None
    _update_cache_state.fresh_until = 0.0
    _update_cache_state.stale_until = 0.0
    _update_cache_state.retry_after = 0.0
    _update_cache_state.failure_count = 0
    _update_cache_state.endpoint_payloads.clear()
    _update_cache_state.etags.clear()
