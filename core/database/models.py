from datetime import datetime, timezone
from typing import Optional
from sqlalchemy import JSON, CheckConstraint, Column, Index
from sqlmodel import Field, SQLModel

# Registro único de las nuevas tablas; sin engine, red ni doble escritura.
from core.database.catalog_models import (
    Episode, Season, Series, SeriesSeasonAlias, TorrentSeriesCandidate, TorrentCandidatePool,
    TorrentForumEvidence, ForumThread, SpecialRuntime,
)


# ------------------------------------------------------------
# Devuelve el instante UTC actual sin tzinfo para columnas SQLite legacy.
# No recibe entradas ni tiene efectos/I/O, no lanza errores esperados y depende
# de datetime aware para evitar datetime.utcnow(), deprecado desde Python 3.12.
# ------------------------------------------------------------
def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)



# ------------------------------------------------------------
# Configuración maestra de Kitsunarr: administrador, API key propia,
# servicios externos Arr y qBittorrent. Los metadatos TVDB llegan por Sonarr;
# no guarda credenciales ni una conexión directa con TheTVDB.
# ------------------------------------------------------------
class SystemConfig(SQLModel, table=True):
    __table_args__ = (CheckConstraint("artwork_mode IN ('requests', 'cache', 'download')", name="ck_system_artwork_mode"),)
    id: int = Field(default=1, primary_key=True)
    admin_user: Optional[str] = Field(default=None)
    admin_password_hash: Optional[str] = Field(default=None)
    api_key: str = Field(unique=True)
    internal_url: Optional[str] = Field(default=None)
    sonarr_url: Optional[str] = Field(default=None)
    sonarr_key: Optional[str] = Field(default=None)
    artwork_mode: str = Field(default="cache", nullable=False)
    radarr_url: Optional[str] = Field(default=None)
    radarr_key: Optional[str] = Field(default=None)
    qbittorrent_url: Optional[str] = Field(default=None)
    qbittorrent_user: Optional[str] = Field(default=None)
    qbittorrent_password: Optional[str] = Field(default=None)

# ------------------------------------------------------------
# Configuración global del motor IA, separada de la política de búsqueda.
# ------------------------------------------------------------
class AIConfig(SQLModel, table=True):
    id: int = Field(default=1, primary_key=True)
    is_enabled: bool = Field(default=False)
    is_automated: bool = Field(default=False)
    provider: str = Field(default="ollama")
    model_name: str = Field(default="llama3")
    api_key: Optional[str] = Field(default=None)
    base_url: Optional[str] = Field(default="http://localhost:11434")
    custom_prompt: Optional[str] = Field(default=None)
    rpm_limit: int = Field(default=5)
    tpm_limit: int = Field(default=250000)
    rpd_limit: int = Field(default=20)


# ------------------------------------------------------------
# Estado persistente por modelo de IA para controlar límites,
# consumo y ventanas de cuota en Kitsunarr.
# ------------------------------------------------------------
class AIModel(SQLModel, table=True):
    model_key: str = Field(primary_key=True)
    provider: Optional[str] = None
    model_name: Optional[str] = None
    rpm_limit: int = Field(default=4)
    tpm_limit: int = Field(default=250000)
    rpd_limit: int = Field(default=20)

    minute_window_start: Optional[str] = None
    minute_requests: int = Field(default=0)
    minute_tokens: int = Field(default=0)

    daily_date: Optional[str] = None
    daily_count: int = Field(default=0)

# ------------------------------------------------------------
# Configuración de cada tracker/indexador disponible en Kitsunarr,
# incluyendo autenticación, estado y credenciales cifradas.
# ------------------------------------------------------------
class IndexerConfig(SQLModel, table=True):
    identifier: str = Field(primary_key=True)
    name: str
    is_enabled: bool = Field(default=True)
    auth_type: str = Field(default="cookie") 
    cookie_string: Optional[str] = Field(default=None)
    username: Optional[str] = Field(default=None)
    password: Optional[str] = Field(default=None)
    api_key: Optional[str] = Field(default=None)
    status: str = Field(default="ok") 


