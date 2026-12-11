# Verificación de M1, M2 y M3

> Registro histórico de verificación. Sus resultados y límites corresponden a la
> etapa descrita; el contrato vigente se consulta en el [índice técnico](../../README.md).

## Ampliación de diagnósticos — 2026-09-24

La suite completa alcanza **324 pruebas correctas**: las 289 del cierre anterior,
10 casos adicionales de diagnósticos, 24 del catálogo M4 y una regresión M3 de
temporadas por año detectada en Sonarr real. `ResourceWarning` como
error, sockets bloqueados y DB/secretos temporales. AST 85 archivos Python,
JavaScript 22 y Jinja 20 correctos. La nueva evidencia real se detalla en el
[informe M4](verification-m4.md), con Sonarr 4.0.20.3014 y qB 5.2.3.

El registro Sonarr ahora distingue URL interna sin guardar/inválida, campos Sonarr
ausentes, API incorrecta, acceso rechazado y validación remota del indexador.
qB prueba login más versión; IA distingue conexión/autorización/modelo/cuota/formato.
Las máscaras de prueba no se reutilizan al cambiar destino/proveedor/usuario.
Contratos y límites en [diagnóstico de conexiones](../../operations/connection-diagnostics.md).

M1–M3 pasan la regresión; el rango de temporadas se ha ampliado a Int32, incluidos
sus CHECK SQL. Requiere DB nueva si se creó con el límite anterior 999; no se
incorpora migración. El catálogo de M4 tiene [documentación](../../Sonarr/catalog.md).
Los servicios reales descritos debajo son evidencia del 2026-09-23.

## Resultado — 2026-09-23

Los defectos detectados en la importación histórica y la confirmación del registro
Arr están corregidos. La suite completa pasa **289 pruebas**, con ResourceWarning
como error, sockets bloqueados y persistencia temporal.

Comprobaciones finales: AST de 79 archivos Python, sintaxis de 22 JavaScript
(20 propios y dos bundles), 20 plantillas Jinja, fixture Node de configuración
Sonarr y git diff --check correctos. Las 99 funciones del alcance inspeccionado
tienen comentario previo; los bloques modificados documentan sus contratos.

M1 (fundamento), M2 (portabilidad) y M3 (cliente/configuración) superan los casos
descritos. Esto no implica que Sonarr sustituya ya a TVDB en worker, búsquedas o
vistas: esa integración pertenece a módulos posteriores.

## Aislamiento

- SQLite nueva y configuración aislada. El origen histórico se abrió en modo
  de solo lectura para obtener un snapshot consistente.
- Sin migración ni escritura sobre DB/secretos originales. TVDB/IA desactivados.
- Sonarr **4.0.19.2979**, API v3; qBittorrent **5.2.3**, WebAPI **2.15.1**.
- HTTP real con Uvicorn para catálogo, Sonarr y rehidratación. La comprobación
  final de telemetría usa transporte ASGI local y qBittorrent real.
- Sin altas de series, grab ni descarga multimedia. La validación del indexador
  desde Sonarr sí consulta Torznab e incorpora resultados a la DB temporal.

## M1: esquema y decisiones

Las pruebas cubren DB limpia, constraints/FKs, rollback, -1/S00, protección de
decisiones manuales y revisiones obsoletas. La verificación real inicial persistió
DTOs Sonarr en otra SQLite: una serie, tres temporadas y 29 episodios, cinco
especiales. Integrity check y foreign key check correctos. Es composición del
arnés, no un sincronizador de producción.

Se retiraron sqlite_url y el generador get_session del engine, sin callers. Se
conservan registro de modelos, create_all/WAL y la política de transición de FKs.
No se modifica el esquema ni se retiran consumidores legacy todavía activos.

## M2: correcciones y portabilidad

### Temporadas y tipos legacy

El adaptador rechazaba parsed_season NULL. Ahora convierte únicamente temporada
ausente/NULL legacy a -1; conserva S00 y rechaza strings, booleanos y flotantes.
El formato nativo mantiene su contrato estricto y no acepta NULL como temporada.

La prueba real importó directamente el sobre histórico reconstruido, sin editar
sus 14 temporadas NULL: **20 torrents, 3 series, 8 temporadas, 98 episodios y
13 candidatos**. Repetir añadió cero filas. Importación HTTP y exportación nativa:
200. El sobre procede del productor legacy sobre filas históricas, no de un
archivo archivado de otra release.

