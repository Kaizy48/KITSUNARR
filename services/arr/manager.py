import asyncio
import httpx
from core.app.logger import logger
from services.arr.sonarr_client import SonarrError, normalize_sonarr_url, validate_api_key

_sync_lock = asyncio.Lock()
SYNC_DEADLINE = 90.0

REGISTRATION_ERRORS = {
    "configuration": "Configuración Arr inválida. Revisa la URL de destino, URL interna y claves guardadas.",
    "auth": "La instancia Arr o su proxy ha rechazado el acceso (401/403). Revisa la API key de Sonarr/Radarr, no la clave de KITSUNARR, y los permisos del proxy.",
    "unavailable": "No se pudo conectar con la instancia Arr. Revisa su URL, puerto, subruta, proxy y disponibilidad desde KITSUNARR.",
    "protocol": "El destino no respondió con la API de indexadores esperada. Revisa URL, puerto y subruta de Sonarr/Radarr o su proxy.",
    "conflict": "Hay indexadores KITSUNARR duplicados o el nombre está ocupado por otro proveedor. Revisa la lista en Sonarr/Radarr antes de registrar.",
    "busy": "Ya hay un registro Arr en curso. Espera a que termine antes de repetirlo.",
    "unconfirmed": "El registro quedó sin confirmar. Puede haberse guardado en Sonarr/Radarr; revisa allí su configuración antes de reintentar.",
    "indexer_rejected": "Sonarr/Radarr respondió, pero rechazó la validación del indexador. Revisa la URL interna de KITSUNARR accesible DESDE Arr, su proxy y el estado del tracker en KITSUNARR. Consulta también el test del indexador en Arr.",
    "internal_url_unreachable": "Sonarr/Radarr rechazó la dirección del indexador. Revisa la URL interna de KITSUNARR DESDE la red de Arr (IP/nombre de servicio, puerto, subruta y proxy). En Docker, localhost apunta a Arr, no a KITSUNARR. Un fallo Torznab o del tracker también puede causar este rechazo.",
    "indexer_key": "Arr rechazó la clave del indexador KITSUNARR. No es la API key de Sonarr/Radarr: revisa si la URL interna apunta a otra instalación de KITSUNARR o si su clave cambió.",
    "rate_limited": "La instancia Arr o su proxy ha limitado las solicitudes (429). Espera antes de volver a registrar.",
}


class RegistrationConflict(ValueError):
    """Identidad remota ambigua: no se elige ni sobrescribe un candidato."""


# ------------------------------------------------------------
# Proyecta únicamente códigos conocidos a texto local para API/UI. Sin I/O ni
# datos remotos; un código desconocido cae a unavailable, nunca refleja texto.
# ------------------------------------------------------------
def registration_error(code: str) -> dict:
    code = code if isinstance(code, str) and code in REGISTRATION_ERRORS else "unavailable"
    return {"success": False, "code": code, "error": REGISTRATION_ERRORS[code]}


# ------------------------------------------------------------
# Clasifica 400 de validación Arr solo por propertyName allowlisted, sin usar
# mensajes, attemptedValue ni URLs/keys remotos. Payload acotado; ambiguo o JSON
# inválido queda genérico. No I/O ni logs; no demuestra causa de red concreta.
# ------------------------------------------------------------
def _validation_code(response: httpx.Response) -> str:
    try:
        if len(response.content) > 65536:
            return "indexer_rejected"
        rows = response.json()
        if not isinstance(rows, list) or len(rows) > 100:
            return "indexer_rejected"
        fields = {str(row.get("propertyName", "")).split(".")[-1].lower() for row in rows if isinstance(row, dict)}
        if "apikey" in fields:
            return "indexer_key"
        if fields & {"baseurl", "apipath"}:
            return "internal_url_unreachable"
    except (ValueError, TypeError):
        pass
    return "indexer_rejected"


