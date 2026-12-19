# Mapa de módulos propios

Inventario del código. Cada fila enlaza al código; los comentarios de
bloque explican los contratos locales antes de funciones, métodos y callbacks.
Las carpetas `venv`, datos, secretos y dependencias de terceros no son código
propio. Los contratos por área se consultan en el [índice](../README.md).

## Backend HTTP

| Código | Responsabilidad |
| --- | --- |
| [api/downloads/download.py](../../api/downloads/download.py) | Proxy autenticado de metainfo y resolución de GUID fuente. |
| [api/torznab/torznab.py](../../api/torznab/torznab.py) | Capacidades, búsqueda supervisada, relectura y serialización XML. |
| [api/ui/ai.py](../../api/ui/ai.py) | Configuración IA, cuotas, preview, selección y vuelta al automático. |
| [api/ui/artwork.py](../../api/ui/artwork.py) | Política de imágenes y endpoints neutrales de arte. |
| [api/ui/auth.py](../../api/ui/auth.py) | Setup validado, Argon2, login JWT ligado al administrador y logout de cookie. |
| [api/ui/catalog.py](../../api/ui/catalog.py) | Biblioteca Sonarr local, búsqueda explícita, refresh, alta y tareas. |
| [api/ui/catalog_io.py](../../api/ui/catalog_io.py) | Upload/export del catálogo portable y progreso de importación. |
| [api/ui/health.py](../../api/ui/health.py) | Lectura de requisitos y solicitud asíncrona de sondas. |
| [api/ui/identity.py](../../api/ui/identity.py) | Candidatos y vínculo manual por identidad TVDB. |
| [api/ui/indexers.py](../../api/ui/indexers.py) | Asistente de indexador: acceso, intervalo de últimas subidas, habilitar, eliminar y probar. |
| [api/ui/recent.py](../../api/ui/recent.py) | Últimas subidas guardadas, páginas anteriores, vista previa y guardado en la biblioteca. |
| [api/ui/logs.py](../../api/ui/logs.py) | Lectura, filtros, exportación censurada y borrado de eventos. |
| [api/ui/router.py](../../api/ui/router.py) | Agregación de routers de interfaz y servicios compatibles. |
| [api/ui/sonarr.py](../../api/ui/sonarr.py) | Guardar/probar Sonarr, URL interna y registro de indexador. |
| [api/ui/system.py](../../api/ui/system.py) | Configuración general, clave local, Radarr, cliente y reinicio. |
| [api/ui/torrents.py](../../api/ui/torrents.py) | Biblioteca y edición, búsqueda interactiva, proxy de imágenes, rehydrate y acciones qB. |
| [api/ui/updates.py](../../api/ui/updates.py) | Snapshot del comprobador de versiones para la WebUI. |
| [api/ui/views.py](../../api/ui/views.py) | Páginas Jinja y redirects compatibles, recursos TVDB versionados. |

## Composición e infraestructura

| Código | Responsabilidad |
| --- | --- |
| [core/app/background.py](../../core/app/background.py) | Worker por señales/vencimientos, pausa y lotes máximos. |
| [core/app/catalog_format.py](../../core/app/catalog_format.py) | DTOs y validación estricta del formato portable. |
| [core/app/catalog_io.py](../../core/app/catalog_io.py) | Sesiones, exportación, preflight/restauración atómica y remapeo de relaciones. |
| [core/app/catalog_legacy.py](../../core/app/catalog_legacy.py) | Adaptación offline de exportaciones relacionales antiguas, sin ORM retirado. |
| [core/app/encrypt.py](../../core/app/encrypt.py) | Clave maestra Fernet, cifrado compatible y contraseña Argon2. |
| [core/app/logger.py](../../core/app/logger.py) | Formato, categorías, rotación, saneamiento y censura para exportar. |
| [core/app/version.py](../../core/app/version.py) | Versión/SHA/canal instalados desde entorno y VERSION. |
| [core/app/web_assets.py](../../core/app/web_assets.py) | Huella acotada de CSS/JS locales para invalidación de recursos TVDB. |
| [main.py](../../main.py) | Composición FastAPI, arranque/cierre, seguridad y routers. |

