# Catálogo Sonarr: persistencia y ciclo de vida

## Alcance

La [identificación](identification.md), las acciones explícitas y la
[WebUI](../WebUI/README.md) comparten el catálogo neutral. No quedan tablas ni
clientes directos de TVDB. La biblioteca local expone procedencia, identidad,
temporadas y episodios mediante API privada y galerías de metadatos.
`find_candidates` devuelve candidatos temporales para selección manual.
El worker usa `discover_candidates(..., progressive=True)` para comparar variantes
localmente contra biblioteca y reunir todos los recomendados más cinco adicionales,
sin maestros previos; `query_hypothesis` obtiene contexto por ID de la misma
biblioteca. `prepare_series` verifica serie/episodios sin persistir y
`commit_staged` materializa solo el maestro que el torrent logra vincular.
No hay lookup ni petición por prefijo en esta identificación automática.
El índice de aliases para hipótesis vive en RAM cinco minutos por conexión.
Máximo5.000series, cola16 para GET compartido y refresco ante ID ausente cacheado.
El buscador general queda para consulta manual y guardado explícito.
El esquema acepta numeración por año de Sonarr; una DB histórica con constraints
más restrictivos no se actualiza con create_all. Los episodios guardan además la
marca `finaleType` de Sonarr (`finale_type`), que delimita las partes de cada
temporada. Las versiones 0.6.0 y 0.7.0 requieren base
nueva: [esquema e integridad](../database/README.md).

## Código

| Archivo | Responsabilidad |
| --- | --- |
| `services/metadata/catalog.py` | Copia local, frescura, coordinación de lecturas remotas y commits. |
| `services/metadata/catalog_store.py` | Upsert, integridad de episodios, selección visible y borrado en cascada confirmado. |
| `services/metadata/tasks.py` | Supervisor con deduplicación, admisión acotada y apagado. |
| `api/ui/catalog.py` | API privada bajo `/api/ui/catalog/sonarr`. |
| `main.py::lifespan` | Crea servicio/supervisor en `app.state`, cancela y drena al apagar. |
| `tests/test_sonarr_catalog.py` | Pruebas de persistencia, HTTP simulado, errores, concurrencia y lifecycle. |

Se reutiliza `core.app.catalog_io.catalog_session` para sesiones consistentes,
escrituras `BEGIN IMMEDIATE` y rollback. Las claves foráneas están activadas por
conexión en `core/database/connection.py`, también en el engine de runtime.

## Flujo y frescura

1. **Lectura local.** La galería filtra maestros acreditados en la biblioteca
   de Sonarr con al menos un vínculo torrent listo. El detalle también puede
   leer una ficha guardada directamente por ID. Estas lecturas son de SQLite.
2. **Actualizar fichas guardadas.** GET del índice y actualización de los IDs
   que ya existen en SQLite. TTL de una hora por conexión. `force=true` lo omite.
3. **Detalle temporal.** Búsqueda por título/alias o vista previa por TVDB ID.
   Consulta Sonarr al vuelo. Los candidatos conservan referencias de portada
   limitadas en memoria y abrir un resultado no materializa un maestro.
4. **Resolución para guardar o refrescar.** Usa primero la copia local fresca (24 h),
   después consulta la biblioteca con `tvdbId`, y solo ante ausencia consulta
   lookup `tvdb:ID` cuando el guardado local está confirmado o ya existe copia.
5. **Episodios a demanda.** TTL independiente de seis horas. Solo biblioteca tiene
   un ID interno utilizable. Antes de pedirlos se vuelve a resolver la serie por
   ID externo; no se reutiliza a ciegas el ID interno guardado.
6. **Guardado local fuera de Sonarr.** Conserva los datos disponibles y temporadas
   del lookup. Una copia lookup fresca también se reutiliza cuando se
   solicitan episodios, indicando `episodes_available=false`.
