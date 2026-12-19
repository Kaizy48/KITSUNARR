# Indexadores

`core/app/indexers/manager.py` instancia adaptadores integrados y los resuelve por
`identifier`. Actualmente incluye [Union Fansub](Union_Fansub/README.md).
`IndexerConfig` decide cuáles están habilitados y su autenticación; construir el
registro no inicia sesión.

## Contrato y responsabilidades

`base.py` define `BaseIndexer`: clave, nombre visible, prueba de conexión, login,
búsqueda y descarga de metainfo. `SearchResults` es una lista compatible con
indicador de parcialidad. `IndexerSearchError` y `IndexerResultError` distinguen
fallos de consulta y de ficha.

El dispatcher comprueba capacidades antes de pasar contexto, aliases de filtro
o callback progresivo. No obliga a adaptadores legacy a aceptar argumentos propios
de Union Fansub. `snapshots.py` define DTOs inmutables de ficha, captura y archivo
y reglas de validación/fusión; no decide identidad Sonarr ni edición manual.

## Protección del origen

`pacing.paced_get` comparte turno y reloj para browse, detalles, AJAX y foro: una
pausa fija de 0,5 s tras cada GET (`pacing.DEFAULT_INTERVAL`, constante del código),
incluso con error. HTTP 429, o 503 con Retry-After, activa enfriamiento compartido.
La espera no se aplica al prefiltro local, binario `.torrent` o imágenes.

### Prioridad de Sonarr

Las peticiones esperan su turno en una cola ordenada por prioridad y llegada:
`SONARR`, `BACKGROUND` (por defecto: worker, rehidratación, últimas subidas,
exploración de fansubs) y `WEBUI` (búsqueda interactiva). `pacing.priority(nivel)`
declara la prioridad de un bloque y de las tareas que crea.

- Una petición que lleva `PROMOTE_SECONDS` (10 s) esperando compite como las de
  Sonarr, para terminar una ficha ya empezada que otra búsqueda puede necesitar.
- Hasta 32 peticiones en espera por proceso (64 para Sonarr, que no se rechaza
  porque otros hayan llenado la cola).
- `sonarr_work()` marca un trabajo de Sonarr en curso (el productor Torznab).
  Mientras dure, `wait_turn()` detiene a los demás **entre fichas**, nunca dentro de
  una ni con `ficha_guard` tomado. La búsqueda del adaptador, la rehidratación (que
  atiende la orden de detenerse mientras espera), las últimas subidas y la
  exploración de fansubs ceden ahí.

## Últimas subidas

`services/recent_uploads.RecentUploads` consulta el listado sin texto de cada
indexador habilitado según su calendario (`IndexerFeed`, tabla `indexer_feed`):

- Intervalo de `FEED_MIN_HOURS` a `FEED_MAX_HOURS` (4–24 h), `FEED_DEFAULT_HOURS` (8 h)
  por defecto. Cada consulta se adelanta al azar hasta `JITTER_MINUTES` (5) y nunca
  se retrasa. El calendario revisa cada 10 min; la primera revisión es 60 s después
  de arrancar, de modo que reiniciar no adelanta una consulta no vencida.
- Novedades: filas con id mayor que `highest_id`. Las filas fijadas arriba no
  sirven de marca. Si hay más de una página nueva se leen hasta `MAX_PAGES` (10).
- Se guardan las `RECENT_LIMIT` (25) últimas en `recent_upload`, sean o no de la
  biblioteca, con la ficha leída (`snapshot`). Una lectura fallida se reintenta
  hasta `MAX_ATTEMPTS` (5).
- Una ficha cuya serie está en la biblioteca de Sonarr se da de alta en
  `TorrentCache` y despierta al worker. `recent_upload` es independiente de la
  biblioteca: borrar una ficha no la quita de aquí ni hace que se recree.
- Fallo: `last_error` guarda un código cerrado y la próxima consulta es a
  `RETRY_MINUTES` (15), duplicándose con cada fallo hasta el intervalo normal.
- Cambiar el intervalo cuenta desde la última consulta correcta y no consulta el
  tracker.

Las páginas anteriores del listado y las fichas abiertas desde la WebUI se leen a
prioridad `WEBUI` y solo quedan en memoria (10 min por página, 100 fichas): no
entran en `recent_upload`.

## Tracker caído

`availability.py` distingue tres situaciones:

| Situación | Cómo se detecta | Efecto |
| --- | --- | --- |
| Tracker caído | Error de transporte, 5xx o página sin marco del sitio, confirmados por una sonda al explorador sin consulta que también falla | `TrackerUnavailable`; el tracker queda en pausa 30 s, 60 s, 120 s… hasta 10 min, sin peticiones hasta que vence la espera |
| Consulta rechazada | La página de error aparece pero la sonda responde bien (p. ej. operadores de búsqueda que el tracker no admite) | `TrackerQueryRejected`; se pasa al siguiente alias y el tracker sigue disponible |
| Fallo aislado | 5xx o error de red de una sola petición con la sonda sana | Solo falla esa petición |

Una página es «del sitio» si trae el marco de navegación de una sesión iniciada
(enlaces a `browse.php` y a cerrar sesión) o una de sus estructuras de contenido.
El login devuelto con 200 sigue siendo un problema de sesión, no una caída. La
sonda solo se lanza tras un fallo, nunca en el camino normal. Con el tracker caído
la búsqueda no prueba los aliases restantes, la rehidratación se detiene entera y
las pruebas de conexión no intentan renovar la sesión. El estado vive en memoria y
se pierde al reiniciar.

`deduplication.ficha_guard` excluye raspados simultáneos por ficha/DB hasta confirmar
su guardado. El conjunto de GUIDs por búsqueda evita repetir entre aliases.
Los cache hits aportan evidencia de consulta sin descargar sus detalles.

## Extensión

Un adaptador nuevo debe implementar contrato, origen/GUID estable, errores seguros,
recursos/cancelación y anunciar solo capacidades reales. Probar autenticación,
listados vacíos, login HTTP 200, fichas incompletas, paginación y binarios.
Referencias de contrato: `tests/indexers/` y tests de búsqueda/Torznab.