## Base de datos

| Código | Responsabilidad |
| --- | --- |
| [core/database/catalog.py](../../core/database/catalog.py) | Escritores relacionales de series, temporadas, episodios y candidatos. |
| [core/database/catalog_models.py](../../core/database/catalog_models.py) | Modelos neutrales y constraints del catálogo/evidencias. |
| [core/database/connection.py](../../core/database/connection.py) | Factory de engine SQLite y activación de FKs por conexión. |
| [core/database/engine.py](../../core/database/engine.py) | Engine de instalación y creación de tablas; no migraciones. |
| [core/database/models.py](../../core/database/models.py) | Configuración, tracker, IA, consumo y ficha TorrentCache. |

## Indexadores

| Código | Responsabilidad |
| --- | --- |
| [core/app/indexers/base.py](../../core/app/indexers/base.py) | Interfaz BaseIndexer, resultados parciales y errores del adaptador. |
| [core/app/indexers/availability.py](../../core/app/indexers/availability.py) | Estado del tracker en memoria: caída, consulta rechazada, espera creciente entre sondas. |
| [core/app/indexers/deduplication.py](../../core/app/indexers/deduplication.py) | Exclusión por GUID/DB del raspado en frío. |
| [core/app/indexers/forum_cache.py](../../core/app/indexers/forum_cache.py) | Caché persistente de hilos del foro (tabla `forum_thread`). |
| [core/app/indexers/forum.py](../../core/app/indexers/forum.py) | Parser del primer post y relaciones verificadas del foro. |
| [core/app/indexers/manager.py](../../core/app/indexers/manager.py) | Registro de adaptadores nativos por clave estable. |
| [core/app/indexers/pacing.py](../../core/app/indexers/pacing.py) | Cola por prioridad (Sonarr, fondo, WebUI), pausa y cooldown compartidos de páginas tracker. |
| [core/app/indexers/snapshots.py](../../core/app/indexers/snapshots.py) | DTOs inmutables de ficha/archivo/captura y fusión de observaciones. |
| [core/app/indexers/unionfansub.py](../../core/app/indexers/unionfansub.py) | Login, browse paginado, detalles, AJAX, foro y descarga Union Fansub. |

## Aplicación e integraciones

