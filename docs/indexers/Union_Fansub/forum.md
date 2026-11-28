# Foro y relaciones

## Observación

`core/app/indexers/forum.py` interpreta el **primer post** de un hilo válido.
Debe acreditar que el GUID torrent pertenece al post; respuestas, citas o enlaces
externos no son evidencia de pertenencia.

Conserva ficha y enlaces tipados: otros fansubs, secuela, precuela y alternativas
reconocibles. Puede descubrir equivalencias entre traducciones/nombres distintos.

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
