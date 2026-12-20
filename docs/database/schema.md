# Diccionario de modelos persistentes

Campos declarados en SQLModel. Tipos, defaults, FK y constraints se documentan
desde el código, no desde una base del usuario. La lista no es un migrador ni
un contrato de exportación: el portable utiliza su propia lista cerrada.

Para autoridad, transacciones y borrado véase [base de datos](README.md); para
conservación entre instalaciones, [portabilidad](portability.md).

## SystemConfig

Configuración de instalación, acceso e integraciones; no forma parte de la exportación de fichas.

Código: [core/database/models.py](../../core/database/models.py).

| Campo | Tipo | Default y relación declarados |
| --- | --- | --- |
| `id` | `int` | `1; primary_key=True` |
| `admin_user` | `Optional[str]` | `None` |
| `admin_password_hash` | `Optional[str]` | `None` |
| `api_key` | `str` | `Obligatorio; unique=True` |
| `internal_url` | `Optional[str]` | `None` |
| `sonarr_url` | `Optional[str]` | `None` |
| `sonarr_key` | `Optional[str]` | `None` |
| `artwork_mode` | `str` | `'cache'` |
| `radarr_url` | `Optional[str]` | `None` |
| `radarr_key` | `Optional[str]` | `None` |
| `qbittorrent_url` | `Optional[str]` | `None` |
| `qbittorrent_user` | `Optional[str]` | `None` |
| `qbittorrent_password` | `Optional[str]` | `None` |

Restricciones de estado/rango adicionales:

- `artwork_mode IN ('requests', 'cache', 'download')`

## AIConfig

Selección de proveedor, modelo, preferencias y activación manual/automática.

Código: [core/database/models.py](../../core/database/models.py).

| Campo | Tipo | Default y relación declarados |
| --- | --- | --- |
| `id` | `int` | `1; primary_key=True` |
| `is_enabled` | `bool` | `False` |
| `is_automated` | `bool` | `False` |
| `provider` | `str` | `'ollama'` |
| `model_name` | `str` | `'llama3'` |
| `api_key` | `Optional[str]` | `None` |
| `base_url` | `Optional[str]` | `'http://localhost:11434'` |
| `custom_prompt` | `Optional[str]` | `None` |
| `rpm_limit` | `int` | `5` |
| `tpm_limit` | `int` | `250000` |
| `rpd_limit` | `int` | `20` |

## AIModel

Consumo y límites por proveedor/modelo, con ventanas minute/day calculadas por runtime.

Código: [core/database/models.py](../../core/database/models.py).

| Campo | Tipo | Default y relación declarados |
| --- | --- | --- |
| `model_key` | `str` | `Obligatorio; primary_key=True` |
| `provider` | `Optional[str]` | `None` |
| `model_name` | `Optional[str]` | `None` |
| `rpm_limit` | `int` | `4` |
| `tpm_limit` | `int` | `250000` |
| `rpd_limit` | `int` | `20` |
| `minute_window_start` | `Optional[str]` | `None` |
| `minute_requests` | `int` | `0` |
| `minute_tokens` | `int` | `0` |
| `daily_date` | `Optional[str]` | `None` |
| `daily_count` | `int` | `0` |

## IndexerConfig

Sesión/configuración del tracker; secretos cifrados, excluidos del portable.

Código: [core/database/models.py](../../core/database/models.py).

| Campo | Tipo | Default y relación declarados |
| --- | --- | --- |
| `identifier` | `str` | `Obligatorio; primary_key=True` |
| `name` | `str` | `Obligatorio` |
| `is_enabled` | `bool` | `True` |
| `auth_type` | `str` | `'cookie'` |
| `cookie_string` | `Optional[str]` | `None` |
| `username` | `Optional[str]` | `None` |
| `password` | `Optional[str]` | `None` |
| `api_key` | `Optional[str]` | `None` |
| `status` | `str` | `'ok'` |

## IndexerFeed

Calendario de la consulta de últimas subidas de cada indexador (`indexer_feed`).
`last_error` es un código cerrado, nunca un cuerpo remoto.

Código: [core/database/models.py](../../core/database/models.py).

| Campo | Tipo | Default y relación declarados |
| --- | --- | --- |
| `identifier` | `str` | `Obligatorio; primary_key=True` |
| `interval_hours` | `int` | `FEED_DEFAULT_HOURS (8)` |
| `highest_id` | `Optional[int]` | `None` |
| `checked_at` | `Optional[datetime]` | `None` |
| `next_check_at` | `Optional[datetime]` | `None` |
| `failures` | `int` | `0` |
| `last_error` | `Optional[str]` | `None` |

