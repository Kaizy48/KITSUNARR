# Verificación de reintentos y redescubrimiento de identidad

> Registro histórico de verificación. Sus resultados y límites corresponden a la
> etapa descrita; el contrato vigente se consulta en el [índice técnico](../../README.md).

## Alcance

El worker activo utiliza Sonarr, no la API directa de TheTVDB. Corrección de
semillas de consulta sobre fichas cacheadas, exclusiones y protección de títulos
numerados. Sin columnas nuevas, migraciones, cambios del prefiltro tracker,
cadencia de scraping, descarga de metainfo o interfaz.

## Causa y comportamiento

El writer Torznab ya ejecutaba `seed_query_identity` en cache hits y despertaba
el worker. El defecto estaba en el pool: los IDs rechazados contaban como conocidos,
pero su DTO se eliminaba. Una nueva recomendación para ese mismo ID no se consideraba
ni una incorporación ni una promoción; la ficha permanecía bloqueada.

Ahora conserva el DTO rechazado como memoria acotada, lo oculta al selector y
permite recuperarlo una vez mediante su primera recomendación de consulta.
Incrementar revisión invalida trabajo anterior y reinicia intentos de fichas no
resueltas. Otras recomendaciones y exclusiones permanecen; una repetición idéntica
no genera un ciclo de red. Exportar omite esta memoria operativa de descartados.

La protección numérica evita que similitud alta o un alias abreviado confundan
serie base y secuela 0. La IA recibe la distinción en el prompt y su selección
también se comprueba antes de solicitar episodios. No se identifica automáticamente
por la consulta ni se convierte el número propio del título en temporada S00.

## Pruebas automatizadas

Suite completa: **554/554 correctas** en15,365s, red bloqueada, datos/secretos
temporales y `ResourceWarning` como error. Parseo AST de123 archivos Python
correcto; `git diff --check` limpio. No se modificó README ni se ejecutó commit/push.

`tests/test_identity_rediscovery.py` cubre diez escenarios con SQLite temporal,
Sonarr simulado y worker real:

- GATE → fallo → cache hit Steins;Gate → recomendación → worker → vínculo correcto.
- Exclusión anterior recuperada y snapshot concurrente invalidado.
- Repetir seis veces la misma recomendación no reabre un terminal ni hace lookup.
- Compatibilidad con pools anteriores que solo conservaban el ID descartado.
- Interactiva, manuales, conexión obsoleta y ready protegidos.
- Promoción de candidato existente tras una respuesta IA null.
- Éxito exactamente en el quinto candidato.
- Cinco errores de transporte con backoff y parada definitiva.
- Base/secuela, cifra pegada, alias abreviado y elección IA contradictoria.
- Revisión cambiada entre guardar y releer hipótesis: se omite el resultado
  obsoleto sin excepción inesperada ni falso fallo de transporte.

Se conservan además las regresiones previas de cinco candidatos rechazados,
cancelación, null, cuotas, SQL, export/import, búsquedas y Torznab. Los cinco
intentos de selección ya existían: se comprueba su funcionamiento y se mejoran
los logs de salida temprana y agotamiento. El contador SQL representa errores
transitorios, no el número de candidatos elegidos.

## Contraste real de solo lectura — 2026-10-06

Sonarr **4.0.20.3014**, siete series en biblioteca. Dos listados de primera página
por ejecución, sin recorrer exhaustivamente el tracker. Se mantiene `paced_get`
compartido con intervalo de 0,75 s y persistencia temporal. El alcance se limitó
a listados, metadatos de fichas y consultas de identidad.

| Caso | Resultado |
| --- | --- |
| Consulta GATE | 25 filas,23 aceptadas por el prefiltro deliberadamente amplio. |
| Consulta Steins Gate | 25 filas,13 aceptadas, incluidos títulos de películas/especiales. |
| Release de Steins;Gate | Tras un rechazo previo simulado, la nueva recomendación sobre caché confirmó TVDB 244061 y sus episodios. |
| Release de Steins;Gate 0 | El comparador propuso 339268. Al faltar esa serie en la biblioteca de Sonarr, la ficha quedó bloqueada y sin vínculo con la serie base. |
| Release de película | Los candidatos obtenidos fueron insuficientes y la ficha quedó sin vínculo. |

La prueba de redescubrimiento prepara el estado fallido en SQLite temporal: no
pretende reproducir una caída histórica real ni altera Sonarr para provocarla.
La resolución, details, lookup, confirmación de biblioteca y episodios posteriores
sí usan los servicios reales. SQLite: `integrity_check=ok`, sin violaciones FK.
Hash del fichero DB original idéntico antes/después en ambas ejecuciones.

## Límites y comprobación manual

- Para comprobar éxito con Steins;Gate0 debe añadirse esa serie a Sonarr y esperar
  sus episodios. Si ya consumió su recomendación, solicitar reproceso explícito.
- Una ficha bloqueada no se reprocesa solo por reiniciar la app; repetir la
  búsqueda correcta aporta oportunidad si el ID aún no había sido recomendado.
- Un null, un empate o ausencia de candidatos no necesitan cinco inferencias
  iguales. Hay hasta cinco selecciones útiles, no cinco llamadas obligatorias.
- IA real no probada en este cambio; callback simulado cubre restricciones y
  reintentos. No se afirma precisión universal de títulos/películas/aliases.
- Revisar en Eventos por GUID: nueva recomendación/revisión, intento `/5`, ID
  elegido, motivo de exclusión o confirmación. El feed actualizado se observa
  en una consulta posterior, sin bloquear el request mientras identifica.

Referencias de contrato consultadas: [Sonarr API](https://sonarr.tv/docs/api/) y
[Python difflib](https://docs.python.org/3/library/difflib.html). La similitud es
una heurística de texto, no una acreditación de identidad por sí sola.