7. **Fallo remoto.** Conserva DB. Si ya había copia, `resolve` devuelve
   `success=false`, `cached=true`, `stale=true`, código/mensaje seguro y esa copia.
   Sin copia devuelve error. `not_found` solo nace de una consulta válida sin
   coincidencia, nunca de timeout/auth/HTML.

`cached` expresa si la respuesta utiliza la copia anterior sin confirmación remota;
`stale` se refiere a metadatos/identidad. La frescura de episodios se lee en
`episodes_synced_at`; `episodes_available` indica biblioteca frente a lookup, no
que se hayan descargado episodios en una petición que no los solicita.

El servicio de catálogo no programa sondeo periódico ni reintentos por sí mismo.
Los TTL se evalúan al solicitar la operación; el worker de identidad puede consultarlo al
procesar pendientes y aplica su propia política de reintentos. Un TTL no demuestra que Sonarr no haya cambiado desde
la última lectura. Lecturas puramente locales muestran observaciones históricas.

## Integridad de episodios

El refresco con episodios hace GET ficha → GET episodios → GET ficha sobre el ID
interno recién resuelto. Ambas fichas deben conservar el TVDB ID esperado.
También aplica esta verificación a `[]`: una serie eliminada durante la consulta
no puede vaciar silenciosamente el dataset local.

El cliente valida tipos, pertenencia, numeración y duplicados; `EpisodeBatch` revalida la
proyección a la PK local. Solo después se ejecuta una transacción con upsert del
maestro/temporadas, DELETE e inserción del conjunto y fecha de episodios. Un error
SQL, colisión o fallo de red anterior preserva la copia completa. Se conserva S00,
numeración absoluta/escena y valores desconocidos, sin inventar traducciones.

Sincronizar únicamente biblioteca actualiza la frescura de metadatos y no la de
episodios. Temporadas omitidas se conservan: eliminarlas por cascada podría borrar
episodios o enriquecimientos locales. Sonarr no ofrece aquí un snapshot atómico
entre sus endpoints; las dos comprobaciones reducen la carrera, no la eliminan
si el servidor cambia y restaura exactamente la identidad entre ambas lecturas.

## Cambios de instancia, borrados y decisiones

La URL normalizada y la clave generan una huella privada en memoria. El commit
vuelve a leer la configuración y las guardas locales y descarta el staging si
cambiaron durante HTTP. El primer guardado después de arrancar conserva las
acreditaciones de las otras series. Guardar una URL o clave distinta retira
la acreditación anterior y reabre las identidades automáticas en la misma
transacción que guarda la conexión. Se conservan textos, temporadas, episodios,
vínculos y decisiones manuales. `imported` designa una copia sin autoridad
vigente, tanto si procede de una restauración como de una invalidación.

En el primer pase con Sonarr configurado, el worker busca registros `imported`
con vínculos locales `ready` automáticos o manuales. Si encuentra casos, una
lectura de la biblioteca de Sonarr permite acreditar los TVDB ID que siguen
presentes. Conserva la ficha del tracker y usa los episodios locales existentes.
Las copias importadas pendientes mantienen su estado hasta la revisión de su
propio flujo. Si falla la consulta, el worker vuelve a intentarla después de un
minuto y puede seguir atendiendo las fichas pendientes.

Una biblioteca válida que omite una serie tampoco borra su copia: retira su
binding y la deja pendiente de revalidación. La respuesta vacía no provoca un
borrado de torrents. IDs internos intercambiados/reutilizados se resuelven por
TVDB ID; nunca cambian la PK externa ni asignaciones de torrents. Cambiar un ID
de serie invalida IDs Sonarr y frescura de sus episodios, conservando su contenido.

Refrescar una ficha exige existencia antes y después de red. El guardado
del worker y el vínculo son transaccionales. La lectura temporal y el índice
de candidatos funcionan con independencia de la copia guardada.

