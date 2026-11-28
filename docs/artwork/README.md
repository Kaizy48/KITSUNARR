# Arte y caché de imágenes

El resolvedor usa identidad y temporada acreditadas del catálogo. Prioridad:
**Sonarr → tracker → logo KITSUNARR**. Nunca cambia la identidad para conseguir
una portada ni inicia una descarga completa de la biblioteca al arrancar.

## Políticas configurables

Las portadas del buscador de metadatos usan
`/api/ui/artwork/preview/{tvdb_id}/poster`. La referencia procede de una lectura
reciente de Sonarr y se comprueba contra su conexión. Esta ruta sirve arte
local o proxificado por Sonarr sin guardar binarios en disco, incluso si la
galería local usa descarga. Si la referencia vence o falla, sirve el logo.

| Modo | Almacenamiento |
| --- | --- |
| `requests` | Petición bajo demanda, sin guardar binarios. |
| `cache` | Caché RAM hasta 32 MiB durante 5 min, aprovechando los recursos servidos por Sonarr. |
| `download` | Descarga bajo demanda hasta 256 MiB en disco, renovación tras 24 h. |

Cambiar política invalida RAM tras el commit, sin borrar automáticamente archivos
anteriores. La configuración solo se aplica al guardar desde Ajustes.

Una petición concurrente equivalente comparte trabajo. Cachés, locks, fallos y
cuotas de disco están acotados; errores no se guardan como imágenes exitosas.
La cancelación y el cierre no abandonan operaciones de disco en curso.

## Recursos y confinamiento

- `/api/ui/artwork/torrent/{guid}/poster`: resuelve identidad/temporada desde DB.
- `/api/ui/artwork/series/{tvdb_id}/{poster|banner}?season=N`: maestro existente;
  `-1` general, `0` especiales, positivos temporadas oficiales.
- `/api/ui/artwork/settings`: política de obtención, sin exponer configuración.

No se aceptan URLs arbitrarias del navegador en las rutas del catálogo. Referencias
Sonarr se validan y las credenciales no viajan al CDN/tracker ni a otro destino.
El proxy de capturas del tracker conserva allowlist, límite de lectura, validación
raster y eliminación de cookies entre orígenes. Los fallbacks no se fijan como
portadas definitivas en navegador.

Se ha retirado la caché y cliente directo antiguos de TVDB. Las rutas y helpers
actuales utilizan el resolvedor neutral; los IDs TVDB identifican al maestro,
no una consulta al SDK de TVDB.

## Código y verificación

`services/artwork/resolver.py`, `cache.py`, `images.py`; API
`api/ui/artwork.py`; helpers `static/js/core/utils.js`.
Pruebas `test_artwork_m7.py`, `test_image_proxy_contract.py`,
`test_torrent_detail_view_contract.py` verifican política, límites, concurrencia,
fallos, cambios de identidad/configuración y seguridad de las imágenes.
