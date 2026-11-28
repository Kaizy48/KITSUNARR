"""Exportación consistente e importación atómica del catálogo; sin red."""

from contextlib import contextmanager
import json

from sqlalchemy import select
from sqlmodel import Session

from core.app.catalog_format import (
    CatalogFormatError, COLLECTIONS, MAX_BYTES, MAX_RECORDS, PortableCandidate,
    PortableEpisode, PortableSeason, PortableSeries, PortableTorrent,
    canonical_bytes, decode_catalog, encode_catalog, strict_loads,
)
from core.app.catalog_legacy import adapt_legacy
from core.database.models import (
    Episode, Season, Series, SeriesSeasonAlias, TorrentCache, TorrentSeriesCandidate, TorrentCandidatePool,
)


# ------------------------------------------------------------
# Abre conexión propia y transacción real SQLite (lectura coherente o escritura
# BEGIN IMMEDIATE). En import activa FKs solo en esta conexión y restaura el
# valor antes de devolverla al pool. Caller recibe Session, sin commits internos;
# cualquier excepción del cuerpo revierte todo. No cambia esquema ni hace red;
# desconexión HTTP no detiene un thread SQLite ya iniciado.
# ------------------------------------------------------------
@contextmanager
def catalog_session(engine, *, write=False):
    with engine.connect() as connection:
        previous = connection.exec_driver_sql("PRAGMA foreign_keys").scalar()
        connection.rollback()
        try:
            if write:
                connection.exec_driver_sql("PRAGMA foreign_keys=ON")
                connection.commit()
                if connection.exec_driver_sql("PRAGMA foreign_keys").scalar() != 1:
                    raise CatalogFormatError("No se pudo activar la integridad relacional.")
                connection.rollback()
            connection.exec_driver_sql("BEGIN IMMEDIATE" if write else "BEGIN")
            with Session(bind=connection) as session:
                yield session
                session.flush()
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            if write:
                connection.exec_driver_sql(f"PRAGMA foreign_keys={int(previous)}")
                connection.commit()


# ------------------------------------------------------------
# Itera filas de una tabla por lotes de una, con conteo por tabla y presupuesto
# de lectura compartido en Session.info. Aborta antes de acumular más de 16 MiB
# de JSON de origen; cierra Result al salir. No exporta columnas automáticamente:
# model_dump solo mide memoria, la salida usa proyecciones DTO explícitas.
# ------------------------------------------------------------
def _rows(session, model):
    with session.execute(select(model).limit(MAX_RECORDS + 1)).yield_per(1) as result:
        for count, row in enumerate(result.scalars(), start=1):
            if count > MAX_RECORDS:
                raise CatalogFormatError("Demasiadas filas para un paquete de catálogo.")
            try:
                size = len(canonical_bytes(row.model_dump(mode="json")))
            except (TypeError, ValueError, UnicodeError):
                raise CatalogFormatError("Una fila de origen no es serializable dentro de los límites.") from None
            consumed = session.info.get("catalog_read_bytes", 0) + size
            if consumed > MAX_BYTES:
                raise CatalogFormatError("El origen supera el presupuesto de lectura de 16 MiB.")
            session.info["catalog_read_bytes"] = consumed
            yield row


# ------------------------------------------------------------
# Proyecta campos del contrato especificado desde ORM, excluyendo IDs de enlace
# que requieren conversión explícita. Sin I/O/mutación ni serialización libre.
# ------------------------------------------------------------
def _project(row, contract):
    return {field: getattr(row, field) for field in contract.model_fields if hasattr(row, field)}


