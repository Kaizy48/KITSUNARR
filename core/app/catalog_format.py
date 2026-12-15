"""Formato portable torrent_catalog v2: validación offline y límites de entrada."""

import hashlib
import json
import math
import re
from datetime import date, datetime, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_serializer, field_validator, model_validator

MAX_BYTES = 16 * 1024 * 1024
MAX_RECORDS = 20000
COLLECTIONS = ("series", "seasons", "episodes", "torrents", "candidates")
JSON_FIELDS = {
    "screenshots_json": list, "tracker_metadata_json": dict, "file_entries_json": list,
    "raw_filenames": list, "rename_mapping": dict, "tags": list, "tags_override": list,
}
Identifier = Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
Counter = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]
SeasonNumber = Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)]
Source = Literal["manual", "automatic", "imported"]
Text = Annotated[str, Field(max_length=50000)]
Title = Annotated[str, Field(min_length=1, max_length=2000)]
_SENSITIVE_KEY = re.compile(r"(?i)^(api_?key|password|passwd|cookie|authorization|token|passkey|secret|secrets|sonarr_key)$")
_SENSITIVE_TEXT = re.compile(r"(?i)(?:api_?key|password|passkey|token|authorization|cookie)\s*[=:]|https?://[^/\s]+@")


class CatalogFormatError(ValueError):
    """Error público controlado que no incluye el contenido rechazado."""


# ------------------------------------------------------------
# Recibe pares JSON y devuelve dict sin claves repetidas. Callback de loads;
# sin I/O. Rechaza ambigüedad con error fijo, nunca refleja valores del archivo.
# ------------------------------------------------------------
def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CatalogFormatError("El JSON contiene claves duplicadas.")
        result[key] = value
    return result


# ------------------------------------------------------------
# Callback del parser para NaN/Infinity: siempre falla sin revelar la entrada.
# Sin efectos ni I/O; strict_loads lo usa para exigir JSON estándar.
# ------------------------------------------------------------
def _invalid_constant(value):
    raise CatalogFormatError("El JSON contiene números no finitos.")


# ------------------------------------------------------------
# Valida bytes UTF-8, tamaño y profundidad antes de deserializar. Devuelve valor
# JSON; rechaza duplicados/no finitos/sintaxis con error seguro. No hace I/O.
# La exploración léxica cuenta anidación fuera de strings, sin recursión.
# ------------------------------------------------------------
def strict_loads(raw: bytes):
    if len(raw) > MAX_BYTES:
        raise CatalogFormatError("El archivo supera 16 MiB.")
    depth, quoted, escaped = 0, False, False
    for char in raw:
        if quoted:
            if escaped:
                escaped = False
            elif char == 92:
                escaped = True
            elif char == 34:
                quoted = False
        elif char == 34:
            quoted = True
        elif char in (91, 123):
            depth += 1
            if depth > 24:
                raise CatalogFormatError("El JSON supera la profundidad permitida.")
        elif char in (93, 125):
            depth -= 1
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except (UnicodeError, ValueError, RecursionError) as error:
        raise CatalogFormatError("El archivo no contiene JSON UTF-8 válido y acotado.") from error


# ------------------------------------------------------------
# Recorre JSON con límite global de nodos y detecta claves/URLs sensibles
# conocidas. Devuelve None o falla cerrado. No modifica datos ni hace I/O;
# no es anonimización de texto libre ni autorización para descargar URLs.
# ------------------------------------------------------------
def check_content(value) -> None:
    pending, count = [value], 0
    while pending:
        item = pending.pop()
        count += 1
        if count > 250000:
            raise CatalogFormatError("El JSON contiene demasiados elementos.")
        if isinstance(item, dict):
            if any(_SENSITIVE_KEY.fullmatch(key) for key in item):
                raise CatalogFormatError("El catálogo contiene campos sensibles no permitidos.")
            pending.extend(item.values())
            pending.extend(item.keys())
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeError:
                raise CatalogFormatError("El catálogo contiene texto Unicode inválido.") from None
            if _SENSITIVE_TEXT.search(item):
                raise CatalogFormatError("El catálogo contiene posibles credenciales; revise el archivo localmente.")
        elif isinstance(item, float) and not math.isfinite(item):
            raise CatalogFormatError("El catálogo contiene números no finitos.")


