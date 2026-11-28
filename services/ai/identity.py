"""Transportes IA M5: respuesta cerrada, sin SQL ni selección propia de candidatos."""

import asyncio
import json
import re

import httpx

from services.arr.sonarr_client import normalize_sonarr_url, SonarrError, unique_pairs, reject_constant
from services.metadata.identity import IdentityAnswer, identity_messages, parse_answer

ERRORS = {
    "configuration": "Revisa proveedor, destino, credenciales, modelo y límites de IA.",
    "auth": "El proveedor IA o su proxy rechazó el acceso. Revisa sus permisos.",
    "model": "El endpoint o modelo IA no está disponible. Revisa URL y modelo instalado.",
    "rate_limited": "El proveedor o la cuota local limita las peticiones; espera al próximo vencimiento.",
    "timeout": "La IA no terminó a tiempo; un modelo local puede tardar en cargar.",
    "unavailable": "No se pudo comunicar con el proveedor IA.",
    "protocol": "La IA no devolvió una respuesta de identidad válida y completa.",
    "limit": "La respuesta de IA supera el límite de tamaño permitido.",
    "busy": "Hay otra inferencia en curso. Reintenta cuando termine.",
}


class IdentityAIError(Exception):
    # ------------------------------------------------------------
    # Error cerrado para runner/UI; no conserva respuesta, URL ni excepción HTTP.
    # No hace I/O. El código permite distinguir bloqueos y fallos transitorios.
    # ------------------------------------------------------------
    def __init__(self, code, *, retry_after=None):
        self.code = code if code in ERRORS else "protocol"
        self.retry_after = retry_after
        super().__init__(ERRORS[self.code])


# ------------------------------------------------------------
# Consulta un modelo YA instalado mediante /api/chat, sin descargar modelos ni
# escribir DB. Usa mensajes/validador compartidos M5 y schema con IDs cerrados.
# Una llamada, deadline configurable 120/300 s (caliente/fría), 64 KiB, sin
# compresión ni redirects/proxies de
# entorno; cliente y stream se cierran incluso al cancelar. Destino administrativo
# admite LAN/loopback con validación M3 sin quitar subruta /api. El transporte
# opcional permite tests sin red. Runtime/laboratorio usan este mismo adaptador.
# ------------------------------------------------------------
async def identify_ollama(base_url, model, title, description, candidates, *, custom_prompt=None, transport=None, cold=True):
    try:
        base_url = normalize_sonarr_url(base_url, strip_api_suffix=False)
        if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:-]{0,199}", model):
            raise ValueError()
    except (SonarrError, ValueError):
        raise IdentityAIError("configuration") from None
    messages = identity_messages(title, description, candidates, custom_prompt=custom_prompt)
    schema = IdentityAnswer.model_json_schema()
    schema["properties"]["tvdb_id"] = {"enum": [None, *[item.tvdb_id for item in candidates]]}
    payload = {"model": model, "messages": messages, "stream": False, "format": schema,
               "options": {"temperature": 0, "num_predict": 300}, "keep_alive": "5m"}
    envelope = await _post_json(base_url + "/api/chat", payload, {},
                                timeout=300 if cold else 120, transport=transport)
    try:
        if (not isinstance(envelope, dict) or envelope.get("done") is not True
                or envelope.get("done_reason") not in (None, "stop")):
            raise ValueError()
        return parse_answer(envelope["message"]["content"], candidates)
    except (ValueError, KeyError, TypeError, RecursionError):
        raise IdentityAIError("protocol") from None


