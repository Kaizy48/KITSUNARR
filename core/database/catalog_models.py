"""Tablas neutrales consumidas por portabilidad y catálogo Sonarr."""

from datetime import date, datetime

from sqlalchemy import JSON, CheckConstraint, Column, ForeignKeyConstraint, UniqueConstraint
from sqlmodel import Field, SQLModel


class Series(SQLModel, table=True):
    __tablename__ = "series"
    __table_args__ = (
        CheckConstraint("tvdb_id > 0 AND (sonarr_series_id IS NULL OR sonarr_series_id > 0)", name="ck_series_ids"),
        CheckConstraint("tmdb_id IS NULL OR tmdb_id > 0", name="ck_series_tmdb"),
        CheckConstraint("length(trim(title)) > 0", name="ck_series_title"),
        CheckConstraint("origin IN ('imported', 'sonarr_lookup', 'sonarr_library')", name="ck_series_origin"),
        CheckConstraint(
            "(origin = 'imported' AND sonarr_series_id IS NULL "
            "AND in_sonarr_library IS NULL AND identity_verified_at IS NULL "
            "AND metadata_synced_at IS NULL AND episodes_synced_at IS NULL) "
            "OR (origin = 'sonarr_lookup' AND sonarr_series_id IS NULL "
            "AND in_sonarr_library IS NOT NULL AND in_sonarr_library = 0 "
            "AND identity_verified_at IS NOT NULL) "
            "OR (origin = 'sonarr_library' AND sonarr_series_id IS NOT NULL "
            "AND in_sonarr_library IS NOT NULL AND in_sonarr_library = 1 "
            "AND identity_verified_at IS NOT NULL)",
            name="ck_series_authority",
        ),

    )
    id: int | None = Field(default=None, primary_key=True)
    tvdb_id: int = Field(unique=True)
    sonarr_series_id: int | None = Field(default=None, unique=True)
    tmdb_id: int | None = None
    imdb_id: str | None = None
    title: str
    aliases: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    overview: str | None = None
    overview_language: str | None = None
    poster_url: str | None = None
    banner_url: str | None = None
    first_aired: date | None = None
    status: str | None = None
    origin: str = "imported"
    in_sonarr_library: bool | None = None
    identity_verified_at: datetime | None = None
    metadata_synced_at: datetime | None = None
    episodes_synced_at: datetime | None = None


class SeriesSeasonAlias(SQLModel, table=True):
    """Ámbito de aliases Sonarr separado de nombres de búsqueda y snapshots."""
    __tablename__ = "series_season_alias"
    __table_args__ = (CheckConstraint(
        "position BETWEEN 0 AND 199 AND length(trim(title)) BETWEEN 1 AND 500 AND "
        "(season_number IS NULL OR season_number BETWEEN 0 AND 2147483647) AND "
        "(scene_season_number IS NULL OR scene_season_number BETWEEN 0 AND 2147483647)",
        name="ck_alias_seasons"),)
    series_id: int = Field(primary_key=True, foreign_key="series.id", ondelete="CASCADE")
    position: int = Field(primary_key=True)
    title: str
    season_number: int | None = None
    scene_season_number: int | None = None


class Season(SQLModel, table=True):
    __tablename__ = "season"
    __table_args__ = (CheckConstraint("season_number BETWEEN 0 AND 2147483647", name="ck_season_number"),)
    series_id: int = Field(primary_key=True, foreign_key="series.id", ondelete="CASCADE")
    season_number: int = Field(primary_key=True)
    title: str | None = None
    overview: str | None = None
    overview_language: str | None = None
    poster_url: str | None = None


