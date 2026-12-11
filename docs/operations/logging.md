# Eventos y trazabilidad

`core/app/logger.py` configura consola y fichero rotativo
`KITSUNARR_DATA_DIR/kitsunarr.log`. El formato es
`fecha - [NIVEL] - [CATEGORÍA] - mensaje`. `api/ui/logs.py` también interpreta
líneas heredadas y normaliza categorías a una lista cerrada.

## Estructura

Niveles: DEBUG, INFO, WARNING, ERROR y CRITICAL. Categorías: SYSTEM, SECURITY,
AUTH, WORKER, INDEXER, SEARCH, TORZNAB, DOWNLOAD, CACHE, REHYDRATE, TVDB, ARTWORK,
SONARR, METADATA, AI, QBITTORRENT, ARR, IMPORT_EXPORT y GENERAL.
TVDB es una categoría compatible, no evidencia de llamadas directas a su API.

El GUID `UNF-<id>` es la clave primaria real de ficha y permite buscar su recorrido.
Los eventos cubren listado/descarte, raspado/guardado, variantes/candidatos,
selección/rechazo, TVDB confirmado, normalización, reintento y cambios persistidos.
`services/metadata/trace.py` registra estado **después** del commit, no staging
como si ya se hubiera confirmado.

## Límites y lectura

- Mensaje normal: 4.000 caracteres con saneamiento de secretos/caracteres de control.
- Rotación: 2 MiB por archivo y tres respaldos; no historial indefinido.
- Lectura UI: ventana máxima de 10.000 líneas, agrupando continuaciones heredadas.
- Exportación: archivos activos/rotados propios con lectura acotada y saneamiento.

La consola permite filtro por nivel, categoría y texto/GUID. Las tareas SQLite,
el prefiltro y los servicios HTTP no comparten necesariamente un orden temporal
lineal: utilizar GUID, revisión e intento para interpretar concurrencia.

## Compartir un diagnóstico

El botón Exportar muestra un aviso antes de generar texto censurado. Se eliminan
patrones de claves, cookies, Authorization, userinfo URL, JWT/Fernet e IP conocidas
IPv4/IPv6. El encabezado del archivo recuerda revisarlo manualmente: no se promete
anonimización de cualquier secreto escrito como texto libre.

Exportar logs no exporta las fichas ni cambia su estado. Borrar logs es una acción
aparte. No añadir prompts, cookies ni cuerpos de error remotos para «mejorar» una
traza; registrar códigos locales y referencias de ficha.

Pruebas: `test_logs_contract.py`, `test_frontend_logs_contract.py`,
`test_frontend_security_contract.py` y suites de identidad/ingestión.
