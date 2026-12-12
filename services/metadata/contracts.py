"""Contratos M1: datos normalizados, no respuestas HTTP completas ni secretos."""

from datetime import date, datetime, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

PositiveId = Annotated[int, Field(strict=True, gt=0)]
# Sonarr usa Int32 y también temporadas por año; 0 sigue siendo especiales.
SeasonNumber = Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)]
EpisodeNumber = Annotated[int, Field(strict=True, ge=0)]
ShortText = Annotated[str, Field(min_length=1, max_length=500)]
Origin = Literal["imported", "sonarr_lookup", "sonarr_library"]
DecisionSource = Literal["automatic", "manual", "imported"]
WorkStatus = Literal["pending", "ready", "not_found", "blocked", "transient_error"]
# Marca `finaleType` de Sonarr: último episodio de un bloque emitido (mitad de temporada,
# temporada o serie). Delimita las partes/cours de una temporada.
FinaleType = Literal["midseason", "season", "series"]


class MetadataContract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    # ------------------------------------------------------------
    # Normaliza los datetime recibidos a UTC naive para SQLite. No hace I/O;
    # conserva None y los otros tipos. Naive ya significa UTC en este contrato.
    # Pydantic ejecuta el validador tras validar cada campo; errores se propagan.
    # ------------------------------------------------------------
    @field_validator("*", mode="after")
    @classmethod
    def normalize_timestamp(cls, value):
        if isinstance(value, datetime) and value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value


class SeasonAliasData(MetadataContract):
    title: ShortText
    season_number: SeasonNumber | None = None
    scene_season_number: SeasonNumber | None = None


class SeriesData(MetadataContract):
    tvdb_id: PositiveId
    sonarr_series_id: PositiveId | None = None
    tmdb_id: PositiveId | None = None
    imdb_id: Annotated[str, Field(pattern=r"^tt\d+$", max_length=32)] | None = None
    title: ShortText
    aliases: list[ShortText] = Field(default_factory=list, max_length=200)
    overview: str | None = Field(default=None, max_length=50000)
    overview_language: str | None = Field(default=None, max_length=35)
    poster_url: str | None = Field(default=None, max_length=2048)
    banner_url: str | None = Field(default=None, max_length=2048)
    first_aired: date | None = None
    status: str | None = Field(default=None, max_length=80)
    origin: Origin = "imported"
    in_sonarr_library: bool | None = None
    identity_verified_at: datetime | None = None
    metadata_synced_at: datetime | None = None
    episodes_synced_at: datetime | None = None

    # ------------------------------------------------------------
    # Comprueba procedencia/IDs del DTO completo y devuelve self. Sin I/O;
    # impide tratar una importación como autoridad o reutilizar su ID Sonarr.
    # Lanza ValueError convertido por Pydantic en ValidationError.
    # ------------------------------------------------------------
    @model_validator(mode="after")
    def validate_authority(self):
        if self.origin == "imported":
            if any(value is not None for value in (
                self.sonarr_series_id, self.in_sonarr_library,
                self.identity_verified_at, self.metadata_synced_at,
                self.episodes_synced_at,
            )):
                raise ValueError("Una importación no acredita estado de esta instancia Sonarr.")
        elif self.identity_verified_at is None:
            raise ValueError("La identidad Sonarr requiere fecha de verificación.")
        if self.origin == "sonarr_library":
            if self.sonarr_series_id is None or self.in_sonarr_library is not True:
                raise ValueError("Una serie de biblioteca requiere ID interno y pertenencia.")
        if self.origin == "sonarr_lookup":
            if self.sonarr_series_id is not None or self.in_sonarr_library is not False:
                raise ValueError("Lookup no acredita un ID interno de biblioteca.")
        return self


class SeasonData(MetadataContract):
    series_id: PositiveId
    season_number: SeasonNumber
    title: ShortText | None = None
    overview: str | None = Field(default=None, max_length=50000)
    overview_language: str | None = Field(default=None, max_length=35)
    poster_url: str | None = Field(default=None, max_length=2048)


