"""Configuración IA y acciones M5; un runner y un adaptador compartidos."""

from typing import Annotated, Literal
from fastapi import APIRouter, Request, HTTPException
from pydantic import BaseModel, Field, StrictInt
from sqlmodel import Session, select

from core.database.engine import engine
from core.database.models import AIConfig, AIModel
from core.app.encrypt import encrypt_secret, decrypt_secret
from core.app.background import wake_worker
from services.ai.runtime import config_token, load_config, quota_snapshot
from services.ai.identity import IdentityAIError
from services.arr.sonarr_client import SonarrError
from services.metadata.catalog import CatalogError, database_call
from services.metadata.changes import retry_configuration
from services.metadata.identity import identity_messages
from services.metadata.identity_store import release_manual_decisions

router = APIRouter(prefix="/api/ui/ai", tags=["UI AI"])
Limit = Annotated[StrictInt, Field(ge=0, le=2**31 - 1)]
Guid = Annotated[str, Field(min_length=1, max_length=300)]


class AIConfigForm(BaseModel):
    provider: Literal["ollama", "openai", "gemini"]
    model_name: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9_./:-]*$")
    api_key: str | None = Field(default=None, max_length=512)
    base_url: str | None = Field(default=None, max_length=2048)
    rpm_limit: Limit = 15
    tpm_limit: Limit = 250000
    rpd_limit: Limit = 200


class RuntimeConfigForm(AIConfigForm):
    custom_prompt: str | None = Field(default=None, max_length=4000)


class ForceBatchForm(BaseModel):
    guids: list[Guid] = Field(max_length=500)


class AIPingForm(BaseModel):
    config: RuntimeConfigForm


class AITestForm(AIPingForm):
    guid: Guid


class ResetForm(BaseModel):
    provider: Literal["ollama", "openai", "gemini"] | None = None
    model_name: str | None = Field(default=None, max_length=200)


class PromptForm(BaseModel):
    custom_prompt: str | None = Field(default=None, max_length=4000)


class ReleaseManualForm(BaseModel):
    identity: bool = False
    normalization: bool = False


# ------------------------------------------------------------
# Devuelve al automático solo los dominios pedidos explícitamente, sin consulta
# remota dentro del handler. Revisión invalida staging y señal activa worker.
# No configura IA ni cambia snapshot; ficha ausente devuelve fallo lógico.
# ------------------------------------------------------------
@router.post("/release_manual/{guid}")
async def release_manual(guid: Guid, data: ReleaseManualForm):
    changed = await database_call(release_manual_decisions, engine, guid,
        identity=data.identity, normalization=data.normalization)
    if changed:
        wake_worker("liberación manual explícita")
    return {"success": changed}


# ------------------------------------------------------------
# Obtiene componentes del lifespan, sin construir runners alternativos ni I/O.
# HTTP 503 si arranque no terminó; los handlers no conservan secretos en app.state.
# ------------------------------------------------------------
def runtime(request):
    runner = getattr(request.app.state, "identity_runner", None)
    tasks = getattr(request.app.state, "identity_tasks", None)
    if runner is None or tasks is None:
        raise HTTPException(503, "El motor de identificación todavía no está disponible.")
    return runner, tasks


# ------------------------------------------------------------
# Resuelve máscara solo para proveedor/destino guardado; formulario validado y
# config desacoplada entran, config RAM sale. No SQL/red. Mantiene prompt/límites
# guardados cuando no se suministran. Secretos jamás forman parte de respuestas.
# ------------------------------------------------------------
def _runtime_ai_config_from_payload(conf, db_config=None):
    values = conf.model_dump(exclude_unset=True) if isinstance(conf, BaseModel) else dict(conf)
    provider = values.get("provider", "ollama")
    secret = values.get("api_key")
    if not secret or secret == "********":
        if db_config and provider == db_config.provider and (
                provider != "ollama" or (values.get("base_url") or "").rstrip("/") == (db_config.base_url or "").rstrip("/")):
            secret = decrypt_secret(db_config.api_key) if db_config.api_key else None
        elif secret == "********":
            raise IdentityAIError("configuration")
        else:
            secret = None
    return AIConfig(provider=provider, model_name=values.get("model_name", ""),
        base_url=values.get("base_url"), api_key=secret,
        custom_prompt=values.get("custom_prompt", db_config.custom_prompt if db_config else None),
        rpm_limit=values.get("rpm_limit", db_config.rpm_limit if db_config else 15),
        tpm_limit=values.get("tpm_limit", db_config.tpm_limit if db_config else 250000),
        rpd_limit=values.get("rpd_limit", db_config.rpd_limit if db_config else 200))


# ------------------------------------------------------------
# Proyecta errores tipados locales; desconocidos no reflejan SQL/texto remoto.
# Sin efectos externos. Mantiene success/error para consumidores WebUI existentes.
# ------------------------------------------------------------
def failure(error):
    if isinstance(error, (IdentityAIError, CatalogError, SonarrError)):
        return {"success": False, "code": error.code, "error": str(error),
                "retry_after": getattr(error, "retry_after", None)}
    return {"success": False, "code": "internal", "error": "No se pudo completar la operación de identificación."}


