# WebUI y biblioteca

La interfaz mantiene la paleta morado/amarillo y usa el menú lateral contraíble.
Los datos remotos se muestran como texto o HTML contextual escapado; contenido
Markdown de avisos de versión se renderiza con sanitización local.

## Pantallas

- Indexadores: asistente único de alta y edición (acceso por usuario/contraseña o
  cookie e intervalo de las últimas subidas, de 4 a 24 h), prueba del tracker y
  logotipo con enlace a su web. El asistente avisa de que un intervalo corto genera
  más peticiones al tracker. Cambiar solo el intervalo no pide credenciales.
- Últimas subidas (`/recent`): las 25 fichas guardadas por la última consulta, de la
  más nueva a la más antigua, sin pedir nada al tracker. «Cargar subidas anteriores»
  pide páginas anteriores del listado. Una ficha de la biblioteca abre su ficha normal; una ajena
  abre la vista previa (`/recent/torrent/{guid}`), la misma página de ficha sin
  editar, IA, borrado ni cliente, con «Guardar en la biblioteca» y «Volver a Últimas
  subidas». Las tarjetas ajenas a la biblioteca llevan un icono de nube («No está en
  tu biblioteca») en lugar de los iconos del worker.
- Búsqueda tracker: texto literal, prefiltro y filtros compartidos con biblioteca.
- Biblioteca Fichas Torrent: pósters, filtros desplegables, rehidratación e
  importación/exportación con seguimiento visual.
- Biblioteca de metadatos TVDB. Muestra únicamente series de Sonarr con una ficha
  torrent vinculada y lista, con póster, sinopsis, estado y episodios disponibles.
- Búsqueda de metadatos. Consulta temporal de Sonarr con guardado local
  explícito y opción de añadir también a Sonarr mediante su formulario.
- IA: configuración/laboratorio y revisión explícita.
- Eventos: niveles/categorías, búsqueda por GUID y exportación saneada.
- [Ajustes](settings.md): formulario vertical con guardado explícito por bloques.

La estantería torrent conserva cabecera maestra, filtros y temporadas/torrents.
Si una temporada tiene partes, su estantería se divide en sub-estanterías: «Temporada
completa» y «Parte 1 · E01–E12», «Parte 2 · E13–E24»…, numeradas por orden de rango cubierto.
La estantería de especiales se divide igual en «Con episodio» (S00Exx, publicables) y «Sin
episodio» (no se publican). El audio externo va en su propia estantería, «Audio externo»,
porque Sonarr nunca lo recibe; la temporada que muestra su tarjeta es solo informativa.
Un torrent que cruza temporadas (`season_spans`) aparece en la estantería de cada
temporada que cubre, dentro de su tramo y con la insignia «Varias temporadas»; el
filtro de temporada también lo muestra, y seleccionar o borrar una de sus copias actúa
sobre la ficha una sola vez. El detalle del torrent lista las temporadas cubiertas.
Las herramientas de episodios/metadatos se reservan al detalle de la biblioteca.
No existen páginas reservadas de proveedores adicionales ni controles del cliente
TVDB directo. Las rutas históricas de páginas TVDB redirigen a las bibliotecas
actuales para conservar marcadores del navegador.

## Paginación de las bibliotecas

Las dos cuadrículas muestran hasta 25 pósteres en cada página. Debajo de las
tarjetas aparecen **Anterior**, el rango y **Siguiente**. En la biblioteca
torrent, series agrupadas y fichas sueltas comparten el límite, en ese orden.
Los filtros por nombre, alias y atributos se aplican antes de paginar los datos
recibidos de Caché. Esa lectura abarca hasta 2.000 fichas y presenta hasta 1.000
sueltas. La biblioteca TVDB filtra y pagina en SQLite. Cambiar el filtro vuelve
a la primera página en las dos vistas. Solo se montan los pósteres de la página
actual, con su diseño y carga actuales.

## Ficha maestra de metadatos

La biblioteca TVDB utiliza una réplica visual de las tarjetas de la caché:
póster por proxy con carga diferida, nombre, temporadas regulares, año y número
de fichas vinculadas listas. El punto es verde en emisión, rojo finalizada/cancelada
y gris si falta estado acreditado. Los conteos usan dos agregados por página,
sin consultas por cada tarjeta ni peticiones a Sonarr al listar.
`catalog_posters.js` y `catalog_posters.css` pertenecen exclusivamente a las
pantallas de metadatos; no cambian el renderer ni el estilo de la biblioteca torrent.

