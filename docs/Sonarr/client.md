# Cliente de metadatos Sonarr

## Responsabilidad y límites

`services/arr/sonarr_client.py` implementa lecturas de Sonarr API v3. No importa el engine SQLite, no lee secretos globales, no guarda un catálogo y no programa tareas. El consumidor proporciona URL y clave, reutiliza el cliente durante un lote y lo cierra con `async with`.

`services/arr/sonarr_contracts.py` proyecta las respuestas externas sobre los [contratos del catálogo](../database/README.md). No conserva respuestas completas, rutas de biblioteca, archivos descargados ni configuración interna de Sonarr.

`services/arr/manager.py` permanece separado: registra/actualiza el indexador Torznab mediante una acción explícita. No se usa para consultar metadatos.

## Operaciones

Los métodos públicos del catálogo de metadatos usan **GET**. Las rutas se añaden
a la URL base, conservando la subruta configurada. El transporte privado también
acepta POST200/201 exclusivamente para el servicio separado de
[alta explícita de series](add-series.md); no convierte lookup/worker en escrituras.

| Método | Ruta API v3 / parámetros | Resultado |
|---|---|---|
| `get_status()` | `system/status` | `SonarrStatus`: nombre y versión mínima |
| `list_series()` | `series?includeSeasonImages=true` | Biblioteca normalizada |
| `get_series_by_tvdb_id(tvdb_id)` | `series?tvdbId=…&includeSeasonImages=true` | Serie de biblioteca o `None` |
| `get_series(sonarr_series_id)` | `series/{id}?includeSeasonImages=true` | Serie de biblioteca; exige el ID solicitado |
| `lookup_series(term)` | `series/lookup?term=…` | Candidatos; no acredita biblioteca |
| `get_episodes(sonarr_series_id)` | `episode?seriesId=…` | Dataset normalizado completo |
| `get_media_cover(sonarr_series_id, filename)` | `mediacover/{id}/{filename}` | `SonarrImage`: bytes y MIME |
| `get_artwork(reference, expected_series_id=...)` | MediaCover API v3 o MediaCoverProxy local | `Image`: bytes y MIME validados |

`lookup_series` acepta un título o `tvdb:ID`, codificados como parámetro de consulta. Sonarr puede consultar su proveedor de metadatos para responder: **lookup no implica que todo provenga de su caché**. No se añaden series, no se consulta `/release` ni se emiten comandos de búsqueda/descarga.

`includeSeasonImages` se solicita en biblioteca y ficha individual, no en lookup: el controlador lookup consultado no ofrece ese parámetro.

## Identidad, numeración y proyección

- `SeriesResource.id` → `SeriesData.sonarr_series_id`; `SeriesResource.tvdbId` → `SeriesData.tvdb_id`.
- `EpisodeResource.seriesId` debe coincidir con el ID **interno Sonarr** solicitado. Su `tvdbId` identifica el **episodio**, no la serie.
- `Series.id` de SQLite es una tercera identidad. Temporadas y episodios solo se convierten a DTOs persistibles mediante `to_local(series_id)` con esa PK local resuelta por el consumidor.
- Biblioteca establece `origin=sonarr_library`, pertenencia verdadera y fechas de identidad/metadatos. Lookup establece `origin=sonarr_lookup`, sin ID interno ni pertenencia acreditada. Consultar una ficha no marca sus episodios como sincronizados.
- Temporada `0` se conserva como especiales. No se fabrica temporada `-1` en el catálogo de temporadas: ese valor sigue siendo el estado sin identificar del torrent.
- Numeración absoluta y de escena conservan `None` y cero. No se deriva numeración ausente ni se usa el idioma original de la serie para atribuir idioma a la sinopsis.
- Alias, sinopsis, título, fechas, estado, IDs externos y referencias de arte se proyectan explícitamente. Claves desconocidas del JSON remoto se ignoran; no se copian a los DTOs.
- ID inválido, fila de otra serie, duplicados o tipo/fecha incorrectos rechazan el dataset entero. No se entrega una colección parcialmente validada.

