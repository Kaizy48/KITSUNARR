"""Escritura común del snapshot de búsqueda; sin HTTP ni decisiones de identidad."""

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import re

from core.database.models import TorrentCache
from core.app.indexers.snapshots import merge_tracker_metadata_json
from services.metadata.changes import inputs, invalidate_inputs


# ------------------------------------------------------------
# Convierte fecha ISO/RFC/datetime a UTC naive SQLite. Ausencia o formato inválido
# devuelve None sin inventar publicación/frescura. No I/O ni mutación.
# ------------------------------------------------------------
def snapshot_datetime(value):
    if value is None:
        return None
    try:
        if isinstance(value, datetime):
            parsed = value
        else:
            text = str(value).strip()
            try:
                parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
            except ValueError:
                parsed = parsedate_to_datetime(text)
        return parsed.astimezone(timezone.utc).replace(tzinfo=None) if parsed.tzinfo else parsed
    except (TypeError, ValueError, OverflowError):
        return None


# ------------------------------------------------------------
# Entero tracker SQLite no negativo, sin bool/float/coerción truncada. Cadenas
# decimales legacy son compatibles; centinelas de tamaño se excluyen con mínimo 2.
# Valores desconocidos/ilegales devuelven None y nunca borran observación válida.
# ------------------------------------------------------------
def snapshot_integer(value, *, minimum=0):
    if type(value) is int:
        number = value
    elif isinstance(value, str) and len(value.strip()) <= 19 and value.strip().isascii() and value.strip().isdecimal():
        number = int(value.strip())
    else:
        return None
    return number if minimum <= number <= 2**63 - 1 else None


# ------------------------------------------------------------
# Inserta/fusiona UNA ficha en Session del caller; devuelve fila y flags de alta/
# cambio, sin commit/HTTP. Caller debe serializar check+write (BEGIN IMMEDIATE),
# proyectar dentro de Session y confirmar después. GUID/source contradictorios
# fallan cerrado. Cache hit solo lee la fila vigente: una copia anterior no pisa
# rehydrate/ediciones concurrentes ni resucita un borrado. Snapshot remoto viejo
# tampoco retrocede frescura. Datos omitidos se conservan; vacíos observados sí
# reemplazan. Overrides, manuales, hash/qB e identificación son propiedad ajena;
# invalidate_inputs reabre solo lo automático cuando cambia contenido efectivo;
# archivos nuevos reabren normalización sin volver a identificar una serie ready.
# ------------------------------------------------------------
def upsert_search_snapshot(session, result, indexer_identifier, indexer_name, base_url):
    guid = result.get('guid')
    if not isinstance(guid, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}', guid):
        raise ValueError('GUID de búsqueda inválido.')
    row = session.get(TorrentCache, guid)
    if result.get('scraped_from_tracker') is False:
        if row is None:
            raise ValueError('La ficha cacheada ya no existe; repetir búsqueda.')
        return row, False, False

    source_guid = str(result.get('source_guid') or '').strip() or None
    if row and row.source_guid and source_guid and row.source_guid != source_guid:
        raise ValueError('Identidad tracker contradictoria para el GUID.')
    scraped_at = snapshot_datetime(result.get('last_scraped_at'))
    if row and scraped_at and row.last_scraped_at and scraped_at < snapshot_datetime(row.last_scraped_at):
        return row, False, False

    created = row is None
    before_inputs = inputs(row)
    if created:
        title = str(result.get('original_title') or result.get('title') or f'Torrent {guid}')
        row = TorrentCache(guid=guid, source_guid=source_guid,
            original_title=title, enriched_title=str(result.get('title') or title),
            tracker_title=result.get('tracker_title') or title,
            indexer=indexer_identifier, fansub_name=indexer_name,
            download_url=f'{base_url}/api/download/{guid}_base')
        session.add(row)
    before_fields = row.model_dump()

    values = {field: result.get(field) for field in (
        'tracker_title', 'description', 'poster_url', 'forum_url',
        'screenshots_json', 'file_entries_json', 'raw_filenames', 'tags')}
    values.update(source_guid=source_guid,
        original_title=result.get('original_title') or None,
        enriched_title=result.get('title') or None,
        fansub_name=result.get('fansub_name') or result.get('fansub') or indexer_name,
        published_at=snapshot_datetime(result.get('published_at') or result.get('publish_date')),
        size_bytes=snapshot_integer(result.get('size_bytes'), minimum=2),
        tracker_seeders=snapshot_integer(result.get('tracker_seeders', result.get('seeders'))),
        tracker_leechers=snapshot_integer(result.get('tracker_leechers', result.get('leechers'))))
    for field, value in values.items():
        if value is not None or field == 'forum_url' and field in (result.get('observed_fields') or ()):
            setattr(row, field, value)

    metadata = result.get('tracker_metadata')
    if metadata is None and result.get('tracker_metadata_json') is not None:
        try:
            metadata = json.loads(result['tracker_metadata_json'])
        except (TypeError, ValueError):
            metadata = None
    if isinstance(metadata, dict):
        row.tracker_metadata_json = merge_tracker_metadata_json(row.tracker_metadata_json, metadata)

    freeleech = result.get('freeleech_present', result.get('tracker_freeleech'))
    if type(freeleech) is bool:
        row.tracker_freeleech = freeleech
        if not freeleech:
            row.freeleech_until = None
        elif 'freeleech_until' in result:
            row.freeleech_until = snapshot_datetime(result['freeleech_until'])
    elif snapshot_datetime(result.get('freeleech_until')) is not None:
        row.freeleech_until = snapshot_datetime(result['freeleech_until'])

    if result.get('scraped_from_tracker') is True:
        scraped_at = scraped_at or datetime.now(timezone.utc).replace(tzinfo=None)
    if scraped_at is not None:
        row.last_scraped_at = scraped_at
    revision = snapshot_integer(result.get('scrape_revision'))
    if revision is not None:
        row.scrape_revision = max(row.scrape_revision, revision)
    invalidate_inputs(session, row, before_inputs)
    if not created and before_fields.get('file_entries_json') != row.file_entries_json and row.normalization_source != 'manual':
        row.normalization_status = 'pending'
        row.normalization_next_retry_at = None
    updated = not created and before_fields != row.model_dump()
    session.add(row)
    session.flush()
    return row, created, updated