El borrado prepara un impacto por TVDB ID con todos los vínculos por FK, incluso
los pendientes. La confirmación de hasta 48 series lleva la huella de ese conjunto.
SQLite la revalida bajo `BEGIN IMMEDIATE` y elimina primero los torrents vinculados
y luego los maestros, en el mismo commit. La relación conserva `RESTRICT` y sus
datos dependientes usan las FKs vigentes. Otras fichas que tenían una hipótesis
con esa serie se conservan. Búsquedas persistentes en curso o una importación
activa pueden devolver conflicto recuperable. El descubrimiento de foro
espera a que termine el commit y comprueba la vigencia del ancla antes de
guardar. La operación solo afecta a KITSUNARR.

## API privada

Todos los endpoints requieren la sesión WebUI existente y devuelven `no-store`.
Los `{id}` siguientes son **TVDB ID externo**, no el ID interno de Sonarr ni SQLite.

| Método y ruta relativa | Uso |
| --- | --- |
| `GET /browse` | Galería paginada de maestros acreditados en Sonarr con vínculos listos. |
| `GET /series?offset=0&limit=100` | Biblioteca local paginada. |
| `GET /series/{id}?episodes=true` | Ficha y episodios locales; 404 si falta. |
| `POST /library/sync?force=true` | Actualiza fichas locales existentes desde el índice. |
| `GET /preview/{id}?episodes=true` | Datos de Sonarr y portada temporales. |
| `POST /series/{id}/save` | Guarda ficha; `local_only=true` permite guardar desde lookup sin alta en Sonarr. |
| `POST /series/{id}/refresh?episodes=true` | Refresh forzado, requiere maestro existente; episodios activados por defecto. |
| `POST /series/delete-preview` | Devuelve impacto y huella de confirmación para `tvdb_ids`. |
| `POST /series/delete` | Borra selección y torrents vinculados de forma indivisible si la huella sigue vigente. |
| `GET /tasks` | Contadores activo/pendientes/capacidad/cierre, sin historial. |

Errores de operación locales usan 409; saturación añade `Retry-After: 5`.
Errores Sonarr sin copia usan 502 más código seguro. Una respuesta con fallback
puede ser HTTP 200 pero `success=false`: el consumidor debe leer el envelope.
Un timeout/cancelación no demuestra ausencia de commit: volver a leer antes de
repetir una acción. Los parámetros de ruta rechazan IDs no positivos/fuera de rango.

## Recursos y límites

- Una operación activa y quince pendientes por proceso. Peticiones con la misma
  operación/ID/opciones comparten task. Una reserva rechazada no se considera
  completada ni se guarda como un trabajo invisible: el caller recibe `busy` y
  puede reintentar. No es una cola durable.
- No se crean coroutines de trabajo antes de admitirlas. Al terminar se retiran
  referencias y se consumen excepciones. No hay historial por ID creciente.
- HTTP del consumidor cancelado no abandona la tarea compartida; el shutdown sí
  cancela y espera activas/pendientes. SQL se ejecuta en threads con sesiones
  propias; los threads iniciados se drenan incluso ante cancelaciones repetidas.
- Plazo de operación 180 s, además de los límites de cada lectura del cliente. No incluye
  espera previa en la cola; cerrar SQL puede prolongar el plazo de cancelación.
- Staging remoto del cliente: JSON 8 MiB, biblioteca 5.000 series, episodios 20.000 por
  serie. Lectura local de episodios también rechaza más de 20.000; guardas de
  sincronización limitadas a 20.000 maestros locales. No es una cota de toda la RAM.
- Hasta 128 tarjetas temporales de lookup/detalle, cinco minutos, separadas
  por conexión. Las portadas de esta vista no se guardan en disco.
- El supervisor registra códigos/textos locales en SONARR; el descubrimiento usa
  SONARR/METADATA y detalla variantes, GUID e IDs para trazabilidad. No se exponen
  respuestas completas, claves ni SQL. Los clientes HTTP se cierran tras la operación.
- Soportado: un proceso/instancia de servicio. No se introduce coordinación de
  procesos, scheduler distribuido, migración ni framework de jobs.

## Verificación