# ------------------------------------------------------------
# Respuesta de configuración sin escritura en GET; máscara y prompt por defecto
# salen del contrato M5, no de una copia JS. Session cerrada antes de responder.
# ------------------------------------------------------------
@router.get("/config")
async def get_ai_config():
    with Session(engine) as session:
        config = session.get(AIConfig, 1) or AIConfig()
        data = config.model_dump()
        data["api_key"] = "********" if config.api_key else ""
    return {"success": True, "config": data, "default_prompt": identity_messages("Ejemplo", "", ())[0]["content"]}


# ------------------------------------------------------------
# Guarda configuración/cifrado y límites (0 ilimitado) en una transacción breve,
# sin ping ni cambio de modelo remoto. Máscara no cruza proveedor/destino.
# Solo cambios efectivos reabren terminales no manuales y despiertan worker;
# retry_configuration se ejecuta fuera de la Session de configuración.
# ------------------------------------------------------------
@router.post("/config")
async def save_ai_config(data: AIConfigForm):
    try:
        with Session(engine) as session:
            config = session.get(AIConfig, 1) or AIConfig()
            before = config_token(config)
            runtime_config = _runtime_ai_config_from_payload(data, config)
            for name in ("provider", "model_name", "base_url", "rpm_limit", "tpm_limit", "rpd_limit"):
                setattr(config, name, getattr(runtime_config, name))
            current_key = decrypt_secret(config.api_key) if config.api_key else None
            if runtime_config.api_key != current_key:
                config.api_key = encrypt_secret(runtime_config.api_key) if runtime_config.api_key else None
            changed = before != config_token(config)
            session.add(config)
            key = f"{config.provider}:{config.model_name.lower()}"
            model = session.get(AIModel, key) or AIModel(model_key=key, provider=config.provider, model_name=config.model_name)
            model.rpm_limit, model.tpm_limit, model.rpd_limit = config.rpm_limit, config.tpm_limit, config.rpd_limit
            session.add(model)
            session.commit()
        if changed:
            await database_call(retry_configuration, engine)
            wake_worker("configuración IA modificada")
        return {"success": True, "tested": False}
    except IdentityAIError as error:
        return {"success": False, "code": "credentials_required", "error": "Introduce de nuevo la clave al cambiar de proveedor o destino."}


# ------------------------------------------------------------
# Configuración temporal manual: exige enabled persistido, cierra DB y valida
# máscara antes de red. None devuelve error descriptivo sin cambiar switches.
# ------------------------------------------------------------
async def manual_config(data):
    stored = await database_call(load_config, engine, manual=True)
    if stored is None:
        return None, {"success": False, "code": "disabled", "error": "El motor de IA está desactivado. Actívalo en Configuración."}
    try:
        return _runtime_ai_config_from_payload(data.config, stored), None
    except IdentityAIError:
        return None, {"success": False, "code": "credentials_required", "error": "Introduce de nuevo la API key al cambiar de proveedor o destino."}


# ------------------------------------------------------------
# Ping con el mismo adapter/cuotas/carga fría que ejecución. No persiste fichas,
# no consulta Sonarr y no cambia configuración. Supervisor retiene/cierra tarea
# si se pierde HTTP; devuelve errores seguros y despierta worker al liberar slot.
# Conserva en salud solo booleano/hora del test explícito, nunca prompt ni claves.
# ------------------------------------------------------------
@router.post("/ping")
async def test_ai_provider(data: AIPingForm, request: Request):
    from services.health import record_test
    config, error = await manual_config(data)
    if error:
        return record_test(request, 'ai', error)
    runner, tasks = runtime(request)
    # ------------------------------------------------------------
    # Ejecuta una inferencia de diagnóstico con config desacoplada y candidatos
    # vacíos. Devuelve un acuse seguro o failure ante errores tipados; finally
    # despierta el worker. Usa el mismo adaptador/cuotas que el procesamiento.
    # ------------------------------------------------------------
    async def operation():
        try:
            await runner.ai.infer(config, "Prueba de conexión", "", ())
            return {"success": True, "result": f"Ping correcto con {config.provider.upper()}."}
        except (IdentityAIError, CatalogError, SonarrError, ValueError, TimeoutError) as error:
            return failure(error)
        finally:
            wake_worker("fin de ping IA")
    try:
        return record_test(request, 'ai', await tasks.run(("ping", config_token(config)), operation))
    except CatalogError as error:
        return record_test(request, 'ai', failure(error))


