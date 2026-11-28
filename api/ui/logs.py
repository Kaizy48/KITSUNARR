import asyncio
import logging
import re
from collections import Counter, deque
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query, Response

from core.app.logger import (
    LOG_BACKUP_COUNT,
    LOG_CATEGORIES,
    LOG_FILE,
    LOG_LEVELS,
    LOG_MAX_BYTES,
    infer_log_category,
    logger,
    normalize_log_category,
    sanitize_log_export_text,
    sanitize_log_text,
    strip_legacy_log_tags,
)

router = APIRouter(prefix="/api/ui/logs", tags=["UI Logs"])
LOG_READ_MAX_LINES = 10000
LOG_EXPORT_MAX_BYTES_PER_FILE = LOG_MAX_BYTES + (64 * 1024)
LOG_EXPORT_PREAMBLE = (
    "# KITSUNARR - Registro de diagnóstico censurado\n"
    "# Se han redactado credenciales conocidas, cabeceras sensibles, userinfo URL, "
    "tokens e IPv4/IPv6.\n"
    "# Revisa manualmente el contenido antes de compartirlo: los datos sensibles "
    "escritos como texto libre pueden no ser reconocibles automáticamente.\n"
)
_STRUCTURED_LOG_RE = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) - "
    r"\[(?P<level>[A-Z]+)\] - \[(?P<category>[A-Z_]+)\] - (?P<message>.*)$"
)
_LEGACY_LOG_RE = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) - "
    r"\[(?P<level>[A-Z]+)\] - (?P<message>.*)$"
)


# ------------------------------------------------------------
# Convierte una línea nueva o histórica en un evento. Recibe texto, devuelve un
# dict timestamp/level/category/message o None; no hace I/O y toma la severidad
# solo de la cabecera real. Sanea de nuevo el mensaje y usa inferencia cerrada
# para logs legacy sin permitir categorías arbitrarias.
# ------------------------------------------------------------
def _parse_log_line(line: str) -> dict | None:
    raw_line = str(line or "").rstrip("\r\n")
    match = _STRUCTURED_LOG_RE.match(raw_line)
    if match:
        level = match.group("level") if match.group("level") in LOG_LEVELS else "INFO"
        return {
            "timestamp": match.group("timestamp"),
            "level": level,
            "category": normalize_log_category(match.group("category")),
            "message": sanitize_log_text(match.group("message")),
        }

    match = _LEGACY_LOG_RE.match(raw_line)
    if not match:
        return None
    level = match.group("level") if match.group("level") in LOG_LEVELS else "INFO"
    message = sanitize_log_text(match.group("message"))
    return {
        "timestamp": match.group("timestamp"),
        "level": level,
        "category": infer_log_category(message),
        "message": strip_legacy_log_tags(message),
    }


# ------------------------------------------------------------
# Lee una ventana acotada del log activo y agrupa continuaciones heredadas.
# Recibe un Path, devuelve eventos cronológicos; hace I/O síncrono pensado para
# asyncio.to_thread, usa deque O(1) de máximo 10.000 líneas y tolera rotación,
# ausencia, bytes inválidos y trazas multilínea sin lanzar al endpoint.
# ------------------------------------------------------------
def _read_log_events(log_path: Path) -> list[dict]:
    if not log_path.is_file():
        return []
    try:
        with log_path.open("r", encoding="utf-8", errors="replace") as handle:
            lines = deque(handle, maxlen=LOG_READ_MAX_LINES)
    except OSError:
        return []

    events: list[dict] = []
    for line in lines:
        parsed = _parse_log_line(line)
        if parsed:
            events.append(parsed)
            continue
        continuation = sanitize_log_text(line)
        if continuation and events:
            events[-1]["message"] = sanitize_log_text(f"{events[-1]['message']} {continuation}")
    return events


# ------------------------------------------------------------
# Serializa un evento al formato de texto compatible con clientes antiguos.
# Recibe un dict parseado, devuelve una sola línea ya saneada y no hace I/O. Los
# campos nivel/categoría vuelven a pasar por listas cerradas antes de insertarse.
# ------------------------------------------------------------
def _event_to_log_line(event: dict) -> str:
    level = event.get("level") if event.get("level") in LOG_LEVELS else "INFO"
    category = normalize_log_category(event.get("category"))
    return (
        f"{event.get('timestamp', '')} - [{level}] - [{category}] - "
        f"{sanitize_log_text(event.get('message', ''))}"
    )


