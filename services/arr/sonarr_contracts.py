"""Proyecciones mínimas Sonarr; nunca conservar SeriesResource completo."""

from datetime import date, datetime, timezone

from pydantic import Field

from services.metadata.contracts import (
    EpisodeData, EpisodeNumber, FinaleType, MetadataContract, PositiveId, SeasonData,
    SeasonNumber, SeriesData, ShortText, SeasonAliasData,
)


class SonarrSeason(MetadataContract):
    season_number: SeasonNumber
    poster_url: str | None = Field(default=None, max_length=2048)

    # ------------------------------------------------------------
    # Convierte temporada remota en DTO con PK LOCAL aportada por el caller.
    # No consulta/persiste nada ni confunde IDs Sonarr con SQLite; valida el contrato.
    # ------------------------------------------------------------
    def to_local(self, series_id: int) -> SeasonData:
        return SeasonData(series_id=series_id, **self.model_dump())


class SonarrSeries(MetadataContract):
    series: SeriesData
    seasons: list[SonarrSeason] = Field(default_factory=list, max_length=1000)
    season_aliases: list[SeasonAliasData] = Field(default_factory=list, max_length=200)
    folder: str | None = Field(default=None, max_length=500)


class SonarrEpisode(MetadataContract):
    sonarr_series_id: PositiveId
    sonarr_episode_id: PositiveId
    tvdb_episode_id: PositiveId | None = None
    season_number: SeasonNumber
    episode_number: EpisodeNumber
    absolute_number: EpisodeNumber | None = None
    scene_season_number: SeasonNumber | None = None
    scene_episode_number: EpisodeNumber | None = None
    scene_absolute_number: EpisodeNumber | None = None
    title: ShortText | None = None
    overview: str | None = Field(default=None, max_length=50000)
    air_date: date | None = None
    finale_type: FinaleType | None = None
    # Minutos; solo se guarda la de los especiales (SpecialRuntime).
    runtime: PositiveId | None = None

    # ------------------------------------------------------------
    # Remapea episodio al ID LOCAL resuelto por el catálogo; no escribe ni interpreta
    # idioma. La duración no viaja: no es columna de Episode. EpisodeData revalida datos y propaga ValidationError al caller.
    # ------------------------------------------------------------
    def to_local(self, series_id: int) -> EpisodeData:
        return EpisodeData(series_id=series_id, **self.model_dump(exclude={"sonarr_series_id", "runtime"}))


# ------------------------------------------------------------
# Valida entero JSON sin coerción bool/string, con cero opcional conservado.
# Devuelve int o ValueError genérico; solo memoria, sin reflejar la entrada.
# ------------------------------------------------------------
def integer(value, *, minimum=1, maximum=2**31 - 1):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("Entero remoto inválido.")
    return value


# ------------------------------------------------------------
# Convierte ID opcional 0/NULL de Sonarr a desconocido; otros IDs deben ser
# enteros positivos. No convierte bool ni IDs negativos en ausencia silenciosa.
# ------------------------------------------------------------
def optional_id(value):
    if value is None or (type(value) is int and value == 0):
        return None
    return integer(value)


# ------------------------------------------------------------
# Valida lista remota opcional, tamaño y filas objeto. NULL significa colección
# opcional no aportada, no éxito de un endpoint de lista. No hace I/O.
# ------------------------------------------------------------
def objects(value, limit):
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > limit or any(not isinstance(row, dict) for row in value):
        raise ValueError("Colección remota inválida.")
    return value


# ------------------------------------------------------------
# Extrae fecha calendario ISO sin usar timezone para desplazar el día. Acepta
# NULL/vacío remoto; rechaza números/formato inválido, sin inventar una fecha.
# ------------------------------------------------------------
def calendar_date(value):
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValueError("Fecha remota inválida.")
    if len(value) == 10:
        return date.fromisoformat(value)
    return datetime.fromisoformat(value.replace("Z", "+00:00")).date()


# ------------------------------------------------------------
# Normaliza `finaleType` de Sonarr (midseason/season/series, sin distinguir
# mayúsculas). Ausente, vacío o un valor que esta versión no conoce devuelve None:
# una marca desconocida no debe abortar la sincronización ni inventar partes.
# La usa: parse_episodes. Sin I/O.
# ------------------------------------------------------------
def finale_type(value):
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    return value if value in ('midseason', 'season', 'series') else None


# ------------------------------------------------------------
# Selecciona URL de imagen mediante el validador del cliente. Omite arte inválido
# sin perder identidad/metadatos; no hace fetch. Colecciones malformadas fallan.
# ------------------------------------------------------------
def cover(images, kind, validate_url):
    for item in objects(images, 30):
        if item.get("coverType") == kind:
            reference = validate_url(item.get("url"))
            if reference:
                return reference
    return None


