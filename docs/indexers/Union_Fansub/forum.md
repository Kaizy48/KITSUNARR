# Foro y relaciones

## Observación

`core/app/indexers/forum.py` interpreta el **primer post** de un hilo válido.
Debe acreditar que el GUID torrent pertenece al post; respuestas, citas o enlaces
externos no son evidencia de pertenencia.

Conserva ficha y enlaces tipados: otros fansubs, secuela, precuela y alternativas
reconocibles. Puede descubrir equivalencias entre traducciones/nombres distintos.
También guarda el «Título original» del post (`original_title`), que la
identificación usa como nombre alternativo cuando la ficha está titulada en español,
y la «Duración» en minutos (`episode_minutes`) cuando es una sola duración legible:
con el año de la obra identifica especiales (véase
[temporadas y foro](../../Sonarr/seasons-and-forum.md)).

El mismo post aporta la lista de archivos de cada torrent del hilo cuando la ficha
no la trae ([raspado](scraping.md#detalles-y-snapshot)).

## Caché de hilos

`forum_cache.py` guarda en la tabla `forum_thread` la observación ya validada de
cada hilo y su portada. Un hilo reciente (7 días) que ya contiene la ficha pedida
se reutiliza sin volver a descargarlo; si la ficha no figura en él (torrent nuevo
en el hilo) o la copia es antigua, se descarga de nuevo y se reemplaza. Así varias
fichas del mismo hilo, o búsquedas repetidas, cuestan una sola petición al foro.
La tabla solo es caché: no se exporta y puede vaciarse sin perder decisiones.

## Contraste e invalidación

`forum_resolution.py` distingue observación, ancla y decisión. Mismo hilo u Otros
Fansubs puede apoyar misma identidad/temporada con ancla acreditada y cobertura
propia de vídeo contrastada. El objetivo valida también sus archivos y partes.

Secuela/precuela **no suma/resta temporadas**: puede ser película, OVA, especial o
parte. Sonarr acredita numeración. Audio externo no prueba cobertura de vídeo.

`TorrentForumEvidence` conserva hashes/procedencia de inputs, ancla y catálogo.
Cambios/borrado invalidan la presentación derivada y pueden reabrir automático.
Importar una relación no demuestra observación local; requiere rehidratar/contrastar.

## Descubrimiento acotado

`ForumDiscovery` tiene cola 16 y un consumidor; explora solo Otros Fansubs con
pacing, grupos acotados y deduplicación. No rastrea secuelas recursivamente.
Cada ficha nueva se guarda y avisa al worker. Guardas evitan resucitar borrados.

Detalles de S01, S00, partes y recuentos: [temporadas y foro](../../Sonarr/seasons-and-forum.md).
Pruebas: `test_season_resolution.py`, `test_forum_refinement.py`, `test_release_refinement.py`.
