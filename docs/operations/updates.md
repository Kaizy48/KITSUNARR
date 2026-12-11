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
`Kaizy48/KITSUNARR`. Lee los commits de ambas ramas, el fichero `VERSION` en el SHA de
`main` y la última release estable.

- **Main** abre el aviso una vez por versión superior en `main`. El botón lleva
  a las notas de la release coincidente o al listado de releases si aún no se
  han publicado. Las instalaciones desde fuente usan esta comparación numérica.
- **Develop** enciende su triángulo cuando el SHA instalado difiere del commit
  de la rama. Al pulsarlo muestra ambos SHA y el mensaje del commit. Requiere
  un build identificado como `develop` con SHA. Al instalar ese commit se apaga.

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

Las páginas comparten cada renovación, que hace hasta cuatro peticiones públicas
con ETag. Si GitHub falla, se indica que la comprobación no está disponible o se
muestra el último estado comprobado con su procedencia.

## WebUI

`static/js/core/updates.js` muestra aviso estable main y el indicador develop.
Las notas del commit de develop pasan por Marked y DOMPurify **solo en ese modal**;
si faltan recursos se usa texto escapado. No ejecuta HTML remoto ni convierte
los demás campos de la aplicación en Markdown.

El aviso enlaza a GitHub para consultar las novedades. El script del modal usa
`?v=huella` para renovar la copia del navegador cuando cambia su código.

Pruebas: `test_update_checker_contract.py`, `test_update_build_contract.py`,
`test_frontend_update_contract.py`; licencias/hashes en `static/vendor/README.md`.
