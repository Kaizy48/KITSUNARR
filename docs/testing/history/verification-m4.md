# Verificación del catálogo Sonarr M4

> Registro histórico de verificación. Sus resultados y límites corresponden a la
> etapa descrita; el contrato vigente se consulta en el [índice técnico](../../README.md).

## Resultado y alcance — 2026-09-24

Catálogo neutral implementado y comprobado con **Sonarr 4.0.20.3014**.
**324 pruebas automatizadas correctas** con `ResourceWarning` como error, sockets
bloqueados y SQLite/secretos temporales. AST de 85 fuentes Python, `node --check`
de 22 scripts, parseo de 20 plantillas Jinja y `git diff --check` correctos.
Estas pruebas no requieren servicios externos; comando en
[cliente Sonarr](../../Sonarr/client.md#verificación-automatizada).

Las comprobaciones de integración usaron un snapshot SQLite de solo lectura y
persistencia temporal para catálogo, búsquedas y configuración. Se limitaron a
consultas de Sonarr y qBittorrent y a verificar la publicación Torznab. El arnés
usó un worker inactivo para aislar el catálogo M4.

## Comprobaciones reales

| Área | Comprobación | Resultado |
| --- | --- | --- |
| Conexión | GET status Sonarr; login y GET versión qB | Sonarr 4.0.20.3014; qBittorrent v5.2.3. |
| Biblioteca | Sync M4 de biblioteca configurada | Una serie; ID TVDB 355966 separado del ID interno Sonarr. |
| Episodios | Resolve con episodios de The Quintessential Quintuplets | 29 episodios, 5 especiales S00 y 3 temporadas. |
| Fidelidad | Comparación independiente M3 contra copia M4 | 14 campos de serie, 8 aliases, todas las propiedades de 29 episodios y 3 referencias de arte de temporada coinciden. |
| Caché | Segunda resolución sin forzar, instrumentando llamadas del cliente | Cero peticiones HTTP nuevas; no cambia la fecha de episodios. |
| Concurrencia | Ocho consumidores del mismo trabajo real | Una consulta de episodios compartida; todos reciben el mismo resultado; cola vacía al terminar. |
| Error remoto | Clave deliberadamente inválida solo en configuración temporal | Error `auth`, `success=false`, copia y fechas íntegramente conservadas. Se restaura la clave temporal. |
| URL incorrecta | Subruta inexistente de Sonarr | `protocol`: este servidor responde con contenido que no es la API esperada, no con un recurso válido. |
| Registro | URL interna ausente en copia temporal | `internal_url_missing` antes de ejecutar el registro; sin escritura en Sonarr. |
| Sync parcial | Sync de biblioteca después de descargar episodios | Episodios y su fecha de sincronización intactos. |
| Lookup | Tokyo Ghoul 281249 y Re:Zero 305089 fuera de biblioteca | Maestro/temporadas sin episodios; caché caliente; no autoalta. Biblioteca Sonarr sigue con una serie. |
| Temporadas por año | Lookup exacto re:View 317175 hacia DB nueva | Persiste temporada 2016 y otras temporadas por año; no las convierte a S00. |
| Torznab | Búsqueda con un indexador configurado | 10 resultados con tamaño positivo en RSS y snapshots persistidos. |
| Raspado fresco | Lectura de metadatos de una ficha | Tamaño en bytes, referencias de capturas y `partial=false`. |
| Portabilidad | Export M2 → import a DB nueva → reimport → resolución Sonarr | 34 torrents, 4 series, 14 temporadas y 29 episodios; reimport añade cero; snapshots preservados y 29 episodios revalidados. |
| SQLite | Integridad del catálogo y de la DB restaurada | `integrity_check=ok`, cero errores de claves foráneas. |

La prueba Torznab utilizó el lifecycle, el middleware y las rutas de la app
mediante transporte ASGI. Proporcionó el ID al endpoint de catálogo y comprobó
que `series_id` se conservaba. La identificación automática corresponde a
módulos posteriores.

La portabilidad se verificó sin incluir credenciales, configuración ni IDs internos
Sonarr en el paquete. Los maestros importados comienzan sin acreditación; M4 los
revalida. Se compararon tamaño, vínculo local (sin asignaciones nuevas), capturas
y fecha de raspado de las fichas. No equivale a una migración de configuración.

## Defecto detectado y corregido

La búsqueda textual `Re:Zero` devolvió 20 candidatos, entre ellos `re:View` con
temporadas numeradas por año. El límite anterior 999 provocaba `protocol` y
rechazaba toda la respuesta válida. Se ajustaron DTOs, proyección M3, formato
portable y CHECK SQL al entero Int32 no negativo usado por Sonarr; se conservan
los límites de cantidad de temporadas y los rechazos de bool, negativos y overflow.
S00 continúa siendo especiales; `-1` solo significa temporada desconocida del torrent.

Las regresiones nuevas cubren lookup con años, episodios, persistencia SQL y
export/import. Los tests anteriores de overflow ahora utilizan `2**31`.
**Una DB creada con los CHECK antiguos requiere recreación limpia**; `create_all()`
no los actualiza. Respaldar antes y utilizar M2 para conservar opcionalmente fichas;
la aplicación no borra ni migra bases existentes. Las vistas y exportaciones TVDB
legacy no se han reconectado al catálogo nuevo y mantienen sus límites anteriores.

Otro hallazgo de contrato: el primer candidato textual de `Re:Zero` fue
`Ga-Rei-Zero`, no la serie deseada. Para probar Re:Zero se utilizó el ID exacto
305089. M4 no selecciona identidades mediante orden/fuzzy matching; ese caso debe
incluirse entre las pruebas del futuro resolvedor.

## Cobertura simulada y límites pendientes

La suite cubre además rollback SQL, lista de episodios vacía con comprobación de
identidad, IDs Sonarr reciclados, cambio de conexión, borrado/desvínculo durante
HTTP, protección de decisiones manuales, fallos/offline, saturación, deduplicación,
cancelación repetida y drenaje de threads/tareas al apagar. Esos fallos se inyectan
de forma determinista: no se reinstaló ni se destruyó la biblioteca Sonarr real.

Funcionamiento, endpoints, TTL y límites de recursos:
[catálogo Sonarr](../../Sonarr/catalog.md). Contratos externos contrastados con el
[SeriesResource oficial 4.0.20.3014](https://github.com/Sonarr/Sonarr/blob/v4.0.20.3014/src/Sonarr.Api.V3/Series/SeriesResource.cs).
