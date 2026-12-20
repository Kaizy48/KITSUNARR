# Exportación e importación de fichas

La biblioteca exporta todas las fichas del catálogo dentro de los límites del
archivo, sin filtrar por estado de identificación ni por uso de IA. La exportación
es una lectura consistente; no contacta al tracker ni inicia procesos.

## Formato nativo

`type=torrent_catalog`, `format_version=2`, UTF-8, cinco colecciones:

| Colección | Contenido |
| --- | --- |
| `series` | IDs externos, título, aliases y sus ámbitos, sinopsis, fechas, estado y referencias de arte. |
| `seasons` | Temporadas por ID TVDB/número, descripción y referencias de portada. |
| `episodes` | Numeración oficial, absoluta y scene; título, sinopsis, fecha y marca de final (`finale_type`) disponibles. |
| `torrents` | GUID, snapshot completo del scraper, archivos/capturas, tamaño, fechas, overrides, identidad/temporada (con el rango cubierto `covered_episode_start/end`) y normalización exportables, hipótesis. |
| `candidates` | Relaciones de candidatos por GUID e ID TVDB. |

Los contratos explícitos de `core/app/catalog_format.py` son la lista definitiva
de campos. Los campos de 0.6.1 son opcionales dentro del formato 2: un archivo de
0.6.0 se importa sin ellos, pero un archivo exportado por 0.6.1 que los incluya no
lo acepta una instalación 0.6.0 (contratos estrictos). El rango cubierto exige
ambos extremos, temporada acreditada e inicio no mayor que el fin. No se serializa libremente el ORM. No viajan configuración, claves,
cookies, URL de descarga autenticada, IDs locales Sonarr ni telemetría viva de qB.
Las imágenes binarias se reconstruyen mediante el resolvedor; no se incluyen.

El sobre añade fecha UTC, conteos y SHA-256 del JSON canónico sin checksum.
SHA-256 detecta corrupción accidental, no autentica al autor del archivo.

Límites: 16 MiB, profundidad 24, 20.000 registros totales, 5.000 fichas/series.
Se rechazan claves repetidas, no finitos, tipos incompatibles, referencias rotas,
duplicados y patrones conocidos de secretos. No es un anonimizador de texto libre.

## Lectura de archivos anteriores

- V1: se validan checksum, conteos, límites y contenido **originales** antes de
  conservar las cinco colecciones actuales y descartar listas retiradas.
- JSON relacional anterior al formato nativo: `catalog_legacy.py` valida su sobre conocido y
  adapta IDs y fechas. Solo conserva los datos que ese archivo llegó a exportar.
- Ninguna compatibilidad de JSON modifica ni migra el esquema SQLite.

V2 exige exactamente las colecciones del contrato y rechaza extras.

## Importación supervisada

1. Validación completa y preflight local: Sonarr y trackers correspondientes
   configurados. Si IA está habilitada, debe estar configurada correctamente;
   deshabilitada se utiliza el checker determinista.
2. Restauración atómica con integridad relacional. Crea ausentes; reemplaza fichas
   existentes solo si `last_scraped_at` es estrictamente posterior. Empate, fecha
   anterior o desconocida conservan el destino. No importa telemetría del cliente.
3. Rehidratación **completa y obligatoria** de los GUIDs del archivo, incluidos
   aquellos cuyos datos locales se conservaron por frescura.
4. Checker obligatorio con Sonarr y, si está activada, IA. Revisa todas las fichas;
   las manuales se contrastan sin sobrescribir su elección, título o temporada. La
   vista previa del checker resuelve con los archivos, el foro y la fecha de la
   ficha, igual que el worker.
5. Una ficha que falla o discrepa en el checker se pide otra vez al tracker por su
   id del indexador (el mismo raspado que la rehidratación, cediendo el turno a
   Sonarr) y se revisa de nuevo con lo recién raspado:
   - automática: el runner la vuelve a identificar;
   - manual en desacuerdo: se refresca su serie en Sonarr y la decisión se conserva
     si la serie está verificada por Sonarr y, con temporada manual, esa temporada
     existe y contiene los episodios elegidos. Si no, se liberan la identidad y la
     temporada manuales y la ficha se identifica como una nueva del tracker.
   Si el tracker no devuelve la ficha, la decisión manual queda intacta.
6. El job termina `completed` si la rehidratación no deja fichas fallidas ni
   omitidas y el checker revisa todas. Una ficha raspada con avisos (parcial) cuenta
   como raspada. Cancelación o fallos producen `incomplete`, conservando los datos
   ya confirmados; los eventos dicen qué fichas no se revisaron.

Los maestros importados no acreditan identidad; observaciones del foro pierden
`verified` hasta el raspado nuevo y las recomendaciones importadas quedan como
candidatos normales. El resto de workers evita los GUIDs reservados al checker.

Un único job por proceso; una subida idéntica activa se reengancha, otra se
rechaza. El diálogo muestra restauración, rehidratación y checker. HTTP 202 indica
aceptación, nunca finalización. El cierre cancela/drena tareas y libera reservas.

## Rutas y pruebas

- `GET /api/ui/catalog/export`: attachment privado `kitsunarr-torrent-catalog-v2.json`.
- `POST /api/ui/catalog/import`: JSON crudo, máximo 16 MiB/30 s; no multipart.
- `GET /api/ui/catalog/import/status`: progreso escalar del único job.

Pruebas: `tests/database/test_m2_portability.py`, `test_catalog_api_contract.py`,
`test_catalog_import_jobs.py`, `test_beta_polish.py`.
