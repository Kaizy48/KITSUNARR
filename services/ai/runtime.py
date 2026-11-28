"""Inferencia M5 compartida: configuración, cuota atómica y carga fría O(1)."""

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import time

from sqlmodel import select

from core.app.catalog_io import catalog_session
from core.app.encrypt import decrypt_secret
from core.database.models import AIConfig, AIModel
from services.ai.identity import IdentityAIError, identify_cloud, identify_ollama
from services.metadata.catalog import database_call
from services.metadata.identity import identity_messages


# ------------------------------------------------------------
# Copia configuración efectiva y cierra SQLite; automático exige ambos switches,
# manual solo enabled. Sin red ni descifrado si está desactivada. Devuelve None
# o modelo desacoplado; nunca devuelve secretos al navegador por esta función.
# ------------------------------------------------------------
def load_config(engine, *, manual=False):
    with catalog_session(engine) as session:
        row = session.get(AIConfig, 1)
        if row is None or not row.is_enabled or (not manual and not row.is_automated):
            return None
        return AIConfig.model_validate(row.model_dump())


# ------------------------------------------------------------
# Huella RAM de toda la configuración que influye en una inferencia; evita
# aplicar respuestas de una configuración anterior. Sin persistencia ni logs.
# El ciphertext se compara, nunca se publica ni se usa como credencial HTTP.
# ------------------------------------------------------------
def config_token(config):
    payload = config.model_dump() if config is not None else None
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).digest()


# ------------------------------------------------------------
# Proyecta consumo efectivo y bloqueo local para cualquier proveedor. Normaliza
# ventanas vencidas/futuras y cambio de día UTC sin escribir DB ni llamar a IA.
# Devuelve stats/backoff con el mismo cálculo que reserve_quota; cero ilimitado.
# Entradas ORM/config ya validadas, now inyectable; errores de límites son locales.
# ------------------------------------------------------------
def quota_snapshot(model, *, now=None):
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    if now.tzinfo is not None:
        now = now.astimezone(timezone.utc).replace(tzinfo=None)
    limits = (model.rpm_limit, model.tpm_limit, model.rpd_limit)
    if any(type(value) is not int or value < 0 for value in limits):
        raise IdentityAIError('configuration')
    try:
        start = datetime.fromisoformat(getattr(model, 'minute_window_start', None) or '')
        if start.tzinfo is not None:
            start = start.astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError, TypeError):
        start = now - timedelta(seconds=61)
    requests = getattr(model, 'minute_requests', 0)
    tokens = getattr(model, 'minute_tokens', 0)
    if start > now or now - start >= timedelta(seconds=60):
        start, requests, tokens = now, 0, 0
    daily = getattr(model, 'daily_count', 0) if getattr(model, 'daily_date', None) == now.date().isoformat() else 0
    retry, reasons = 0, []
    for exceeded, reason in ((model.rpm_limit and requests >= model.rpm_limit, 'rpm'),
                             (model.tpm_limit and tokens >= model.tpm_limit, 'tpm')):
        if exceeded:
            retry = max(retry, int((start + timedelta(seconds=60) - now).total_seconds()) + 1)
            reasons.append(reason)
    if model.rpd_limit and daily >= model.rpd_limit:
        retry = max(retry, int(((now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0) - now).total_seconds()) + 1)
        reasons.append('rpd')
    return {'stats': dict(minute_window_start=start.isoformat(), minute_requests=requests,
                         minute_tokens=tokens, daily_date=now.date().isoformat(), daily_count=daily),
            'backoff': dict(active=bool(retry), status='paused' if retry else 'active', remaining_seconds=retry,
                            until_iso=(now + timedelta(seconds=retry)).replace(tzinfo=timezone.utc).isoformat() if retry else None,
                            reason=','.join(reasons) or None)}