# ------------------------------------------------------------
# Recibe una fila remota y URL interna normalizada; devuelve si es Torznab de
# Kitsunarr por nombre o URL. No modifica ni consulta nada. No identifica un
# proveedor de otra implementación solo por llamarse Kitsunarr.
# ------------------------------------------------------------
def _is_kitsunarr_indexer(idx: dict, clean_kitsunarr_url: str) -> bool:
    return isinstance(idx, dict) and idx.get("implementation") == "Torznab" and (
        str(idx.get("name", "")).strip().lower() == "kitsunarr"
        or (
            any(
                f.get("name") == "baseUrl" and str(f.get("value", "")).rstrip("/") == clean_kitsunarr_url
                for f in idx.get("fields", [])
            )
        )
    )


# ------------------------------------------------------------
# Lee lista Arr con cliente cerrado al salir; devuelve coincidencia única o
# None. Rechaza JSON/identidad ambiguos, sin logs del contenido. El caller
# convierte errores HTTP/ValueError en fallo seguro, nunca en éxito supuesto.
# ------------------------------------------------------------
async def _find_existing_kitsunarr_indexer(clean_app_url: str, headers: dict, clean_kitsunarr_url: str) -> dict | None:
    async with httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=8.0), trust_env=False, follow_redirects=False) as client:
        resp = await client.get(f"{clean_app_url}/api/v3/indexer", headers=headers)
        resp.raise_for_status()
        existing_indexers = resp.json()
        return _select_existing_indexer(existing_indexers, clean_kitsunarr_url)


# ------------------------------------------------------------
# Selecciona un único candidato de lista JSON validada; no escribe ni hace I/O.
# Duplicados o nombre ocupado por otro proveedor exigen revisión, no elegir el
# primero y sobrescribirlo. Error fijo sin datos remotos ni credenciales.
# ------------------------------------------------------------
def _select_existing_indexer(rows, base_url):
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Lista de indexadores inválida.")
    named = [row for row in rows if str(row.get("name", "")).strip().lower() == "kitsunarr"]
    if any(row.get("implementation") != "Torznab" for row in named):
        raise RegistrationConflict("Nombre de indexador ocupado.")
    matches = [row for row in rows if _is_kitsunarr_indexer(row, base_url)]
    if len(matches) > 1:
        raise RegistrationConflict("Registro de indexador ambiguo.")
    if matches and (type(matches[0].get("id")) is not int or matches[0]["id"] <= 0):
        raise ValueError("ID de indexador inválido.")
    return matches[0] if matches else None


# ------------------------------------------------------------
# Compara confirmación GET con valores enviados (incluidas claves solo en RAM).
# Ignora propiedades calculadas por Arr; categorías son conjuntos sin orden.
# Exige ID original al actualizar. Sin I/O, logs ni modificación de respuestas;
# Solo tras escritura 2xx admite la máscara oficial de apiKey: el acuse acredita
# el envío del secreto y GET comprueba campos visibles, no revela la clave.
# Sin acuse, una máscara no confirma escrituras ambiguas. Sin logs de secretos.
# ------------------------------------------------------------
def _indexer_matches(actual, expected, expected_id=None, *, acknowledged=False):
    if not actual or (expected_id is not None and actual.get("id") != expected_id):
        return False
    keys = ("name", "implementation", "configContract", "enableRss", "enableAutomaticSearch",
            "enableInteractiveSearch", "priority")
    if any(type(actual.get(key)) is not type(expected[key]) or actual.get(key) != expected[key] for key in keys):
        return False
    fields = actual.get("fields")
    if not isinstance(fields, list) or any(not isinstance(field, dict) for field in fields):
        return False
    values = {field.get("name"): field.get("value") for field in fields}
    if len(values) != len(fields):
        return False
    for field in expected["fields"]:
        value, wanted = values.get(field["name"]), field["value"]
        if acknowledged and field["name"] == "apiKey" and value == "********":
            continue
        if isinstance(wanted, list):
            if not isinstance(value, list) or any(type(item) is not int for item in value) or sorted(value) != sorted(wanted):
                return False
        elif type(value) is not type(wanted) or value != wanted:
            return False
    return True