# ------------------------------------------------------------
# Exporta las cinco colecciones activas en una única lectura consistente.
# Devuelve bytes versionados/limitados; no escribe ni descarga nada. Prioriza
# maestro neutral y conserva todas las fichas sin filtros
# IA/TVDB. Decisiones actuales explícitas, también vacías, prevalecen sobre
# campos compatibles antiguos; no se recupera autoridad de tablas retiradas.
# Contratos inválidos abortan export, no producen archivo parcial.
# Exporta hipótesis elegibles, no tombstones de rechazos/recomendaciones usadas.
# Ámbitos de aliases se incluyen como metadatos portables del maestro.
# ------------------------------------------------------------
def export_catalog(engine) -> bytes:
    with catalog_session(engine) as session:
        content = {name: [] for name in COLLECTIONS}
        torrents = list(_rows(session, TorrentCache))
        content['torrents'] = [_project(row, PortableTorrent) for row in torrents]
        masters = list(_rows(session, Series))
        ids = {row.id: row.tvdb_id for row in masters}
        by_tvdb = {}
        for row in masters:
            by_tvdb[row.tvdb_id] = _project(row, PortableSeries)
        for alias in _rows(session, SeriesSeasonAlias):
            target = by_tvdb.get(ids.get(alias.series_id))
            if target is None:
                raise CatalogFormatError('Alias con referencia de serie inválida.')
            target.setdefault('season_aliases', []).append(dict(title=alias.title,
                season_number=alias.season_number, scene_season_number=alias.scene_season_number))
        content["series"] = list(by_tvdb.values())
        pools = {row.torrent_guid: row for row in _rows(session, TorrentCandidatePool)}
        for source, target in zip(torrents, content["torrents"]):
            pool = pools.get(source.guid)
            target['candidate_hypotheses'] = [item for item in pool.candidates if item['tvdb_id'] not in pool.rejected
                ] if pool and pool.input_revision == source.identity_input_revision else []
            for field in ("normalized_title", "normalization_source"):
                target[field] = getattr(source, field)
            target["identity_source"] = source.identity_source
            # Solo el vínculo relacional actual viaja como identidad portable.
            if source.series_id is not None:
                if source.series_id not in ids:
                    raise CatalogFormatError("Existe una referencia local de serie inválida.")
                target["tvdb_id"] = ids[source.series_id]
            else:
                target["tvdb_id"] = None
        specs = (
            ("seasons", Season, PortableSeason, ("tvdb_id", "season_number")),
            ("episodes", Episode, PortableEpisode, ("tvdb_id", "season_number", "episode_number")),
            ("candidates", TorrentSeriesCandidate, PortableCandidate, ("torrent_guid", "tvdb_id")),
        )
        for name, model, contract, key_fields in specs:
            merged = {}
            for row in _rows(session, model):
                data = _project(row, contract)
                if row.series_id not in ids:
                    raise CatalogFormatError("Existe una referencia local de serie inválida.")
                data["tvdb_id"] = ids[row.series_id]
                merged[tuple(data[field] for field in key_fields)] = data
            content[name] = list(merged.values())
        return encode_catalog(content)


# ------------------------------------------------------------
# Prepara bytes nativos o legacy antes de cualquier escritura, validando ambos
# mediante el mismo contrato final. Devuelve DTO y tipo origen; no hace I/O.
# La conversión del legacy añade checksum local, no autentica el fichero origen.
# ------------------------------------------------------------
def prepare_import(raw: bytes):
    value = strict_loads(raw)
    if isinstance(value, dict) and value.get("type") == "torrent_catalog":
        return decode_catalog(raw), "torrent_catalog"
    try:
        return decode_catalog(encode_catalog(adapt_legacy(value))), "legacy_0.6.0"
    except (AttributeError, TypeError, KeyError) as error:
        raise CatalogFormatError("El formato legacy no es válido.") from error


# ------------------------------------------------------------
# Acumula un registro omitido y hasta 100 conflictos con claves portables.
# Muta solo el informe recibido, no DB; motivo fijo sin valores SQL/secretos.
# Todos los registros omitidos cuentan aunque se trunque el detalle.
# ------------------------------------------------------------
def _preserve(skipped, conflicts, collection, key, reason="existing_preserved"):
    skipped[collection] += 1
    if len(conflicts) < 100:
        conflicts.append({"collection": collection, "key": key, "reason": reason})


# ------------------------------------------------------------
# Copia histórica de relaciones permanece exportable, pero importarla no prueba
# que destino haya verificado su primer post. Solo rehydrate remoto recupera
# verified=True; no se importan decisiones derivadas/procedencia ejecutable.
# ------------------------------------------------------------
def imported_forum_metadata(value):
    if value is None:
        return None
    data = json.loads(value)
    if isinstance(data, dict) and isinstance(data.get('forum'), dict):
        data['forum']['verified'] = False
        return json.dumps(data, ensure_ascii=False, sort_keys=True)
    return value