Las temporadas admiten Int32 no negativo, no solo tres cifras: Sonarr puede
devolver temporadas por año también entre candidatos de búsquedas de anime.
La prueba real de `Re:Zero` incluyó `re:View` con temporadas 2016–2026; rechazar
esos números hacía fallar toda la respuesta. Los límites de cantidad de filas
siguen vigentes. El orden del lookup textual no acredita la identidad deseada:
el catálogo resuelve por ID externo exacto y no por el primer resultado.

Una lista válida vacía no equivale a fallo HTTP. `get_series_by_tvdb_id` devuelve `None` exclusivamente ante una lista válida vacía; 404/autenticación/timeout tienen errores propios. Sonarr puede devolver `[]` al consultar episodios de un ID inexistente: el consumidor debe verificar existencia e identidad antes de reemplazar episodios locales por un conjunto vacío.

## Imágenes

El Sonarr consultado convierte las imágenes generales de series de biblioteca a rutas `MediaCover`. Las imágenes de temporadas pueden seguir siendo referencias HTTPS remotas. Para candidatos fuera de biblioteca puede devolver rutas `MediaCoverProxy`; ese proxy de Sonarr no garantiza que el archivo esté almacenado permanentemente en disco.

`get_media_cover` solo construye la ruta API local a partir de un ID positivo y un nombre permitido: `poster`, `banner` o `fanart`, opcionalmente con sufijo de tamaño `-N`, y extensión `jpg`, `png` o `gif`. No admite URL, traversal ni SVG. Comprueba MIME y firma raster básica, no realiza una decodificación completa de la imagen.

`get_artwork` y `media_cover_path` aceptan referencias locales MediaCover del ID
esperado y MediaCoverProxy registrado por Sonarr. Conservan la subruta configurada;
rechazan URLs externas, traversal, credenciales y queries libres. El parámetro
`lastWrite` numérico puede estar presente como metadato de referencia, pero no se
envía a la ruta de descarga. Una referencia mal formada genera un error tipado
que permite continuar el fallback. No se construyen hashes de proxy a partir de
URLs externas ni se accede directamente a TVDB.

El [resolvedor de arte](../artwork/README.md) verifica pertenencia, orden de fallback y política
de caché; el cliente HTTP no persiste binarios ni modifica el catálogo. Solo se
incluye la clave en peticiones a la instancia Sonarr configurada.

## Configuración y WebUI

Las siguientes rutas requieren sesión WebUI mediante el middleware de la aplicación. Responden con `success`; los errores controlados añaden `code`, un mensaje cerrado y `retry_after` cuando procede. No devuelven cuerpos ni cabeceras del servicio remoto.

| POST | Entrada | Efecto |
|---|---|---|
| `/api/ui/system/sonarr` | `url`, `api_key` | Guarda URL normalizada y clave cifrada; `tested=false`, sin red |
| `/api/ui/system/sonarr/test` | `url`, `api_key` | Consulta status con esos campos; no guarda ni registra |
| `/api/ui/system/sonarr/register` | Sin formulario | Registra usando exclusivamente la configuración guardada |
| `/api/ui/system/internal-url` | `internal_url` | Guarda dirección de Kitsunarr accesible desde Arr; vacío la elimina |

La WebUI muestra **Guardar**, **Probar conexión** y **Registrar indexador**. Registrar requiere confirmación y recuerda revisar RSS/búsqueda automática en Sonarr. La URL interna tiene guardado independiente. El texto del diagnóstico se inserta como texto, no HTML. Los botones Sonarr se bloquean durante una acción y se liberan también al cancelar o fallar.

`********` reutiliza la clave guardada solo cuando coincide la URL completa normalizada, incluyendo esquema, puerto y subruta. Cambiar de destino requiere introducir una clave explícita. La ruta general `/config` aplica la misma protección para Sonarr. Guardar no acredita conectividad; probar no acredita que los campos hayan sido guardados.

