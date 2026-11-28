# Avisos de nuevas versiones

## Identidad instalada

`core/app/version.py` valida versión, SHA y canal al importar. Prioridad de versión:
`KITSUNARR_APP_VERSION` → `APP_VERSION` → `VERSION` → respaldo del código.
`VERSION` es la referencia de las ejecuciones fuente y los builds de rama. Para
preparar una versión, escribe `X.Y.Z` en ese archivo y publica el commit en el
canal correspondiente. Una ejecución local lee el valor al arrancar y la imagen
lo incorpora al construirse. El workflow solo acepta un tag `vX.Y.Z` que coincida
con `VERSION`.

## Consulta y comparación

`services/updates/github_updates.py` consulta el repositorio fijo
`Kaizy48/KITSUNARR`. Lee el último commit de cada rama y su fichero `VERSION`
en el mismo SHA, además de la última release estable. Valida los payloads y
acota el texto que puede pasar al modal.

- **Main** compara el `VERSION` de `main` y el tag estable con la versión
  instalada. Si hay una versión superior, abre el modal automáticamente. A igual
  versión remota, usa las notas de la release estable. Si va por delante `main`,
  muestra el número y el mensaje del commit de esa rama.
- **Develop** compara su propio `VERSION` con la versión instalada. Una versión
  superior enciende el triángulo. Al pulsarlo se muestran el número y las notas
  del commit de `develop`.
- Con números remotos iguales o inferiores se omiten los avisos de actualización.
  Para una rama anterior que todavía carece de `VERSION`, la comparación por SHA
  se reserva a un build identificado del mismo canal.

La WebUI consulta `GET /api/ui/updates`. El backend comparte una caché de GitHub
entre las pantallas.

| Control | Valor |
| --- | --- |
| Caché fresca | 30 min |
| Copia antigua tolerada | Hasta 24 h, marcada como tal |
| Backoff de error | 60 s hasta 1 h |
| Espera de rate limit | Acotada hasta 24 h según cabeceras |
| Respuesta remota | 512 KiB máximo |
| Markdown | Hasta 16.000 caracteres |

Las páginas comparten cada renovación, que hace hasta cinco peticiones públicas
con ETag. Si GitHub falla, se indica que la comprobación no está disponible o se
muestra el último estado comprobado con su procedencia.

## WebUI

`static/js/core/updates.js` muestra aviso estable main y el indicador develop.
Las notas del release/commit pasan por Marked y DOMPurify **solo en ese modal**;
si faltan recursos se usa texto escapado. No ejecuta HTML remoto ni convierte
los demás campos de la aplicación en Markdown.

El aviso enlaza a GitHub para consultar las novedades. El script del modal usa
`?v=huella` para renovar la copia del navegador cuando cambia su código.

Pruebas: `test_update_checker_contract.py`, `test_update_build_contract.py`,
`test_frontend_update_contract.py`; licencias/hashes en `static/vendor/README.md`.