# ------------------------------------------------------------
# Serializa JSON canónico a bytes acotados. No escribe archivos; comprueba cada
# fragmento para no construir una respuesta ilimitada. TypeError/ValueError
# indican datos no serializables; CatalogFormatError indica límite de tamaño.
# ------------------------------------------------------------
def canonical_bytes(value) -> bytes:
    output = bytearray()
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    for chunk in encoder.iterencode(value):
        encoded = chunk.encode("utf-8")
        if len(output) + len(encoded) > MAX_BYTES:
            raise CatalogFormatError("El catálogo supera 16 MiB.")
        output.extend(encoded)
    return bytes(output)


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_default=True)

    # ------------------------------------------------------------
    # Rechaza timestamps numéricos/coerciones y títulos vacíos antes de tipar.
    # Acepta ISO textual o objetos temporales ORM; no modifica texto ni fechas.
    # ValueError se traduce a error de formato por encode/decode; sin I/O.
    # ------------------------------------------------------------
    @field_validator("*", mode="before")
    @classmethod
    def validate_scalar_shape(cls, value, info):
        instants = {"exported_at", "published_at", "first_seen_at", "last_scraped_at", "freeleech_until"}
        calendars = {"first_aired", "air_date"}
        if value is not None and info.field_name in instants | calendars:
            allowed = (str, datetime) if info.field_name in instants else (str, date)
            if not isinstance(value, allowed) or (isinstance(value, str) and value.isdecimal()):
                raise ValueError("La fecha debe ser ISO 8601, no un timestamp numérico.")
        if info.field_name == "title" and isinstance(value, str) and not value.strip():
            raise ValueError("El título no puede estar vacío.")
        return value

    # ------------------------------------------------------------
    # Convierte instantes recibidos a UTC naive para SQLite sin alterar texto
    # ni fechas de calendario. Validador puro de los campos ya tipados.
    # ------------------------------------------------------------
    @field_validator("*", mode="after")
    @classmethod
    def normalize_utc(cls, value):
        if isinstance(value, datetime) and value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value

    # ------------------------------------------------------------
    # Serializa instantes como UTC explícito; delega el resto al serializador
    # Pydantic. Solo afecta JSON portable, no al datetime guardado en SQLite.
    # Sin efectos ni red; las fechas de calendario conservan YYYY-MM-DD.
    # ------------------------------------------------------------
    @field_serializer("*", mode="wrap", when_used="json")
    def serialize_utc(self, value, handler):
        if isinstance(value, datetime):
            return value.replace(tzinfo=timezone.utc).isoformat()
        return handler(value)


class PortableSeasonAlias(Record):
    title: Annotated[str, Field(min_length=1, max_length=500)]
    season_number: SeasonNumber | None = None
    scene_season_number: SeasonNumber | None = None


class PortableSeries(Record):
    tvdb_id: Identifier
    tmdb_id: Identifier | None = None
    imdb_id: str | None = Field(default=None, max_length=32, pattern=r"^tt\d+$")
    title: Title
    aliases: list[Title] = Field(default_factory=list, max_length=200)
    season_aliases: list[PortableSeasonAlias] = Field(default_factory=list, max_length=200)
    overview: Text | None = None
    overview_language: str | None = Field(default=None, max_length=35)
    poster_url: str | None = Field(default=None, max_length=2048)
    banner_url: str | None = Field(default=None, max_length=2048)
    first_aired: date | None = None
    status: str | None = Field(default=None, max_length=80)


class PortableSeason(Record):
    tvdb_id: Identifier
    season_number: SeasonNumber
    title: Title | None = None
    overview: Text | None = None
    overview_language: str | None = Field(default=None, max_length=35)
    poster_url: str | None = Field(default=None, max_length=2048)


class PortableEpisode(Record):
    tvdb_id: Identifier
    season_number: SeasonNumber
    episode_number: Counter
    tvdb_episode_id: Identifier | None = None
    absolute_number: Counter | None = None
    scene_season_number: SeasonNumber | None = None
    scene_episode_number: Counter | None = None
    scene_absolute_number: Counter | None = None
    title: Title | None = None
    overview: Text | None = None
    overview_language: str | None = Field(default=None, max_length=35)
    air_date: date | None = None
    finale_type: Literal["midseason", "season", "series"] | None = None


class PortableScreenshot(Record):
    thumbnail_url: str = Field(min_length=1, max_length=2048)
    gallery_url: str | None = Field(default=None, max_length=2048)
    alt: str | None = Field(default=None, max_length=300)


class PortableFile(Record):
    path: str = Field(min_length=1, max_length=4096)
    size_bytes: Counter | None = None


class PortableHypothesis(Record):
    tvdb_id: Identifier
    title: Title
    aliases: list[Title] = Field(default_factory=list, max_length=200)
    year: int | None = Field(default=None, strict=True, ge=1, le=9999)
    query_recommended: bool = Field(default=False, strict=True)