Un clic en el póster o su título navega directamente a `/library/{tvdb_id}`.
Son enlaces nativos: admiten teclado, historial, copiar dirección y abrir otra
pestaña. La biblioteca no incluye ni carga un modal o script de detalle.
La página usa `components/catalog_detail.html`, `views/catalog_series.html` y
`static/js/views/catalog_detail.js` con `static/css/catalog.css` para organizar
la serie en tres zonas:

- **Izquierda:** un único póster proxificado con marco verde, total de fichas
  vinculadas, acceso a `/cache/series/{tvdb_id}` y atribución TheTVDB vía Sonarr.
  El total se obtiene de SQLite mediante el índice de vínculo, sin cargar fichas.
- **Centro:** título y estado de emisión, métricas en recuadros, sinopsis y tabla
  de datos (estreno, ID TVDB, presencia en Sonarr e idioma/IDs TMDB/IMDb si existen).
  Otros nombres y fechas de verificación/sincronización son desplegables propios.
  Sinopsis de más de 1000 caracteres permiten expandir el texto completo.
- **Derecha:** temporadas desplegables y tabla compacta de episodios. S00 son
  especiales; numeración absoluta/de escena se añade cuando aporta un valor
  distinto al código ya visible, sin eliminar esos datos del catálogo.

No hay pestañas de episodios, pósters de temporada ni sinopsis de episodios.
Las sinopsis de episodio se conservan en los datos y en el formato portable. La estantería de torrents sigue en `/cache/series/{tvdb_id}`.

La galería ocupa el ancho disponible y utiliza el scroll principal; la distribución
se adapta al ancho real disponible con container queries. En pantallas intermedias
las temporadas pasan debajo; en móvil se apilan los bloques sin scroll lateral.
Un único desplegable abierto limita la tabla visible a 25
episodios, con paginación local por temporada y sin nuevas solicitudes. Cerrar
libera sus nodos; al refrescar se conserva la temporada y página si siguen
disponibles. Los resúmenes de temporadas vacías permanecen visibles.

Se lee primero la copia local y se solicita refresh de Sonarr sujeto a TTL;
**Actualizar desde Sonarr** fuerza el refresco. Los errores conservan la copia
visible. Navegar fuera invalida respuestas tardías y el transporte compartido
aborta HTTP; volver mediante el historial con bfcache renueva la copia local.
En el buscador el póster abre `/series_search/{tvdb_id}`. Esta página usa la
misma distribución y consulta al vuelo sin crear ni refrescar maestros. La opción
**Guardar en biblioteca TVDB** guarda la ficha de Sonarr. Si el ID está fuera de
su biblioteca, el diálogo permite **Guardar solo en KITSUNARR**, **Añadir también
a Sonarr** o **Cancelar**. La ficha guardada se puede abrir desde el buscador.
La galería local la muestra cuando tenga un vínculo torrent acreditado en Sonarr.
El [formulario de alta](../Sonarr/add-series.md) presenta opciones obtenidas del
servidor, con aspecto propio de KITSUNARR.

Caché y TVDB comparten la selección de pósteres y el botón **Borrar series**.
El diálogo de confirmación enumera los maestros y cuántas fichas eliminan,
incluidas las que queden fuera del filtro actual. Confirmar borra en conjunto
maestros y fichas enlazadas. Desde la estantería, marcar la serie usa el mismo
diálogo. El detalle guardado también permite retirar la serie con ese aviso,
incluso antes de que tenga vínculos para aparecer en la galería. La selección
individual por GUID conserva su acción de borrado.

## Entrega de estilos y scripts

Todas las plantillas cargan sus CSS/JS con `?v=` y una huella del archivo
(`asset_version`); un test lo exige para cada recurso de plantilla.
`core/app/web_assets.py` valida que se trate de un CSS/JS bajo `static`, comprueba
mtime/tamaño y conserva como máximo 128 huellas pequeñas. Un cambio de contenido
genera una URL distinta, evitando mezclar HTML nuevo con CSS/JS antiguos en caché.
No se cambian los recursos ni la política de imágenes de la biblioteca torrent.

