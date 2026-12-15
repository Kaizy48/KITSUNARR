"""Normalización: lectura/cálculo/commit guardado, sin credenciales ni red."""

from dataclasses import dataclass, field
import hashlib
import json
from sqlmodel import select
from sqlalchemy import case

from core.app.catalog_io import catalog_session
from core.database.catalog import apply_normalization_decision
from core.database.models import TorrentCache
from services.metadata.normalization import normalize_release


@dataclass(frozen=True)
class NormalizationSnapshot:
    guid: str
    fingerprint: bytes = field(repr=False)
    title: str = field(repr=False)
    description: str = field(repr=False)
    manual: bool
    status: str = "pending"


# ------------------------------------------------------------
# Huella efímera de inputs y propiedad/estado de normalización. Incluye revisión
# general para invalidaciones explícitas; identidad manual no impide normalizar.
# Incluye archivos/vínculo, fecha y metadatos del foro (año de la obra) para
# descartar temporadas calculadas con inputs viejos;
# ignora telemetría/frescura sin cambios de contenido. Sin I/O ni texto en logs.
# ------------------------------------------------------------
def _fingerprint(row):
    fields = ("original_title", "tracker_title", "description", "description_override",
              "normalized_title", "parsed_season", "normalization_source",
              "normalization_status", "normalization_updated_at", "normalization_attempt_count",
              "normalization_next_retry_at", "identity_input_revision", "file_entries_json",
              "series_id", "identification_status", "published_at", "tracker_metadata_json")
    payload = {name: getattr(row, name) for name in fields}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str,
                                     ensure_ascii=True).encode()).digest()


# ------------------------------------------------------------
# Copia entradas efectivas y guarda de una ficha; None si falta. La descripción
# manual vacía prevalece sobre tracker. Cierra sesión antes del cálculo y no
# exige configuración Sonarr/IA; incluye estado para selección, sin modificarlo.
# ------------------------------------------------------------
def prepare_normalization(engine, guid):
    with catalog_session(engine) as session:
        row = session.get(TorrentCache, guid)
        if row is None:
            return None
        return NormalizationSnapshot(guid, _fingerprint(row),
            row.original_title or row.tracker_title or "",
            row.description_override if row.description_override is not None else row.description or "",
            row.normalization_source == "manual", row.normalization_status)


# ------------------------------------------------------------
# Recalcula decisión pura desde snapshot cerrado y la confirma solo si inputs,
# revisión y propiedad siguen iguales bajo BEGIN IMMEDIATE/FKs. Manual o borrado
# devuelve False; error de validación/SQL propaga con rollback, sin texto remoto.
# Rango/conflicto/vacío queda blocked terminal, no pending infinito. Solo modifica
# columnas de normalización vía core.database.catalog; conserva identidad, lote, tracker y qB.
# No admite DTO arbitrario ni salida IA para escribir una temporada inventada.
# Identidad ready existente contrasta temporada/nombre mediante normalized_decision;
# especialmente permite normalizar una identidad manual sin volver a identificar.
# ------------------------------------------------------------
def commit_normalization(engine, snapshot):
    if snapshot.manual:
        return False
    result = normalize_release(snapshot.title, snapshot.description)
    with catalog_session(engine, write=True) as session:
        row = session.get(TorrentCache, snapshot.guid)
        if (row is None or row.normalization_source == "manual"
                or _fingerprint(row) != snapshot.fingerprint):
            return False
        if row.series_id and row.identification_status == "ready":
            from services.metadata.identity_store import normalized_decision
            decision, review = normalized_decision(session, snapshot.title, snapshot.description, row.series_id, torrent=row)
        else:
            decision, review = result.decision, result.needs_review
        if not apply_normalization_decision(session, snapshot.guid, decision):
            return False
        if review:
            session.refresh(row)
            row.normalization_status = "blocked"
            session.add(row)
        return True


# ------------------------------------------------------------
# Lista hasta 50 normalizaciones pendientes no manuales. Sin red/mutación;
# terminales no se seleccionan aunque la identificación esté bloqueada. Priority
# y exclude solo ordenan trabajo elegible, nunca reinician decisiones.
# ------------------------------------------------------------
def pending_normalizations(engine, *, preferred=(), exclude=()):
    with catalog_session(engine) as session:
        return list(session.exec(select(TorrentCache.guid).where(
            TorrentCache.normalization_source != "manual",
            TorrentCache.normalization_status == "pending", TorrentCache.guid.not_in(tuple(exclude)))
            .order_by(case((TorrentCache.guid.in_(tuple(preferred)[:500]), 0), else_=1), TorrentCache.guid).limit(50)))


# ------------------------------------------------------------
# Una entrada inválida termina blocked bajo la misma guarda, evitando ciclos.
# No borra título previo ni snapshot; False si edición/borrado invalidó el cálculo.
# ------------------------------------------------------------
def block_normalization(engine, snapshot):
    with catalog_session(engine, write=True) as session:
        row = session.get(TorrentCache, snapshot.guid)
        if row is None or row.normalization_source == "manual" or _fingerprint(row) != snapshot.fingerprint:
            return False
        row.normalization_status = "blocked"
        row.normalization_next_retry_at = None
        session.add(row)
        return True