Restricciones de estado/rango adicionales:

- `interval_hours BETWEEN 4 AND 24` (`FEED_MIN_HOURS`, `FEED_MAX_HOURS`)

## RecentUpload

Últimas subidas de cada indexador (`recent_upload`), sean o no de la biblioteca.
Independiente de `TorrentCache`: borrar una ficha no la quita de aquí ni hace que se
recree. No participa en exportaciones.

Código: [core/database/models.py](../../core/database/models.py).

| Campo | Tipo | Default y relación declarados |
| --- | --- | --- |
| `identifier` | `str` | `Obligatorio; primary_key=True` |
| `source_id` | `int` | `Obligatorio; primary_key=True` |
| `guid` | `str` | `Obligatorio` |
| `title` | `str` | `Obligatorio` |
| `seen_at` | `datetime` | `Obligatorio` |
| `published_at` | `Optional[datetime]` | `None` |
| `snapshot` | `Optional[dict]` | `None; JSON` (ficha leída; None si falta leerla) |
| `attempts` | `int` | `0` |
| `saved` | `Optional[bool]` | `None` (sin comparar), `False` (ajena), `True` (dada de alta) |

## SeriesSearch

Series buscadas enteras en un indexador (`series_search`) y entregas pendientes del
RSS. No participa en exportaciones.

Código: [core/database/models.py](../../core/database/models.py).

| Campo | Tipo | Default y relación declarados |
| --- | --- | --- |
| `identifier` | `str` | `Obligatorio; primary_key=True` |
| `tvdb_id` | `int` | `Obligatorio; primary_key=True` |
| `completed_at` | `Optional[datetime]` | `None` (última búsqueda completa sin cortes) |
| `owed_seasons` | `Optional[list]` | `None; JSON` (temporadas recibidas incompletas; `[-1]` = serie entera) |
| `owed_until` | `Optional[datetime]` | `None` |

## TorrentCache

Snapshot, overrides, identidad, normalización y telemetría separados. GUID es PK. Último raspado no es fecha de publicación.

Código: [core/database/models.py](../../core/database/models.py).

| Campo | Tipo | Default y relación declarados |
| --- | --- | --- |
| `guid` | `str` | `Obligatorio; primary_key=True` |
| `source_guid` | `Optional[str]` | `None` |
| `info_hash` | `Optional[str]` | `None` |
| `tracker_title` | `Optional[str]` | `None` |
| `fansub_name` | `Optional[str]` | `None` |
| `original_title` | `str` | `Obligatorio` |
| `enriched_title` | `str` | `Obligatorio` |
| `description` | `Optional[str]` | `None` |
| `description_override` | `Optional[str]` | `None` |
| `poster_url` | `Optional[str]` | `None` |
| `forum_url` | `Optional[str]` | `None` |
| `screenshots_json` | `Optional[str]` | `None` |
| `tracker_metadata_json` | `Optional[str]` | `None` |
| `file_entries_json` | `Optional[str]` | `None` |
| `size_bytes` | `Optional[int]` | `None` |
| `indexer` | `Optional[str]` | `'unionfansub'` |
| `download_url` | `Optional[str]` | `None` |
| `published_at` | `Optional[datetime]` | `None` |
| `first_seen_at` | `datetime` | `fábrica _utcnow_naive` |
| `last_scraped_at` | `Optional[datetime]` | `None` |
| `scrape_revision` | `int` | `0` |
| `tracker_freeleech` | `Optional[bool]` | `None` |
| `freeleech_until` | `Optional[datetime]` | `None` |
| `ai_translated_title` | `Optional[str]` | `None` |
| `parsed_season` | `int` | `-1` |
| `covered_episode_start` | `Optional[int]` | `None` |
| `covered_episode_end` | `Optional[int]` | `None` |
| `is_batch` | `bool` | `False` |
| `raw_filenames` | `Optional[str]` | `None` |
| `rename_mapping` | `Optional[str]` | `None` |
| `tags` | `Optional[str]` | `None` |
| `tags_override` | `Optional[str]` | `None` |
| `tracker_seeders` | `Optional[int]` | `None` |
| `tracker_leechers` | `Optional[int]` | `None` |
| `ai_status` | `str` | `'Pendiente'` |
| `tvdb_id` | `Optional[str]` | `None` |
| `tvdb_status` | `str` | `'Pendiente'` |
| `series_id` | `Optional[int]` | `None; foreign_key='series.id'; ondelete='RESTRICT'` |
| `identification_status` | `str` | `'pending'` |
| `identity_source` | `str` | `'automatic'` |
| `identity_input_revision` | `int` | `0` |
| `identity_updated_at` | `Optional[datetime]` | `None` |
| `identification_attempt_count` | `int` | `0` |
| `identification_next_retry_at` | `Optional[datetime]` | `None` |
| `normalized_title` | `Optional[str]` | `None` |
| `normalization_status` | `str` | `'pending'` |
| `normalization_source` | `str` | `'automatic'` |
| `normalization_updated_at` | `Optional[datetime]` | `None` |
| `normalization_attempt_count` | `int` | `0` |
| `normalization_next_retry_at` | `Optional[datetime]` | `None` |
| `exists_in_client` | `bool` | `False` |
| `client_status` | `Optional[str]` | `'unknown'` |
| `progress` | `float` | `0.0` |
| `peers_seeds` | `int` | `0` |
| `peers_leechs` | `int` | `0` |
| `download_speed` | `int` | `0` |
| `upload_speed` | `int` | `0` |
| `eta` | `int` | `8640000` |