| Código | Responsabilidad |
| --- | --- |
| [services/ai/identity.py](../../services/ai/identity.py) | Adaptadores HTTP IA y errores cerrados. |
| [services/ai/runtime.py](../../services/ai/runtime.py) | Configuración efectiva, reserva de cuota e inferencia compartida. |
| [services/arr/manager.py](../../services/arr/manager.py) | Registro/prueba de indexador Torznab en Sonarr o Radarr. |
| [services/arr/series_add.py](../../services/arr/series_add.py) | Opciones y alta explícita de serie en Sonarr. |
| [services/arr/sonarr_client.py](../../services/arr/sonarr_client.py) | Cliente API v3 acotado, URLs, protocolo y transporte seguro. |
| [services/arr/sonarr_contracts.py](../../services/arr/sonarr_contracts.py) | DTOs y parseo validado de series, aliases, temporadas, episodios e imágenes. |
| [services/artwork/__init__.py](../../services/artwork/__init__.py) | Paquete del resolvedor neutral de imágenes. |
| [services/artwork/cache.py](../../services/artwork/cache.py) | LRU RAM, backoff y disco reconstruible confinado/atómico. |
| [services/artwork/images.py](../../services/artwork/images.py) | Límites, MIME/firma y descargas de imágenes controladas. |
| [services/artwork/resolver.py](../../services/artwork/resolver.py) | Prioridad Sonarr → tracker → logo y política de caché. |
| [services/catalog_import.py](../../services/catalog_import.py) | Importación supervisada: restaurar, rehidratar, checker obligatorio y nuevo raspado de las fichas que no lo superan. |
| [services/connection_checks.py](../../services/connection_checks.py) | Sondas de configuración guardada cada ocho horas o a petición. |
| [services/health.py](../../services/health.py) | Requisitos locales, avisos y últimos resultados sin historial creciente. |
| [services/metadata/catalog.py](../../services/metadata/catalog.py) | Orquestación Sonarr, índice, candidatos, confirmación y database_call. |
| [services/metadata/catalog_store.py](../../services/metadata/catalog_store.py) | Lectura/escritura breve de catálogo, procedencia y guardas de conexión. |
| [services/metadata/changes.py](../../services/metadata/changes.py) | Inputs/revisión e invalidación de decisiones automáticas. |
| [services/metadata/contracts.py](../../services/metadata/contracts.py) | Contratos desacoplados de identidad, catálogo y evidencia. |
| [services/metadata/forum_discovery.py](../../services/metadata/forum_discovery.py) | Cola supervisada para otros fansubs con pacing y guardado progresivo. |
| [services/metadata/forum_resolution.py](../../services/metadata/forum_resolution.py) | Equivalencias, anclas, cobertura y procedencia invalidable del foro. |
| [services/metadata/identity.py](../../services/metadata/identity.py) | Normalización textual, comparación global, pool y contrato de prompt/respuesta. |
| [services/metadata/identity_runner.py](../../services/metadata/identity_runner.py) | Orquestación exclusiva de identificación, IA, confirmación y normalización. |
| [services/metadata/identity_store.py](../../services/metadata/identity_store.py) | Snapshots de decisión, persistencia atómica, manuales y reintentos. |
| [services/metadata/ingestion.py](../../services/metadata/ingestion.py) | Escritor único de snapshots y propiedad/frescura de campos. |
| [services/metadata/metadata_wait.py](../../services/metadata/metadata_wait.py) | Progreso por señales, prioridad y espera de metadatos con reserva HTTP. |
| [services/metadata/normalization.py](../../services/metadata/normalization.py) | Normalización básica y preparación de decisiones de temporada. |
| [services/metadata/normalization_store.py](../../services/metadata/normalization_store.py) | Persistencia independiente de normalización con guardas/manuales. |
| [services/metadata/presentation.py](../../services/metadata/presentation.py) | Proyección neutral para WebUI y DTOs de compatibilidad. |
| [services/metadata/publication.py](../../services/metadata/publication.py) | Nombre canónico publicable y marcadores técnicos sin reescribir origen. |
| [services/metadata/query_identity.py](../../services/metadata/query_identity.py) | Hipótesis aditivas recomendadas, revisión y memoria de exclusiones. |
| [services/recent_uploads.py](../../services/recent_uploads.py) | Consulta periódica de últimas subidas, alta de fichas de la biblioteca y lecturas en memoria para la WebUI. |
| [services/metadata/search.py](../../services/metadata/search.py) | Parseo de parámetros, contexto inmutable, aliases y dispatcher. |
| [services/metadata/search_jobs.py](../../services/metadata/search_jobs.py) | Propiedad de productores, deduplicación, ventanas y buffers efímeros. |
| [services/metadata/season_resolution.py](../../services/metadata/season_resolution.py) | Temporadas por título/sinopsis, aliases, archivos, extras y episodios. |
| [services/metadata/specials.py](../../services/metadata/specials.py) | Contraste de subtítulos/padres con episodios S00 de Sonarr. |
| [services/metadata/tasks.py](../../services/metadata/tasks.py) | Supervisor acotado, deduplicación y drenaje de catálogo/acciones. |
| [services/metadata/title_filter.py](../../services/metadata/title_filter.py) | Prefiltro contenido/tolerante previo a raspado con reglas de números. |
| [services/metadata/trace.py](../../services/metadata/trace.py) | Evento por GUID del estado persistido después del commit. |
| [services/torrent/metainfo.py](../../services/torrent/metainfo.py) | Infohash v1 mediante bencode y SHA-1. |
| [services/torrent/qbittorrent.py](../../services/torrent/qbittorrent.py) | Sesión, login/versión, metainfo al cliente y telemetría por hash. |
| [services/updates/__init__.py](../../services/updates/__init__.py) | Paquete de consulta de nuevas versiones. |
| [services/updates/github_updates.py](../../services/updates/github_updates.py) | Comparación release/ramas, caché, ETag, backoff y notas saneadas. |

