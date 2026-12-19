# Validación de indexador y RSS de Sonarr

Sonarr comprueba Torznab con `caps` y una petición del feed reciente: una consulta
sin texto ni ID. La misma consulta es su RSS periódico; no existe un marcador
fiable que distinga la validación del resto.

## Contrato

- `caps` responde inmediatamente, sin scraper ni escrituras.
- Consulta sin texto, ID TVDB ni nombre resuelto: `_sonarr_feed` responde desde la
  base de datos, **sin consultar el tracker** y sin guardar ni despertar workers.
  Con el tracker caído responde igual.
- Búsqueda por nombre o ID resuelto sigue guardando progresivamente, aunque una
  consulta por ID no incluya `q` textual.
- Sin indexadores habilitados: HTTP 503 con `<error code='910'>`. Un 401 lo
  reservaría para una API key incorrecta, que es como lo interpreta Sonarr.

## Contenido del RSS

Sonarr solo compara las releases que recibe juntas y la mejora automática se
alimenta del RSS. Por eso cada novedad sale con todas las fichas que compiten con
ella:

1. Series de la biblioteca de Sonarr con alguna ficha identificada publicada en los
   últimos `RSS_DAYS` (30) días (`_recent_series`).
2. Solo las ya buscadas enteras en todos los indexadores habilitados
   (`series_search.completed_at`, `_searched_series`). Mientras falte esa búsqueda,
   la biblioteca puede no tener las mejores versiones y la serie no se ofrece.
3. Cada novedad arrastra todas las fichas publicables de la misma serie que
   comparten temporada; en S00, también episodio si ambas lo declaran
   (`_competes`), aunque sean antiguas.
4. Primero van las temporadas que Sonarr recibió incompletas (véase abajo) y
   después las novedades, de más nueva a más antigua. Como mucho `RSS_ITEMS` (100)
   fichas; un grupo que no cabe entero se deja fuera, nunca se corta.
5. Solo fichas identificadas y normalizadas, con temporada, vídeo, tamaño real y,
   en S00, episodio concreto.

Mientras haya fichas guardadas hace menos de `RSS_SETTLE` (1 h) y pendientes de
identificar o normalizar, el RSS no ofrece ninguna serie: una versión mejor podría
estar entre ellas. Sin nada que ofrecer, el RSS lleva una única entrada informativa,
«KITSUNARR - Sin novedades en la biblioteca», cuya descarga da 404: Sonarr
rechaza un indexador cuyo RSS llega vacío.

## Búsquedas completas y entregas tardías

- `complete_recent_series`, llamada por `RecentUploads` tras cada revisión, busca
  enteras, de una en una y a prioridad de fondo, las series con novedades o con
  entregas pendientes que aún no lo están. Usa los huecos de la WebUI de
  `SearchJobs` y espacia los reintentos `COMPLETE_RETRY_SECONDS` (1 h).
- Una búsqueda de serie sin cortes anota `completed_at` en `series_search`
  (`_mark_series_searched`).
- Cuando una búsqueda de Sonarr responde como parcial, `_owe_to_sonarr` anota la
  temporada pedida en `owed_seasons` durante `RSS_OWED` (1 día). Si Sonarr pidió un
  episodio de anime por número absoluto, que no dice su temporada, anota `-1`: la
  serie entera. El RSS ofrece esas fichas aunque no sean novedad.

## Pruebas y fuentes

`test_registration_rss.py`, `test_recent_uploads.py`, `test_beta_polish.py` y
`test_search_m6.py` verifican el feed desde la caché, la entrada informativa, los
grupos que compiten, las entregas tardías, la no persistencia y los errores sin
secretos.

Fuentes: [TestConnection de Sonarr](https://github.com/Sonarr/Sonarr/blob/v4.0.20.3014/src/NzbDrone.Core/Indexers/HttpIndexerBase.cs),
[petición del feed reciente](https://github.com/Sonarr/Sonarr/blob/v4.0.20.3014/src/NzbDrone.Core/Indexers/Newznab/NewznabRequestGenerator.cs).