# ------------------------------------------------------------
# POST único acotado para destinos ya validados por adaptadores. Devuelve JSON
# sin duplicados/no finitos, máximo 64 KiB, sin redirects/cookies/proxy de entorno.
# Distingue auth/cuota/timeout/protocolo con texto local. Cierra recursos incluso
# al cancelar; nunca reenvía automáticamente una inferencia posiblemente cobrada.
# ------------------------------------------------------------
async def _post_json(url, payload, auth_headers, *, timeout, transport=None):
    try:
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(timeout=httpx.Timeout(timeout - 10, connect=5), transport=transport,
                                         trust_env=False, follow_redirects=False) as client:
                async with client.stream("POST", url, json=payload,
                        headers={"Accept": "application/json", "Accept-Encoding": "identity", **auth_headers}) as response:
                    status = response.status_code
                    if status != 200:
                        code = ("auth" if status in (401, 403) else "model" if status == 404 else
                                "rate_limited" if status == 429 else "unavailable" if status >= 500 else "protocol")
                        raw_retry = response.headers.get("retry-after", "")
                        retry = min(86401, int(raw_retry)) if raw_retry.isascii() and raw_retry.isdecimal() and len(raw_retry) <= 8 else None
                        raise IdentityAIError(code, retry_after=retry)
                    if (response.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"
                            or response.headers.get("content-encoding", "identity").lower() != "identity"):
                        raise IdentityAIError("protocol")
                    content = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(content) + len(chunk) > 65536:
                            raise IdentityAIError("limit")
                        content.extend(chunk)
        return json.loads(content.decode("utf-8"), object_pairs_hook=unique_pairs, parse_constant=reject_constant)
    except (TimeoutError, httpx.TimeoutException):
        raise IdentityAIError("timeout") from None
    except httpx.RequestError:
        raise IdentityAIError("unavailable") from None
    except (ValueError, KeyError, TypeError, RecursionError):
        raise IdentityAIError("protocol") from None


# ------------------------------------------------------------
# Adaptadores cloud existentes, ahora con mensajes y validador M5 compartidos.
# Endpoints HTTPS fijos; clave solo en cabecera, nunca query. JSON mode conserva
# modelos compatibles sin asumir soporte JSON Schema; validación local es obligatoria.
# Rechaza negativa/truncado/candidatos múltiples; no SQL, retries ni selección
# de modelo. Caller controla cuotas. Transporte inyectable permite pruebas offline.
# ------------------------------------------------------------
async def identify_cloud(provider, model, api_key, title, description, candidates, *, custom_prompt=None, transport=None):
    if (provider not in ("openai", "gemini") or not isinstance(model, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}", model)
            or not isinstance(api_key, str) or not 1 <= len(api_key) <= 512
            or not all(33 <= ord(char) <= 126 for char in api_key)):
        raise IdentityAIError("configuration")
    messages = identity_messages(title, description, candidates, custom_prompt=custom_prompt)
    if provider == "openai":
        url = "https://api.openai.com/v1/chat/completions"
        headers = {"Authorization": "Bearer " + api_key}
        payload = {"model": model, "messages": messages, "stream": False,
                   "response_format": {"type": "json_object"}, "max_completion_tokens": 1024}
    else:
        url = "https://generativelanguage.googleapis.com/v1beta/models/" + model + ":generateContent"
        headers = {"x-goog-api-key": api_key}
        payload = {"systemInstruction": {"parts": [{"text": messages[0]["content"]}]},
                   "contents": [{"role": "user", "parts": [{"text": messages[1]["content"]}]}],
                   "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 1024}}
    envelope = await _post_json(url, payload, headers, timeout=120, transport=transport)
    try:
        if provider == "openai":
            choices = envelope["choices"]
            if len(choices) != 1 or choices[0]["finish_reason"] != "stop" or choices[0]["message"].get("refusal"):
                raise ValueError()
            raw = choices[0]["message"]["content"]
        else:
            choices = envelope["candidates"]
            if len(choices) != 1 or choices[0]["finishReason"] != "STOP":
                raise ValueError()
            parts = choices[0]["content"]["parts"]
            raw = "".join(part["text"] for part in parts if not part.get("thought", False))
        return parse_answer(raw, candidates)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
        raise IdentityAIError("protocol") from None
