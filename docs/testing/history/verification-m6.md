# Verificación incremental M6

> Registro histórico de verificación. Sus resultados y límites corresponden a la
> etapa descrita; el contrato vigente se consulta en el [índice técnico](../../README.md).

## Alcance

Integración de contexto de búsqueda, publicador, adaptador acotado y escritor común.
No acredita todavía el cierre completo de M6. Entorno Python 3.14; no se ha
reconstruido ni validado en esta fase la imagen Docker Python 3.12.

## Pruebas automatizadas

Resultado: **425/425 pruebas superadas**, frente al baseline de 391 M1–M5.
`tests/test_search_m6.py` contiene 22 pruebas para:

- Texto, ID, absoluto, S00, daily y RSS diferenciados.
- Validación de duplicados, números, controles, límites y categorías.
- Resultados provisionales y contradicciones acreditadas.
- Rangos, temporadas por año y exclusión de falsos tokens técnicos.
- Retirada de marcadores TVDB embebidos obsoletos.
- Resolución local sin HTTP y sin conexiones SQL retenidas.
- ID no resuelto sin browse ni llamada al tracker.
- Cancelación con liberación del proveedor y presupuesto restante compartido.
- Paginación, tamaño en bytes y ausencia de identidad heredada de la petición.
- Capacidades anunciadas, categorías ajenas y offset fuera del conjunto.
- Fallo total y resultado parcial en Torznab y WebUI.
- Autenticación fallida del tracker como error explícito.
- Límite de filas antes del acceso SQL, con paginación simulada infinita.
- RSS frío sin catálogo, resolución fría que conserva alias explícito, packs
  multitemporada y error de persistencia total frente a resultado parcial.

`tests/test_search_ingestion_m6.py` añade 11 pruebas: equivalencia entre writers,
observaciones parciales, revisión de inputs, conservación de manuales/telemetría,
cache hits obsoletos sin resurrección de borrados, frescura/revisión monótonas,
rollback de lote, altas simultáneas, valores estrictos, freeleech y cancelación
de ambos endpoints durante escritura real en un thread.

Se detectó y corrigió una carrera en cuotas M5: la hora se tomaba antes de
adquirir el lock, de modo que dos threads podían reiniciar la ventana. Se añade
una regresión de orden reloj/transacción y se repitió **20 veces** el test de
reserva concurrente RPM=1: todas superadas. Son repeticiones, no 20 casos nuevos.

Validación estática adicional: AST de 102 fuentes Python, sintaxis del JavaScript
de búsqueda y `git diff --check`, sin errores.

La suite usa SQLite y secretos temporales, sockets prohibidos y ResourceWarning
como error. El procedimiento reproducible es el de
[verification-m5.md](verification-m5.md#reproducir-la-suite-aislada); descubre
también las nuevas pruebas M6. No necesita servicios reales para ejecutarse.

## Integraciones reales

Ejecutadas el 2026-09-25 sobre copia temporal privada de la base y secretos.
La muestra inicial tenía 25 fichas y un indexador. Se llamó al handler Torznab
con requests controladas, no mediante un grab real de Sonarr ni un navegador.
El worker se sustituyó durante el smoke para no mezclar identificación con la
prueba síncrona de búsqueda.

| Prueba | Resultado observado |
| --- | --- |
| Sonarr autenticado | 4.0.20.3014; lectura de biblioteca con una serie. |
| Contexto `tvdbid=355966&q=03` | Nombre resuelto por catálogo; «03» no enviado como nombre al tracker. |
| Unión Fansub, `Gotoubun no Hanayome` + ID | HTTP 200, 10 resultados, sin indicador parcial. |
| Repetición del mismo texto/ID | HTTP 200, 10 resultados, sin indicador parcial. |
| Unión Fansub, ID + absoluto 03 | HTTP 200, 7 resultados, sin indicador parcial. |
| Tamaños publicados de la muestra textual | Todos mayores que 1 byte. |
| qBittorrent autenticado | 5.2.3; consulta de telemetría correcta, cero torrents de ese tracker en la muestra. |
| Recursos | Cero conexiones SQL prestadas al terminar. |
| Persistencia original | SHA-256 de la DB sin cambios después de las pruebas. |

La diferencia 10/7 entre alias explícito y nombre canónico refleja conjuntos
observados distintos; **no demuestra que ambos sean exhaustivos ni correctos
en identidad**. Debe ampliarse la cobertura de aliases y falsos positivos.
La primera campaña partió de una copia con fichas, no de una caché vacía.

### Segunda campaña: caché vacía y persistencia común

El mismo día se creó otra DB temporal con esquema actual, copiando únicamente
configuración/indexadores y secretos de cifrado. Cero torrents/maestros iniciales,
worker desactivado; consultas reales mediante el handler Torznab:

| Prueba | Resultado |
| --- | --- |
| Sonarr autenticado | 4.0.20.3014; biblioteca de una serie. |
| Gotoubun + ID con catálogo y caché fríos | 200; 10 resultados, no parcial. |
| Repetición con caché caliente | 200; 10 resultados, no parcial. |
| RSS sin texto ni ID | 200; 3 resultados, parcial por límite deliberado del arnés. |
| Snapshots | 13 fichas, todas sin identidad inventada a partir de la búsqueda. |
| Tamaños e integridad | Todos >1 byte, integrity_check OK, cero infracciones FK. |
| Recursos y origen | Cero conexiones prestadas; SHA-256 de DB original intacto. |

El arnés limitó el proveedor a 12 fichas por búsqueda textual y 3 en RSS para
acotar tráfico; no acredita descarga de todo el feed ni paginación completa.
No se repitió qBittorrent en esta segunda campaña porque este cambio no toca
su protocolo. Las cifras anteriores de qB corresponden a la primera campaña.

## Pendiente de validación ampliada

- Más series/aliases y volumen real sostenido; no hay unión automática de aliases.
- Caídas combinadas de servicios y carga prolongada; cancelación/concurrencia SQL
  y fallo de persistencia sí tienen regresiones aisladas.
- WebUI en navegador y comportamiento real de Sonarr al consumir varias páginas.
- Flujo completo búsqueda→identificación→grab real con la futura WebUI adaptada.

Contrato y decisiones de implementación: [search-m6.md](../../search/torznab.md).
