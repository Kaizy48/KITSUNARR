# Union Fansub

Adaptador `core/app/indexers/unionfansub.py`, clave `unionfansub`, nombre visible
**Union Fansub** y GUID `UNF-<id>`. Produce un snapshot técnico del tracker,
no una identidad confirmada de anime.

| Documento | Operaciones |
| --- | --- |
| [Raspado](scraping.md) | Browse, prefiltro, detalles, AJAX, archivos y tamaño. |
| [Autenticación y descarga](authentication-and-downloads.md) | Cookies, login, conexión y `.torrent`. |
| [Foro](forum.md) | Primer post, pertenencia, otros fansubs y relaciones. |
| [Búsqueda de aplicación](../../search/torznab.md) | Contexto, aliases, persistencia y plazos. |
| [Temporadas](../../Sonarr/seasons-and-forum.md) | Contraste con numeración/episodios Sonarr. |

El scraper valida recursos y conserva observaciones. `ingestion.py` decide cómo
guardarlas y qué cambia revisión. El worker acredita identidad/temporada. El proxy
obtiene metainfo; enviar al cliente es una acción separada. Imágenes y metainfo
usan validadores diferentes y no permiten reenviar cookies a destinos arbitrarios.

`tests/fixtures/unionfansub/` contiene detalles válidos, AJAX y login HTTP 200.
Son fixtures de parser, no credenciales operativas del tracker.