class PortableTorrent(Record):
    guid: str = Field(min_length=1, max_length=300, pattern=r"^[A-Za-z0-9_-]+$")
    source_guid: str | None = Field(default=None, max_length=300)
    indexer: str = Field(default="unionfansub", min_length=1, max_length=100)
    info_hash: str | None = Field(default=None, pattern=r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")
    tracker_title: Title | None = None
    fansub_name: Title | None = None
    original_title: Title
    enriched_title: Title
    description: Text | None = None
    description_override: Text | None = None
    poster_url: str | None = Field(default=None, max_length=2048)
    forum_url: str | None = Field(default=None, max_length=2048)
    screenshots_json: str | None = Field(default=None, max_length=250000)
    tracker_metadata_json: str | None = Field(default=None, max_length=250000)
    file_entries_json: str | None = Field(default=None, max_length=2000000)
    size_bytes: Annotated[int, Field(strict=True, gt=1, le=2**63 - 1)] | None = None
    published_at: datetime | None = None
    first_seen_at: datetime
    last_scraped_at: datetime | None = None
    scrape_revision: Counter = 0
    tracker_freeleech: Annotated[bool, Field(strict=True)] | None = None
    freeleech_until: datetime | None = None
    tracker_seeders: Counter | None = None
    tracker_leechers: Counter | None = None
    parsed_season: Annotated[int, Field(strict=True, ge=-1, le=2**31 - 1)] = -1
    covered_episode_start: Counter | None = None
    covered_episode_end: Counter | None = None
    is_batch: Annotated[bool, Field(strict=True)] = False
    raw_filenames: str | None = Field(default=None, max_length=2000000)
    rename_mapping: str | None = Field(default=None, max_length=2000000)
    tags: str | None = Field(default=None, max_length=50000)
    tags_override: str | None = Field(default=None, max_length=50000)
    ai_translated_title: Title | None = None
    ai_status: Literal["Pendiente", "Listo", "Error", "Manual"] = "Pendiente"
    tvdb_id: Identifier | None = None
    identity_source: Source = "imported"
    normalized_title: Title | None = None
    normalization_source: Source = "imported"
    candidate_hypotheses: list[PortableHypothesis] = Field(default_factory=list, max_length=100)

    # ------------------------------------------------------------
    # Rango cubierto coherente con ck_torrent_covered_episodes de TorrentCache: ambos
    # extremos nulos, o temporada acreditada (>=0) con inicio <= fin. Evita que un
    # paquete importado falle a mitad de escritura. Pydantic la ejecuta tras los campos.
    # ------------------------------------------------------------
    @model_validator(mode="after")
    def validate_covered_episodes(self):
        start, end = self.covered_episode_start, self.covered_episode_end
        if (start is None) != (end is None) or (start is not None and (self.parsed_season < 0 or end < start)):
            raise ValueError("Rango de episodios cubierto inválido.")
        return self

    # ------------------------------------------------------------
    # Valida las columnas JSON serializadas preservando su representación.
    # Recibe una cadena o None; limita forma/colecciones y detecta secretos
    # anidados con strict_loads/check_content. No persiste ni consulta red.
    # ------------------------------------------------------------
    @field_validator(*JSON_FIELDS)
    @classmethod
    def validate_json_columns(cls, value, info):
        if value is not None:
            decoded = strict_loads(value.encode("utf-8"))
            if not isinstance(decoded, JSON_FIELDS[info.field_name]) or len(decoded) > 5000:
                raise ValueError("Columna JSON inválida o demasiado extensa.")
            check_content(decoded)
            if info.field_name in ("screenshots_json", "file_entries_json"):
                contract = PortableScreenshot if info.field_name == "screenshots_json" else PortableFile
                for entry in decoded:
                    contract.model_validate(entry)
            elif info.field_name in ("raw_filenames", "tags", "tags_override"):
                if any(not isinstance(entry, str) or len(entry) > 4096 for entry in decoded):
                    raise ValueError("Lista de texto inválida.")
            elif info.field_name == "rename_mapping":
                if any(not isinstance(entry, str) or len(key) > 4096 or len(entry) > 4096 for key, entry in decoded.items()):
                    raise ValueError("Mapa de renombrado inválido.")
        return value


class PortableCandidate(Record):
    torrent_guid: str = Field(min_length=1, max_length=300)
    tvdb_id: Identifier




class CatalogData(Record):
    series: list[PortableSeries] = Field(default_factory=list, max_length=5000)
    seasons: list[PortableSeason] = Field(default_factory=list, max_length=MAX_RECORDS)
    episodes: list[PortableEpisode] = Field(default_factory=list, max_length=MAX_RECORDS)
    torrents: list[PortableTorrent] = Field(default_factory=list, max_length=5000)
    candidates: list[PortableCandidate] = Field(default_factory=list, max_length=MAX_RECORDS)

    # ------------------------------------------------------------
    # Comprueba referencias y claves únicas de todo el paquete en memoria antes
    # de abrir DB. Devuelve self; no confía en que destino tenga dependencias.
    # Valida también la unicidad global del ID externo de episodio.
    # ------------------------------------------------------------
    @model_validator(mode="after")
    def validate_relations(self):
        keys = {}
        for collection in COLLECTIONS:
            seen = set()
            for row in getattr(self, collection):
                if collection == "series":
                    key = row.tvdb_id
                elif collection == "torrents":
                    key = row.guid
                elif collection == "candidates":
                    key = (row.torrent_guid, row.tvdb_id)
                elif collection == "episodes":
                    key = (row.tvdb_id, row.season_number, row.episode_number)
                else:
                    key = (row.tvdb_id, row.season_number)
                if key in seen:
                    raise ValueError("Registro duplicado en catálogo.")
                seen.add(key)
            keys[collection] = seen
        if sum(len(keys[name]) for name in COLLECTIONS) > MAX_RECORDS:
            raise ValueError("Demasiados registros en el paquete.")
        for collection in COLLECTIONS[1:]:
            for row in getattr(self, collection):
                if row.tvdb_id is not None and row.tvdb_id not in keys["series"]:
                    raise ValueError("Referencia a serie ausente.")
                if collection == "episodes" and row.season_number is not None:
                    if (row.tvdb_id, row.season_number) not in keys["seasons"]:
                        raise ValueError("Referencia a temporada ausente.")
                if collection == "candidates" and row.torrent_guid not in keys["torrents"]:
                    raise ValueError("Referencia a torrent ausente.")
        episode_ids = set()
        for row in self.episodes:
            if row.tvdb_episode_id is not None:
                if row.tvdb_episode_id in episode_ids:
                    raise ValueError("ID de episodio duplicado.")
                episode_ids.add(row.tvdb_episode_id)
        return self


class CatalogPackage(Record):
    type: Literal["torrent_catalog"] = "torrent_catalog"
    format_version: Literal[2] = 2
    exported_at: datetime
    counts: dict[str, Counter]
    data: CatalogData
    checksum: str = Field(pattern=r"^[0-9a-f]{64}$")


# ------------------------------------------------------------
# Empaqueta colecciones explícitas, valida relaciones y calcula SHA-256 sobre
# el sobre sin checksum. Devuelve bytes UTF-8 limitados; sin DB/archivos/red.
# Errores de contenido se devuelven como CatalogFormatError sin datos privados.
# ------------------------------------------------------------
def encode_catalog(data: dict) -> bytes:
    try:
        records = CatalogData.model_validate(data)
        content = records.model_dump(mode="json")
        check_content(content)
        payload = {
            "type": "torrent_catalog", "format_version": 2,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "counts": {key: len(content[key]) for key in COLLECTIONS}, "data": content,
        }
        payload["checksum"] = hashlib.sha256(canonical_bytes(payload)).hexdigest()
        return canonical_bytes(payload)
    except ValidationError as error:
        raise CatalogFormatError("El catálogo no cumple el contrato portable.") from error


# ------------------------------------------------------------
# Valida límites, checksum y conteos ORIGINALES antes de adaptar archivos v1.
# V2 exige cinco colecciones exactas; v1 conserva esas cinco y descarta otras
# listas retiradas, sin modelos de proveedores ni escritura/red. Los límites y
# búsqueda de secretos también cubren lo descartado. SHA-256 no autentica autor.
# Devuelve DTO relacional completo o CatalogFormatError sin contenido remoto.
# ------------------------------------------------------------
def decode_catalog(raw: bytes) -> CatalogData:
    value = strict_loads(raw)
    if (not isinstance(value, dict) or value.get("type") != "torrent_catalog"
            or type(value.get("format_version")) is not int
            or value["format_version"] not in (1, 2)):
        raise CatalogFormatError("Versión de catálogo no compatible.")
    check_content(value)
    unsigned = {key: entry for key, entry in value.items() if key != "checksum"}
    if hashlib.sha256(canonical_bytes(unsigned)).hexdigest() != value.get("checksum"):
        raise CatalogFormatError("El checksum del catálogo no coincide.")
    data, counts = value.get("data"), value.get("counts")
    if (not isinstance(data, dict) or not isinstance(counts, dict)
            or not set(COLLECTIONS).issubset(data)
            or any(not isinstance(rows, list) for rows in data.values())
            or any(type(count) is not int for count in counts.values())
            or counts != {key: len(rows) for key, rows in data.items()}
            or sum(counts.values()) > MAX_RECORDS):
        raise CatalogFormatError("Los conteos del catálogo no coinciden.")
    if value["format_version"] == 1:
        value = {**value, "format_version": 2,
                 "data": {key: data[key] for key in COLLECTIONS},
                 "counts": {key: counts[key] for key in COLLECTIONS}}
    try:
        return CatalogPackage.model_validate(value).data
    except ValidationError as error:
        raise CatalogFormatError("El archivo no cumple el contrato portable.") from error