# ------------------------------------------------------------
# Relee Arr tras una escritura ambigua y compara todos los campos administrados.
# Recibe payload esperado e ID opcional; devuelve bool, sin reintentar POST/PUT.
# Espera breve solo en este camino; errores de lectura se propagan al caller.
# ------------------------------------------------------------
async def _confirm_existing_after_ambiguous_sync(clean_app_url: str, headers: dict, clean_kitsunarr_url: str, expected: dict, expected_id=None) -> bool:
    await asyncio.sleep(2.0)
    existing_indexer = await _find_existing_kitsunarr_indexer(clean_app_url, headers, clean_kitsunarr_url)
    return _indexer_matches(existing_indexer, expected, expected_id)

# ------------------------------------------------------------
# Reserva un único registro por proceso sin acumular peticiones; recibe tipo,
# URLs y claves, devuelve resultado del helper o error seguro de ocupado/plazo.
# El lock O(1) evita altas duplicadas concurrentes y se libera ante error/cancel.
# Deadline incluye lecturas, escritura y confirmación; no reintenta mutaciones.
# No escribe DB local y no programa tareas; varios procesos no comparten lock.
# ------------------------------------------------------------
async def sync_indexer_to_arr(app_type: str, app_url: str, app_api_key: str, kitsunarr_url: str, kitsunarr_api_key: str) -> dict:
    if _sync_lock.locked():
        return registration_error("busy")
    async with _sync_lock:
        try:
            async with asyncio.timeout(SYNC_DEADLINE):
                return await _sync_indexer_to_arr(app_type, app_url, app_api_key, kitsunarr_url, kitsunarr_api_key)
        except TimeoutError:
            return registration_error("unconfirmed")