class Episode(SQLModel, table=True):
    __tablename__ = "episode"
    __table_args__ = (
        ForeignKeyConstraint(["series_id", "season_number"], ["season.series_id", "season.season_number"], ondelete="CASCADE"),
        UniqueConstraint("series_id", "season_number", "episode_number", name="uq_episode_number"),
        CheckConstraint("season_number BETWEEN 0 AND 2147483647 AND episode_number >= 0", name="ck_episode_number"),
        CheckConstraint(
            "(absolute_number IS NULL OR absolute_number >= 0) "
            "AND (scene_season_number IS NULL OR scene_season_number BETWEEN 0 AND 2147483647) "
            "AND (scene_episode_number IS NULL OR scene_episode_number >= 0) "
            "AND (scene_absolute_number IS NULL OR scene_absolute_number >= 0)",
            name="ck_episode_optional_numbers",
        ),
        CheckConstraint(
            "(sonarr_episode_id IS NULL OR sonarr_episode_id > 0) "
            "AND (tvdb_episode_id IS NULL OR tvdb_episode_id > 0)",
            name="ck_episode_ids",
        ),
        CheckConstraint("finale_type IS NULL OR finale_type IN ('midseason', 'season', 'series')",
                        name="ck_episode_finale_type"),
    )
    id: int | None = Field(default=None, primary_key=True)
    series_id: int
    season_number: int
    episode_number: int
    sonarr_episode_id: int | None = Field(default=None, unique=True)
    tvdb_episode_id: int | None = Field(default=None, unique=True)
    absolute_number: int | None = None
    scene_season_number: int | None = None
    scene_episode_number: int | None = None
    scene_absolute_number: int | None = None
    title: str | None = None
    overview: str | None = None
    overview_language: str | None = None
    air_date: date | None = None
    # Marca finaleType de Sonarr; delimita las partes de una temporada.
    finale_type: str | None = None


# ------------------------------------------------------------
# Duración en minutos que Sonarr da a cada especial (S00). Tabla propia para no cambiar
# la de episodios: se llena sola en la siguiente sincronización de la serie. La escribe
# catalog_store.replace_episodes y la lee catalog_store.special_minutes.
# ------------------------------------------------------------
class SpecialRuntime(SQLModel, table=True):
    __tablename__ = "special_runtime"
    __table_args__ = (CheckConstraint("minutes > 0", name="ck_special_runtime"),)
    series_id: int = Field(primary_key=True, foreign_key="series.id", ondelete="CASCADE")
    episode_number: int = Field(primary_key=True)
    minutes: int


class TorrentCandidatePool(SQLModel, table=True):
    """Hipótesis de Sonarr sin maestros, episodios ni vínculo de identidad."""
    __tablename__ = "torrent_candidate_pool"
    torrent_guid: str = Field(primary_key=True, foreign_key="torrentcache.guid", ondelete="CASCADE")
    input_revision: int = 0
    connection: str = ""
    candidates: list[dict] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    rejected: list[int] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))


class TorrentSeriesCandidate(SQLModel, table=True):
    __tablename__ = "torrent_series_candidate"
    __table_args__ = (CheckConstraint("input_revision >= 0", name="ck_candidate_revision"),)
    torrent_guid: str = Field(primary_key=True, foreign_key="torrentcache.guid", ondelete="CASCADE")
    series_id: int = Field(primary_key=True, foreign_key="series.id", ondelete="CASCADE", index=True)
    input_revision: int = 0


class TorrentForumEvidence(SQLModel, table=True):
    """Decisión derivada local; separada de observaciones remotas/exportaciones."""
    __tablename__ = 'torrent_forum_evidence'
    __table_args__ = (CheckConstraint('season_number IS NULL OR season_number >= 0', name='ck_forum_season'),)
    torrent_guid: str = Field(primary_key=True, foreign_key='torrentcache.guid', ondelete='CASCADE')
    anchor_guid: str | None = Field(default=None, foreign_key='torrentcache.guid', ondelete='SET NULL', index=True)
    series_id: int | None = Field(default=None, foreign_key='series.id', ondelete='SET NULL')
    season_number: int | None = None
    inferred_identity: bool = False
    source_token: str
    target_token: str
    catalog_token: str
    reason: str




class ForumThread(SQLModel, table=True):
    """Caché de hilos del foro: observación del primer post ya validada, sin HTML ni cookies."""
    __tablename__ = 'forum_thread'
    thread_id: int = Field(primary_key=True)
    observation: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False))
    poster_url: str | None = None
    fetched_at: datetime