# ------------------------------------------------------------
# Filtra eventos estructurados. Recibe colección, nivel/categoría/query y límite,
# devuelve los últimos resultados manteniendo orden cronológico; no muta la
# entrada ni hace I/O. Los filtros inválidos se comportan como TODOS y la
# búsqueda es case-insensitive sobre categoría y mensaje.
# ------------------------------------------------------------
def _filter_log_events(
    events: list[dict],
    *,
    level: str | None = None,
    category: str | None = None,
    query: str | None = None,
    limit: int = 150,
) -> list[dict]:
    normalized_level = str(level or "").strip().upper()
    if normalized_level not in LOG_LEVELS:
        normalized_level = ""
    normalized_category = normalize_log_category(category) if category else ""
    if normalized_category == "GENERAL" and str(category or "").strip().upper() != "GENERAL":
        normalized_category = ""
    normalized_query = str(query or "").strip().casefold()

    filtered = []
    for event in events:
        if normalized_level and event.get("level") != normalized_level:
            continue
        if normalized_category and event.get("category") != normalized_category:
            continue
        if normalized_query:
            haystack = f"{event.get('category', '')} {event.get('message', '')}".casefold()
            if normalized_query not in haystack:
                continue
        filtered.append(event)
    return filtered[-limit:]


# ------------------------------------------------------------
# Trunca de forma coordinada el handler activo y elimina sus backups rotados.
# No recibe datos y devuelve None; se ejecuta en thread, adquiere los locks de
# logging, hace flush/seek/truncate y borra solo `kitsunarr.log.N` conocidos. Los
# errores se propagan para que el endpoint responda de forma genérica.
# ------------------------------------------------------------
def _clear_log_files() -> None:
    handlers = [handler for handler in logger.handlers if isinstance(handler, logging.FileHandler)]
    for handler in handlers:
        handler.acquire()
    try:
        for handler in handlers:
            handler.flush()
            if handler.stream:
                handler.stream.seek(0)
                handler.stream.truncate(0)
        active_path = Path(LOG_FILE)
        if not handlers:
            active_path.parent.mkdir(parents=True, exist_ok=True)
            active_path.write_text("", encoding="utf-8")
        for index in range(1, LOG_BACKUP_COUNT + 1):
            backup = Path(f"{LOG_FILE}.{index}")
            if backup.is_file():
                backup.unlink()
    finally:
        for handler in reversed(handlers):
            handler.release()


# ------------------------------------------------------------
# Construye la lista cerrada de ficheros que puede formar una exportación.
# Recibe la ruta activa fijada por configuración y devuelve backups del más
# antiguo al más reciente seguidos del activo; no hace I/O ni acepta nombres del
# cliente. Depende solo de LOG_BACKUP_COUNT y evita traversal o globs amplios.
# ------------------------------------------------------------
def _fixed_export_log_paths(active_path: Path) -> tuple[Path, ...]:
    backups = tuple(
        Path(f"{active_path}.{index}")
        for index in range(LOG_BACKUP_COUNT, 0, -1)
    )
    return (*backups, active_path)


# ------------------------------------------------------------
# Lee como máximo una ventana final de un fichero rotado. Recibe Path fijo y
# devuelve UTF-8 tolerante; hace I/O síncrono bajo el lock del handler, limita
# memoria incluso si un archivo fue manipulado y descarta la primera línea si la
# ventana comienza a mitad. Ausencia/errores se propagan al snapshot llamador.
# ------------------------------------------------------------
def _read_bounded_log_text(log_path: Path) -> str:
    with log_path.open("rb") as handle:
        handle.seek(0, 2)
        file_size = handle.tell()
        start = max(0, file_size - LOG_EXPORT_MAX_BYTES_PER_FILE)
        handle.seek(start)
        payload = handle.read(LOG_EXPORT_MAX_BYTES_PER_FILE)
    if start > 0:
        first_line_break = payload.find(b"\n")
        payload = payload[first_line_break + 1 :] if first_line_break >= 0 else b""
    return payload.decode("utf-8", errors="replace")


# ------------------------------------------------------------
# Toma una fotografía consistente del historial rotado disponible. Recibe la
# ruta activa interna y devuelve pares nombre/contenido solo para `.N` conocidos
# y el activo; hace flush y mantiene brevemente el lock del FileHandler mientras
# copia un máximo acotado, liberándolo siempre. No borra, renombra ni expone paths.
# ------------------------------------------------------------
def _snapshot_log_history(active_path: Path) -> list[tuple[str, str]]:
    resolved_active = active_path.resolve()
    handlers = [
        handler
        for handler in logger.handlers
        if isinstance(handler, logging.FileHandler)
        and Path(handler.baseFilename).resolve() == resolved_active
    ]
    for handler in handlers:
        handler.acquire()
    try:
        for handler in handlers:
            handler.flush()
        snapshot = []
        for log_path in _fixed_export_log_paths(active_path):
            if log_path.is_file():
                snapshot.append((log_path.name, _read_bounded_log_text(log_path)))
        return snapshot
    finally:
        for handler in reversed(handlers):
            handler.release()