# ------------------------------------------------------------
# Preview usa mismo staging, prompt y validador que worker; puede refrescar
# catálogo y consumir cuota, pero nunca modifica torrent/candidatos/manuales.
# Un supervisor de capacidad uno drena/cancela al apagar; fallos no son éxito.
# ------------------------------------------------------------
@router.post("/test")
async def run_ai_test(data: AITestForm, request: Request):
    config, error = await manual_config(data)
    if error:
        return error
    runner, tasks = runtime(request)
    # ------------------------------------------------------------
    # Ejecuta runner.preview con GUID y configuración capturados sin mantener
    # Session viva. Devuelve vista previa o failure seguro, sin persistir la
    # elección; finally despierta el worker incluso al terminar con error.
    # ------------------------------------------------------------
    async def operation():
        try:
            return await runner.preview(data.guid, config)
        except (IdentityAIError, CatalogError, SonarrError, ValueError, TimeoutError) as error:
            return failure(error)
        finally:
            wake_worker("fin de laboratorio IA")
    try:
        return await tasks.run(("preview", data.guid, config_token(config)), operation)
    except CatalogError as error:
        return failure(error)


# ------------------------------------------------------------
# Ejecuta exclusivamente los GUIDs seleccionados con runner compartido; [] no
# consume cola. Respeta identidad/normalización manuales por separado y comunica
# conteos reales. No exige IA: Sonarr y normalización determinista son utilizables
# sin proveedor opcional. Sin tareas huérfanas al perder HTTP ni al apagar.
# ------------------------------------------------------------
@router.post("/force_specific")
async def force_specific_ai(data: ForceBatchForm, request: Request):
    runner, tasks = runtime(request)
    # ------------------------------------------------------------
    # Procesa únicamente data.guids mediante runner.process y devuelve
    # conteos/success según failed. Convierte errores conocidos en failure y
    # despierta al worker en finally; no consume una selección global implícita.
    # ------------------------------------------------------------
    async def operation():
        try:
            counts = await runner.process(data.guids)
            return {"success": counts["failed"] == 0, **counts,
                    "error": "Algunas fichas requieren revisión; consulta sus estados." if counts["failed"] else None}
        except (IdentityAIError, CatalogError, SonarrError, ValueError, TimeoutError) as error:
            return failure(error)
        finally:
            wake_worker("fin de selección explícita")
    try:
        return await tasks.run(("selected", tuple(dict.fromkeys(data.guids))), operation)
    except CatalogError as error:
        return failure(error)


# ------------------------------------------------------------
# Lee reservas locales estimadas, no facturación. No consulta proveedor ni usa
# backoffs legacy en memoria; vencimientos pertenecen a cada ficha en SQLite.
# Conserva forma de respuesta UI y semántica cero sin límites.
# Proyecta ventanas/día vencidos y pausa efectiva con quota_snapshot, compartida
# con la reserva atómica. Solo lectura; incluye también modelos locales Ollama.
# ------------------------------------------------------------
@router.get("/model_limits")
async def get_model_limits(provider: str, model_name: str):
    key = f"{provider.strip().lower()}:{model_name.strip().lower()}"
    with Session(engine) as session:
        model = session.get(AIModel, key)
        config = session.get(AIConfig, 1) or AIConfig()
        source = model or config
        snapshot = quota_snapshot(source)
        return {"success": True,
            "limits": {name: getattr(source, name) for name in ("rpm_limit", "tpm_limit", "rpd_limit")},
            "stats": snapshot['stats'] if model else None,
            "backoff": snapshot['backoff']}


# ------------------------------------------------------------
# Guarda preferencia acotada; no sustituye reglas de seguridad/JSON. Si cambia,
# reactiva terminales automáticos y notifica worker; sin inferencia en el handler.
# ------------------------------------------------------------
@router.post("/prompt")
async def save_prompt(data: PromptForm):
    with Session(engine) as session:
        config = session.get(AIConfig, 1) or AIConfig()
        changed = config.custom_prompt != data.custom_prompt
        config.custom_prompt = data.custom_prompt
        session.add(config)
        session.commit()
    if changed:
        await database_call(retry_configuration, engine)
        wake_worker("preferencia IA modificada")
    return {"success": True}


# ------------------------------------------------------------
# Reinicio explícito de contadores locales, no de cuota remota. No retiene mapa
# en memoria; reset parcial/todos conservan límites/modelos. Reactiva terminales
# automáticos una sola vez y despierta worker, sin llamar proveedor.
# ------------------------------------------------------------
@router.post("/reset_quota")
async def reset_ai_quota(data: ResetForm | None = None):
    with Session(engine) as session:
        query = select(AIModel)
        if data and data.provider and data.model_name:
            query = query.where(AIModel.model_key == f"{data.provider}:{data.model_name.lower()}")
        for model in session.exec(query):
            model.minute_requests = model.minute_tokens = model.daily_count = 0
            model.minute_window_start = model.daily_date = None
            session.add(model)
        session.commit()
    await database_call(retry_configuration, engine)
    wake_worker("cuota local reiniciada")
    return {"success": True}