# Horas entre consultas de las últimas subidas: mínimo, máximo y valor por defecto.
FEED_MIN_HOURS, FEED_MAX_HOURS, FEED_DEFAULT_HOURS = 4, 24, 8


# ------------------------------------------------------------
# Estado de la consulta de últimas subidas de un indexador: intervalo en horas,
# id más alto ya visto y calendario. `last_error` es un código cerrado.
# ------------------------------------------------------------
class IndexerFeed(SQLModel, table=True):
    __tablename__ = "indexer_feed"
    __table_args__ = (CheckConstraint(f"interval_hours BETWEEN {FEED_MIN_HOURS} AND {FEED_MAX_HOURS}", name="ck_feed_interval"),)
    identifier: str = Field(primary_key=True)
    interval_hours: int = Field(default=FEED_DEFAULT_HOURS)
    highest_id: Optional[int] = None
    checked_at: Optional[datetime] = None
    next_check_at: Optional[datetime] = None
    failures: int = Field(default=0)
    last_error: Optional[str] = None


# ------------------------------------------------------------
# Últimas subidas de cada indexador, sean o no de la biblioteca. `snapshot` es la
# ficha leída (None si falta leerla). `saved`: None sin comparar con la biblioteca,
# False si no es de ella y True si ya se dio de alta. Independiente de TorrentCache:
# borrar una ficha de la biblioteca no la quita de aquí ni hace que se recree.
# ------------------------------------------------------------
class RecentUpload(SQLModel, table=True):
    __tablename__ = "recent_upload"
    identifier: str = Field(primary_key=True)
    source_id: int = Field(primary_key=True)
    guid: str
    title: str
    seen_at: datetime
    published_at: Optional[datetime] = None
    snapshot: Optional[dict] = Field(default=None, sa_column=Column(JSON(none_as_null=True)))
    attempts: int = Field(default=0)
    saved: Optional[bool] = None


# ------------------------------------------------------------
# Series cuya búsqueda completa en un indexador terminó sin cortes. Mientras falte,
# la biblioteca puede no tener las mejores versiones y el RSS no ofrece la serie.
# Después, las últimas subidas mantienen la serie al día. `owed_seasons` son las
# temporadas que Sonarr pidió y recibió incompletas ([-1] si pidió toda la serie): el
# RSS las ofrece hasta `owed_until` aunque no sean novedad.
# ------------------------------------------------------------
class SeriesSearch(SQLModel, table=True):
    __tablename__ = "series_search"
    identifier: str = Field(primary_key=True)
    tvdb_id: int = Field(primary_key=True)
    completed_at: Optional[datetime] = None
    owed_seasons: Optional[list] = Field(default=None, sa_column=Column(JSON(none_as_null=True)))
    owed_until: Optional[datetime] = None