## JavaScript propio

Los scripts son cargados por página desde Jinja. Los nombres globales compartidos
exigen conservar orden de carga; no son módulos ES independientes. La réplica
TVDB tiene CSS/JS propios y no modifica el renderer de la biblioteca torrent.

| Código | Responsabilidad |
| --- | --- |
| [globals.js](../../static/js/core/globals.js) | Constantes/estado de presentación compartido. |
| [health.js](../../static/js/core/health.js) | Triángulo, panel de notificaciones y sondas. |
| [modals.js](../../static/js/core/modals.js) | Apertura/cierre y estado de diálogos comunes. |
| [series_delete.js](../../static/js/core/series_delete.js) | Selección, impacto y confirmación del borrado de series compartido. |
| [navigation.js](../../static/js/core/navigation.js) | Sidebar contraíble, drawer móvil y persistencia de preferencia. |
| [tags.js](../../static/js/core/tags.js) | Tarjetas torrent/serie, metadatos compactos y arte. |
| [torrent_card.js](../../static/js/core/torrent_card.js) | Tarjeta de ficha compartida por biblioteca, estanterías y últimas subidas. |
| [torrent_filters.js](../../static/js/core/torrent_filters.js) | Filtros desplegables compartidos y selección de categorías. |
| [updates.js](../../static/js/core/updates.js) | Avisos main/develop y Markdown restringido al modal. |
| [utils.js](../../static/js/core/utils.js) | Fetch/utilidades, texto seguro, tamaños y enlaces de arte. |
| [ai_lab.js](../../static/js/views/ai_lab.js) | Laboratorio, selección, preview y diagnóstico IA. |
| [cache.js](../../static/js/views/cache.js) | Biblioteca torrent, agrupación, selección, importar y rehidratar. |
| [catalog_detail.js](../../static/js/views/catalog_detail.js) | Galería de metadatos, ficha maestra y temporadas/episodios locales. |
| [catalog_posters.js](../../static/js/views/catalog_posters.js) | Réplica de tarjetas verdes exclusiva de metadatos. |
| [config.js](../../static/js/views/config.js) | Conexiones/configuración, pruebas y cuotas IA. |
| [edit_torrent.js](../../static/js/views/edit_torrent.js) | Edición de ficha, elección manual de identidad y de rango de episodios. |
| [events.js](../../static/js/views/events.js) | Consola con filtros, polling encadenado y exportación censurada. |
| [indexers.js](../../static/js/views/indexers.js) | Asistente y operaciones de indexadores. |
| [library.js](../../static/js/views/library.js) | Galería local y búsqueda explícita de metadatos Sonarr. |
| [login.js](../../static/js/views/login.js) | Formulario de acceso y redirect tras respuesta. |
| [recent.js](../../static/js/views/recent.js) | Pestaña de últimas subidas y carga de páginas anteriores. |
| [search.js](../../static/js/views/search.js) | Búsqueda tracker, resultados parciales y filtros. |
| [series.js](../../static/js/views/series.js) | Estantería de torrents de una identidad, con fichas de varias temporadas en cada una. |
| [settings.js](../../static/js/views/settings.js) | Cambios por bloque, toolbar y confirmación de guardado. |
| [setup.js](../../static/js/views/setup.js) | Formulario de primer administrador. |
| [sonarr_add.js](../../static/js/views/sonarr_add.js) | Formulario de alta con carpetas, calidad y monitorización. |
| [torrent_lab.js](../../static/js/views/torrent_lab.js) | Controlador histórico conservado por contratos; ruta redirigida. |
| [tracker_torrent.js](../../static/js/views/tracker_torrent.js) | Detalle de ficha y vista previa de últimas subidas, imágenes, archivos, acciones de cliente y aviso del tracker. |