# ------------------------------------------------------------
# Proyecta SeriesResource sobre contratos + temporadas sin IDs locales.
# library exige ID Sonarr; lookup no acredita pertenencia aunque traiga ID.
# Conserva temporadas Int32, incluidas las numeradas por año. Sanea referencias
# con callback. Solo conserva nombre de subcarpeta previsto en el DTO temporal,
# e ignora paths/config/idioma original (que no
# demuestra idioma del overview). Conserva scopes de aliases por separado;
# -1/NULL significa sin ámbito, otros valores exigen Int32 no negativo.
# Sin SQL/red; errores se traducen en cliente.
# ------------------------------------------------------------
def parse_series(row: dict, *, library: bool, validate_url) -> SonarrSeries:
    if not isinstance(row, dict):
        raise ValueError("Ficha de serie inválida.")
    now = datetime.now(timezone.utc)
    aliases, scopes = [], []
    for item in objects(row.get("alternateTitles"), 200):
        title = item.get("title")
        if not isinstance(title, str) or not title.strip() or len(title) > 500:
            raise ValueError("Alias remoto inválido.")
        if title not in aliases:
            aliases.append(title)
        numbers = []
        for field in ('seasonNumber', 'sceneSeasonNumber'):
            value = item.get(field)
            numbers.append(None if value is None or type(value) is int and value == -1
                           else integer(value, minimum=0))
        if any(value is not None for value in numbers):
            scope = SeasonAliasData(title=title, season_number=numbers[0], scene_season_number=numbers[1])
            if scope not in scopes:
                scopes.append(scope)
    seasons, numbers = [], set()
    for item in objects(row.get("seasons"), 1000):
        number = integer(item.get("seasonNumber"), minimum=0)
        if number in numbers:
            raise ValueError("Temporada remota duplicada.")
        numbers.add(number)
        seasons.append(SonarrSeason(season_number=number, poster_url=cover(item.get("images"), "poster", validate_url)))
    series = SeriesData(
        tvdb_id=integer(row.get("tvdbId")),
        sonarr_series_id=integer(row.get("id")) if library else None,
        tmdb_id=optional_id(row.get("tmdbId")), imdb_id=row.get("imdbId") or None,
        title=row.get("title"), aliases=aliases, overview=row.get("overview"),
        poster_url=cover(row.get("images"), "poster", validate_url),
        banner_url=cover(row.get("images"), "banner", validate_url),
        first_aired=calendar_date(row.get("firstAired")), status=row.get("status"),
        origin="sonarr_library" if library else "sonarr_lookup", in_sonarr_library=library,
        identity_verified_at=now, metadata_synced_at=now,
    )
    folder = row.get('folder')
    if not isinstance(folder, str) or not folder.strip() or len(folder) > 500 or '/' in folder or '\\' in folder:
        folder = None
    return SonarrSeries(series=series, seasons=seasons, season_aliases=scopes, folder=folder)


# ------------------------------------------------------------
# Duración en minutos de un episodio de Sonarr, o None si falta, es 0 (Sonarr no la sabe) o
# no es creíble. Nunca falla: un dato descriptivo no invalida el catálogo. Pura.
# La usa: parse_episodes.
# ------------------------------------------------------------
def runtime(value):
    return value if type(value) is int and 0 < value <= 1000 else None


# ------------------------------------------------------------
# Proyecta y valida dataset de episodios del ID Sonarr solicitado, sin SQL/red.
# Un registro inválido/ajeno/duplicado aborta todo, nunca entrega una lista parcial.
# Conserva NULL y S00/numeración cero; el campo tvdbId es ID del EPISODIO.
# Usa: integer, optional_id, objects, calendar_date, finale_type, runtime.
# ------------------------------------------------------------
def parse_episodes(rows: list, sonarr_series_id: int) -> list[SonarrEpisode]:
    result, numbers, identifiers, external = [], set(), set(), set()
    for row in objects(rows, 20000):
        series_id = integer(row.get("seriesId"))
        if series_id != sonarr_series_id:
            raise ValueError("Episodio de otra serie.")
        item = SonarrEpisode(
            sonarr_series_id=series_id, sonarr_episode_id=integer(row.get("id")),
            tvdb_episode_id=optional_id(row.get("tvdbId")), season_number=row.get("seasonNumber"),
            episode_number=row.get("episodeNumber"), absolute_number=row.get("absoluteEpisodeNumber"),
            scene_season_number=row.get("sceneSeasonNumber"), scene_episode_number=row.get("sceneEpisodeNumber"),
            scene_absolute_number=row.get("sceneAbsoluteEpisodeNumber"), title=row.get("title"),
            overview=row.get("overview"), air_date=calendar_date(row.get("airDate")),
            finale_type=finale_type(row.get("finaleType")), runtime=runtime(row.get("runtime")),
        )
        key = (item.season_number, item.episode_number)
        if key in numbers or item.sonarr_episode_id in identifiers or (item.tvdb_episode_id is not None and item.tvdb_episode_id in external):
            raise ValueError("Episodio duplicado.")
        numbers.add(key)
        identifiers.add(item.sonarr_episode_id)
        if item.tvdb_episode_id is not None:
            external.add(item.tvdb_episode_id)
        result.append(item)
    return result