# ------------------------------------------------------------
# Ficha local de torrent con snapshot remoto versionado, frescura, capturas y
# archivos. Separa overrides del usuario, swarm del tracker y telemetría viva
# de qBittorrent, además del enriquecimiento IA/TVDB usado por Sonarr.
# ------------------------------------------------------------
class TorrentCache(SQLModel, table=True):
    __table_args__ = (
        CheckConstraint("parsed_season BETWEEN -1 AND 2147483647", name="ck_torrent_parsed_season"),
        CheckConstraint(
            "(covered_episode_start IS NULL AND covered_episode_end IS NULL) "
            "OR (parsed_season >= 0 AND covered_episode_start IS NOT NULL AND covered_episode_end IS NOT NULL "
            "AND covered_episode_start >= 0 AND covered_episode_end >= covered_episode_start)",
            name="ck_torrent_covered_episodes",
        ),
        CheckConstraint("identification_status IN ('pending', 'ready', 'not_found', 'blocked', 'transient_error')", name="ck_torrent_identification_status"),
        CheckConstraint("normalization_status IN ('pending', 'ready', 'not_found', 'blocked', 'transient_error')", name="ck_torrent_normalization_status"),
        CheckConstraint(
            "identity_source IN ('automatic', 'manual', 'imported') "
            "AND normalization_source IN ('automatic', 'manual', 'imported')",
            name="ck_torrent_sources",
        ),
        CheckConstraint(
            "identity_input_revision >= 0 AND identification_attempt_count >= 0 "
            "AND normalization_attempt_count >= 0",
            name="ck_torrent_attempts",
        ),
        CheckConstraint(
            "(identification_status = 'transient_error' AND identification_next_retry_at IS NOT NULL) "
            "OR (identification_status != 'transient_error' AND identification_next_retry_at IS NULL)",
            name="ck_torrent_identity_retry",
        ),
        CheckConstraint(
            "(normalization_status = 'transient_error' AND normalization_next_retry_at IS NOT NULL) "
            "OR (normalization_status != 'transient_error' AND normalization_next_retry_at IS NULL)",
            name="ck_torrent_normalization_retry",
        ),
        CheckConstraint("identification_status != 'ready' OR series_id IS NOT NULL", name="ck_torrent_ready_series"),
        Index("ix_torrent_identity_queue", "identification_status", "identification_next_retry_at"),
        Index("ix_torrent_normalization_queue", "normalization_status", "normalization_next_retry_at"),
    )
    guid: str = Field(primary_key=True)
    source_guid: Optional[str] = Field(default=None, index=True)
    info_hash: Optional[str] = Field(default=None, index=True)
    tracker_title: Optional[str] = None
    fansub_name: Optional[str] = None
    original_title: str
    enriched_title: str
    description: Optional[str] = None
    description_override: Optional[str] = None
    poster_url: Optional[str] = None
    forum_url: Optional[str] = None
    screenshots_json: Optional[str] = None
    tracker_metadata_json: Optional[str] = None
    file_entries_json: Optional[str] = None
    size_bytes: Optional[int] = None
    indexer: Optional[str] = "unionfansub"
    download_url: Optional[str] = None
    published_at: Optional[datetime] = Field(default=None, index=True)
    first_seen_at: datetime = Field(default_factory=_utcnow_naive)
    last_scraped_at: Optional[datetime] = Field(default=None, index=True)
    scrape_revision: int = Field(default=0)
    tracker_freeleech: Optional[bool] = None
    freeleech_until: Optional[datetime] = None
    ai_translated_title: Optional[str] = None
    parsed_season: int = Field(default=-1, index=True)
    # Rango de episodios de parsed_season que cubre la ficha. NULL en ambos =
    # temporada completa o sin temporada; un rango = parte de temporada o episodio S00.
    covered_episode_start: Optional[int] = None
    covered_episode_end: Optional[int] = None
    is_batch: bool = Field(default=False)
    raw_filenames: Optional[str] = None
    rename_mapping: Optional[str] = None
    tags: Optional[str] = None
    tags_override: Optional[str] = None
    tracker_seeders: Optional[int] = None
    tracker_leechers: Optional[int] = None
    
    ai_status: str = "Pendiente"
    tvdb_id: Optional[str] = Field(default=None, index=True)
    tvdb_status: str = Field(default="Pendiente")
    # Vínculo neutral confirmado por el catálogo; las proyecciones compatibles
    # TVDB/IA se calculan al leer y no sustituyen esta relación persistente.
    series_id: Optional[int] = Field(default=None, foreign_key="series.id", ondelete="RESTRICT", index=True)
    identification_status: str = "pending"
    identity_source: str = "automatic"
    identity_input_revision: int = 0
    identity_updated_at: Optional[datetime] = None
    identification_attempt_count: int = 0
    identification_next_retry_at: Optional[datetime] = None
    normalized_title: Optional[str] = None
    normalization_status: str = "pending"
    normalization_source: str = "automatic"
    normalization_updated_at: Optional[datetime] = None
    normalization_attempt_count: int = 0
    normalization_next_retry_at: Optional[datetime] = None
    exists_in_client: bool = False
    client_status: Optional[str] = "unknown"
    progress: float = 0.0
    peers_seeds: int = 0
    peers_leechs: int = 0
    download_speed: int = 0
    upload_speed: int = 0
    eta: int = 8640000
