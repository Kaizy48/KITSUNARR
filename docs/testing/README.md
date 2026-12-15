# Pruebas y mantenimiento de contratos

## Ejecutar la suite

Instalar dependencias de `requirements.txt`, disponer de Node para contratos JS y
ejecutar desde la raíz:

```sh
PYTHONDONTWRITEBYTECODE=1 python tests/run_isolated.py
```

La misma entrada admite nombres unittest para una batería dirigida:

```sh
PYTHONDONTWRITEBYTECODE=1 python tests/run_isolated.py test_title_filter test_sonarr_catalog
```

El runner establece datos/secretos temporales **antes** de importar la app,
intercepta conexiones socket salientes, eleva `ResourceWarning` a error y cierra
engine/logging al salir. No retirar el bloqueo de red para resolver un fallo de
un test aislado. Los contratos que usan Node deben ejecutarse, no darse por
verificados si el intérprete falta y aparecen como omitidos.

## Cobertura por área

| Área | Suites principales |
| --- | --- |
| SQLite y portabilidad | `tests/database/`, `test_database_contract.py`, `test_catalog_import_jobs.py` |
| Cliente y registro Sonarr | `tests/arr/`, `test_sonarr_config_contract.py`, `test_connection_diagnostics.py` |
| Catálogo y API | `test_sonarr_catalog.py`, `test_catalog_api_contract.py` |
| Scraper y descarga | `tests/indexers/`, `test_tracker_availability.py`, `test_download_contract.py`, `test_torznab_contract.py` |
| Prefiltro, aliases, ingesta | `test_title_filter.py`, `test_phrase_search.py`, `test_query_search_feedback.py`, `test_complete_search.py`, `test_progressive_ingestion.py`, `test_search_ingestion_m6.py` |
| Supervisor y plazos | `test_supervised_search.py`, `test_registration_rss.py`, `test_progressive_identity.py` |
| Identidad y reaparición | `test_identity_m5.py`, `test_identity_flow_m5.py`, `test_global_identity.py`, `test_identity_rediscovery.py` |
| Temporadas y foro | `test_normalization_m5.py`, `test_season_resolution.py`, `test_forum_refinement.py`, `test_forum_cache.py`, `test_release_refinement.py` |
| IA y cuotas | `test_identity_runtime_m5.py`, `test_settings_polish.py`, `test_connection_checks_periodic.py` |
| qBittorrent y rehydrate | `test_qbittorrent_contract.py`, `test_ui_rehydrate_contract.py` |
| Arte/proxy | `test_artwork_m7.py`, `test_image_proxy_contract.py` |
| WebUI y seguridad | `test_frontend_*`, `test_webui_m9.py`, `test_feedback_m9.py`, `test_series_shelves_contract.py`, `test_torrent_detail_view_contract.py` |
| Galería TVDB/publicación | `test_catalog_design.py`, `test_canonical_publication.py` |
| Logs y versiones | `test_logs_contract.py`, `test_update_*`, contratos frontend asociados |
| Herramientas de barrido | `test_barrido_sonarr.py` |

Las suites de catálogo y borrado comprueban consulta sin altas implícitas, guardado
confirmado, impacto que cambia entre lectura y confirmación, productores activos y
conservación de fichas ajenas. La publicación durante un reproceso se comprueba con
Sonarr simulado detenido entre lecturas, leyendo el XML en ese intervalo.

Las pruebas de reinicio cubren el primer guardado de metadatos y el del worker sobre
series ya agrupadas. Los contratos WebUI ejercitan páginas de 25 tarjetas mixtas en
Caché y de 25 series en TVDB, con la última página y los filtros por alias.

El [mapa de módulos](../reference/modules.md) inventaría todos los archivos propios.
Los sufijos `_m1`…`_m9` de algunas suites solo forman parte del nombre del archivo.

## Fixtures y verificación

`tests/fixtures/unionfansub/` modela contratos HTML, incluyendo login HTTP 200.
`tests/database/fixtures/legacy_060.json` prueba la lectura offline de un formato
anterior, sin migrador. Los `.cjs` ejercitan controladores frontend con DOM/fetch
simulados; no sustituyen comprobar accesibilidad y diseño en un navegador.

## Herramientas de barrido

[Barrido de la biblioteca](barrido.md) describe `tools/barrido/`: recorrer todas las
series de Sonarr con un KITSUNARR aislado, reproducir el worker sin red del tracker y
comparar resultados entre versiones. No forman parte de la aplicación ni de la imagen.