## Estilos y plantillas

| Código | Responsabilidad |
| --- | --- |
| [catalog.css](../../static/css/catalog.css) | Galería de ficha maestra TVDB y adaptación a ancho real. |
| [catalog_posters.css](../../static/css/catalog_posters.css) | Pósters verdes solo de biblioteca de metadatos. |
| [events.css](../../static/css/events.css) | Consola y exportación de eventos. |
| [navigation.css](../../static/css/navigation.css) | Sidebar/drawer. |
| [settings.css](../../static/css/settings.css) | Bloques/toolbar/formularios de Ajustes. |
| [style.css](../../static/css/style.css) | Paleta, componentes globales y tarjetas torrent. |
| [base.html](../../templates/base.html) | Marco, navegación, notificaciones, actualizaciones y scripts comunes. |
| [components/catalog_detail.html](../../templates/components/catalog_detail.html) | Ficha maestra, sinopsis/datos y temporadas desplegables. |
| [components/delete_series_button.html](../../templates/components/delete_series_button.html) | Botón de borrado de series compartido por las bibliotecas. |
| [components/library_pagination.html](../../templates/components/library_pagination.html) | Controles al pie de las bibliotecas torrent y TVDB. |
| [components/modal_ai.html](../../templates/components/modal_ai.html) | Diálogos de diagnóstico/selección IA. |
| [components/modal_indexer.html](../../templates/components/modal_indexer.html) | Asistente de indexador: acceso e intervalo. |
| [components/unionfansub_logo.html](../../templates/components/unionfansub_logo.html) | Logotipo de Unión Fansub con enlace a su web. |
| [components/modal_info.html](../../templates/components/modal_info.html) | Diálogo de información de torrent. |
| [components/modal_system.html](../../templates/components/modal_system.html) | Diálogos de configuración/sistema. |
| [components/sonarr_add.html](../../templates/components/sonarr_add.html) | Confirmación de alta Sonarr. |
| [components/torrent_filters.html](../../templates/components/torrent_filters.html) | Formulario desplegable compartido para filtros torrent. |
| [views/ai_lab.html](../../templates/views/ai_lab.html) | Laboratorio IA. |
| [views/cache.html](../../templates/views/cache.html) | Biblioteca Fichas Torrent. |
| [views/catalog_series.html](../../templates/views/catalog_series.html) | Página /library/{tvdb_id} y recursos propios. |
| [views/config.html](../../templates/views/config.html) | Ajustes verticales. |
| [views/edit_torrent.html](../../templates/views/edit_torrent.html) | Edición de ficha. |
| [views/events.html](../../templates/views/events.html) | Consola de eventos. |
| [views/indexers.html](../../templates/views/indexers.html) | Indexadores configurados. |
| [views/library.html](../../templates/views/library.html) | Biblioteca y búsqueda de metadatos, tarjetas nativas. |
| [views/login.html](../../templates/views/login.html) | Acceso. |
| [views/recent.html](../../templates/views/recent.html) | Últimas subidas. |
| [views/search.html](../../templates/views/search.html) | Búsqueda tracker. |
| [views/series.html](../../templates/views/series.html) | Estantería de fichas torrent por serie. |
| [views/setup.html](../../templates/views/setup.html) | Primer administrador. |
| [views/torrent_lab.html](../../templates/views/torrent_lab.html) | Plantilla histórica sin ruta de render activa. |
| [views/tracker_torrent.html](../../templates/views/tracker_torrent.html) | Detalle de ficha tracker. |

## Recursos y pruebas