Restricciones de estado/rango adicionales:

- `parsed_season BETWEEN -1 AND 2147483647`
- `(covered_episode_start IS NULL AND covered_episode_end IS NULL) OR (parsed_season >= 0 AND covered_episode_start IS NOT NULL AND covered_episode_end IS NOT NULL AND covered_episode_start >= 0 AND covered_episode_end >= covered_episode_start)`
- `identification_status IN ('pending', 'ready', 'not_found', 'blocked', 'transient_error')`
- `normalization_status IN ('pending', 'ready', 'not_found', 'blocked', 'transient_error')`
- `identity_source IN ('automatic', 'manual', 'imported') AND normalization_source IN ('automatic', 'manual', 'imported')`
- `identity_input_revision >= 0 AND identification_attempt_count >= 0 AND normalization_attempt_count >= 0`
- `(identification_status = 'transient_error' AND identification_next_retry_at IS NOT NULL) OR (identification_status != 'transient_error' AND identification_next_retry_at IS NULL)`
- `(normalization_status = 'transient_error' AND normalization_next_retry_at IS NOT NULL) OR (normalization_status != 'transient_error' AND normalization_next_retry_at IS NULL)`
- `identification_status != 'ready' OR series_id IS NOT NULL`

## Series

Maestro neutral por TVDB ID externo; Sonarr acredita pertenencia, ID interno y frescura.

Código: [core/database/catalog_models.py](../../core/database/catalog_models.py).

| Campo | Tipo | Default y relación declarados |
| --- | --- | --- |
| `id` | `int \| None` | `None; primary_key=True` |
| `tvdb_id` | `int` | `Obligatorio; unique=True` |
| `sonarr_series_id` | `int \| None` | `None; unique=True` |
| `tmdb_id` | `int \| None` | `None` |
| `imdb_id` | `str \| None` | `None` |
| `title` | `str` | `Obligatorio` |
| `aliases` | `list[str]` | `fábrica list` |
| `overview` | `str \| None` | `None` |
| `overview_language` | `str \| None` | `None` |
| `poster_url` | `str \| None` | `None` |
| `banner_url` | `str \| None` | `None` |
| `first_aired` | `date \| None` | `None` |
| `status` | `str \| None` | `None` |
| `origin` | `str` | `'imported'` |
| `in_sonarr_library` | `bool \| None` | `None` |
| `identity_verified_at` | `datetime \| None` | `None` |
| `metadata_synced_at` | `datetime \| None` | `None` |
| `episodes_synced_at` | `datetime \| None` | `None` |

Restricciones de estado/rango adicionales:

- `tvdb_id > 0 AND (sonarr_series_id IS NULL OR sonarr_series_id > 0)`
- `tmdb_id IS NULL OR tmdb_id > 0`
- `length(trim(title)) > 0`
- `origin IN ('imported', 'sonarr_lookup', 'sonarr_library')`
- `(origin = 'imported' AND sonarr_series_id IS NULL AND in_sonarr_library IS NULL AND identity_verified_at IS NULL AND metadata_synced_at IS NULL AND episodes_synced_at IS NULL) OR (origin = 'sonarr_lookup' AND sonarr_series_id IS NULL AND in_sonarr_library IS NOT NULL AND in_sonarr_library = 0 AND identity_verified_at IS NOT NULL) OR (origin = 'sonarr_library' AND sonarr_series_id IS NOT NULL AND in_sonarr_library IS NOT NULL AND in_sonarr_library = 1 AND identity_verified_at IS NOT NULL)`

## SeriesSeasonAlias

Alias de serie con ámbito de temporada oficial/scene; no deducir el ámbito por posición.

Código: [core/database/catalog_models.py](../../core/database/catalog_models.py).

| Campo | Tipo | Default y relación declarados |
| --- | --- | --- |
| `series_id` | `int` | `Obligatorio; primary_key=True; foreign_key='series.id'; ondelete='CASCADE'` |
| `position` | `int` | `Obligatorio; primary_key=True` |
| `title` | `str` | `Obligatorio` |
| `season_number` | `int \| None` | `None` |
| `scene_season_number` | `int \| None` | `None` |

Restricciones de estado/rango adicionales:

- `position BETWEEN 0 AND 199 AND length(trim(title)) BETWEEN 1 AND 500 AND (season_number IS NULL OR season_number BETWEEN 0 AND 2147483647) AND (scene_season_number IS NULL OR scene_season_number BETWEEN 0 AND 2147483647)`

## Season

Temporada de una serie con numeración oficial; 0 corresponde a especiales.

Código: [core/database/catalog_models.py](../../core/database/catalog_models.py).

| Campo | Tipo | Default y relación declarados |
| --- | --- | --- |
| `series_id` | `int` | `Obligatorio; primary_key=True; foreign_key='series.id'; ondelete='CASCADE'` |
| `season_number` | `int` | `Obligatorio; primary_key=True` |
| `title` | `str \| None` | `None` |
| `overview` | `str \| None` | `None` |
| `overview_language` | `str \| None` | `None` |
| `poster_url` | `str \| None` | `None` |

Restricciones de estado/rango adicionales:

- `season_number BETWEEN 0 AND 2147483647`

## Episode

Episodio y numeración oficial/absoluta/scene junto con metadatos disponibles.

Código: [core/database/catalog_models.py](../../core/database/catalog_models.py).

| Campo | Tipo | Default y relación declarados |
| --- | --- | --- |
| `id` | `int \| None` | `None; primary_key=True` |
| `series_id` | `int` | `Obligatorio` |
| `season_number` | `int` | `Obligatorio` |
| `episode_number` | `int` | `Obligatorio` |
| `sonarr_episode_id` | `int \| None` | `None; unique=True` |
| `tvdb_episode_id` | `int \| None` | `None; unique=True` |
| `absolute_number` | `int \| None` | `None` |
| `scene_season_number` | `int \| None` | `None` |
| `scene_episode_number` | `int \| None` | `None` |
| `scene_absolute_number` | `int \| None` | `None` |
| `title` | `str \| None` | `None` |
| `overview` | `str \| None` | `None` |
| `overview_language` | `str \| None` | `None` |
| `air_date` | `date \| None` | `None` |
| `finale_type` | `str \| None` | `None` |

Restricciones de estado/rango adicionales:

- `season_number BETWEEN 0 AND 2147483647 AND episode_number >= 0`
- `finale_type IS NULL OR finale_type IN ('midseason', 'season', 'series')`
- `(absolute_number IS NULL OR absolute_number >= 0) AND (scene_season_number IS NULL OR scene_season_number BETWEEN 0 AND 2147483647) AND (scene_episode_number IS NULL OR scene_episode_number >= 0) AND (scene_absolute_number IS NULL OR scene_absolute_number >= 0)`
- `(sonarr_episode_id IS NULL OR sonarr_episode_id > 0) AND (tvdb_episode_id IS NULL OR tvdb_episode_id > 0)`

## TorrentCandidatePool

Hipótesis/recomendaciones y memoria de rechazos; no acredita maestros por sí misma.

Código: [core/database/catalog_models.py](../../core/database/catalog_models.py).

| Campo | Tipo | Default y relación declarados |
| --- | --- | --- |
| `torrent_guid` | `str` | `Obligatorio; primary_key=True; foreign_key='torrentcache.guid'; ondelete='CASCADE'` |
| `input_revision` | `int` | `0` |
| `connection` | `str` | `''` |
| `candidates` | `list[dict]` | `fábrica list` |
| `rejected` | `list[int]` | `fábrica list` |

