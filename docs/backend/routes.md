# Inventario HTTP

Rutas declaradas en el código, agrupadas por router. Este inventario no ejecuta
la aplicación ni duplica la inclusión histórica de Torznab. Los formularios
Pydantic y servicios fijan validación, respuesta y efectos. Autenticación y
excepciones públicas: [backend](README.md) y [seguridad](../security/README.md).

## download

Código: [api/downloads/download.py](../../api/downloads/download.py).

| Método | Ruta | Handler |
| --- | --- | --- |
| GET | `/api/download/{guid}_{suffix}` | `proxy_download_torrent` |

## torznab

Código: [api/torznab/torznab.py](../../api/torznab/torznab.py).

| Método | Ruta | Handler |
| --- | --- | --- |
| GET | `/api` | `torznab_endpoint` |

## ai

Código: [api/ui/ai.py](../../api/ui/ai.py).

| Método | Ruta | Handler |
| --- | --- | --- |
| POST | `/api/ui/ai/release_manual/{guid}` | `release_manual` |
| GET | `/api/ui/ai/config` | `get_ai_config` |
| POST | `/api/ui/ai/config` | `save_ai_config` |
| POST | `/api/ui/ai/ping` | `test_ai_provider` |
| POST | `/api/ui/ai/test` | `run_ai_test` |
| POST | `/api/ui/ai/force_specific` | `force_specific_ai` |
| GET | `/api/ui/ai/model_limits` | `get_model_limits` |
| POST | `/api/ui/ai/prompt` | `save_prompt` |
| POST | `/api/ui/ai/reset_quota` | `reset_ai_quota` |

## artwork

Código: [api/ui/artwork.py](../../api/ui/artwork.py).

| Método | Ruta | Handler |
| --- | --- | --- |
| GET | `/api/ui/artwork/settings` | `get_artwork_settings` |
| POST | `/api/ui/artwork/settings` | `set_artwork_settings` |
| GET | `/api/ui/artwork/torrent/{guid}/poster` | `get_torrent_artwork` |
| GET | `/api/ui/artwork/preview/{tvdb_id}/poster` | `get_preview_artwork` |
| GET | `/api/ui/artwork/series/{tvdb_id}/{kind}` | `get_series_artwork` |

## auth

Código: [api/ui/auth.py](../../api/ui/auth.py).

| Método | Ruta | Handler |
| --- | --- | --- |
| POST | `/api/ui/auth/setup` | `setup_system` |
| POST | `/api/ui/auth/login` | `login` |
| POST | `/api/ui/auth/logout` | `logout` |

## catalog

Código: [api/ui/catalog.py](../../api/ui/catalog.py).

| Método | Ruta | Handler |
| --- | --- | --- |
| GET | `/api/ui/catalog/sonarr/add-options` | `add_options` |
| POST | `/api/ui/catalog/sonarr/series/{tvdb_id}/add` | `add_series` |
| GET | `/api/ui/catalog/sonarr/browse` | `browse` |
| GET | `/api/ui/catalog/sonarr/series` | `list_series` |
| GET | `/api/ui/catalog/sonarr/series/{tvdb_id}` | `read_series` |
| POST | `/api/ui/catalog/sonarr/library/sync` | `sync_library` |
| GET | `/api/ui/catalog/sonarr/preview/{tvdb_id}` | `preview_series` |
| POST | `/api/ui/catalog/sonarr/series/{tvdb_id}/save` | `save_series` |
| POST | `/api/ui/catalog/sonarr/series/{tvdb_id}/refresh` | `refresh_series` |
| POST | `/api/ui/catalog/sonarr/series/delete-preview` | `series_delete_preview` |
| POST | `/api/ui/catalog/sonarr/series/delete` | `delete_series` |
| GET | `/api/ui/catalog/sonarr/tasks` | `task_status` |

## catalog_io

Código: [api/ui/catalog_io.py](../../api/ui/catalog_io.py).

| Método | Ruta | Handler |
| --- | --- | --- |
| GET | `/api/ui/catalog/export` | `download_catalog` |
| POST | `/api/ui/catalog/import` | `upload_catalog` |
| GET | `/api/ui/catalog/import/status` | `import_status` |

## health

Código: [api/ui/health.py](../../api/ui/health.py).

| Método | Ruta | Handler |
| --- | --- | --- |
| POST | `/api/ui/system/health/check` | `check_health` |
| GET | `/api/ui/system/health` | `health` |

## identity

Código: [api/ui/identity.py](../../api/ui/identity.py).

| Método | Ruta | Handler |
| --- | --- | --- |
| GET | `/api/ui/tvdb/local_candidates` | `get_local_candidates` |
| GET | `/api/ui/torrent/{guid}/candidates` | `get_torrent_candidates` |
| GET | `/api/ui/catalog/candidates` | `remote_search_candidates` |
| POST | `/api/ui/torrent/{guid}/link_tvdb` | `manual_link_tvdb` |

## indexers

Código: [api/ui/indexers.py](../../api/ui/indexers.py).

| Método | Ruta | Handler |
| --- | --- | --- |
| POST | `/api/ui/indexer` | `save_indexer` |
| DELETE | `/api/ui/indexer/{identifier}` | `delete_indexer` |
| PATCH | `/api/ui/indexer/{identifier}/toggle` | `toggle_indexer` |
| POST | `/api/ui/indexer/test/{identifier}` | `test_indexer` |

## logs

Código: [api/ui/logs.py](../../api/ui/logs.py).

