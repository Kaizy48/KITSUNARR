"""Escrituras relacionales M1, sin HTTP, commits propios ni engine global.

Todavía no se conectan a los writers legacy. El caller posee la transacción;
un IntegrityError requiere rollback del caller, como cualquier escritura SQL.
"""

from datetime import datetime, timezone

from sqlalchemy import update
from sqlmodel import Session, SQLModel

from core.database.models import Episode, Season, Series, TorrentCache, TorrentSeriesCandidate
from services.metadata.contracts import (
    CandidateData, EpisodeData, IdentityDecision,
    NormalizationDecision, SeasonData, SeriesData,
)

_RECORD_MODELS = {
    SeriesData: Series,
    SeasonData: Season,
    EpisodeData: Episode,
    CandidateData: TorrentSeriesCandidate,
}


# ------------------------------------------------------------
# Comprueba la conexión de la Session recibida y devuelve None. Rechaza usar
# este módulo con el engine legacy sin FKs; no crea/convierte esquema ni hace
# red. RuntimeError exige elegir un engine preparado; errores SQL se propagan.
# ------------------------------------------------------------
def _require_integrity(session: Session) -> None:
    enabled = session.connection().exec_driver_sql("PRAGMA foreign_keys").scalar()
    if enabled != 1:
        raise RuntimeError("El catálogo neutral requiere foreign_keys=ON por conexión.")


# ------------------------------------------------------------
# Recibe Session y DTO explícito; revalida sus campos, añade/flush una fila y
# devuelve el ORM con PK. No confirma transacción ni hace I/O remoto. Propaga
# ValidationError/IntegrityError; el caller revierte. No acepta modelos ORM,
# payloads arbitrarios ni model_construct como vía para eludir validación.
# ------------------------------------------------------------
def add_catalog_record(
    session: Session,
    data: SeriesData | SeasonData | EpisodeData | CandidateData,
) -> SQLModel:
    _require_integrity(session)
    model = _RECORD_MODELS.get(type(data))
    if model is None:
        raise TypeError("Se requiere un contrato de catálogo M1.")
    validated = type(data).model_validate(data.model_dump())
    row = model(**validated.model_dump())
    session.add(row)
    session.flush()
    return row


# ------------------------------------------------------------
# Aplica decisión de identidad a un GUID en la transacción del caller. Devuelve
# True si escribió; False ante ficha/revisión obsoleta o decisión manual protegida.
# Un None explícito desvincula, no borra series ni altera tracker/IA/qB. Comprueba
# maestro y procedencia; ID ausente lanza ValueError. Depende de FK, DTO y UPDATE
# condicional para no sobrescribir una decisión manual tomada por otra sesión.
# ------------------------------------------------------------
def apply_identity_decision(session: Session, torrent_guid: str, decision: IdentityDecision) -> bool:
    _require_integrity(session)
    decision = IdentityDecision.model_validate(decision.model_dump())
    series = session.get(Series, decision.series_id) if decision.series_id is not None else None
    if decision.series_id is not None and series is None:
        raise ValueError("La serie candidata no existe.")
    verified = series is not None and series.origin != "imported" and series.identity_verified_at is not None
    status = "not_found" if series is None else (
        "ready" if verified and decision.source != "imported" else "blocked"
    )
    statement = update(TorrentCache).where(
        TorrentCache.guid == torrent_guid,
        TorrentCache.identity_input_revision == decision.input_revision,
    )
    if decision.source != "manual":
        statement = statement.where(TorrentCache.identity_source != "manual")
    result = session.execute(statement.values(
        series_id=decision.series_id,
        identity_source=decision.source,
        identification_status=status,
        identity_updated_at=datetime.now(timezone.utc).replace(tzinfo=None),
        identification_attempt_count=0,
        identification_next_retry_at=None,
    ))
    return result.rowcount == 1


# ------------------------------------------------------------
# Aplica título/temporada normalizados (con el rango cubierto de una parte de
# temporada) y devuelve si escribió. Recibe una
# Session, GUID y DTO; conserva una elección manual ante escrituras automáticas.
# No toca snapshot, título Torznab legacy, identidad, arte ni telemetría. No
# confirma ni hace red; validación/SQL se propagan al caller para rollback.
# ------------------------------------------------------------
def apply_normalization_decision(session: Session, torrent_guid: str, decision: NormalizationDecision) -> bool:
    _require_integrity(session)
    decision = NormalizationDecision.model_validate(decision.model_dump())
    statement = update(TorrentCache).where(TorrentCache.guid == torrent_guid)
    if decision.source != "manual":
        statement = statement.where(TorrentCache.normalization_source != "manual")
    result = session.execute(statement.values(
        normalized_title=decision.normalized_title,
        parsed_season=decision.parsed_season,
        covered_episode_start=decision.covered_episode_start,
        covered_episode_end=decision.covered_episode_end,
        normalization_source=decision.source,
        normalization_status="ready" if decision.normalized_title is not None else "pending",
        normalization_updated_at=datetime.now(timezone.utc).replace(tzinfo=None),
        normalization_attempt_count=0,
        normalization_next_retry_at=None,
    ))
    return result.rowcount == 1