## TorrentSeriesCandidate

Relación de ficha con maestro local y evidencia de la revisión que la creó.

Código: [core/database/catalog_models.py](../../core/database/catalog_models.py).

| Campo | Tipo | Default y relación declarados |
| --- | --- | --- |
| `torrent_guid` | `str` | `Obligatorio; primary_key=True; foreign_key='torrentcache.guid'; ondelete='CASCADE'` |
| `series_id` | `int` | `Obligatorio; primary_key=True; foreign_key='series.id'; ondelete='CASCADE'` |
| `input_revision` | `int` | `0` |

Restricciones de estado/rango adicionales:

- `input_revision >= 0`

## SpecialRuntime

Duración en minutos de cada especial S00 según Sonarr (`special_runtime`). Se llena
al sincronizar los episodios de la serie; la usa la identificación de especiales por
año y duración.

Código: [core/database/catalog_models.py](../../core/database/catalog_models.py).

| Campo | Tipo | Default y relación declarados |
| --- | --- | --- |
| `series_id` | `int` | `Obligatorio; primary_key=True; foreign_key='series.id'; ondelete='CASCADE'` |
| `episode_number` | `int` | `Obligatorio; primary_key=True` |
| `minutes` | `int` | `Obligatorio` |

Restricciones de estado/rango adicionales:

- `minutes > 0`

## ForumThread

Caché de hilos del foro (`forum_thread`): observación validada del primer post y
portada, sin HTML ni cookies. No participa en exportaciones.

Código: [core/database/catalog_models.py](../../core/database/catalog_models.py).

| Campo | Tipo | Default y relación declarados |
| --- | --- | --- |
| `thread_id` | `int` | `Obligatorio; primary_key=True` |
| `observation` | `dict` | `{}; JSON NOT NULL` |
| `poster_url` | `str \| None` | `None` |
| `fetched_at` | `datetime` | `Obligatorio` |

## TorrentForumEvidence

Procedencia invalidable de una equivalencia de foro, ligada a inputs/ancla/catálogo.

Código: [core/database/catalog_models.py](../../core/database/catalog_models.py).

| Campo | Tipo | Default y relación declarados |
| --- | --- | --- |
| `torrent_guid` | `str` | `Obligatorio; primary_key=True; foreign_key='torrentcache.guid'; ondelete='CASCADE'` |
| `anchor_guid` | `str \| None` | `None; foreign_key='torrentcache.guid'; ondelete='SET NULL'` |
| `series_id` | `int \| None` | `None; foreign_key='series.id'; ondelete='SET NULL'` |
| `season_number` | `int \| None` | `None` |
| `inferred_identity` | `bool` | `False` |
| `source_token` | `str` | `Obligatorio` |
| `target_token` | `str` | `Obligatorio` |
| `catalog_token` | `str` | `Obligatorio` |
| `reason` | `str` | `Obligatorio` |

Restricciones de estado/rango adicionales:

- `season_number IS NULL OR season_number >= 0`

## Interpretación

- `Optional` describe ausencia admitida; un dato ausente no prueba un resultado
  negativo de integración.
- Campos `*_json` contienen estructuras versionadas/validadas por su servicio,
  no payload libre apto para publicarse sin saneamiento.
- `parsed_season=-1` es desconocida; S00 necesita cero explícito.
- `covered_episode_start/end` acotan la cobertura dentro de `parsed_season`: ambos
  nulos significan temporada completa (o sin temporada); un rango indica una parte de
  temporada o un episodio concreto de S00. Nunca se publica un pack completo para
  una cobertura parcial.
- `Episode.finale_type` copia la marca `finaleType` de Sonarr (`midseason`,
  `season`, `series`): último episodio de un bloque emitido. Delimita las partes de
  una temporada; una marca que Sonarr añada en el futuro y esta versión no conozca
  se guarda como `None`.
- Los campos compatibles TVDB/IA de TorrentCache no sustituyen `series_id` y sus
  estados acreditados. La proyección efectiva se calcula al leer.
- Timestamps de raspado, publicación, acreditación, normalización y cliente tienen
  dueños distintos; no usarlos como si fueran intercambiables.
- IDs locales Sonarr y telemetría pertenecen a la instalación; la importación
  no les concede autoridad automáticamente.
