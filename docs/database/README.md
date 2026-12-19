# Base de datos del catálogo

SQLite conserva los snapshots del tracker, las decisiones de identificación y
una copia de metadatos de Sonarr. Sonarr acredita identidad y numeración; importar
JSON o encontrar un parecido textual no convierte los datos en autoridad.

El [diccionario de modelos](schema.md) enumera campos, tipos, defaults, relaciones
y restricciones declaradas. El formato portable tiene su propia lista cerrada,
no equivale a volcar todas las tablas de instalación.

## Tablas activas

| Tabla | Responsabilidad |
| --- | --- |
| `systemconfig` | Administrador, API Torznab, URL interna, conexiones Arr/qB y política de imágenes. Secretos cifrados. |
| `indexerconfig` | Tracker habilitado y credenciales de sesión. |
| `aiconfig`, `aimodel` | Proveedor/modelo, interruptores, límites y contadores de consumo. |
| `torrentcache` | Snapshot del tracker, tamaño en bytes, fechas, archivos, capturas, overrides y telemetría del cliente. |
| `series` | Identidad TVDB, ID local de Sonarr, título canónico, aliases, sinopsis, estado y fechas de acreditación. |
| `series_season_alias` | Alias acreditado con ámbito oficial o scene. No infiere temporadas por posición. |
| `season` | Temporada oficial por `(series_id, season_number)`. |
| `episode` | Episodio oficial, numeración absoluta/scene y metadatos disponibles. |
| `torrent_series_candidate` | Relaciones a maestros locales de la revisión actual. |
| `torrent_candidate_pool` | Hipótesis aún no acreditadas, recomendación de búsqueda y rechazos por revisión/conexión. |
| `torrent_forum_evidence` | Procedencia invalidable de equivalencias observadas del foro. |
| `forum_thread` | Caché de hilos del foro ya validados; puede vaciarse sin perder decisiones. |
| `special_runtime` | Duración en minutos de cada especial S00 según Sonarr. |
| `indexer_feed` | Calendario e id más alto visto de la consulta de últimas subidas por indexador. |
| `recent_upload` | Las 25 últimas subidas por indexador, sean o no de la biblioteca. |
| `series_search` | Series buscadas enteras por indexador y temporadas pendientes de entregar por RSS. |

No hay tablas paralelas para descargar directamente datos de TVDB ni reservas de
proveedores adicionales. Los nombres compatibles `tvdb_id`, `tvdb_status` y otros
campos de presentación no sustituyen el vínculo neutral `series_id`.

## Autoridad y estados

`Series.origin` diferencia datos importados, búsqueda explícita de metadatos y
biblioteca Sonarr. Solo Sonarr acredita sus IDs, pertenencia y timestamps.
La identificación automática requiere biblioteca y episodios; el selector manual
permite una elección explícita mediante las operaciones supervisadas del catálogo.

Identificación y normalización tienen estados separados: `pending`, `ready`,
`not_found`, `blocked`, `transient_error`. Un error transitorio exige fecha de
reintento; los terminales se reabren al cambiar evidencia o por acción explícita.
Una decisión manual se protege frente a respuestas automáticas tardías.

Temporada desconocida es `-1` en una ficha torrent. `0` significa especiales.
El catálogo de temporadas/episodios solo admite números no negativos.

## Integridad y transacciones

- `core/database/connection.py` activa `PRAGMA foreign_keys=ON` en cada conexión,
  incluido el engine de runtime.
- Borrar un maestro vinculado está restringido. Temporadas, episodios y relaciones
  tienen sus políticas de cascada; una eliminación explícita debe respetarlas.
- `catalog_session` posee lecturas consistentes y escrituras `BEGIN IMMEDIATE`.
- `database_call` drena el thread SQLite al cancelar: no abandona una transacción
  mientras se libera el trabajo o se apaga el servicio.
- Antes de confirmar HTTP se revalidan conexión, revisión y propiedad de la ficha.

## Esquema y portabilidad

La 0.6.1 requiere una base nueva: añade `Episode.finale_type`,
`TorrentCache.covered_episode_start/end` con sus constraints y la tabla
`forum_thread`. La 0.6.2 solo añade tablas (`indexer_feed`, `recent_upload`,
`series_search`, `special_runtime`), así que se actualiza sobre una base 0.6.1.
`create_all()` crea tablas ausentes, **no migra** columnas ni constraints. La aplicación no borra, renombra ni reconstruye la base
anterior. Exportar antes de actualizar permite recuperar fichas mediante el
[catálogo portable](portability.md); la configuración se introduce de nuevo.

No copiar el archivo SQLite anterior encima del nuevo esquema. Conservar el
respaldo completo junto a sus secretos permite volver a la versión anterior.

## Código y pruebas

Modelos: `core/database/models.py`, `catalog_models.py`.
Writers relacionales: `core/database/catalog.py`.
Importación/exportación: `core/app/catalog_format.py`, `catalog_io.py`.

Las suites `tests/database/`, `test_beta_polish.py`, `test_catalog_import_jobs.py`
verifican DB nueva, claves foráneas, rollback, relaciones, overrides y conflictos.

Referencia: [integridad relacional SQLite](https://www.sqlite.org/foreignkeys.html).