`static/img/` contiene logos/iconos propios y de atribución.
[Dependencias frontend](../../static/vendor/README.md) conserva versiones, hashes y
licencias de Marked/DOMPurify; no se reescriben como código propio.

[Guía de pruebas](../testing/README.md) agrupa cobertura, runner y aislamiento.
Inventario de sus archivos ejecutables y de datos:

| Archivo | Tipo |
| --- | --- |
| [tests/arr/__init__.py](../../tests/arr/__init__.py) | Marcador de paquete de pruebas |
| [tests/arr/test_arr_registration.py](../../tests/arr/test_arr_registration.py) | Prueba/soporte unittest |
| [tests/arr/test_sonarr_client.py](../../tests/arr/test_sonarr_client.py) | Prueba/soporte unittest |
| [tests/database/__init__.py](../../tests/database/__init__.py) | Marcador de paquete de pruebas |
| [tests/database/fixtures/legacy_060.json](../../tests/database/fixtures/legacy_060.json) | Fixture portable |
| [tests/database/test_m1_catalog.py](../../tests/database/test_m1_catalog.py) | Prueba/soporte unittest |
| [tests/database/test_m2_portability.py](../../tests/database/test_m2_portability.py) | Prueba/soporte unittest |
| [tests/fixtures/canonical_publication.cjs](../../tests/fixtures/canonical_publication.cjs) | Contrato DOM/JS simulado |
| [tests/fixtures/library_import_feedback.cjs](../../tests/fixtures/library_import_feedback.cjs) | Contrato DOM/JS simulado |
| [tests/fixtures/library_polish.cjs](../../tests/fixtures/library_polish.cjs) | Contrato DOM/JS simulado |
| [tests/fixtures/settings_form.cjs](../../tests/fixtures/settings_form.cjs) | Contrato DOM/JS simulado |
| [tests/fixtures/sonarr_config_ui.cjs](../../tests/fixtures/sonarr_config_ui.cjs) | Contrato DOM/JS simulado |
| [tests/fixtures/unionfansub/details_valid.html](../../tests/fixtures/unionfansub/details_valid.html) | Fixture de parser |
| [tests/fixtures/unionfansub/filelist_ajax.html](../../tests/fixtures/unionfansub/filelist_ajax.html) | Fixture de parser |
| [tests/fixtures/unionfansub/login_200.html](../../tests/fixtures/unionfansub/login_200.html) | Fixture de parser |
| [tests/fixtures/update_notices.cjs](../../tests/fixtures/update_notices.cjs) | Comportamiento simulado de avisos main y develop |
| [tests/fixtures/webui_m9.cjs](../../tests/fixtures/webui_m9.cjs) | Contrato DOM/JS simulado |
| [tests/indexers/__init__.py](../../tests/indexers/__init__.py) | Marcador de paquete de pruebas |
| [tests/indexers/test_unionfansub_parser.py](../../tests/indexers/test_unionfansub_parser.py) | Prueba/soporte unittest |
| [tests/run_isolated.py](../../tests/run_isolated.py) | Entrada aislada de la suite |
| [tests/test_artwork_m7.py](../../tests/test_artwork_m7.py) | Prueba/soporte unittest |
| [tests/test_auth_setup.py](../../tests/test_auth_setup.py) | Prueba/soporte unittest |
| [tests/test_barrido_sonarr.py](../../tests/test_barrido_sonarr.py) | Prueba/soporte unittest |
| [tests/test_beta_polish.py](../../tests/test_beta_polish.py) | Prueba/soporte unittest |
| [tests/test_canonical_publication.py](../../tests/test_canonical_publication.py) | Prueba/soporte unittest |
| [tests/test_catalog_api_contract.py](../../tests/test_catalog_api_contract.py) | Prueba/soporte unittest |
| [tests/test_catalog_design.py](../../tests/test_catalog_design.py) | Prueba/soporte unittest |
| [tests/test_catalog_import_jobs.py](../../tests/test_catalog_import_jobs.py) | Prueba/soporte unittest |
| [tests/test_complete_search.py](../../tests/test_complete_search.py) | Prueba/soporte unittest |
| [tests/test_connection_checks_periodic.py](../../tests/test_connection_checks_periodic.py) | Prueba/soporte unittest |
| [tests/test_connection_diagnostics.py](../../tests/test_connection_diagnostics.py) | Prueba/soporte unittest |
| [tests/test_database_contract.py](../../tests/test_database_contract.py) | Prueba/soporte unittest |
| [tests/test_download_contract.py](../../tests/test_download_contract.py) | Prueba/soporte unittest |
| [tests/test_feedback_m9.py](../../tests/test_feedback_m9.py) | Prueba/soporte unittest |
| [tests/test_forum_cache.py](../../tests/test_forum_cache.py) | Prueba/soporte unittest |
| [tests/test_forum_refinement.py](../../tests/test_forum_refinement.py) | Prueba/soporte unittest |
| [tests/test_frontend_logs_contract.py](../../tests/test_frontend_logs_contract.py) | Prueba/soporte unittest |
| [tests/test_frontend_modal_contract.py](../../tests/test_frontend_modal_contract.py) | Prueba/soporte unittest |
| [tests/test_frontend_navigation_contract.py](../../tests/test_frontend_navigation_contract.py) | Prueba/soporte unittest |
| [tests/test_frontend_rehydrate_contract.py](../../tests/test_frontend_rehydrate_contract.py) | Prueba/soporte unittest |
| [tests/test_frontend_security_contract.py](../../tests/test_frontend_security_contract.py) | Prueba/soporte unittest |
| [tests/test_frontend_sonarr_contract.py](../../tests/test_frontend_sonarr_contract.py) | Prueba/soporte unittest |
| [tests/test_frontend_update_contract.py](../../tests/test_frontend_update_contract.py) | Prueba/soporte unittest |
| [tests/test_global_identity.py](../../tests/test_global_identity.py) | Prueba/soporte unittest |
| [tests/test_identity_flow_m5.py](../../tests/test_identity_flow_m5.py) | Prueba/soporte unittest |
| [tests/test_identity_m5.py](../../tests/test_identity_m5.py) | Prueba/soporte unittest |
| [tests/test_identity_rediscovery.py](../../tests/test_identity_rediscovery.py) | Prueba/soporte unittest |
| [tests/test_identity_runtime_m5.py](../../tests/test_identity_runtime_m5.py) | Prueba/soporte unittest |
| [tests/test_image_proxy_contract.py](../../tests/test_image_proxy_contract.py) | Prueba/soporte unittest |
| [tests/test_indexer_settings.py](../../tests/test_indexer_settings.py) | Prueba/soporte unittest |
| [tests/test_logs_contract.py](../../tests/test_logs_contract.py) | Prueba/soporte unittest |
| [tests/test_normalization_m5.py](../../tests/test_normalization_m5.py) | Prueba/soporte unittest |
| [tests/test_phrase_search.py](../../tests/test_phrase_search.py) | Prueba/soporte unittest |
| [tests/test_progressive_identity.py](../../tests/test_progressive_identity.py) | Prueba/soporte unittest |
| [tests/test_progressive_ingestion.py](../../tests/test_progressive_ingestion.py) | Prueba/soporte unittest |
| [tests/test_qbittorrent_contract.py](../../tests/test_qbittorrent_contract.py) | Prueba/soporte unittest |
| [tests/test_query_search_feedback.py](../../tests/test_query_search_feedback.py) | Prueba/soporte unittest |
| [tests/test_recent_uploads.py](../../tests/test_recent_uploads.py) | Prueba/soporte unittest |
| [tests/test_recent_view.py](../../tests/test_recent_view.py) | Prueba/soporte unittest |
| [tests/test_registration_rss.py](../../tests/test_registration_rss.py) | Prueba/soporte unittest |
| [tests/test_release_refinement.py](../../tests/test_release_refinement.py) | Prueba/soporte unittest |
| [tests/test_search_ingestion_m6.py](../../tests/test_search_ingestion_m6.py) | Prueba/soporte unittest |
| [tests/test_search_m6.py](../../tests/test_search_m6.py) | Prueba/soporte unittest |
| [tests/test_season_resolution.py](../../tests/test_season_resolution.py) | Prueba/soporte unittest |
| [tests/test_secrets_hardening.py](../../tests/test_secrets_hardening.py) | Prueba/soporte unittest |
| [tests/test_series_shelves_contract.py](../../tests/test_series_shelves_contract.py) | Prueba/soporte unittest |
| [tests/test_settings_polish.py](../../tests/test_settings_polish.py) | Prueba/soporte unittest |
| [tests/test_sonarr_catalog.py](../../tests/test_sonarr_catalog.py) | Prueba/soporte unittest |
| [tests/test_sonarr_config_contract.py](../../tests/test_sonarr_config_contract.py) | Prueba/soporte unittest |
| [tests/test_supervised_search.py](../../tests/test_supervised_search.py) | Prueba/soporte unittest |
| [tests/test_title_filter.py](../../tests/test_title_filter.py) | Prueba/soporte unittest |
| [tests/test_torrent_detail_view_contract.py](../../tests/test_torrent_detail_view_contract.py) | Prueba/soporte unittest |
| [tests/test_torznab_contract.py](../../tests/test_torznab_contract.py) | Prueba/soporte unittest |
| [tests/test_tracker_availability.py](../../tests/test_tracker_availability.py) | Prueba/soporte unittest |
| [tests/test_tracker_priority.py](../../tests/test_tracker_priority.py) | Prueba/soporte unittest |
| [tests/test_ui_rehydrate_contract.py](../../tests/test_ui_rehydrate_contract.py) | Prueba/soporte unittest |
| [tests/test_update_build_contract.py](../../tests/test_update_build_contract.py) | Prueba/soporte unittest |
| [tests/test_update_checker_contract.py](../../tests/test_update_checker_contract.py) | Prueba/soporte unittest |
| [tests/test_webui_m9.py](../../tests/test_webui_m9.py) | Prueba/soporte unittest |