Los errores de actualización mantienen la copia local y se muestran una sola vez.
La galería no solicita un segundo póster como fondo ni carga arte de todas las
temporadas. Los desplegables y su paginación solo utilizan los datos ya leídos.

## Referencias de diseño

Se adaptan jerarquía y distribución, manteniendo la paleta y componentes de KITSUNARR, sin incorporar código externo:

- [Sonarr: detalle de serie](https://github.com/Sonarr/Sonarr/blob/develop/frontend/src/Series/Details/SeriesDetails.tsx)
  y [estilos](https://github.com/Sonarr/Sonarr/blob/develop/frontend/src/Series/Details/SeriesDetails.module.css):
  portada, título, resumen y temporadas agrupadas.
- [Seerr: detalle de TV](https://github.com/seerr-team/seerr/blob/develop/src/components/TvDetails/index.tsx):
  separación de sinopsis, datos y secciones desplegables.
- [Jellyfin: pantallas oficiales](https://jellyfin.org/): arte destacado y biblioteca
  de pósters con acceso a una página de detalle.

Referencias HTML: [desplegable nativo](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/details)
y [tablas accesibles](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/table).
También [container queries](https://developer.mozilla.org/en-US/docs/Web/CSS/Guides/Containment/Container_queries)
y [versionado de recursos en caché](https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/Caching#cache_busting).

## Cabecera: RSS y tamaño de los pósters

El icono RSS de la cabecera resume las últimas subidas de cada indexador
(`recent_feeds` de `/api/ui/system/health`): verde si la última consulta fue bien,
naranja si falló y gris sin datos. Su texto emergente lleva el intervalo, la última y
la próxima consulta, y pulsarlo abre `/recent`.

Los botones de tamaño (pequeño, normal, grande) ajustan las columnas de pósters, con
un ancho mínimo por tamaño para que no se estrechen en pantallas pequeñas. El botón
activo se marca (`aria-pressed`) y la preferencia se recuerda en el navegador.

## Notificaciones y actualizaciones

El triángulo superior siempre permanece visible: rojo para requisitos esenciales,
naranja para avisos y verde sin incidencias. Al pulsarlo se abre un panel grande
con estado, últimas pruebas y acceso a configuración. Las pruebas automáticas
respetan configuración/interruptores y un periodo de 8 h; la actualización manual prueba
solo servicios habilitados/configurados. Ollama puede usar un prompt de diagnóstico;
proveedores de cuota usan comprobación sin inferencia cuando el contrato lo permite.

Actualización estable abre aviso; develop conserva su indicador. Ambos muestran
las notas con formato Markdown, límites y sanitización, sin afectar otros textos.
La consulta GitHub tiene caché/backoff y usa identidad de versión/SHA/canal de build.

## Fichas y publicaciones

Título visible y título Torznab se calculan desde el mismo maestro acreditado:
tras identificar se usa el nombre principal Sonarr; antes se conserva el tracker.
TVDB y temporada son marcadores independientes. Los detalles mantienen snapshot,
identificación, técnica, capturas proxificadas y qBittorrent.

**Título publicado en Torznab** muestra `torznab_title`, calculado por el servidor
con la misma función que usa el RSS. Los nombres legibles de subtítulos siguen
presentes en las etiquetas, filtros y datos del tracker. Los marcadores que
aparecen en el título sirven para [Custom Formats en Sonarr](../search/torznab.md#subtítulos-para-custom-formats).

El editor de la ficha permite elegir el primer y el último episodio de la temporada
en dos desplegables con número y título de Sonarr. Elegir el inicio ajusta el fin si
quedaría antes, y al revés; vaciar uno vacía los dos.

`Mandar al cliente` y `Descargar .torrent` conservan el cálculo de hash y telemetría.
La telemetría se consulta cada 5 s; si el torrent está en marcha y ningún tracker
funciona, la ficha muestra el aviso del tracker con su mensaje saneado.
Los audios externos reconocidos se conservan como fichas descriptivas, pero no se
publican como packs de vídeo en Torznab.

## Pruebas

`test_webui_m9.py`, `test_feedback_m9.py`, `test_settings_polish.py` y las suites
`test_frontend_*` verifican rutas, permisos, contratos DOM y JavaScript offline.
`test_catalog_design.py` comprueba estilos servidos con huella, aislamiento de
recursos TVDB y rutas de assets.