# ------------------------------------------------------------
# Importa paquete validado a DB existente sin añadir columnas ni llamar servicios.
# Reserva escritura SQLite antes de consultar conflictos; merge_newer permite
# reemplazar campos portables de torrents estrictamente más recientes según
# last_scraped_at. Empates/sin fecha conservan destino. Sin flag inserta ausentes.
# Un único commit incluye dependencias; invalida revisiones ante sobrescritura.
# IDs Sonarr/PK se reconstruyen, identidad importada no se acredita. Devuelve
# conteos y conflictos acotados; fallo SQL revierte íntegramente.
# Recomendación Arr importada se conserva como candidato, pero pierde la marca:
# solo una nueva petición Sonarr en destino puede recomendarlo otra vez.
# Scopes de nuevos maestros se restauran con ellos, sin acreditar autoridad;
# los maestros existentes y sus scopes se preservan juntos.
# Observaciones foro importadas pierden acreditación hasta rehydrate.
# ------------------------------------------------------------
def import_catalog(engine, raw: bytes, *, merge_newer=False) -> dict:
    package, source = prepare_import(raw)
    added = {key: 0 for key in COLLECTIONS}
    skipped = {key: 0 for key in COLLECTIONS}
    updated = 0
    conflicts = []
    with catalog_session(engine, write=True) as session:
        ids, inserted_torrents = {}, set()
        for item in package.series:
            row = session.execute(select(Series).where(Series.tvdb_id == item.tvdb_id)).scalar_one_or_none()
            if row is None:
                row = Series(**item.model_dump(exclude={'season_aliases'}), origin="imported")
                session.add(row)
                session.flush()
                session.add_all([SeriesSeasonAlias(series_id=row.id, position=i, **scope.model_dump())
                                 for i, scope in enumerate(item.season_aliases)])
                added["series"] += 1
            else:
                _preserve(skipped, conflicts, "series", str(item.tvdb_id))
            ids[item.tvdb_id] = row.id
        for item in package.torrents:
            existing = session.get(TorrentCache, item.guid)
            if existing is not None:
                if not merge_newer or item.last_scraped_at is None or (
                        existing.last_scraped_at is not None and item.last_scraped_at <= existing.last_scraped_at):
                    _preserve(skipped, conflicts, "torrents", item.guid, 'destination_not_older')
                    continue
            data = item.model_dump(exclude={"tvdb_id", "candidate_hypotheses"})
            data['tracker_metadata_json'] = imported_forum_metadata(data.get('tracker_metadata_json'))
            data["series_id"] = ids.get(item.tvdb_id)
            data["identity_source"] = "manual" if item.identity_source == "manual" else "imported"
            data["identification_status"] = "blocked" if item.tvdb_id is not None else ("not_found" if item.identity_source == "manual" else "pending")
            data["normalization_source"] = "manual" if item.normalization_source == "manual" else "imported"
            data["normalization_status"] = "ready" if item.normalized_title else "pending"
            data["download_url"] = f"/api/download/{item.guid}_base"
            if existing is None:
                session.add(TorrentCache(**data))
                added["torrents"] += 1
            else:
                # Campos portables solamente: nunca copiar estado vivo del cliente.
                for key, value in data.items():
                    setattr(existing, key, value)
                existing.identity_input_revision += 1
                existing.identification_attempt_count = 0
                existing.identification_next_retry_at = None
                existing.normalization_attempt_count = 0
                existing.normalization_next_retry_at = None
                session.add(existing)
                for candidate in session.execute(select(TorrentSeriesCandidate).where(
                        TorrentSeriesCandidate.torrent_guid == item.guid)).scalars().all():
                    session.delete(candidate)
                updated += 1
            session.flush()
            pool = session.get(TorrentCandidatePool, item.guid)
            if pool is not None:
                session.delete(pool)
                session.flush()
            if item.candidate_hypotheses:
                session.add(TorrentCandidatePool(torrent_guid=item.guid,
                    input_revision=session.get(TorrentCache, item.guid).identity_input_revision,
                    candidates=[{**entry.model_dump(), 'query_recommended': False}
                                for entry in item.candidate_hypotheses]))
            inserted_torrents.add(item.guid)
        for name, model, key_fields in (
            ("seasons", Season, ("series_id", "season_number")),
            ("episodes", Episode, ("series_id", "season_number", "episode_number")),
            ("candidates", TorrentSeriesCandidate, ("torrent_guid", "series_id")),
        ):
            for item in getattr(package, name):
                data = item.model_dump(exclude={"tvdb_id"})
                data["series_id"] = ids[item.tvdb_id]
                portable_key = ":".join(str(item.tvdb_id if key == "series_id" else data[key]) for key in key_fields)
                if name == "candidates" and item.torrent_guid not in inserted_torrents:
                    _preserve(skipped, conflicts, name, portable_key, "existing_torrent_preserved")
                    continue
                statement = select(model)
                for key in key_fields:
                    statement = statement.where(getattr(model, key) == data[key])
                existing = session.execute(statement).scalar_one_or_none()
                if existing is not None:
                    _preserve(skipped, conflicts, name, portable_key)
                    continue
                if name == "episodes" and item.tvdb_episode_id is not None:
                    collision = session.execute(select(Episode).where(Episode.tvdb_episode_id == item.tvdb_episode_id)).first()
                    if collision:
                        raise CatalogFormatError("Un ID de episodio colisiona con otra serie o numeración del destino.")
                session.add(model(**data))
                session.flush()
                added[name] += 1
        if merge_newer:
            for item in package.torrents:
                row = session.get(TorrentCache, item.guid)
                row.identity_input_revision += 1
                if row.identity_source != 'manual':
                    row.identification_status = 'blocked'
                    row.identification_next_retry_at = None
                session.add(row)
    return {"source": source, "added": added, "updated_torrents": updated, "skipped": skipped, "conflicts": conflicts,
            "conflicts_truncated": sum(skipped.values()) > len(conflicts), "rehydration_started": False}