# ------------------------------------------------------------
# Reserva petición y presupuesto conservador input bytes + 1024 tokens output
# bajo BEGIN IMMEDIATE. 0 significa sin límite; exceso intrínseco de TPM es
# configuración inválida, no retry infinito. Cuota denegada no consume intento
# remoto y comunica vencimiento UTC. Se cobra reserva incluso si falla HTTP;
# contadores son estimados, no facturación del proveedor. El reloj se lee tras
# adquirir el lock SQL: un thread retrasado no debe reiniciar la ventana creada
# por otro al comparar con una hora capturada antes de esperar. Sin red.
# Aplica también a Ollama y comparte proyección de ventanas con la WebUI.
# ------------------------------------------------------------
def reserve_quota(engine, config, messages, *, now=None):
    limits = (config.rpm_limit, config.tpm_limit, config.rpd_limit)
    if any(type(value) is not int or value < 0 for value in limits):
        raise IdentityAIError("configuration")
    cost = len(json.dumps(messages, ensure_ascii=False).encode()) + 1024
    if config.tpm_limit and cost > config.tpm_limit:
        raise IdentityAIError("configuration")
    key = f"{config.provider}:{config.model_name.strip().lower()}"
    with catalog_session(engine, write=True) as session:
        now = now or datetime.now(timezone.utc).replace(tzinfo=None)
        if now.tzinfo is not None:
            now = now.astimezone(timezone.utc).replace(tzinfo=None)
        row = session.get(AIModel, key) or AIModel(model_key=key, provider=config.provider, model_name=config.model_name)
        row.rpm_limit, row.tpm_limit, row.rpd_limit = limits
        snapshot = quota_snapshot(row, now=now)
        start = datetime.fromisoformat(snapshot['stats']['minute_window_start'])
        for field, value in snapshot['stats'].items():
            setattr(row, field, value)
        retry = snapshot['backoff']['remaining_seconds']
        if ((config.rpm_limit and row.minute_requests >= config.rpm_limit)
                or (config.tpm_limit and row.minute_tokens + cost > config.tpm_limit)):
            retry = max(retry, 1, int((start + timedelta(seconds=60) - now).total_seconds()) + 1)
        if config.rpd_limit and row.daily_count >= config.rpd_limit:
            retry = max(retry, int(((now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0) - now).total_seconds()) + 1)
        if retry:
            raise IdentityAIError("rate_limited", retry_after=retry)
        row.minute_window_start = start.isoformat()
        row.daily_date = now.date().isoformat()
        row.minute_requests += 1
        row.minute_tokens += cost
        row.daily_count += 1
        session.add(row)


class IdentityAI:
    # ------------------------------------------------------------
    # Un slot compartido por worker/laboratorio y un único modelo caliente.
    # Constructor sin I/O; transport/clock inyectables para tests. No conserva
    # prompts, respuestas ni claves. No crea tasks ni descarga modelos.
    # ------------------------------------------------------------
    def __init__(self, engine, *, transport=None, clock=time.monotonic):
        self.engine = engine
        self.transport = transport
        self.clock = clock
        self._lock = asyncio.Lock()
        self._warm_key = None
        self._warm_until = 0

    # ------------------------------------------------------------
    # Ejecuta contrato común y cuota antes de HTTP, sin sesión abierta. Primera
    # llamada, cambio de configuración o inactividad >4 min concede 300 s a
    # Ollama, resto 120 s; keep_alive 5 min orientativo, no prueba de residencia.
    # Fallo/cancelación invalida calor y no reenvía. Concurrencia falla busy.
    # Config viene de load_config o preview validado; no se persiste aquí.
    # ------------------------------------------------------------
    async def infer(self, config, title, description, candidates):
        if config is None:
            raise IdentityAIError("configuration")
        if self._lock.locked():
            raise IdentityAIError("busy")
        async with self._lock:
            messages = identity_messages(title, description, candidates, custom_prompt=config.custom_prompt)
            provider = config.provider.strip().lower()
            if provider not in ("ollama", "gemini", "openai"):
                raise IdentityAIError("configuration")
            config = AIConfig.model_validate({**config.model_dump(), "provider": provider})
            token = config_token(config)
            cold = token != self._warm_key or self.clock() >= self._warm_until
            await database_call(reserve_quota, self.engine, config, messages)
            self._warm_key = None
            if provider == "ollama":
                result = await identify_ollama(config.base_url, config.model_name, title, description, candidates,
                    custom_prompt=config.custom_prompt, transport=self.transport, cold=cold)
                self._warm_key, self._warm_until = token, self.clock() + 240
            else:
                result = await identify_cloud(provider, config.model_name, decrypt_secret(config.api_key),
                    title, description, candidates, custom_prompt=config.custom_prompt, transport=self.transport)
            return result