La antigua ruta `/api/ui/system/sync/sonarr` devuelve una indicación para usar
las acciones separadas de guardado y registro. Radarr conserva sus controles
heredados, con los límites del [contrato Torznab](../search/torznab.md#publicación).
La regeneración explícita de la API key puede resincronizar indexadores.

El registro requiere URL interna explícita y no supone `localhost`. Primero se
valida la URL interna guardada y se hace un GET de status Sonarr; sus errores
distinguen campos vacíos, autenticación, red y API incompatible. Después se llama
al manager. El preflight añade hasta 30 s al límite independiente de registro.
Véase [Diagnóstico de conexiones](../operations/connection-diagnostics.md) para códigos y límites
de lo que se puede atribuir a cada dirección de red. El manager
comparte los validadores de URL/clave del cliente y solo admite Sonarr/Radarr. Rechaza
coincidencias duplicadas y nombres ocupados por proveedores que no sean Torznab.
Preserva los campos no administrados al actualizar y comprueba por GET los
valores solicitados, incluido el ID original. La mera existencia no basta.

Sonarr oculta claves con `********`. Después de una escritura 2xx se admite esa
máscara y se cotejan los campos visibles: es un acuse de la escritura, no una
lectura del secreto almacenado. Ante timeout/5xx, solo se confirma si se pueden
comparar todos los valores; una clave enmascarada deja la operación sin confirmar.
No se repite automáticamente POST/PUT. Conviene revisar Sonarr antes de reintentar.

Un único slot por proceso rechaza registros simultáneos, sin cola, y se libera
ante error/cancelación. El plazo total es 90 segundos. No se siguen redirects ni
proxies de entorno y los clientes se cierran. Este manager administrativo no
comparte los límites de tamaño/pool del cliente de metadatos descritos debajo;
la exclusión tampoco se comparte entre procesos.

La validación interna de Sonarr consulta el RSS sin nombre. KITSUNARR responde
por progreso tras obtener una ficha válida en vez de esperar los 25 raspados de una
página fría. El resto sigue supervisado y las confirmaciones del manager no se
relajan. Ver [Validación RSS](../search/registration-rss.md) para límites y prueba real.

## Seguridad y recursos

- URL administrativa HTTP(S), sin userinfo, query, fragmento, escapes ni controles; subruta formada por segmentos alfanuméricos, guion o guion bajo. En Sonarr se elimina el sufijo `/api/v3` o `/api`; la URL interna de Kitsunarr conserva esos segmentos.
- Se permiten LAN, loopback y hostnames Docker. Se rechazan IP link-local/multicast/unspecified/reservadas (excepto loopback), formas numéricas ambiguas y nombres conocidos de servicios de metadata. No hay resolución DNS fijada: el hostname que configura el administrador y su DNS constituyen una frontera de confianza. No es un proxy abierto para URLs de fichas.
- `X-Api-Key` se añade por petición al destino configurado, nunca al query. No se siguen redirecciones, tampoco al mismo host. No se reenvían cookies. `trust_env=False` evita proxies/netrc heredados en este cliente de metadatos.
- Pool por cliente: 4 conexiones máximas y 2 keep-alive. Connect/pool: 5 s; read/write: 10 s. Plazo global de cada lectura: 30 s. No hay reintentos automáticos ni esperas por 429.
- JSON: máximo 8 MiB, UTF-8, MIME `application/json`, profundidad máxima 24; rechaza claves repetidas y números no finitos. Imágenes: máximo 12 MiB. Content-Length y bytes efectivos se validan. Compresión inesperada se rechaza; se solicita `Accept-Encoding: identity`.
- Límites de colecciones: biblioteca 5.000 series, lookup 100, temporadas 1.000 por serie, episodios 20.000 por consulta. Excederlos produce error, no truncamiento silencioso. Se deben revisar explícitamente antes de soportar bibliotecas mayores.
- `Response` se cierra en `finally`; el dueño cierra `SonarrClient`, también ante cancelación. El cliente no deja jobs/cachés globales. Las rutas cierran SQLite antes de hacer HTTP.
- Los errores públicos nunca incorporan `str(exception)` de HTTPX ni payload remoto. No registrar requests/headers o tracebacks con variables locales: la petición en memoria necesariamente contiene la clave mientras se ejecuta.

Errores `SonarrError`: `configuration`, `auth` (401/403), `not_found` (404), `rate_limited` (429), `timeout`, `unavailable` (red/5xx), `http`, `protocol`, `too_large`, `redirect`, `unsupported`. `retry_after` admite segundos o HTTP-date, acotado a 1–3.600 s; el futuro scheduler decide cuándo reintentar.

## Verificación automatizada

Fixtures **sintéticas**, no volcados de una instancia real:

- `tests/arr/test_sonarr_client.py`: transporte HTTP, proyección/IDs/temporadas, errores, límites, concurrencia, cancelación, credenciales y MediaCover.
- `tests/arr/test_arr_registration.py`: alta/actualización, máscaras, escrituras ambiguas, campos ajenos preservados, duplicados, concurrencia, cancelación, deadline y categorías Radarr; transporte simulado.
- `tests/test_sonarr_config_contract.py`: SQLite temporal, cifrado, acciones separadas, máscara/cambio de destino, sesión cerrada antes de red y autenticación WebUI.
- `tests/test_frontend_sonarr_contract.py` y `tests/fixtures/sonarr_config_ui.cjs`: plantilla y comportamiento JavaScript con DOM/fetch simulados. Node no requiere paquetes adicionales; si falta, la prueba de ejecución JS indica skip.

Solo cliente, sin importar el engine ni secretos:

```bash
venv/bin/python -W error::ResourceWarning -m unittest discover -s tests/arr -p test_sonarr_client.py -v
node --check static/js/views/config.js
node tests/fixtures/sonarr_config_ui.cjs
```

Para la suite completa hay que aislar directorios **antes de importar módulos de la aplicación**:

```bash
venv/bin/python -W error::ResourceWarning - <<'PY'
import os, tempfile, unittest, logging
from unittest.mock import patch
with tempfile.TemporaryDirectory(prefix="kitsunarr-tests-") as root:
    os.environ["KITSUNARR_DATA_DIR"] = root + "/data"
    os.environ["KITSUNARR_SECRETS_DIR"] = root + "/secrets"
    with patch("socket.socket.connect", side_effect=AssertionError("Red real prohibida")):
        suite = unittest.defaultTestLoader.discover("tests")
        result = unittest.TextTestRunner(verbosity=2).run(suite)
    from core.database.engine import engine
    engine.dispose()
    logging.shutdown()
    raise SystemExit(not result.wasSuccessful())
PY
```

## Prueba de integración

El 2026-09-23 se verificaron lecturas reales contra **Sonarr 4.0.19.2979**,
MediaCover, errores de autenticación/ausencia y lookup fuera de biblioteca.
También se probaron configuración y cancelación de registro en Chromium.
El pulido posterior verificó dos registros efectivos sobre una entrada existente
sin duplicarla y el rechazo de una URL inaccesible sin reemplazarla.
Resultados y límites en [Verificación M1–M3](../testing/history/verification-m1-m3.md).
Quedan sin verificar en vivo Sonarr 3, URL con subruta y el alta desde cero de un
indexador (cubierta con transporte simulado).

Para repetir o ampliar la verificación, usar una instancia Sonarr de pruebas,
anotar versión exacta y preparar una serie normal y otra con especiales;
preferiblemente una serie anime con numeración absoluta. No reutilizar el almacén
de datos/secretos de producción como directorio de ejecución de las pruebas.

1. Guardar la conexión: no debe aparecer ningún indexador ni cambiar la biblioteca.
2. Probar conexión correcta y clave incorrecta: versión o error `auth`, sin guardar cambios.
3. Consultar biblioteca, filtro `tvdbId`, ficha y episodios; cotejar ID interno/externo, S00, nulos y fechas con Sonarr.
4. Ejecutar lookup explícito de una serie que no esté añadida; verificar que sigue sin añadirse. Sonarr puede consultar metadatos externos al resolverlo.
5. Obtener una portada local por MediaCover y comprobar MIME/contenido; comprobar que ausencia o fallo no deriva en petición directa a TVDB.
6. Repetir con URL base/subruta si la instancia la utiliza; revisar que no hay redirects y que las claves no aparecen en logs/respuestas.
7. Comprobar la presentación de los controles en navegador real. Registro de indexador es una prueba **opcional con escritura**, separada del smoke de metadatos de solo lectura; ejecutarla únicamente sobre una instancia desechable y con autorización.

Guardar únicamente fixtures sanitizadas: quitar paths, hostnames privados y credenciales,
manteniendo formas/campos necesarios para reproducir incompatibilidades. La
persistencia se prueba con transporte simulado y existen ensayos reales fechados
en el [historial del catálogo](../testing/history/verification-m4.md). Ninguna
evidencia histórica sustituye verificar una instalación o versión distinta.

## Fuentes primarias

Contrato contrastado el 2026-09-22 con revisión Sonarr `cab419ade8ac7fcab5bf80394ee492abd35d5f5a`, no con una versión instalada. `get_status` admite majors 3/4 con API v3; esto no sustituye el smoke de una versión concreta.

- [SeriesController](https://github.com/Sonarr/Sonarr/blob/cab419ade8ac7fcab5bf80394ee492abd35d5f5a/src/Sonarr.Api.V3/Series/SeriesController.cs), [SeriesLookupController](https://github.com/Sonarr/Sonarr/blob/cab419ade8ac7fcab5bf80394ee492abd35d5f5a/src/Sonarr.Api.V3/Series/SeriesLookupController.cs).
- [EpisodeController](https://github.com/Sonarr/Sonarr/blob/cab419ade8ac7fcab5bf80394ee492abd35d5f5a/src/Sonarr.Api.V3/Episodes/EpisodeController.cs), [EpisodeResource](https://github.com/Sonarr/Sonarr/blob/cab419ade8ac7fcab5bf80394ee492abd35d5f5a/src/Sonarr.Api.V3/Episodes/EpisodeResource.cs).
- [MediaCoverController](https://github.com/Sonarr/Sonarr/blob/cab419ade8ac7fcab5bf80394ee492abd35d5f5a/src/Sonarr.Api.V3/MediaCovers/MediaCoverController.cs), [MediaCoverService](https://github.com/Sonarr/Sonarr/blob/cab419ade8ac7fcab5bf80394ee492abd35d5f5a/src/NzbDrone.Core/MediaCover/MediaCoverService.cs), [MediaCoverProxy](https://github.com/Sonarr/Sonarr/blob/cab419ade8ac7fcab5bf80394ee492abd35d5f5a/src/NzbDrone.Core/MediaCover/MediaCoverProxy.cs).
- [OpenAPI Sonarr](https://github.com/Sonarr/Sonarr/blob/cab419ade8ac7fcab5bf80394ee492abd35d5f5a/src/Sonarr.Api.V3/openapi.json).
- [SchemaBuilder de Sonarr 4.0.19.2979: máscaras de secretos](https://github.com/Sonarr/Sonarr/blob/v4.0.19.2979/src/Sonarr.Http/ClientSchema/SchemaBuilder.cs), [ProviderControllerBase: registro y validación](https://github.com/Sonarr/Sonarr/blob/v4.0.19.2979/src/Sonarr.Api.V3/ProviderControllerBase.cs).
- [HTTPX: async y cierre](https://www.python-httpx.org/async/), [timeouts](https://www.python-httpx.org/advanced/timeouts/), [pool](https://www.python-httpx.org/advanced/resource-limits/); implementación contrastada con HTTPX 0.28.1.
- [Pydantic SecretStr](https://docs.pydantic.dev/latest/api/types/#pydantic.types.SecretStr); versión local 2.13.4.
