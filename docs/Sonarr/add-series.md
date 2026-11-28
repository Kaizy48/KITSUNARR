# Alta explícita de series en Sonarr

`services/arr/series_add.py` reutiliza el transporte seguro API v3 de
`SonarrClient`, sin cambiar las búsquedas ni el worker a operaciones de escritura.
La vista previa de metadatos permite guardar la ficha local. Si el TVDB ID no
existe en Sonarr, ofrece guardado solo en KITSUNARR o alta también en Sonarr.
Esta segunda elección abre el formulario de alta y exige confirmación.

## Flujo y contratos

1. `GET /api/ui/catalog/sonarr/add-options` consulta status, carpetas raíz,
   perfiles de calidad y etiquetas existentes. Sonarr 3 también requiere
   perfiles de idioma. Las opciones se acotan, con IDs únicos y textos
   limitados. Las rutas se muestran solo en la WebUI autenticada.
2. `POST /api/ui/catalog/sonarr/series/{tvdb_id}/add` exige `confirmed=true`,
   `root_folder_id` y `quality_profile_id`. Admite las opciones de monitorización
   compatibles, tipo `anime|standard|daily`, `season_folder`, IDs de etiquetas,
   `search_missing`, `search_cutoff` e idioma v3.
   No acepta rutas, URLs, título ni payload Sonarr libre del navegador.
3. Comprueba si ya existe el ID TVDB en la biblioteca. En ese caso devuelve
   `already_exists=true` sin modificar sus opciones ni hacer POST.
4. Relee opciones, valida selección y lookup por ID exacto. Envía un único
   POST `/api/v3/series`, con título acreditado y root path obtenido del servidor.
   Acepta 200/201; verifica ID externo y relee la serie antes de confirmar éxito.
5. Actualiza catálogo local/episodios por el catálogo. Un fallo en este refresh conserva
   el alta confirmada y devuelve `catalog_refreshed=false`.

La WebUI ofrece **Todos** como monitorización inicial en v4 y **Ninguno** en v3.
Las dos búsquedas iniciales vienen desmarcadas. En el formulario, la subcarpeta
prevista procede del lookup, cuando Sonarr la proporciona. Las búsquedas
iniciales que se confirmen quedan a cargo de Sonarr.

## Seguridad, concurrencia y fallos

Supervisor de catálogo: una operación remota activa, cola limitada y limpieza al terminar.
No mantiene SQLite abierta durante HTTP. Clientes y respuestas se cierran;
alta remota tiene un presupuesto global de 120 segundos, seguido del refresh de catálogo
independiente. La desconexión UI no cancela la tarea compartida del servidor.

Nunca reintenta un POST. Un timeout tras escribir puede ser ambiguo: comprobar
Sonarr antes de repetir. Un nuevo intento comprueba existencia primero. Campos
remotos, errores y logs no exponen la API key ni cuerpos del proveedor.

Pruebas: formulario estricto, opciones inválidas, duplicado, payload mínimo,
confirmación, POST201, autenticación, refresh fallido y timeout sin retries.
Las solicitudes de alta se comprueban con un cliente simulado. Las consultas
reales a Sonarr 4.0.20.3014 fueron de solo lectura.

## Referencias

Contratos de Sonarr 4.0.20.3014.
[OpenAPI Sonarr](https://github.com/Sonarr/Sonarr/blob/v4.0.20.3014/src/Sonarr.Api.V3/openapi.json) ·
[Formulario](https://github.com/Sonarr/Sonarr/blob/v4.0.20.3014/frontend/src/AddSeries/AddNewSeries/AddNewSeriesModalContent.js) ·
[Opciones de monitorización](https://github.com/Sonarr/Sonarr/blob/v4.0.20.3014/frontend/src/Utilities/Series/monitorOptions.ts).
