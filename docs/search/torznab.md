# Búsquedas Torznab e interactivas

## Alcance

Búsquedas con persistencia compartida sobre catálogo e identificación, separadas
del proxy de descarga y del envío al cliente. El feed vacío/de prueba conserva
XML sin persistir. Las limitaciones están identificadas al final.

## Responsabilidades

| Código | Responsabilidad |
| --- | --- |
| `services/metadata/search.py` | Parámetros, contexto inmutable, resolución por ID, evidencia de numeración, filtros y presupuesto remoto. |
| `services/metadata/search_jobs.py` | Propiedad de búsquedas activas, deduplicación, plazos separados y ventanas de GUIDs para paginar. |
| `services/metadata/ingestion.py` | Escritura única de snapshots, frescura, propiedad de campos e invalidación de decisiones. |
| `services/metadata/publication.py` | Título canónico/publicable compartido, sin modificar snapshot ni títulos manuales. |
| `api/torznab/torznab.py` | Capacidades, persistencia/proyección, filtrado, paginación y publicación XML. |
| `api/ui/torrents.py` | Búsqueda interactiva y proyección de fichas para la WebUI. |
| `core/app/indexers/base.py` | Lista compatible `SearchResults` con indicador `partial` y error local `IndexerSearchError`. |
| `core/app/indexers/unionfansub.py` | Adaptador `search_for_context`, límites, raspado y errores de origen. |
| `core/app/indexers/deduplication.py` | Exclusión acotada por GUID/DB hasta confirmar la ficha. |
| `static/js/views/search.js` | Aviso de búsqueda parcial y presentación escapada de errores. |

## Contexto e identidad

`parse_search` separa `q`, ID externo TVDB, temporada, episodio relativo,
episodio absoluto y fecha daily. Rechaza tipos de búsqueda no implementados,
controles en texto, enteros inválidos, categorías malformadas y aliases de
parámetros con valores contradictorios. El texto se limita a 500 caracteres.

| Solicitud | Tratamiento |
| --- | --- |
| `t=search&q=86` | Texto literal; no se interpreta como episodio. |
| `t=tvsearch&tvdbid=355966` | Nombre del maestro Sonarr acreditado; si falta, resolución GET por catálogo. |
| `t=tvsearch&tvdbid=355966&q=03` | Episodio absoluto 3, no búsqueda del nombre «03». |
| `t=tvsearch&tvdbid=355966&q=Gotoubun no Hanayome` | Conserva el texto explícito como alias de búsqueda. |
| `t=tvsearch&tvdbid=355966&season=2&ep=5` | Episodio suelto: se responde desde la caché, sin consultar al tracker. |
| `t=search&q=Nombre S02E05` o `q=Nombre S2 5` | Igual: la base «Nombre» se resuelve en la biblioteca y se lee su caché. |
| `season=0&ep=1` | Especial S00E01; no confundir con temporada desconocida -1. |
| `season=2024&ep=02/29` | Fecha daily válida; no compara con publicación del torrent. |
| Sin texto ni ID | RSS desde la caché (`_sonarr_feed`), sin consultar el tracker. |

### Episodios sueltos

El tracker solo publica temporadas completas, partes de temporada y especiales, así
que una búsqueda por episodio no puede encontrar nada nuevo y multiplicaría las
consultas (una por alias y episodio). `episode_request` la reconoce:

- por parámetros `ep`, episodio absoluto o fecha daily;
- por texto con `SxxEyy` o `Sx N` al final;
- por un número suelto final, solo si el resto es una serie de la biblioteca y el
  texto completo no lo es (así un título que acaba en número sigue siendo un título).

Se responde con las fichas ya guardadas de esa serie, filtradas por temporada y
episodio como siempre. Para que una serie sin caché también tenga resultados, la
primera petición de episodio de una serie sin búsqueda en las últimas
`SERIES_REFRESH_SECONDS` (6 h) lanza en el supervisor una única búsqueda de la serie
completa (`tvsearch` con `tvdbid` y sin temporada; comparte trabajo con una búsqueda
de temporada real). La última búsqueda completa se guarda en `series_search`, así
que un reinicio no la repite; una que no pudo terminar se reintenta tras
`COMPLETE_RETRY_SECONDS` (1 h). Si el catálogo está ocupado, el reconocimiento de la
serie de un episodio se reintenta brevemente en lugar de tratar el texto como un
título y consultar el tracker. Mientras esa búsqueda trabaja:

- cada respuesta desde la caché espera hasta `EPISODE_HOLD_SECONDS` (5 s), o menos si
  termina antes, y se marca como parcial; Sonarr pregunta en serie, así que la espera
  alarga el margen de la búsqueda;
- solo se publican fichas ya identificadas: una ficha pendiente nunca sale sin
  identificar con un GUID que después cambiaría.

Sin búsqueda en curso la respuesta es inmediata. Las búsquedas por temporada, por
texto libre y las de la WebUI no cambian.

La búsqueda interactiva conserva el texto literal y aplica el prefiltro tracker;
no consulta Sonarr, no expande aliases ni siembra IDs por consulta. Su presupuesto
operativo es de 15 minutos, independiente de los 90 segundos del request Arr.

`SearchContext` transporta hipótesis privadas y marca expresamente la procedencia
interactiva. `seed_query_identity` solo añade hipótesis de Sonarr en
`torrent_candidate_pool`, dentro del upsert Torznab. No asigna identidad ni
normalización. Una semilla nueva invalida snapshots de worker en vuelo; repetir
la misma consulta no reinicia terminales/backoff. No existe opción de vinculación
directa por consulta. El worker posterior reúne también sus propios candidatos,
elige y valida serie/episodios antes de confirmar: véase [identificación](../Sonarr/identification.md).

Esto incluye cache hits: promover por primera vez una hipótesis a recomendada
permite rescatar ese ID si había sido excluido. No se repite el raspado ni se
sustituyen otras recomendaciones. La memoria de recomendaciones ya consumidas
evita un ciclo de reintentos por cada consulta idéntica; manuales y ready permanecen.