`tests/test_sonarr_catalog.py` cubre SQLite efímera, caché caliente, datos obsoletos,
lookup sin episodios, S00, lista vacía autoritativa, cambio de conexión/ID, rechazo
de escritura obsoleta, borrado/desvínculo durante HTTP, rollback de episodios,
cola/deduplicación/límites/cancelación, composición ASGI y export/import portable.
Incluye el cliente HTTPX con `MockTransport`; no es una instancia Sonarr real.

La suite se ejecuta con `ResourceWarning` como error, sockets bloqueados y rutas
DATA/SECRETS temporales antes de importar. Comando reproducible en
[cliente Sonarr](client.md#verificación-automatizada).

### Verificación con Sonarr real

Pruebas completadas con Sonarr **4.0.20.3014**, tracker real y persistencia aislada:
[informe M4](../testing/history/verification-m4.md). Incluyen episodios, caché sin tráfico, lookup,
deduplicación, errores de autenticación y portabilidad. Los casos destructivos
de reinstalación/cambio de IDs se verifican mediante simulación, no sobre Sonarr.

Checklist reproducible para otras instalaciones:

Usar directorios nuevos de datos/secretos con el esquema actual y una instancia de
pruebas; no montar la persistencia histórica. Configurar y probar Sonarr por la
WebUI. Las rutas se pueden invocar desde `/docs` con una sesión WebUI autenticada.

1. Anotar versión Sonarr y sincronizar biblioteca; comparar TVDB ID, título,
   aliases, temporadas/S00 y referencias de arte. No debe descargar episodios masivamente.
2. Resolver/refrescar una serie añadida con `episodes=true`; comparar conteo,
   numeración normal/absoluta/escena, fechas y especiales. Repetir sin forzar:
   debe utilizar copia fresca sin nuevas consultas remotas.
3. Resolver una serie no añadida: maestro lookup, sin episodios ni alta en Sonarr.
4. Detener Sonarr y forzar refresh: conservar copia, indicar error/stale y no
   cambiar fechas ni eliminar episodios. Restaurar conexión y repetir.
5. En instancia desechable, quitar/reincorporar una serie y refrescar: resolver
   ID interno nuevo por TVDB ID. No borrar datos desde KITSUNARR para simularlo.
6. Cambiar a otra instancia/subruta y probar revalidación; comprobar que sus
   credenciales no aparecen en respuestas, export o logs.
7. Exportar catálogo, importar en otra instalación limpia y revalidar por Sonarr;
   confirmar snapshot/decisiones del torrent intactos y bindings reconstruidos.
8. Lanzar refresh y apagar KITSUNARR: clientes/tasks deben cerrarse. No prometer
   reanudación; el estado ya confirmado debe seguir siendo consultable.

El informe distingue las comprobaciones reales de las simuladas; esta lista no
implica cobertura real de todas las versiones, subrutas o carreras posibles.

## Fuentes

Consultadas el 2026-09-24, implementación inicialmente contrastada con Sonarr
4.0.19.2979 y verificación real con **4.0.20.3014**:
[SeriesController](https://github.com/Sonarr/Sonarr/blob/v4.0.20.3014/src/Sonarr.Api.V3/Series/SeriesController.cs),
[EpisodeController](https://github.com/Sonarr/Sonarr/blob/v4.0.20.3014/src/Sonarr.Api.V3/Episodes/EpisodeController.cs)
[SeriesResource](https://github.com/Sonarr/Sonarr/blob/v4.0.20.3014/src/Sonarr.Api.V3/Series/SeriesResource.cs)
y [SeasonResource](https://github.com/Sonarr/Sonarr/blob/v4.0.20.3014/src/Sonarr.Api.V3/Series/SeasonResource.cs).
Sesiones y tareas: [SQLAlchemy Session](https://docs.sqlalchemy.org/en/20/orm/session_basics.html)
y [asyncio 3.12](https://docs.python.org/3.12/library/asyncio-task.html).
Los límites y TTL son política local de KITSUNARR, no garantías de estas APIs.