## Herramientas de desarrollo

Uso y salidas en [Barrido de la biblioteca](../testing/barrido.md).

| Código | Responsabilidad |
| --- | --- |
| [tools/barrido/bruto.py](../../tools/barrido/bruto.py) | Caché en bruto de las respuestas del tracker. |
| [tools/barrido/comparar.py](../../tools/barrido/comparar.py) | Diferencias, métricas, precisión y motivos entre resultados. |
| [tools/barrido/directo.py](../../tools/barrido/directo.py) | Barrido contra el Sonarr instalado, solo lectura. |
| [tools/barrido/ejecutar.py](../../tools/barrido/ejecutar.py) | Barrido completo con clon de Sonarr. |
| [tools/barrido/entorno.py](../../tools/barrido/entorno.py) | Rutas, puertos y preparación comunes. |
| [tools/barrido/informe.py](../../tools/barrido/informe.py) | Informe, métricas y SQLite portable. |
| [tools/barrido/reproducir.py](../../tools/barrido/reproducir.py) | Reproducción offline de la identificación. |
| [tools/barrido/sonda.py](../../tools/barrido/sonda.py) | Observación de eventos del KITSUNARR aislado. |
| [tools/barrido/volcado.py](../../tools/barrido/volcado.py) | Volcado de los datos del tracker por ficha. |

## Comentarios y documentación

Un cambio de contrato debe actualizar su documento por área y el comentario de
bloque de la función. Documentar entradas, resultado, efectos, errores y helpers
necesarios; evitar comentarios que repitan únicamente el nombre. Antes de borrar
un fichero, buscar importadores, includes, rutas, scripts y consumidores de tests.