# ------------------------------------------------------------
# Sincroniza Kitsunarr en Sonarr/Radarr como indexador Torznab. Recibe tipo,
# URLs y claves, devuelve success/error y crea o actualiza la entrada con un
# AsyncClient cerrado; confirma por GET los campos guardados incluso tras 2xx.
# Ante respuesta ambigua no basta la existencia anterior. Valida URLs/claves
# con el contrato administrativo M3; sin proxy heredado ni redirects.
# Nunca registra payloads, bodies, headers ni credenciales y reduce excepciones a
# operación/tipo/status. Devuelve códigos de registration_error y clasifica
# validación remota solo por nombre de campo mediante _validation_code.
# ------------------------------------------------------------
async def _sync_indexer_to_arr(app_type: str, app_url: str, app_api_key: str, kitsunarr_url: str, kitsunarr_api_key: str) -> dict:
    try:
        if app_type not in ("sonarr", "radarr"):
            raise SonarrError("configuration")
        clean_app_url = normalize_sonarr_url(app_url)
        clean_kitsunarr_url = normalize_sonarr_url(kitsunarr_url, strip_api_suffix=False)
        validate_api_key(app_api_key)
        validate_api_key(kitsunarr_api_key)
    except SonarrError:
        return registration_error("configuration")
    
    headers = {
        "X-Api-Key": app_api_key,
        "Content-Type": "application/json"
    }
    
    fields = [
        {"name": "baseUrl", "value": clean_kitsunarr_url},
        {"name": "apiPath", "value": "/api"},
        {"name": "apiKey", "value": kitsunarr_api_key}
    ]
    
    if app_type == "sonarr":
        fields.extend([
            {"name": "categories", "value": [5000, 5030, 5040, 5070]},
            {"name": "animeCategories", "value": [5070]},
            {"name": "animeStandardFormatSearch", "value": False},
        ])
    else:
        fields.extend([
            {"name": "categories", "value": [2000, 2030, 2040, 2045]}
        ])
    
    payload = {
        "enableRss": True,
        "enableAutomaticSearch": True,
        "enableInteractiveSearch": True,
        "supportsRss": True,
        "supportsSearch": True,
        "protocol": "torrent",
        "priority": 25,
        "name": "KITSUNARR",
        "fields": fields,
        "implementationName": "Torznab",
        "implementation": "Torznab",
        "configContract": "TorznabSettings"
    }

    sync_keys = [
        "enableRss",
        "enableAutomaticSearch",
        "enableInteractiveSearch",
        "supportsRss",
        "supportsSearch",
        "protocol",
        "priority",
        "name",
        "implementationName",
        "implementation",
        "configContract",
    ]

    write_attempted, expected_id = False, None
    try:
        arr_timeout = httpx.Timeout(60.0, connect=10.0)
        async with httpx.AsyncClient(timeout=arr_timeout, trust_env=False, follow_redirects=False) as client:
            resp = await client.get(f"{clean_app_url}/api/v3/indexer", headers=headers)
            resp.raise_for_status()
            
            existing_indexers = resp.json()
            existing_indexer = _select_existing_indexer(existing_indexers, clean_kitsunarr_url)
            
            if existing_indexer:
                existing_fields = {f.get("name"): f for f in existing_indexer.get("fields", []) if f.get("name")}
                for field in fields:
                    existing_fields[field["name"]] = {"name": field["name"], "value": field["value"]}

                for key in sync_keys:
                    existing_indexer[key] = payload[key]
                existing_indexer["fields"] = list(existing_fields.values())
                
                expected_id = existing_indexer['id']
                write_attempted = True
                put_resp = await client.put(f"{clean_app_url}/api/v3/indexer/{expected_id}", json=existing_indexer, headers=headers)
                put_resp.raise_for_status()
            else:
                write_attempted = True
                post_resp = await client.post(f"{clean_app_url}/api/v3/indexer", json=payload, headers=headers)
                post_resp.raise_for_status()
            confirmed = await _find_existing_kitsunarr_indexer(clean_app_url, headers, clean_kitsunarr_url)
            if not _indexer_matches(confirmed, payload, expected_id, acknowledged=True):
                return registration_error("unconfirmed")
            logger.info("✅ Registro Arr confirmado | app=%s | operación=%s", app_type,
                        "actualizar" if expected_id is not None else "crear", extra={"category": "ARR"})
            return {"success": True}
            
    except httpx.HTTPStatusError as e:
        logger.error(
            "❌ ARR rechazó la sincronización del indexador | app=%s | http=%s",
            app_type.upper(),
            e.response.status_code,
            extra={"category": "ARR"},
        )
        
        try:
            if write_attempted and e.response.status_code >= 500 and await _confirm_existing_after_ambiguous_sync(clean_app_url, headers, clean_kitsunarr_url, payload, expected_id):
                logger.warning(
                    f"⚠️ [{app_type.upper()}] ARR devolvió un error tras la prueba interna, "
                    "pero se confirmó que los valores solicitados quedaron guardados."
                )
                return {
                    "success": True,
                    "warning": "ARR guardó el indexador, aunque devolvió una advertencia durante la prueba interna."
                }
        except Exception:
            pass

        status = e.response.status_code
        if status in (401, 403):
            return registration_error("auth")
        if status == 429:
            return registration_error("rate_limited")
        if status == 400 and write_attempted:
            return registration_error(_validation_code(e.response))
        if status == 404 or 300 <= status < 400:
            return registration_error("protocol")
        return registration_error("unconfirmed" if write_attempted else "unavailable")
    except Exception as e:
        try:
            if write_attempted and isinstance(e, httpx.RequestError) and await _confirm_existing_after_ambiguous_sync(clean_app_url, headers, clean_kitsunarr_url, payload, expected_id):
                logger.warning(
                    f"⚠️ [{app_type.upper()}] La sincronización terminó con una respuesta ambigua "
                    "de red, pero se confirmaron los valores guardados en ARR."
                )
                return {
                    "success": True,
                    "warning": "ARR aceptó el indexador, pero no confirmó la prueba interna antes del timeout."
                }
        except Exception:
            pass

        logger.error(
            "❌ Falló la comunicación al sincronizar el indexador | app=%s | motivo=%s",
            app_type.upper(),
            type(e).__name__,
            extra={"category": "ARR"},
        )
        if isinstance(e, RegistrationConflict):
            return registration_error("conflict")
        if isinstance(e, (ValueError, TypeError, AttributeError)):
            return registration_error("protocol")
        return registration_error("unconfirmed" if write_attempted else "unavailable")
