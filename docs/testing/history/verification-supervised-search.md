# Verificación de búsquedas supervisadas

> Registro histórico de verificación. Sus resultados y límites corresponden a la
> etapa descrita; el contrato vigente se consulta en el [índice técnico](../../README.md).

## Contrato

Torznab espera hasta 90 s; al vencer responde XML parcial con las fichas ya
confirmadas. El productor sigue hasta terminar, fallar o agotar su presupuesto
propio de 15 min, incluida la cola. La búsqueda interactiva espera hasta 15 min y
también sobrevive a una desconexión HTTP. No se modifica una respuesta enviada:
el progreso posterior queda en SQLite para la biblioteca y próximas búsquedas.

`SearchJobs` pertenece al lifespan y conserva hasta 8 trabajos, 2 activos. Deduplica
trabajo equivalente y libera tasks terminadas, consumiendo errores sin esperar
al cliente. Las ventanas de paginación guardan solo GUIDs, hasta 16 durante 120 s.
El apagado cancela/drena antes de cerrar worker/catálogo. No hay cola persistida,
cambio de esquema, nuevo límite de peticiones al tracker ni nueva API pública.

## Pruebas automatizadas

`tests/test_supervised_search.py` usa productores controlados, SQLite temporal
y writers/proyecciones/XML reales. Cubre:

- Respuesta parcial anterior al fin del productor y persistencia posterior.
- Deadline HTTP anterior incluso a la primera ficha.
- Desconexión del consumidor sin cancelar el productor.
- Reutilización de trabajo por peticiones equivalentes y episodios de un pack.
- Separación por configuración/ID/modo/aliases y hashes sin secretos legibles.
- Presupuesto operativo finito, capacidad y cola acotadas, rechazo de saturación.
- Fallos totales y errores tardíos, sin exponer mensajes remotos.
- Ventanas de GUIDs con expiración y límite; paginación sin incorporar progreso nuevo.
- Cancelación repetida del shutdown y drenaje de escritura ya iniciada.
- Lifespan real: productor cerrado antes del worker y supervisores cerrados
  incluso ante fallo de un cierre legacy.
- Reconstrucción de bytes y enlaces Torznab desde IDs confirmados.

La suite se ejecuta fijando `KITSUNARR_DATA_DIR` y `KITSUNARR_SECRETS_DIR` a
directorios temporales **antes de importar** módulos; sockets bloqueados y
`ResourceWarning` como error. Las regresiones de guardado progresivo siguen
verificando parser real, exclusión por ficha, recomendaciones y worker concurrente.

## Contraste con Sonarr real

Sonarr 4.0.20.3014, biblioteca de 8 series. Solo GET de biblioteca/ficha/episodios;
tracker simulado mediante dos páginas y parser real sobre fixture anonimizada.
Descubrimiento controlado desde un candidato de la biblioteca real para no
consultar SkyHook ni acreditar anticipadamente el cambio de fuente de candidatos.

Con espera HTTP reducida a 2 s para hacer la prueba reproducible:

1. Primera ficha confirmada en SQLite; la segunda página queda retenida.
2. HTTP 200 parcial a los 2 s, con un resultado y tarea todavía activa.
3. Repetición mientras continúa: no repite details de la primera ficha.
4. Se libera la segunda página después de responder: se confirma otra ficha.
5. La siguiente respuesta contiene ambas y el TVDB 355966 confirmado por worker.

Resultado global: **590/590 pruebas correctas**, 15 casos nuevos del supervisor,
con red bloqueada y `ResourceWarning` como error. AST de 128 archivos Python
válido y `git diff --check` limpio.

Dos details en total, uno por ficha. `integrity_check=ok`, cero errores de FK
y hash de la DB original conservado. Sin tráfico al tracker privado, altas,
grabs, IA ni qBittorrent. No constituye un nuevo test de scraping remoto ni de UI.

## Límites

Los recortes de tres nombres, veinte páginas y mil resultados se retiraron con
[recorrido completo y prefiltro uniforme](verification-complete-search.md).
La supervisión no cambia el origen de candidatos, ranking ni nombres canónicos. El plazo
de respuesta limita la espera asíncrona, no garantiza latencia dura del proceso:
lectura final, serialización y drenaje de transacciones necesitan terminar.
Identificaciones y borrados pueden cambiar la proyección de una ventana de GUIDs.
Los detalles del contrato están en [búsquedas M6](../../search/torznab.md).

## Referencias

- [asyncio: shield y referencias fuertes a tasks](https://docs.python.org/3.12/library/asyncio-task.html#shielding-from-cancellation).
- [asyncio: timeout_at](https://docs.python.org/3.12/library/asyncio-task.html#asyncio.timeout_at).