Los resultados provisionales publican el nombre tracker enriquecido, con fansub y
técnica. Al confirmarse identidad, el nombre principal de `Series.title` sustituye
al alias tracker **solo en la presentación**. Se añaden `S0X` y `[tvdb-ID]` de
forma independiente según datos acreditados; S00 es especial y -1 omite marcador.
Un especial se publica como `S00Exx` solo con episodio acreditado; un S00 sin episodio
no sale en el XML porque Sonarr lo leería como todos los especiales.
La temporada va suelta justo después del nombre y antes de `[tvdb-ID]`
(`Nombre S01 [tvdb-N] [técnica]`). El parser anime de Sonarr 4 prueba antes el
episodio absoluto de dos o tres cifras que el pack `[S01]` entre corchetes: con el
marcador al final, un nombre o fansub con cifras se leería como episodio suelto.
Una parte de temporada sale como rango `Nombre S01E13-E25 [tvdb-N]` y sus atributos
`episode` son los del rango acreditado; el filtro de búsqueda compara el episodio
pedido con ese rango ([partes de temporada](../Sonarr/seasons-and-forum.md#partes-de-temporada)).
El snapshot original, la normalización y los títulos manuales siguen persistidos
sin reescritura por publicar. Una traducción IA no sustituye el nombre canónico.

`torrent_projection` genera `canonical_title`, `display_title` y `publication_title`
desde maestro/vínculo actuales. Solo ready con maestro acreditado expone canónico;
una copia importada o un desvínculo no revive IDs/nombres antiguos. Torznab y WebUI
comparten `compose_publication_title`, conservando etiqueta tracker/fansub y técnica,
incluidos bloques raros añadidos por el scraper. `sonarr_parser_title` adapta esa
proyección para el RSS y el campo `torznab_title` del detalle WebUI. La temporada
efectiva prevalece y los atributos de episodios y rangos se extraen del snapshot.

## Ritmo compartido del tracker

`core/app/indexers/pacing.py` serializa las peticiones de páginas entre todas las
búsquedas Torznab/interactivas, rehidrataciones y pruebas de conexión del adaptador.
Deja una pausa fija **después de cada GET** (0,5 s, `pacing.DEFAULT_INTERVAL`),
incluso tras errores/cancelaciones:
browse, details, filelist/AJAX y foro (incluido redirect validado).
No afecta al parser ni al proxy de descarga del metainfo o de imágenes.

Una cola por prioridad (Sonarr, fondo, WebUI), un reloj y un máximo de 32
solicitudes en espera por proceso (64 para Sonarr); saturación produce HTTPError
local, no más tráfico. Las búsquedas de Sonarr se marcan con `sonarr_work()` y las
demás tareas ceden entre fichas ([indexadores](../indexers/README.md#prioridad-de-sonarr)). Esperar consume el deadline del caller;
cancelar libera el slot sin abandonar una tarea. HTTP 429, y 503 con Retry-After,
aplican cooldown compartido de 1–60 s mediante Retry-After numérico (en 429, 30 s
si falta o no es numérico), sin retry inmediato. Un 503 sin cabecera solo deja la
pausa normal; la detección de caída lo trata aparte. No interpreta Retry-After como
fecha ni coordina varias réplicas: desplegar un único proceso. Es una cortesía, no
una garantía de conocer todos los límites privados del tracker.

Las fichas de una página se raspan una tras otra: los GET ya van en serie por el
pacer y el trabajo local por ficha es pequeño frente a la red, así que rasparlas en
paralelo apenas acortaría la búsqueda.

## Prefiltro antes del raspado

`title_filter.title_match` se aplica sobre cada título del listado de Union
Fansub **antes de leer su caché, `details.php`, AJAX o recursos del foro**.

- Nombre normalizado contenido: devuelve **100%** aunque tenga fansub, texto
  adicional o temporada delante/detrás. No compara la longitud del release
  completo con la consulta. Conserva orden/repeticiones al buscar esa secuencia.
- Si no existe coincidencia contenida exacta, usa cobertura asimétrica: umbral
  70% tanto del peso como de palabras significativas. Palabras comunes no
  dominan la decisión; compartir solo «girlfriend» no basta.
- Añadir fansub, calidades o temporada no reduce la cobertura. Marcadores
  explícitos `S02`, `Season 2` y `Temporada 2` no son el nombre de la serie.
- Caja/Unicode/acentos/puntuación normalizados; ventanas de palabras completas
  toleran `Go-Toubun`/`Gotoubun` y `Re:Zero`/`ReZero`, sin aceptar `86` dentro de
  `186` ni `GATE` dentro de la palabra `Stargate`.
- Palabras consultadas de cuatro letras o más admiten erratas con similitud mínima
  **70%** y un candidato de al menos tres letras (por ejemplo `Rent`/`Rnt`).
  Las consultas de hasta tres letras y las que contienen números exigen igualdad. Cada
  ocurrencia remota cuenta una vez; repetir una palabra de la consulta requiere
  otra ocurrencia para obtener cobertura completa. Entradas limitadas a 2000 caracteres.
- `SearchContext.filter_aliases` contiene todos los nombres válidos de la **única
  serie resuelta** mediante Sonarr. Consulta y aliases usan el mismo comparador:
  nombre contenido 100%, o cobertura aproximada 70%. Se toma la mejor puntuación;
  no se mezclan aliases de otros candidatos ni se acredita identidad.
- Compartir solo un sufijo con al menos tres letras iniciales omitidas no valida
  una palabra compuesta (`RentAGirlfriend`/`Girlfriend`). Esta protección, los
  números y las palabras cortas se evalúan igual para consulta y aliases, sin
  depender de mayúsculas.
- Comparar alternativas no genera red. El dispatcher sí consulta cada nombre
  distinto, secuencialmente y bajo el mismo plazo operativo. No añade consultas
  por episodios/temporadas. `search_indexer` solo pasa `filter_aliases` a
  adaptadores que anuncian `supports_filter_aliases=True`; Union Fansub lo
  transmite hasta `_search_internal`. Las firmas legacy siguen funcionando.
- Interactiva: solo el texto escrito, sin aliases ni consulta nueva a Sonarr.
  Resolver y dispatcher eliminan alternativas incluso ante contexto mal construido.
- RSS pasa sin filtro. Nombres inválidos o vacíos en un resultado textual fallan
  cerrados. No traduce nombres ni inventa aliases; se necesita evidencia Sonarr.
- Logs por GUID de descartes y resumen de aceptadas/descartadas por página.

No es un clasificador semántico: pueden quedar falsos positivos y perderse
aliases no conocidos. La identificación posterior valida serie y episodios; conservar
IA como verificación es el valor predeterminado.

Un nombre de una sola palabra, como `GATE`, coincide al 100% con su serie, pero
también con otras que la contienen (`Steins;Gate`, `Gate Keepers`). Este comportamiento
deliberadamente permisivo no confirma TVDB ni temporada. El umbral del 80% y las
comprobaciones de biblioteca/episodios del identificador son independientes.

`test_title_filter.py` cubre nombres contenidos, erratas, límites, repeticiones y
negativos; `test_query_search_feedback.py`, el transporte de aliases hasta el scraper, el
descarte anterior a detalles y la separación de la búsqueda interactiva.

## Filtros conservadores

Con la política predeterminada el ID solicitado **solo es candidato**. La proyección neutral
acreditada de cada ficha aporta `confirmed_tvdb_id` únicamente para comparación.
Un vínculo legacy por sí solo no es suficiente para excluir por identidad.

Se excluye una ficha si existe una identidad acreditada distinta o numeración
explícita incompatible. Títulos sin temporada/episodio permanecen provisionales;
OVA sin S00 explícito no se interpreta como temporada 0. Los rangos se comparan
sin expandir listas arbitrariamente grandes. `HEVC`, `EAC3` y resoluciones no
aportan evidencia de episodios. La normalización manual tiene prioridad para
la temporada conocida.

Los packs multitemporada conservan su rango S, pero no se asigna un rango global
de episodios a cada temporada. Ante temporadas contradictorias la numeración
queda indeterminada. Se mantiene un candidato provisional en vez de excluir
una temporada por datos que podrían referirse a otra parte del pack.

Un absoluto solo permite filtrar contra S/E si existen correspondencias locales
Sonarr y la ficha pertenece a esa misma serie acreditada. Sin ese mapa no se
inventa una conversión. La fecha daily se valida, pero todavía no añade un filtro
por fecha de emisión explícita en el release.

## Recursos, parciales y errores

- Plazo de espera Torznab: 90 segundos desde el endpoint, incluida la resolución
  de contexto. Al vencer se responde con los GUIDs confirmados hasta ese momento,
  con indicador parcial; el trabajo sigue bajo `SearchJobs`.
- Plazo operativo independiente: 15 minutos desde la admisión, incluida la cola.
  Todos los indexadores/aliases de ese trabajo comparten este plazo. Al agotarlo
  se cancela I/O y se drena SQL iniciado. No implica una búsqueda ilimitada.
- La WebUI espera hasta 15 minutos y comparte la supervisión: desconectar su
  request tampoco cancela el trabajo. No actualiza automáticamente una respuesta
  ya enviada; las nuevas fichas quedan en la biblioteca y consultas posteriores.
- `shield` protege al productor de cancelación del consumidor; `timeout_at`
  independiente limita su vida. Clientes cierran con context managers y las
  sesiones SQL se cierran antes de los awaits remotos.
- Unión Fansub procesa cada página: prefiltro, caché/details y entrega antes de
  pedir la siguiente. Recorre el paginador hasta su final o hasta el plazo operativo,
  sin corte en veinte páginas ni mil resultados. Páginas sin coincidencias siguen
  si anuncian continuación.
- El paginador considera enlaces del propio `browse.php` (absolutos, relativos o
  query), nunca paginación de foros u otros hosts. Los GET siguen usando el pacing
  compartido (0,5 s por defecto), incluidos los de aliases y páginas posteriores.
- Un alias fallido permite intentar los siguientes y marca parcial. Si todos
  fallan sin fichas se devuelve error. Fallo de almacenamiento, cancelación o
  deadline detiene el trabajo, conservando los commits confirmados.
- Corte de paginación, deadline interno o fallos de fichas marcan `partial`.
  Un fallo global de transporte/autenticación no se convierte en lista vacía
  para los callers con contexto. Los wrappers legacy conservan su contrato previo.
- Torznab publica `X-Kitsunarr-Partial: true/false`. La WebUI recibe `partial`
  y muestra un aviso conservando los resultados obtenidos.
- Fallo de todos los indexadores produce error, no «búsqueda completada sin
  resultados». Los mensajes públicos no contienen cuerpos remotos ni secretos.
- Con el tracker caído (`core/app/indexers/availability.py`) una búsqueda por ID
  TVDB añade las fichas ya identificadas de esa serie que estén en caché y
  responde como parcial; temporada, episodio y tamaño se filtran igual que en
  una búsqueda normal. Sin fichas en caché, o en búsquedas de texto, se mantiene
  el error 503 para que Sonarr sepa que la búsqueda falló. El RSS se sirve desde la
  caché y no depende del tracker.
- Una respuesta parcial a una búsqueda por ID anota la temporada pedida para
  ofrecerla por RSS durante un día ([entregas tardías](registration-rss.md#búsquedas-completas-y-entregas-tardías)).
- Si aún no hay fichas al vencer la espera HTTP se devuelve vacío **parcial**,
  manteniendo el productor. Un fallo total ya confirmado devuelve error 503 en
  Torznab y `success=false` en la WebUI. Saturación tiene mensaje específico.

El presupuesto no es una garantía de latencia de tiempo real: una transacción
SQLite síncrona ya iniciada se termina y las operaciones de cierre se drenan.
La escritura usa `database_call` fuera del event loop y drena el thread incluso
al cancelar. Después de una cancelación se despierta el worker, por si ya se
confirmaron snapshots. No se interrumpe una transacción desde otro hilo.

### Supervisión, deduplicación y paginación

`main.lifespan` posee una instancia `SearchJobs`: hasta ocho trabajos entre
activos y pendientes, dos productores activos como máximo. El pacing del tracker
sigue permitiendo un solo GET de páginas y exige su pausa configurada; dos productores
no equivalen a dos peticiones simultáneas. No hay una task nueva por ficha.

Las peticiones equivalentes comparten un trabajo activo; si ya hay progreso,
la repetición responde con él inmediatamente. La clave es un hash del ámbito DB,
URL base, modo, consultas/aliases, ID e hipótesis y configuración de servicios.
Cambiar credenciales o recomendaciones separa trabajos. Temporada, episodio y
paginación no alteran el raspado de packs, por lo que no duplican trabajo; cada
request conserva su contexto para filtrar y publicar. La búsqueda interactiva
no se une a una Torznab ni hereda sus candidatos.

El registro conserva GUIDs confirmados y referencia fuerte a la task. Los
productores reciben valores copiados, no `Request`, sesiones ORM ni API keys
en enlaces. Las credenciales del tracker solo viven durante el trabajo que las
necesita; sus claves de deduplicación son hashes y no se registran. La API key
KITSUNARR se añade al enlace al generar la respuesta actual, tras releer SQL.

No hay truncamiento por cantidad de GUIDs. Después del callback de persistencia,
scraper, dispatcher y productores retienen referencias mínimas en vez de acumular
sinopsis, listas de archivos o capturas. Los descartes del prefiltro no ocupan el
conjunto de deduplicación del scraper. RAM proporcional a los GUIDs aceptados de
trabajos/ventanas vivos, con caducidad y registros acotados; no es memoria constante
por búsqueda. Respuestas Torznab siguen paginadas hasta 100 filas, independientemente
de la cantidad raspada. La búsqueda interactiva conserva su respuesta de lista.

Se conservan hasta 16 ventanas de GUIDs durante 120 s, podadas por acceso/capacidad
y al cerrar. Una página `offset>0` reutiliza el conjunto observado por el primer
request del mismo contexto/limit para no incorporar filas nuevas mientras pagina.
`offset=0` permite refrescarlo. La identidad y los datos se releen de SQL: esta
ventana estabiliza pertenencia, no congela ediciones, identificaciones ni borrados.
Sin cursor de cliente, dos búsquedas idénticas con `offset=0` pueden renovar la
misma ventana; no ofrece snapshots independientes por cliente.

Al terminar se retira inmediatamente el job y se consume su excepción, incluso
si ningún cliente espera. Los errores tardíos conservan fichas y se registran sin
cuerpos remotos. Al apagar, primero se cancela/drena `SearchJobs` y luego el
worker/catálogo. Los commits sobreviven; las búsquedas incompletas no se reanudan
automáticamente tras reiniciar. Un proceso/event loop, sin cola distribuida.

### Lectura actual y restauración WebUI

El feed sin nombre ni TVDB utilizado por validación Arr y RSS periódico responde
desde la base de datos, sin productor ni tracker: novedades de la biblioteca con
todas las versiones que compiten con ellas, o una única entrada informativa no
descargable. Contrato en [Validación RSS](registration-rss.md).

El supervisor conserva GUIDs, nunca títulos publicables. `_refresh_torznab_results`
y `_refresh_interactive_search_results` abren sesiones nuevas después del raspado
o del plazo de espera, releen filas/maestro y omiten borrados. Una identidad o
cambio de nombre confirmado antes de esa lectura puede aparecer en la misma
respuesta; Torznab por serie puede aprovechar hasta 10 s del margen restante para
esperar decisiones, reservando 5 s para publicación. RSS queda excluido. Una ventana de paginación
conserva pertenencia, pero vuelve a proyectar los nombres actuales.

La WebUI usa `display_title` canónico con temporada en tarjetas y cabecera; conserva
el nombre tracker y el publicable en la ficha. Filtros buscan tanto nombre canónico
como original. `sessionStorage` guarda solo GUIDs/consulta: restaurar resultados
llama `POST /api/ui/search/cached` en lotes de hasta 200 IDs, sin tracker/qB/IA ni jobs.
La respuesta se marca `Cache-Control: no-store`; cuerpo validado, IDs duplicados se
deduplican y borrados se omiten. Una revisión de cliente impide que una restauración
lenta pise una búsqueda nueva. Fallo de storage no convierte una búsqueda correcta
en error; fallo de refresh no muestra snapshots antiguos como actualizados.

No hay notificaciones push ni polling de títulos en pantallas ya abiertas. La
respuesta describe el snapshot SQL de su lectura; posteriores cambios se ven al
consultar/abrir de nuevo. [Flujo completo](pipeline.md).

## Persistencia compartida

Ambos endpoints llaman a `upsert_search_snapshot` dentro de `catalog_session`
con `BEGIN IMMEDIATE`. El bloqueo se adquiere antes de leer/comprobar el GUID,
evitando dos altas concurrentes del mismo torrent. Torznab y búsqueda interactiva
confirman por ficha durante el raspado. El helper interactivo conserva su firma
de lote para otros callers/pruebas, pero el endpoint entrega una ficha cada vez.

`search_context_indexer(..., on_result=callback)` coordina entrega/dedupe. Un
adaptador con `supports_progressive_results=True` recibe callback async y
`skip_guids`: Union Fansub los usa para guardar antes de seguir y omitir GUIDs
entregados por aliases anteriores. Los adaptadores legacy conservan su firma y
se entregan al terminar su consulta. Solo un callback correcto incorpora el GUID
al conjunto entregado; falla cerrado ante almacenamiento inválido.

`_obtain_search_result` toma `ficha_guard(engine,guid)`, relee la caché en una
sesión corta ejecutada fuera del loop y, si falta, obtiene details/recursos.
Mantiene el guard hasta terminar el callback de persistencia. Dos consultas
simultáneas esperan por el mismo GUID; la segunda usa la fila ya confirmada y
añade sus propias hipótesis sin repetir details. Son 32 locks fijos (colisiones
solo serializan), 64 callers admitidos y ningún historial ni task por ficha.
Cancelación libera esperas/contador y drena SQL ya iniciado; fallos no se marcan
como éxitos. Solo coordina un proceso/event loop, como el pacing del tracker.

Union Fansub devuelve solo `{'guid': ...}` cuando recibe callback: el consumidor
ya confirmó el snapshot y la presentación se relee de SQL. Sin callback mantiene
payloads completos para compatibilidad. `max_results=None` solicita el recorrido
completo; un caller directo puede pedir explícitamente un máximo, con `partial`
si corta. Los endpoints normales no lo establecen.

Tras cada commit el endpoint despierta al worker. El lote de 50 del worker es un
máximo por lectura, nunca una espera para llenar 50 fichas. Al finalizar se releen
las decisiones de los GUIDs obtenidos: Torznab usa `_refresh_torznab_results` y
WebUI `_refresh_interactive_search_results`. Un TVDB confirmado durante el
raspado puede aparecer en esa misma respuesta; la espera acotada descrita arriba
solo aplica a Torznab por serie. Los
borrados concurrentes se omiten sin recrear filas. El filtro de identidad se
aplica sobre esa proyección final. Logs de commit/wake y errores incluyen GUID.

- Una respuesta marcada como cacheada solo lee la fila actual: no sobrescribe
  rehidratación/ediciones posteriores ni vuelve a crear una ficha eliminada.
- Un snapshot remoto con fecha anterior no retrocede contenido ni frescura.
  La revisión de scraping es monótona.
- Campos ausentes o `None` conservan datos; cero, cadena vacía y listas vacías
  explícitas actualizan la observación. Metadatos estructurados se fusionan.
- Tamaños centinela de 0/1 byte, booleanos, flotantes y enteros fuera del rango
  SQLite no sustituyen valores válidos. ISO/RFC/datetime convergen a UTC.
- Overrides, identidad/normalización manuales, hash, renombrados y telemetría
  pertenecen a otros escritores. Un cambio real de inputs invalida solo las
  decisiones automáticas; repetir el snapshot no vuelve a consumir revisión.
- El enlace interno persistido en altas nuevas no contiene API key. Torznab
  añade la credencial vigente únicamente al construir el enlace de respuesta.
- GUID inválido o fuente contradictoria abortan la transacción. Fallo total de
  persistencia no se presenta como búsqueda vacía correcta. Si Torznab ya tiene
  resultados confirmados, los conserva y marca la respuesta como parcial.

## Publicación

`caps` anuncia `q,season,ep,tvdbid`, máximo 100 y límite por defecto 50. No anuncia
retención de Usenet ni registro abierto. Categorías TV
5000 y anime 5070 son compatibles; categorías ajenas no consultan el tracker.
El formulario Arr conserva el registro heredado de Radarr, pero la API Torznab
de KITSUNARR carece de búsqueda de películas y de categorías 2xxx. El flujo
soportado de búsqueda e identificación es Sonarr.

Los resultados válidos se ordenan por publicación tracker descendente, con GUID
como desempate. `offset` y `limit` se aplican después de filtrar tamaños e
incompatibilidades. `<torznab:response>` informa offset y total **observado en
esa búsqueda**, no el total global del tracker. Una página fuera del conjunto
queda vacía. No existe snapshot durable entre solicitudes de distintas páginas.

Se preservan GUID, URLs de descarga, bytes exactos, swarm del tracker, freeleech
y hash. Los marcadores TVDB embebidos obsoletos se eliminan del título antes de
añadir el ID efectivo; no se cambian los metadatos del archivo `.torrent`.

Al escribir el RSS, el título se adapta al parser de Sonarr. Ninguna dimensión
`AnchoxAlto` se publica tal cual, porque el parser puede leer `1440x810` como una
pareja temporada/episodio. Cada dimensión se sustituye por su calidad
`NNNp`: con una proporción plausible, la mayor de la altura y la altura 16:9 de la
anchura (`1920x816` → `1080p`, `640x480` → `480p`); con una errata del tracker
(`192x1080`, `1920x180`), la medida que sea estándar. Si no se puede deducir, se
retira. El origen del foro se traduce a la forma que Sonarr reconoce: «Web» pasa a
`WEB-DL` (Sonarr leería «Web» como HDTV; el foro no distingue WEB-DL de WEBRip) y
«Blu-ray4K» a `Blu-ray 4K`. Los demás orígenes no cambian. Un bloque de vídeo «sucio»
(rangos de episodios por resolución como `001-167: 656x480 …`, varias
resoluciones pegadas, DAR, `1280*720` o `1920x1080p`) se reduce a `CÓDEC, NNNp (Origen)`
con la mayor resolución vista y el último origen declarado, porque Sonarr leería esos
rangos como episodios absolutos. El audio explícito usa nombres reconocibles por Sonarr. El título canónico, TVDB, temporada, fuente y códecs
se conservan. Durante un reproceso voluntario, el filtro y el XML mantienen la
decisión acreditada mientras siga respaldada o hasta disponer de un reemplazo.
[Parser de Sonarr 4.0.20.3014](https://github.com/Sonarr/Sonarr/blob/v4.0.20.3014/src/NzbDrone.Core/Parser/Parser.cs) ·
[Idiomas de Sonarr](https://github.com/Sonarr/Sonarr/blob/v4.0.20.3014/src/NzbDrone.Core/Parser/LanguageParser.cs).

### Subtítulos para Custom Formats

El `<title>` publica un bloque como `[Subs: SUBESPCAST, SUBESPLAT, SUBENG]`.
Estos marcadores se pueden puntuar mediante **Release Title** en Sonarr. Se
elige un código por idioma de la lista y se conserva el orden de la fuente.
La página de la ficha muestra ese mismo título y mantiene los nombres legibles
en los campos técnicos y las etiquetas.

| Subtítulo | Marcador |
| --- | --- |
| Español castellano | `SUBESPCAST` |
| Español latino | `SUBESPLAT` |
| Español sin variante declarada | `SUBESP` |
| Inglés | `SUBENG` |
| Alemán | `SUBDEU` |
| Ruso | `SUBRUS` |
| Catalán | `SUBCAT` |
| Italiano | `SUBITA` |
| Francés | `SUBFRA` |
| Japonés | `SUBJPN` |
| Portugués | `SUBPOR` |

Para priorizar subtítulos castellanos, crea un Custom Format con la condición
**Release Title**, usa esta expresión y asigna su puntuación en el perfil de
calidad. Sustituye `SUBESPCAST` por el marcador del idioma que quieras puntuar.
[Implementación de Release Title en Sonarr](https://github.com/Sonarr/Sonarr/blob/v4.0.20.3014/src/NzbDrone.Core/CustomFormats/Specifications/ReleaseTitleSpecification.cs).

```regex
\[\s*Subs\s*:[^\]]*\bSUBESPCAST\b[^\]]*\]
```

La proyección usa `technical.subtitles` del snapshot. En fichas antiguas sin ese
campo, lee las etiquetas de subtítulos o el bloque del título técnico. Una
edición manual de etiquetas es prioritaria, incluso si se quitan todos los
subtítulos. Los idiomas desconocidos quedan disponibles como datos descriptivos
y los títulos sin subtítulos reconocidos omiten el bloque. Las fichas existentes
adquieren los marcadores al leerlas, sin rehidratación ni cambios de esquema.

`test_canonical_publication.py` y el caso de RSS frío de `test_search_m6.py`
verifican las fuentes, el XML, la igualdad con la ficha y los datos legibles.

## Límites

- KITSUNARR combina consulta, título y todos los aliases acreditados de Sonarr,
  secuencialmente bajo el plazo operativo. Deduplica por GUID, sin máximo de fichas ni
  páginas, y conserva respuesta parcial si falla algún alias. No concede confianza a
  aliases del tracker.
- Las búsquedas textuales amplían aliases solo ante un exacto inequívoco. Sonarr puede
  priorizar el ID y no emitir todas las consultas por título. Su biblioteca entrega
  `alternateTitles`, mientras que un lookup de una serie no añadida puede no hacerlo.
- Una numeración daily, mixta o de pack ambiguo no justifica un descarte: la ficha
  queda como candidata provisional.

## Referencias

- [Especificación Torznab 1.3 draft](https://torznab.github.io/spec-1.3-draft/torznab/Specification-v1.3.html): parámetros, capacidades, categorías y paginación.
- [Sonarr NewznabRequestGenerator](https://github.com/Sonarr/Sonarr/blob/main/src/NzbDrone.Core/Indexers/Newznab/NewznabRequestGenerator.cs): búsqueda anime con TVDB ID y `q` numérico absoluto, búsquedas S/E y daily. La referencia main es mutable.
- [asyncio timeout y cancelación](https://docs.python.org/3.12/library/asyncio-task.html#asyncio.timeout): deadline y propagación de cancelación.
- [FastAPI y parámetros de consulta](https://fastapi.tiangolo.com/tutorial/query-params-str-validations/): validación en la frontera HTTP.
- [SeriesController de Sonarr](https://github.com/Sonarr/Sonarr/blob/develop/src/Sonarr.Api.V3/Series/SeriesController.cs): `PopulateAlternateTitles` en biblioteca/detalle.
- [SeriesLookupController](https://github.com/Sonarr/Sonarr/blob/develop/src/Sonarr.Api.V3/Series/SeriesLookupController.cs): búsqueda para series externas, sin promesa de aliases.
- [difflib.SequenceMatcher](https://docs.python.org/3/library/difflib.html): similitud de tokens con `autojunk=False`, no acreditación semántica.
- [Normalización Unicode](https://docs.python.org/3/library/unicodedata.html): NFKD y marcas combinantes.
- [RapidFuzz partial_ratio](https://rapidfuzz.github.io/RapidFuzz/Usage/fuzz.html#partial-ratio): referencia de alineamiento parcial sin penalizar contexto adicional. No se añade dependencia; el contrato propio conserva límites de palabra y cobertura para evitar falsos positivos por una sola palabra compartida.
- [SQLAlchemy Session](https://docs.sqlalchemy.org/en/20/orm/session_basics.html): sesión por unidad de trabajo y control de transacciones.
- [asyncio y trabajo en threads](https://docs.python.org/3/library/asyncio-task.html#asyncio.to_thread): sacar operaciones bloqueantes del event loop; drenar SQL ya iniciado al cancelar.