| Método | Ruta | Handler |
| --- | --- | --- |
| GET | `/api/ui/logs` | `get_logs` |
| GET | `/api/ui/logs/export` | `export_logs` |
| DELETE | `/api/ui/logs` | `clear_logs` |

## recent

Código: [api/ui/recent.py](../../api/ui/recent.py).

| Método | Ruta | Handler |
| --- | --- | --- |
| GET | `/api/ui/recent` | `recent_uploads` |
| GET | `/api/ui/recent/page/{number}` | `older_uploads` |
| GET | `/api/ui/recent/torrent/{guid}` | `recent_detail` |
| POST | `/api/ui/recent/torrent/{guid}/save` | `save_recent` |

## sonarr

Código: [api/ui/sonarr.py](../../api/ui/sonarr.py).

| Método | Ruta | Handler |
| --- | --- | --- |
| POST | `/api/ui/system/sonarr` | `save_sonarr` |
| POST | `/api/ui/system/sonarr/test` | `test_sonarr` |
| POST | `/api/ui/system/sonarr/register` | `register_sonarr` |
| POST | `/api/ui/system/internal-url` | `save_internal_url` |

## system

Código: [api/ui/system.py](../../api/ui/system.py).

| Método | Ruta | Handler |
| --- | --- | --- |
| POST | `/api/ui/system/config` | `save_system_config` |
| POST | `/api/ui/system/apikey/regenerate` | `regenerate_api_key` |
| POST | `/api/ui/system/restart` | `restart_system` |
| POST | `/api/ui/system/advanced` | `save_advanced_settings` |
| POST | `/api/ui/system/radarr` | `save_radarr_config` |
| POST | `/api/ui/system/sync/{app_type}` | `sync_arr_app` |
| POST | `/api/ui/system/qbittorrent/test` | `test_qbittorrent` |
| POST | `/api/ui/system/qbittorrent` | `save_qbittorrent` |

## torrents

Código: [api/ui/torrents.py](../../api/ui/torrents.py).

| Método | Ruta | Handler |
| --- | --- | --- |
| GET | `/api/ui/cache` | `get_torrent_cache` |
| GET | `/api/ui/cache/series/{tvdb_id}` | `get_series_shelf` |
| GET | `/api/ui/cache/torrent/{guid}` | `get_torrent_detail` |
| PUT | `/api/ui/cache/{guid}` | `update_cache_entry` |
| DELETE | `/api/ui/cache/{guid}` | `delete_cache_entry` |
| POST | `/api/ui/search/cached` | `refresh_cached_search` |
| GET | `/api/ui/search/interactive` | `interactive_ui_search` |
| GET | `/api/ui/search` | `interactive_ui_search` |
| GET | `/api/ui/poster` | `proxy_poster` |
| GET | `/api/ui/qbittorrent/list` | `get_qbittorrent_list` |
| POST | `/api/ui/cache/rehydrate` | `start_rehydrate_cache_entries` |
| GET | `/api/ui/cache/rehydrate/active` | `get_active_rehydrate_job` |
| GET | `/api/ui/cache/rehydrate/{job_id}/status` | `get_rehydrate_job_status` |
| POST | `/api/ui/cache/rehydrate/{job_id}/cancel` | `cancel_rehydrate_job` |
| POST | `/api/ui/torrent/pair` | `pair_torrent` |
| GET | `/api/ui/torrent/{guid}/telemetry` | `get_torrent_client_telemetry` |
| POST | `/api/ui/torrent/{guid}/calculate_hash` | `calculate_torrent_info_hash` |
| POST | `/api/ui/torrent/{guid}/send_to_client` | `send_torrent_to_client` |

## updates

Código: [api/ui/updates.py](../../api/ui/updates.py).

| Método | Ruta | Handler |
| --- | --- | --- |
| GET | `/api/ui/updates` | `get_updates` |

## views

Código: [api/ui/views.py](../../api/ui/views.py).

| Método | Ruta | Handler |
| --- | --- | --- |
| GET | `/setup` | `render_setup` |
| GET | `/login` | `render_login` |
| GET | `/` | `render_indexers` |
| GET | `/indexers` | `render_indexers` |
| GET | `/cache` | `render_cache` |
| GET | `/events` | `render_events` |
| GET | `/cache/torrent/{guid}` | `render_torrent_detail` |
| GET | `/recent` | `render_recent` |
| GET | `/recent/torrent/{guid}` | `render_recent_detail` |
| GET | `/cache/edit/{guid}` | `render_torrent_edit` |
| GET | `/cache/series/{tvdb_id}` | `render_series_shelf` |
| GET | `/library/{tvdb_id}` | `render_series_shelf` |
| GET | `/series_search/{tvdb_id}` | `render_series_shelf` |
| GET | `/search` | `render_search` |
| GET | `/library` | `render_tvdb_cache` |
| GET | `/tvdb_cache` | `render_tvdb_cache` |
| GET | `/series_search` | `render_tvdb_search` |
| GET | `/tvdb_search` | `render_tvdb_search` |
| GET | `/torrent_lab` | `render_torrent_lab` |
| GET | `/ai` | `render_ai_lab` |
| GET | `/config` | `render_config` |

Las rutas HTML antiguas pueden redirigir a una página canónica. `GET /api`
selecciona operación mediante `t`, no mediante endpoints separados por cada
tipo Torznab. La autenticación OpenAPI estándar no sustituye el middleware propio.