Solo los centinelas de tamaño enteros 0/1 se convierten en desconocido. Booleanos
o flotantes incorrectos no eluden la validación.

### Decisiones vacías

La exportación podía recuperar un vínculo TVDB o título IA legacy después de que
M1 lo hubiese vaciado explícitamente. Ahora prevalece la decisión neutral, también
automática. Una regresión reproduce el fallo y comprueba exportar → importar en
limpio → volver a exportar sin recuperar esos valores.

### Garantías revalidadas

- Atomicidad, conflictos sin sobrescritura, rollback e idempotencia.
- Snapshot, GUID, bytes, capturas, archivos, frescura, overrides y decisiones.
- S00/UTC/Unicode, checksum, límites, validación estricta y autenticación.
- Sin secretos, telemetría, binarios ni IDs locales Sonarr. Importar no acredita
  autoridad vigente ni inicia enriquecimiento.
- La verificación inicial incluyó import/export en Chromium 153.0.8010.12 con
  Playwright 1.63.0; el pulido posterior no repite una inspección visual completa.

## M3: cliente y registro Arr

Lecturas reales: versión, biblioteca, ficha, filtro TVDB, episodios/especiales y
MediaCover JPEG de **510.033 bytes**. La verificación inicial cubrió además
lookup fuera de biblioteca, auth/ausencia, guardar/probar independientes, máscara
de clave y cancelación del registro en UI.

El manager ahora valida destino/claves, rechaza duplicados y colisiones con otro
proveedor, conserva propiedades ajenas y coteja por GET ID/campos/opciones
solicitados. La mera existencia anterior ya no acredita éxito.

Sonarr oculta apiKey con una máscara. Se admite tras escritura 2xx y comparación
de los campos visibles: no equivale a leer el secreto. Ante timeout/5xx, si la
máscara impide comprobarlo, la operación queda sin confirmar. Sin reenvío
automático de POST/PUT; un slot por proceso, plazo total 90 s y liberación ante
error/cancelación.

Prueba real: dos registros sobre la entrada existente, sin duplicados; una URL
inaccesible devolvió fallo y mantuvo la configuración válida. Se restauraron los
campos visibles anteriores y se restableció explícitamente la clave de la
configuración original de Kitsunarr, corroborando el destino. No se afirma
recuperar un secreto desde la máscara de GET. Biblioteca Sonarr sin cambios.

Alta desde cero, timeout/5xx, respuestas inválidas, concurrencia, cancelación,
deadline y Radarr: transporte simulado, no fallos provocados en Sonarr real.

## Tracker y qBittorrent

- Se comprobó la conexión de Union Fansub desde el entorno aislado.
- La rehidratación completó tamaño en bytes, lista de archivos, referencias de
  capturas y fecha de raspado. La comprobación se limitó a los metadatos.
- qBittorrent: login y telemetría real de torrent sintético privado, detenido desde
  el alta; stoppedDL, progreso 0 y velocidad 0. Endpoint backend HTTP 200 con
  presencia correcta.
- Se retiró exclusivamente esa entrada con deleteFiles=false. El backend detectó
  ausencia y la lista original quedó restaurada. Sin borrar archivos ni probar
  transferencia de piezas.
- El primer arnés exigía el texto Ok. al añadir; qB aceptó con 200 sin ese texto.
  Se ajustó el arnés, no el cliente productivo, que ya lo admitía.

## Límites

No se inicia M4 ni se elimina TVDB/export legacy con callers activos. No se
certifican Sonarr 3, HTTPS/subruta real, Radarr real, bibliotecas grandes,
multiproceso ni consumo prolongado. Una ficha no cubre todos los uploaders.

## Referencias y repetición

- [Contrato M1](../../database/README.md), [catálogo M2](../../database/portability.md),
  [cliente M3 y ejecución aislada de tests](../../Sonarr/client.md).
- [Sonarr API v3](https://sonarr.tv/docs/api/),
  [máscaras de Sonarr 4.0.19.2979](https://github.com/Sonarr/Sonarr/blob/v4.0.19.2979/src/Sonarr.Http/ClientSchema/SchemaBuilder.cs).
- [qBittorrent WebAPI 5](https://github.com/qbittorrent/qBittorrent/wiki/WebUI-API-%28qBittorrent-5.0%29).