# ------------------------------------------------------------
# Convierte el texto de un fichero en registros exportables de una sola línea.
# Recibe texto local y devuelve líneas censuradas; no hace I/O, agrupa trazas y
# continuaciones legacy con su cabecera para detectar secretos partidos entre
# líneas y depende de los regex de formato más sanitize_log_export_text.
# ------------------------------------------------------------
def _sanitize_export_records(log_text: str) -> list[str]:
    sanitized_records: list[str] = []
    pending_parts: list[str] = []
    for raw_line in str(log_text or "").splitlines():
        starts_event = bool(
            _STRUCTURED_LOG_RE.match(raw_line) or _LEGACY_LOG_RE.match(raw_line)
        )
        if starts_event and pending_parts:
            safe_record = sanitize_log_export_text(" ".join(pending_parts))
            if safe_record:
                sanitized_records.append(safe_record)
            pending_parts = []
        pending_parts.append(raw_line)
    if pending_parts:
        safe_record = sanitize_log_export_text(" ".join(pending_parts))
        if safe_record:
            sanitized_records.append(safe_record)
    return sanitized_records


# ------------------------------------------------------------
# Construye un archivo de diagnóstico nuevo desde la fotografía de logs. Recibe
# ruta activa interna y fecha UTC opcional, devuelve bytes UTF-8 con preámbulo,
# fuentes ordenadas y redacción fuerte; hace lectura acotada mediante
# _snapshot_log_history y nunca entrega los ficheros originales directamente.
# ------------------------------------------------------------
def _build_safe_log_export(
    active_path: Path,
    generated_at: datetime | None = None,
) -> bytes:
    export_time = generated_at or datetime.now(timezone.utc)
    sections = _snapshot_log_history(active_path)
    output_lines = [
        LOG_EXPORT_PREAMBLE.rstrip("\n"),
        f"# Generado en UTC: {export_time.astimezone(timezone.utc).isoformat()}",
    ]
    if not sections:
        output_lines.append("# No había eventos registrados en el historial disponible.")
    for source_name, log_text in sections:
        output_lines.append(f"# --- Fuente local: {source_name} ---")
        records = _sanitize_export_records(log_text)
        output_lines.extend(records or ["# Sin eventos legibles en este fichero."])
    return ("\n".join(output_lines).rstrip() + "\n").encode("utf-8")


# ------------------------------------------------------------
# Entrega eventos estructurados a la consola WebUI. Recibe filtros opcionales y
# límite 1..500, devuelve eventos, categorías, contadores y texto compatible;
# lee en un thread para no bloquear FastAPI, filtra antes de tomar los últimos N
# y no modifica archivos. Depende de los parsers cerrados de este módulo.
# ------------------------------------------------------------
@router.get("")
async def get_logs(
    level: str | None = Query(default=None),
    category: str | None = Query(default=None),
    query: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=150, ge=1, le=500),
):
    events = await asyncio.to_thread(_read_log_events, Path(LOG_FILE))
    filtered = _filter_log_events(
        events,
        level=level,
        category=category,
        query=query,
        limit=limit,
    )
    counts = Counter(event.get("level", "INFO") for event in events)
    available_categories = [
        item for item in LOG_CATEGORIES if any(event.get("category") == item for event in events)
    ]
    legacy_text = "\n".join(_event_to_log_line(event) for event in filtered)
    return {
        "success": True,
        "events": filtered,
        "logs": legacy_text or "Aún no hay eventos registrados.",
        "available_categories": available_categories,
        "counts": {level_name: counts.get(level_name, 0) for level_name in LOG_LEVELS},
        "total": len(filtered),
    }


# ------------------------------------------------------------
# Exporta una copia censurada del historial de logs. No recibe parámetros del
# cliente y devuelve un attachment UTF-8 generado en memoria con filename ASCII,
# no-store y nosniff; ejecuta snapshot/saneado en thread y nunca usa FileResponse
# sobre el original. Ante fallos registra solo el tipo y responde detalle genérico.
# ------------------------------------------------------------
@router.get("/export")
async def export_logs():
    export_time = datetime.now(timezone.utc)
    try:
        payload = await asyncio.to_thread(
            _build_safe_log_export,
            Path(LOG_FILE),
            export_time,
        )
    except Exception as error:
        logger.error(
            "No se pudo preparar la exportación censurada de eventos | motivo=%s",
            type(error).__name__,
            extra={"category": "SYSTEM"},
        )
        raise HTTPException(
            status_code=500,
            detail="No se pudo preparar la exportación de eventos.",
        ) from None

    filename = f"kitsunarr-diagnostico-{export_time.strftime('%Y%m%dT%H%M%SZ')}.log"
    return Response(
        content=payload,
        media_type="text/plain",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, no-store",
            "Pragma": "no-cache",
            "X-Content-Type-Options": "nosniff",
        },
    )


# ------------------------------------------------------------
# Vacía el registro activo y sus backups cuando el usuario lo confirma. No
# recibe datos, devuelve success/error genérico y ejecuta el I/O coordinado en
# un thread; nunca expone paths ni excepciones al cliente y registra el tipo de
# fallo en consola solo si la limpieza no pudo completarse.
# ------------------------------------------------------------
@router.delete("")
async def clear_logs():
    try:
        await asyncio.to_thread(_clear_log_files)
        return {"success": True}
    except Exception as error:
        logger.error(
            "No se pudo vaciar el registro de eventos | motivo=%s",
            type(error).__name__,
            extra={"category": "SYSTEM"},
        )
        return {"success": False, "error": "No se pudo vaciar el registro de eventos."}
