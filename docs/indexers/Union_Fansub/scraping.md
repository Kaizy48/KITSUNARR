# Raspado de Union Fansub

## Listados

`search_for_context` adapta el contexto a `_search_internal`. Las consultas
deseadas recorren `browse.php` para el nombre original y todos los aliases
acreditados hasta fin de páginas o plazo operativo; no añaden búsquedas por
episodio para un tracker de temporadas completas.

El listado aporta ID, título y resumen. `title_filter.title_match` actúa antes
de caché/detalles: nombre normalizado contenido al 100%, cobertura tolerante al
70% para variaciones, misma regla para consulta/aliases. Descartar no causa HTTP.

La ficha existente sale de SQLite sin aplicar caducidad por `last_scraped_at`.
Una nueva entra en `ficha_guard`, vuelve a comprobar existencia y solicita detalles.
El guardado progresivo permite identificar mientras continúa el listado. El feed
vacío/de prueba utiliza salida efímera: [validación/RSS](../../search/registration-rss.md).

## Detalles y snapshot

`details.php` debe contener una ficha reconocible; login o HTTP 200 genérico no
son un resultado válido. El listado de archivos puede requerir AJAX; primer post
del foro y capturas aportan observaciones opcionales. Todas esas páginas comparten
pacing.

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