class EpisodeData(MetadataContract):
    series_id: PositiveId
    season_number: SeasonNumber
    episode_number: EpisodeNumber
    sonarr_episode_id: PositiveId | None = None
    tvdb_episode_id: PositiveId | None = None
    absolute_number: EpisodeNumber | None = None
    scene_season_number: SeasonNumber | None = None
    scene_episode_number: EpisodeNumber | None = None
    scene_absolute_number: EpisodeNumber | None = None
    title: ShortText | None = None
    overview: str | None = Field(default=None, max_length=50000)
    overview_language: str | None = Field(default=None, max_length=35)
    air_date: date | None = None
    finale_type: FinaleType | None = None


class EpisodeBatch(MetadataContract):
    series_id: PositiveId
    episodes: list[EpisodeData] = Field(max_length=20000)

    # ------------------------------------------------------------
    # Valida en memoria un dataset completo antes de cualquier escritura.
    # Devuelve self; rechaza otra serie, numeración e IDs repetidos. No interpreta
    # una lista vacía como éxito remoto; esa decisión corresponde a M4.
    # Depende de EpisodeData y Pydantic; ValueError no modifica ninguna DB.
    # ------------------------------------------------------------
    @model_validator(mode="after")
    def validate_dataset(self):
        numbers, sonarr_ids, tvdb_ids = set(), set(), set()
        for episode in self.episodes:
            if episode.series_id != self.series_id:
                raise ValueError("El episodio pertenece a otra serie.")
            key = (episode.season_number, episode.episode_number)
            if key in numbers:
                raise ValueError("Numeración de episodio duplicada.")
            numbers.add(key)
            for identifier, seen in (
                (episode.sonarr_episode_id, sonarr_ids),
                (episode.tvdb_episode_id, tvdb_ids),
            ):
                if identifier is not None:
                    if identifier in seen:
                        raise ValueError("ID de episodio duplicado.")
                    seen.add(identifier)
        return self




class IdentityDecision(MetadataContract):
    # Campo obligatorio y nullable: omitirlo NO significa desvincular.
    series_id: PositiveId | None
    source: DecisionSource
    input_revision: Annotated[int, Field(strict=True, ge=0)]


class NormalizationDecision(MetadataContract):
    normalized_title: ShortText | None
    parsed_season: Annotated[int, Field(strict=True, ge=-1, le=2**31 - 1)]
    source: DecisionSource
    # Parte de temporada: rango de episodios cubierto dentro de parsed_season (0.7.0).
    covered_episode_start: EpisodeNumber | None = None
    covered_episode_end: EpisodeNumber | None = None

    # ------------------------------------------------------------
    # Mismo criterio que ck_torrent_covered_episodes: ambos extremos o ninguno, con
    # temporada acreditada e inicio <= fin. Evita llegar a SQL con un rango roto.
    # La usa: core.database.catalog.apply_normalization_decision (vía validación).
    # ------------------------------------------------------------
    @model_validator(mode="after")
    def validate_covered_episodes(self):
        start, end = self.covered_episode_start, self.covered_episode_end
        if (start is None) != (end is None) or (start is not None and (self.parsed_season < 0 or end < start)):
            raise ValueError("Rango de episodios cubierto inválido.")
        return self


class CandidateData(MetadataContract):
    torrent_guid: Annotated[str, Field(min_length=1, max_length=300)]
    series_id: PositiveId
    input_revision: Annotated[int, Field(strict=True, ge=0)]


class WorkState(MetadataContract):
    status: WorkStatus = "pending"
    attempt_count: Annotated[int, Field(strict=True, ge=0)] = 0
    next_retry_at: datetime | None = None

    # ------------------------------------------------------------
    # Valida un estado de trabajo y lo devuelve, sin programar tareas ni I/O.
    # Solo un error transitorio tiene próximo reintento; el worker se hará en M5.
    # Pydantic convierte ValueError en error de validación de entrada.
    # ------------------------------------------------------------
    @model_validator(mode="after")
    def validate_retry(self):
        if (self.status == "transient_error") != (self.next_retry_at is not None):
            raise ValueError("Solo transient_error requiere fecha de reintento.")
        return self
