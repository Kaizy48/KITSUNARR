# Rehidratación de fichas

`api/ui/torrents.py` reobtiene snapshots del tracker para fichas persistidas.
No modifica el esquema ni migra bases antiguas. La WebUI elige ámbito y política:
completa o fichas cuyo `last_scraped_at` supera días enteros seleccionados.
`published_at`/`pub_date` no se usa como frescura.

## Ejecución

1. Validar formulario, tracker y selección; reservar o reenganchar un trabajo.
2. Elegir GUIDs, con contador separado de frescas omitidas.
3. Leer contexto fuera del HTTP, raspar origen con pacing y fusionar cada snapshot
   en transacción corta, protegiendo borrados y ediciones concurrentes
   (`_rehydrate_guid`). Antes de cada ficha se cede el tracker a Sonarr (`wait_turn`).
4. Conservar overrides, identidad/normalización manuales, hash y telemetría.
   Un cambio relevante invalida las decisiones automáticas dependientes.
5. Segunda pasada: cada ficha fallida o parcial se pide otra vez al tracker por su
   id. Un resultado completo, o parcial donde antes falló, sustituye al de la
   primera pasada en los contadores.
6. Actualizar progreso y terminar como `completed`, `failed` o `cancelled`.

No hay pausa ni cola reanudable: detener conserva commits realizados; ejecutar
de nuevo comienza otra selección. Desconexión de un navegador no abandona la task
poseída por el servicio. Shutdown cancela/drena explícitamente.

## Memoria y estados

El estado actual usa **un slot activo, una referencia a su task y un único slot
terminal** bajo `_rehydrate_jobs_lock`. No existe un diccionario creciente de todos
los jobs ni se necesita TTL para un historial ilimitado. Al finalizar, el último
resultado sustituye al anterior y se libera el activo. Un `request_id` permite
reenganche idempotente; los GUIDs no se copian al DTO público de progreso.

Rutas: iniciar, consultar activo, consultar estado y cancelar; véase
[inventario HTTP](../backend/routes.md). La importación supervisada integra una
rehidratación **obligatoria** y después checker, que reutiliza `_rehydrate_guid`
para volver a raspar las fichas que no supera; aceptar el upload no equivale a
haber completado esas fases.

Pruebas: `test_ui_rehydrate_contract.py`, `test_frontend_rehydrate_contract.py`,
`test_catalog_import_jobs.py`.
