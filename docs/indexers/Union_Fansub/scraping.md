# Raspado de Union Fansub

## Listados

`search_for_context` adapta el contexto a `_search_internal`. Las consultas
deseadas recorren `browse.php` para el nombre original y todos los aliases
acreditados hasta fin de páginas o plazo operativo; no añaden búsquedas por
episodio para un tracker de temporadas completas. Todas las consultas piden
solo fichas vivas (`incldead=0`) de las categorías de anime (`c13` Animación, `c1`
Anime, `c2` Anime/ISO, `c3` Anime/RAW; `ANIME_CATEGORIES`). El buscador no siempre
respeta ese filtro, así que `_parse_search_rows` lee la categoría del enlace de cada
fila y el listado descarta, antes de raspar, las filas de otra categoría (novelas,
BSO, manga…). Los nombres pasan por `tracker_name` (signos tipográficos a ASCII):
el buscador trata `×` como separador (la frase pierde esa palabra) y, con él, ignora
además el filtro de categorías.

### Búsqueda por frase

El buscador del tracker es de texto completo (MySQL en modo booleano): sin comillas
basta con que aparezca cualquier palabra, y caracteres como `-`, `~` o `+` se
interpretan como operadores. Entre comillas busca la frase exacta e incluye campos
que no se ven en el listado (nombre del torrent y título original).
`services/metadata/search.search_plan` ordena las consultas:

1. Cada nombre acreditado como frase (`"nombre"`). Se omiten los nombres sin letras
   latinas, que como frase no encuentran nada y en modo amplio devuelven el
   catálogo entero.
2. Variantes de reserva, también como frase (`phrase_variants`, máximo 4): la parte
   anterior a `:`, ` - `, `!` o `?`, el nombre sin año final y el prefijo común de
   dos nombres que empiezan igual.
3. Solo si todas las frases terminan sin error y sin fichas, los nombres se repiten
   en modo amplio (palabras sueltas).

La búsqueda literal de la WebUI usa el modo amplio.

El listado aporta ID, título y resumen. `title_filter.title_match` actúa antes
de caché/detalles: nombre normalizado contenido al 100%, cobertura tolerante al
70% para variaciones, misma regla para consulta/aliases. Descartar no causa HTTP.

El prefiltro es silencioso: cada página deja una línea INFO con filas, aceptadas
y descartadas, y el detalle de cada descarte solo sale en DEBUG. La paginación se
corta antes del final del listado en dos casos:

- La página repite exactamente otra anterior (`pagina_repetida`).
- En modo frase, la página no trae ninguna fila aceptada ni ya entregada por otro
  nombre (`sin_filas_de_la_serie`): la frase solo coincide ya con fichas ajenas,
  como ocurre con alias muy cortos o genéricos.

El modo amplio de reserva sigue recorriendo todas las páginas, porque el listado
va por fecha y no por relevancia.

La ficha existente sale de SQLite sin aplicar caducidad por `last_scraped_at`.
Una nueva entra en `ficha_guard`, vuelve a comprobar existencia y solicita detalles.
El guardado progresivo permite identificar mientras continúa el listado. El feed
vacío/de prueba utiliza salida efímera: [validación/RSS](../../search/registration-rss.md).

## Detalles y snapshot

`details.php?id=<id>` debe contener una ficha reconocible; login o HTTP 200
genérico no son un resultado válido. La ficha se pide sin el parámetro `hit`, que
sumaría una visita al contador público del torrent. Primer post del foro y capturas
aportan observaciones opcionales. Todas esas páginas comparten pacing.

Lista de archivos, por orden:

1. La que trae la propia ficha (`#cfilelist`).
2. La del primer post del hilo del foro, que ya se lee para la portada
   (`_parse_forum_file_lists`). Con un torrent en el hilo, toda la tabla es suya; con
   varios, cada cabecera abre el bloque del torrent cuyo enlace tiene ese mismo texto.
   Un texto ambiguo, repetido o sin enlace no se asigna, y más de 5000 archivos
   descartan la lista. Solo se acepta si su recuento coincide con el que anuncia la
   ficha (`_forum_file_entries`).
3. `filelist.php` por AJAX, como reserva.

Los tamaños con separador de miles (`1.234,5 MiB`) se leen como un único número.

| Observación | Persistencia/uso |
| --- | --- |
| ID y origen | `guid`, `source_guid`; descarga/rehidratación del origen correcto. |
| Título/fansub | `tracker_title`, `original_title`, `fansub_name`; origen separado del canónico. |
| Descripción | `description`; evidencia para identificación/temporada. |
| Portada/capturas | `poster_url`, `screenshots_json`; URLs para servir por backend. |
| Foro | `forum_url`; referencia al hilo, no autoridad por sí sola. |
| Tamaño | `size_bytes`; entero bytes, sin centinela 1 B. |
| Fecha tracker | `published_at`/compatibilidad RFC822; orden y `pubDate` Torznab. |
| Fechas locales | `first_seen_at`, `last_scraped_at`; primera observación/último raspado. |
| Swarm/freeleech | Campos propios del tracker; no son telemetría qB. |
| Archivos | `file_entries_json`, `raw_filenames`; nombres, rutas y tamaños observados. |
| Técnica/foro | `tracker_metadata_json`; estructura versionada de idiomas, codecs, contenedor y evidencia. |
| Versión parser | `scrape_revision`; cómo se obtuvo el snapshot. |

No todos los campos existen en todas las fichas. Ausencia no se convierte en fecha
actual, idioma supuesto, S00 o tamaño ficticio.

## Unidades, fechas y fusión

El parser usa conversión decimal controlada y datos de ficha/archivos para obtener
bytes válidos. Torznab publica **bytes**, no bits. La WebUI usa GiB/MiB. No reutiliza
el texto remoto de tamaño como número sin validar.

Fechas españolas absolutas y Hoy/Ayer se interpretan con zona IANA `TZ` (respaldo
`Europe/Madrid`) y se normalizan a UTC. Publicación no es frescura. Una fecha
inválida conserva ausencia y diagnóstico seguro.

`TrackerSnapshot` valida estructura/límites. La ingestión conserva campos ausentes
o `None`; cero, falso y listas vacías explícitas sí actualizan. Rehidratar no pisa
overrides, hash, telemetría ni decisiones manuales. Un cambio de inputs relevantes
invalida las decisiones automáticas dependientes.

## Código y pruebas

Parser: `unionfansub.py`; DTO/fusión: `snapshots.py`; persistencia:
`services/metadata/ingestion.py`; rehidratación: `api/ui/torrents.py`.
Regresiones: `tests/indexers/test_unionfansub_parser.py`, `test_title_filter.py`,
`test_complete_search.py`, `test_progressive_ingestion.py`, `test_ui_rehydrate_contract.py`.
