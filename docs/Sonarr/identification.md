# Identificación Sonarr, normalización y ejecución IA

## Alcance

El catálogo neutral conecta worker, acciones manuales, laboratorio y proyección
para fichas y Torznab. Sonarr acredita identidad; el tracker aporta contenido.
La IA elige entre candidatos elegibles y la elección se confirma con Sonarr antes
del vínculo, o devuelve ausencia de selección. Identificar no añade series a Sonarr.

Utiliza el [esquema actual](../database/README.md) y el [catálogo](catalog.md), con
una tabla independiente de hipótesis. No altera metainfo, telemetría, fecha de
raspado ni snapshot para guardar una decisión. No hay migrador automático.

## Responsabilidades

| Código | Función |
| --- | --- |
| `services/metadata/identity.py` | Comparación Unicode, candidatos, prompt y respuesta cerrada. |
| `catalog.py`, `catalog_store.py` | Índice de biblioteca, candidatos y confirmación de serie/episodios antes del maestro. |
| `query_identity.py` | Hipótesis aditivas sin maestros, revisión y exclusión de candidatos. |
| `identity_store.py` | Revisión, guardas, identidad/candidatos atómicos, manuales y backoff. |
| `normalization.py`, `normalization_store.py`, `season_resolution.py` | Evidencia explícita y resolución local de temporada con catálogo/archivos. |
| `identity_runner.py` | Un slot para lotes y laboratorio; identidad y normalización independientes. |
| `services/ai/identity.py` | Adaptadores Ollama/OpenAI/Gemini sin SQL. |
| `services/ai/runtime.py` | Configuración efectiva, cuotas atómicas y carga fría/caliente. |
| `services/metadata/changes.py` | Invalidación por contenido/configuración, no por telemetría. |
| `services/metadata/presentation.py` | Proyección neutral a nombres DTO existentes, sin doble escritura. |
| `core/app/background.py`, `main.py` | Worker por eventos/vencimientos y propiedad/cierre de recursos. |
| `api/ui/ai.py` | Configuración, ping, laboratorio, selección explícita y vuelta al automático. |

## Flujo por ficha

1. Normalizar presentación básica y capturar revisión, entradas y configuración.
2. Leer recomendaciones y rechazos vigentes y obtener el índice de **biblioteca
   de Sonarr**, máximo 5.000 series y TTL cinco minutos por conexión. No se consulta
   el buscador general ni se hace una petición por palabra.
3. Comparar localmente título y prefijos con nombres/aliases de biblioteca. Reunir
   **todos los recomendados elegibles más hasta cinco adicionales** distintos,
   ordenados por evidencia global plausible (umbral 0,5, no autoidentificación).
   No se crean maestros; IDs ausentes de biblioteca no son elegibles.
4. Con IA habilitada para esa ejecución, enviar título original, sus variantes
   progresivas de comparación, contexto de anime, sinopsis y lista cerrada de
   candidatos en un único prompt (no una llamada por prefijo).
   La IA solo puede escoger un ID permitido o null; ni
   siquiera una coincidencia exacta sustituye un null.
   El uso de IA por el worker requiere los interruptores de IA y automatización.
   La identificación determinista funciona sin IA; las acciones IA explícitas
   requieren su activación, sin imponerla a todo el pipeline.
5. Sin IA, evaluar **todos** los candidatos contra título completo y todos sus
   prefijos antes de elegir. Mínimo 80% textual; puntuación global = similitud ×
   fracción del título conservada. Un recorte no gana peso artificial por ser corto.
   Empates entre TVDB distintos quedan ambiguos; aliases del mismo ID se agrupan.
   No se utiliza coincidencia libre de subcadena. Un prefijo debe conservar al
   menos 50% de los caracteres normalizados y alguna palabra significativa; si
   conserva menos del 70%, necesita coincidencia exacta y dos palabras significativas.
   Así una palabra residual larga puede retirarse sin identificar solo por «The».
   Estas salvaguardas son independientes del prefiltro del tracker (70%).
6. Validar el elegido mediante la biblioteca Sonarr y sus episodios. Deben existir
   serie, temporadas y episodios no vacíos; comprobar pertenencia antes/después
   del GET de episodios. No se crean series en Sonarr ni se usa lookup como
   sustituto de una serie ausente de su biblioteca.
7. Preparar maestro, temporadas y episodios en memoria. Revalidar la
   revisión, configuración y propiedad en la transacción que guarda los datos
   y vincula el torrent. Si falla el vínculo, tampoco queda el maestro.
8. Si Sonarr responde válidamente que falta la serie o está incompleta, retirar
   ese ID y volver a elegir entre los restantes. Máximo una selección por ID de
   la ventana reunida: hasta cinco adicionales **más** todos los recomendados.
   Si IA/comparador no eligen nada, terminar inmediatamente con error revisable.
   Red/auth/protocolo no prueban identidad incorrecta: conservan las hipótesis
   y utilizan el tratamiento de errores/backoff correspondiente.

`torrent_candidate_pool` conserva el ID y nombre de hipótesis, recomendaciones y rechazos
(máximo 100 DTOs por ficha; desborde requiere revisión), independiente de `Series`.
Renovar adicionales retira extras anteriores no recomendados ni rechazados;
conserva recomendaciones e historial necesario para no reabrir ciclos. Solo los
IDs elegibles de la ventana actual pasan a elección. Nuevas entradas de consulta
invalidan la revisión anterior. Reintentar explícitamente conserva hipótesis y
permite reconsiderar exclusiones. Manuales y ready están protegidos.

### Reaparición y límites de selección/transporte

El upsert Torznab procesa las hipótesis de consulta también en un **cache hit**,
sin volver a descargar details. Una primera recomendación de Sonarr para un ID
ya descubierto —incluso rechazado— es evidencia nueva: conserva el resto del pool,
retira únicamente la exclusión de ese ID, incrementa revisión, pone una ficha no
resuelta en `pending` y reinicia contador/backoff. El endpoint despierta el worker
tras persistir. Un worker con snapshot anterior ya no puede confirmar resultados.
Si la revisión cambia entre guardar y releer el pool, el intento obsoleto se omite
sin consumir backoff; la nueva evidencia queda pendiente para el siguiente ciclo.

Los DTO de candidatos rechazados permanecen dentro del JSON existente para
recordar si ya fueron recomendados; `seeded_candidates` los excluye de las
elecciones. No se necesitan columnas nuevas ni migración. Los registros anteriores
que solo guardaban el ID rechazado pueden recuperarse una vez al recomendarlo.
Repetir idéntica evidencia no reinicia terminales indefinidamente. Una ficha
manual o ya identificada no se desvincula por aparecer en otra búsqueda.
La búsqueda interactiva sigue sin sembrar IDs ni recomendaciones.

Hay dos límites independientes:

- **Selección de candidatos:** una elección por ID de la ventana de cinco
  adicionales más recomendados, limitada además por el contrato de 100 DTOs.
  Si falta serie/episodios excluye ese ID y continúa; puede confirmar después
  del quinto candidato. Si no quedan candidatos o IA devuelve null/comparador no
  encuentra coincidencia, termina antes: repetir la misma evidencia no ayuda.
- **Transporte:** `identification_attempt_count` cuenta fallos transitorios,
  no candidatos. Backoff de 30/60/120/240 segundos y quinto fallo terminal.
  Auth/configuración/protocolo no consumen cinco llamadas inútiles. Una repetición
  de búsqueda sin evidencia nueva no evade el backoff.

Los logs por GUID distinguen índice Sonarr/caché, variantes locales,
recomendados/adicionales, prefijos evaluados y resumen de selección global.
Muestran candidato elegido, recomendación, intento `N/total_de_candidatos`,
exclusión por biblioteca incompleta, falta de elección y agotamiento. Si una
ficha quedó bloqueada con una regla anterior, se puede seleccionar en la biblioteca
y reprocesar con **Lote IA**. Con IA desactivada, esa acción usa la identificación
determinista. Una búsqueda conserva el estado terminal si la evidencia de la
consulta sigue siendo la misma.

### Nombres numerados y secuelas

Antes de puntuar un candidato automático, el título limpio de la ficha debe
contener las cifras propias del nombre oficial de Sonarr. Las etiquetas técnicas,
el fansub y los marcadores como `S02` o `[tvdb-N]` quedan fuera de esa comprobación. La misma
regla se aplica a aliases, recomendaciones y candidatos a especiales, y se
revalida tras preparar el candidato con Sonarr.

Un año de edición al final del nombre de Sonarr puede omitirse si el nombre
principal o un alias identifican la serie en la biblioteca. Se conserva el
título oficial al publicar. Si varias series en Sonarr comparten ese nombre,
la coincidencia sin año prefiere el estreno más antiguo acreditado. Con fechas
incompletas y un nombre base sin etiqueta, se prefiere la edición sin etiqueta.
Un alias que realmente distingue una obra se evalúa por su propio texto.
Antes de vincular se contrastan identidad y episodios con Sonarr.

El comparador exige que los números del nombre coincidan en cada alias evaluado.
La comprobación adicional `numbered_identity_conflict` veta mismo nombre base con
números distintos, incluso si un alias abreviado ocultaba el sufijo; también se
aplica a elecciones IA antes de pedir episodios. Por ejemplo `Steins;Gate`,
`Steins;Gate 0` y la variante pegada `Steins;Gate0` no confunden base y secuela.
Los marcadores explícitos `S02`/`Season 2` se limpian; el `0` propio del
nombre no se convierte en S00.

Un año declarado como `de 2011` o `(2011)` exige una raíz comparable y el mismo
año de estreno en Sonarr. Cuando dos ediciones comparten el nombre sin año, el nombre
solo identifica la original y `Nombre 2011`, `Nombre (2011)` o `Nombre de 2011`, la
edición de ese año. Los empates entre identidades elegibles siguen requiriendo revisión.

En coincidencias aproximadas, rótulos genéricos compartidos como «The Animation»
no aportan similitud. Una ficha que añade `- Parte 2` o `- Arco 02 [014-027]`
puede acreditar la serie por una raíz exacta cuando el título completo no aporta
una identidad más específica. También se admiten `Nombre Part 2` (sin separador),
rangos con `~` y una raíz con subtítulo previo al sufijo (`Nombre: Subtítulo Part 2` →
`Nombre`).

Sin ningún candidato suficiente para el título (no por empate) y sin IA, un nombre
alternativo de la obra puede acreditar una coincidencia exacta con un único ID de
la biblioteca (`_identity_from_name`, detalle en
[temporadas y foro](seasons-and-forum.md)). Se prueban por orden:

1. El «Título original» del primer post del hilo del foro, sin sufijos de
   temporada, para fichas tituladas en español.
2. El nombre común de los vídeos del pack, cuando los archivos usan el título en
   romaji o inglés.

Las dos vías exigen las mismas garantías: coincidencia exacta y única, cifras
compatibles con el título de la ficha y sin marcadores de película u OVA.

Un entero positivo final separado (`1..999`) puede retirarse
si el prefijo coincide **exactamente** con la serie y no existe otro candidato
exacto al nombre completo. `The Quintessential Quintuplets 2` puede elegir esa serie,
pero `prepare_series(required_season=2)` exige que Sonarr tenga S02 tanto antes
como después de leer los episodios. No asigna `parsed_season`: comprobar que una
temporada existe no prueba qué episodios contiene el torrent. Si hay una secuela
exacta, descartarla no permite degradar después a la serie base; se conserva el
conjunto de referencia de esa ejecución. Los marcadores Movie/OVA/especiales no
se eliminan para aceptar una base que carezca de ellos en título/aliases.

Una traducción propuesta para un ID descartado no
se reutiliza al terminar sin elección. Son reglas conservadoras, no una garantía
general para todas las películas, secuelas o aliases traducidos.

Una búsqueda Torznab por serie puede esperar hasta 10 segundos por metadatos si
queda margen dentro del plazo HTTP. Después relee las decisiones disponibles
antes de publicar. Con identidad acreditada usa el nombre principal de Sonarr,
conservando fansub y técnica. Las fichas pendientes usan el nombre del tracker.
TVDB se añade al título y como
atributo; temporada conocida añade `S0X` suelto tras el nombre, independientemente. No infiere temporada
desde la consulta. `publication.py` comparte formato con WebUI, sin sobrescribir
snapshot ni campos de normalización/manuales. El título manual sigue editable en
su campo; la publicación de una identidad confirmada usa el nombre canónico.

Una biblioteca sin episodios puede deberse a sincronización pendiente o estreno
futuro, no necesariamente a una identificación errónea; se muestra no confirmado
y permite revisión/reintento. El umbral de título es una heurística, no prueba
semántica de temporada, película o contenido.

La [resolución de temporadas](seasons-and-forum.md) añade fallback de subtítulo
exacto sin elección suficiente, ámbitos de aliases y fase local posterior a identidad.
No introduce otra task ni modifica el prompt IA.

## Descubrimiento progresivo y procedencia

`discover_candidates(..., progressive=True)` compara prefijos **localmente**
para worker/laboratorio; el contexto Arr textual usa solo el título completo.
Ambos usan exclusivamente el índice de biblioteca para hipótesis automáticas.
`query_hypothesis(tvdb_id)` obtiene el ID de ese índice; si falta en una copia
cacheada refresca una vez para detectar altas nuevas antes del TTL. Lecturas y
misses concurrentes comparten descarga: máximo 16 callers y 15 s totales por consulta
por ID. Se revalidan credenciales antes de confirmar la caché.

Índice de hasta 5.000 DTOs, TTL 5 min y aislamiento por conexión, sin historial por
término ni cuerpos HTTP. Errores no se cachean como ausencias. Ranking fuera del
event loop mediante `database_call`; nombres/números se preparan una vez por
candidato. Hasta 64 variantes/500 caracteres: entradas más largas conservan completo
y 63 prefijos cortos. Presupuesto de catálogo 180 s y global por ficha 960 s.

No solicita episodios ni crea maestros durante descubrimiento. Confirmar sigue
siendo en vivo. El buscador general permanece para búsquedas manuales de metadatos
y `resolve`; no participa en esta identificación.

Cada candidato admite `query_recommended` (false por defecto) en su JSON, sin
nueva columna SQLite. Solo `seed_query_identity`, desde una consulta Sonarr con
ID o coincidencia exacta inequívoca, puede recomendar. El descubridor solo
conserva marcas recibidas explícitamente: la similitud no crea recomendaciones.
Interactiva no siembra.
Importar retira la marca y conserva la hipótesis. La IA recibe esta pista, no
una orden ni un permiso para saltar la confirmación.

## Normalización y propiedad manual

Una temporada explícita tracker no necesita identidad TVDB. Se conserva aun si
la identificación falla. Si existe maestro y contradice esa temporada, se marca
para revisión como antes; datos ambiguos no se presentan como conocidos.

`normalize_release` admite título de 500 caracteres y descripción de 50.000.
La limpieza conserva Unicode y numerales de secuela, elimina marcadores TVDB
incrustados y no es un sanitizador HTML. Las vistas deben escapar el texto.

Antes de identificar admite evidencia explícita: S02, T2, S02E03, Season2,
Temporada2, ordinales ingleses/españoles y descripciones declarativas. No usa
resolución, prosa incidental ni título generado por IA. Después de identificar,
`season_resolution.py` añade contraste con scopes, episodios y archivos, fallback
de única S01 compatible y especiales respaldados por catálogo. Contradicciones,
mezclas y packs parciales requieren revisión; no cambia is_batch ni inventa cobertura.

- -1: desconocida.
- 0: S00 explícita, especiales.
- Positivos hasta Int32: incluido un año usado como número de temporada por Sonarr.

La decisión final contrasta evidencia con numeración oficial/scene del maestro.
Sin equivalencia conserva -1 y solicita revisión. No identifica por cantidad entre
varias temporadas iguales. Un título válido puede normalizarse sin identificar serie.

El título canónico Sonarr prevalece al existir una identidad aceptada. Un título
limpio de IA no acredita identidad ni numeración; se admite como alternativa cuando
no introduce marcadores de episodio/temporada. La composición técnica existente
de Torznab continúa a cargo de su publicador.

Identidad manual y normalización manual son dominios independientes: una identidad
manual admite limpieza automática; un título/temporada manual no se sobrescribe.
El editor permite desvincular deliberadamente y volver al automático por dominio.

El editor también fija el rango de episodios de la temporada (`covered_episodes` en
`PUT /api/ui/cache/{guid}`): primer y último episodio, elegidos de los episodios de
Sonarr con su título. El servidor rechaza un rango invertido, episodios sin
temporada, episodios que esa temporada no tiene y valores que no sean números.
Guardar solo el título conserva el rango; enviar una temporada sin episodios lo
descarta, porque cada temporada enviada lleva su propio rango.
La liberación exige confirmación en WebUI y descarta su borrador local; el worker
procesa después. Vincular requiere maestro Sonarr acreditado, no solo un ID escrito.

## Contrato y proveedores IA

Respuesta cerrada:

```json
{"tvdb_id": null, "translated_title": "Nombre limpio"}
```

ID positivo incluido en los candidatos o null; nunca strings/bools/IDs inventados.
Sin candidatos solo null. Título de 1–500 caracteres, sin controles inválidos ni
surrogates. Rechaza campos adicionales, claves duplicadas, fences, JSON incompleto
y salida superior a 8.000 bytes. Cada respuesta vuelve a validarse localmente.

El prompt base es constante. La preferencia personalizada es dato separado, no
sustituye reglas; máximo 4.000 caracteres. Descripción enviada: 6.000 caracteres;
hasta 12 aliases por candidato. Configuración guardada y laboratorio comparten
adaptador y prompt efectivo; el laboratorio admite cambios temporales sin guardarlos.

| Proveedor | Petición | Protección |
| --- | --- | --- |
| Ollama | /api/chat, stream=false, esquema con enum de IDs | Temperatura 0, num_predict=300, keep_alive=5m. |
| OpenAI | Chat Completions, JSON object | Endpoint HTTPS fijo, validación local cerrada. |
| Gemini | generateContent, application/json | Endpoint HTTPS fijo, clave en cabecera. |

Ollama espera hasta 300 s en arranque frío (lectura 290 s), frente a 120 s caliente
(lectura 110 s), conexión 5 s. El estado caliente es O(1), por configuración, durante
240 s; un fallo/cancelación lo invalida. No descarga modelos ni reenvía automáticamente
una inferencia fallida. Un cambio de modelo/destino vuelve a frío.

Transporte raw limitado a 64 KiB, MIME JSON, sin compresión/redirecciones/proxy de
entorno. Se comprueban finalización y ausencia de truncado/refusal según proveedor.
Cliente y stream se cierran ante error/cancelación. Errores son códigos locales,
sin cuerpos remotos, URLs con secretos o credenciales en respuestas.

Para todos los proveedores (incluido Ollama), reserva local de RPM/TPM/RPD en
SQLite bajo BEGIN IMMEDIATE y ventanas UTC.
La hora se captura después de adquirir la transacción: capturarla antes permite
que un thread retrasado reinicie la ventana creada por otra reserva concurrente.
Cero desactiva ese límite. TPM es una estimación conservadora (bytes UTF-8 más
reserva de salida), no facturación exacta del proveedor. La reserva se conserva
aunque falle HTTP para no exceder límites por reintentos. Se atiende Retry-After
numérico; no se interpreta su variante fecha. Las cuotas locales de Ollama son
independientes de cualquier proveedor cloud y 0 permite desactivarlas.
Modelos/proveedores pueden imponer restricciones adicionales a las de esta app.

`quota_snapshot()` comparte normalización de ventanas/día con la reserva atómica;
`GET /api/ui/ai/model_limits` muestra consumo vigente y pausa local sin escribir
DB ni inferir. Los límites se editan siempre en Ajustes; renovar consumo no pisa
las cuotas que se están editando. [Detalles de configuración](../WebUI/settings.md#límites-de-ia).

## Worker, estados y concurrencia

Un runner compartido por proceso, más un adaptador IA compartido. Acciones manuales
usan supervisor de capacidad uno; catálogo conserva su supervisor acotado de catálogo.
Saturación devuelve busy; no se crean runners alternativos. No soporta coordinación
de varios procesos Uvicorn sobre la misma cola.

- process(None): hasta 50 pendientes de normalización/identidad o errores vencidos.
- process([]): cero trabajo.
- Selección explícita: máximo 500 GUIDs, deduplicados; no consume cola global.
  Reabre solo esos GUIDs y respeta manuales.
- ready: identidad aceptada.
- not_found: consulta válida sin coincidencia, terminal por revisión.
- blocked: ambigüedad, overflow o error no recuperable.
- transient_error: backoff de 30/60/120/240 s; quinto fallo bloquea.
  Cuota/Retry-After puede extender la espera, como máximo un día.

El lote de 50 no espera a llenarse: una sola ficha elegible empieza a procesarse.
Las búsquedas nativas guardan por ficha y despiertan al worker después del commit,
mientras el scraper continúa con la página/alias siguiente. Reaparecer desde caché
también puede aportar una primera recomendación nueva sin repetir el raspado;
ready/manual no se reabren por ese evento. La respuesta relee identidades al
terminar, pero no espera a que el worker resuelva todas las fichas.

Cada ficha tiene deadline global de 960 s. Cinco selecciones es un máximo, no una
obligación de agotar peticiones si un servicio no responde dentro del presupuesto.
Los lotes fallidos siguen dando paso al resto de la
cola. Al agotarla, espera un evento o el vencimiento más próximo; no sondea
permanentemente terminales. Sin Sonarr configurado normaliza offline y espera
configuración nueva. IA apagada permite el comparador determinista (80%).

La pausa es cooperativa entre fichas y no abandona una escritura iniciada.
Apagado cancela/draina worker, tareas de acciones manuales y catálogo. Una petición
HTTP desconectada no deja un job sin supervisión. Los threads SQLite iniciados se
drenan incluso ante cancelaciones repetidas.

## Guardas e invalidación

No hay sesiones SQLite abiertas durante HTTP. Commit con FKs y BEGIN IMMEDIATE
revalida existencia, revisión, entradas, configuración Sonarr/IA y acreditación de
todos los maestros. Borrados, edición manual, cambio de conexión y respuestas
obsoletas descartan el staging; fallo transaccional revierte toda la decisión.

Búsqueda, Torznab, edición y rehidratación invalidan una revisión si cambia su
entrada efectiva. Una fecha de raspado o telemetría nuevas no bastan. Descripción
manual vacía prevalece sobre la remota. No se modifica el snapshot para normalizar.

Cambios de configuración IA reabren fallos/no encontrados, no éxitos; cambios de
conexión Sonarr reabren identidades automáticas. Manuales conservan propiedad y
deben acreditar el maestro antes de publicarse. Guardado de configuración y
reactivación son dos transacciones: un fallo intermedio requiere repetir el guardado
con cambio efectivo o un reproceso explícito; no se presenta como transacción única.

## Compatibilidad de API y WebUI

- /api/ui/ai/force_specific ejecuta la selección y devuelve conteos reales.
- /api/ui/ai/test previsualiza sin escribir torrent, candidatos ni maestros.
  La lectura temporal puede contrastar episodios y reservar cuota para inferencia.
- /api/ui/ai/ping utiliza el mismo adaptador, cuota y política de arranque frío.
- /api/ui/ai/release_manual/{guid} libera identity y/o normalization.
- /api/ui/catalog/candidates devuelve candidatos temporales sin modificar el catálogo.
- Selector local y /torrent/{guid}/link_tvdb conservan nombre de ruta compatible,
  pero seleccionan/acreditan maestros Sonarr.
- El editor consulta candidatos y verifica IDs en
  `/api/ui/catalog/sonarr/preview/{tvdb_id}`. **Guardar cambios** materializa
  el maestro si es necesario y confirma su vínculo en el mismo commit.
- Caché, detalle, editor y Torznab proyectan datos neutrales sin copiar decisiones
  a columnas/tablas legacy. Una decisión explícitamente vacía no revive IDs viejos.
- Un reproceso voluntario de datos vigentes mantiene la publicación acreditada
  en curso. El resultado confirmado la sustituye. Cambios de entradas,
  desvinculación o invalidación de evidencia retiran la proyección afectada.
- Temporadas del DTO de serie se indexan por número real, no posición de array.
  La sinopsis original se muestra cuando falta traducción.
- Arte neutral resuelve Sonarr, tracker y logo bajo la política elegida. Un ID
  externo TVDB no activa un descargador directo de TVDB.

## Material especial y revisión de importación

La selección de candidatos puede completar plazas disponibles con un padre cuyo
nombre/alias sea prefijo exacto de un especial. La confirmación consulta episodios
S00 del mismo padre antes de acreditar; no relaja la separación de secuelas
numéricas. Varias coincidencias de padre siguen siendo ambiguas.

El checker de importación usa comparación determinista con Sonarr si IA está
desactivada. Si está habilitada se valida configuración y se mantiene su revisión
obligatoria, respetando cuotas y propiedad manual. Su vista previa
(`identity_store.preview_decision` con `guid`) resuelve con los archivos, el foro y
la fecha de la ficha, igual que el worker. Una ficha que no supera la revisión se
vuelve a raspar y, si es manual, se conserva solo si Sonarr la respalda
([portabilidad](../database/portability.md#importación-supervisada)).

## Pruebas

`test_identity_m5.py`, `test_identity_flow_m5.py`, `test_normalization_m5.py`,
`test_identity_runtime_m5.py`, `test_global_identity.py`, `test_progressive_identity.py` y
`test_identity_rediscovery.py`.

## Referencias primarias

- [Ollama chat](https://docs.ollama.com/api/chat).
- [Ollama structured outputs](https://docs.ollama.com/capabilities/structured-outputs).
- [OpenAI structured outputs y JSON mode](https://developers.openai.com/api/docs/guides/structured-outputs).
- [Gemini generateContent](https://ai.google.dev/api/generate-content).
- [HTTPX async y cierre de streams](https://www.python-httpx.org/async/).
- [Sincronización asyncio](https://docs.python.org/3/library/asyncio-sync.html).
- [SQLAlchemy UPDATE ORM](https://docs.sqlalchemy.org/en/20/orm/queryguide/dml.html#orm-update-and-delete-with-custom-where-criteria).
- Contratos y referencias Sonarr fijados en [cliente Sonarr](client.md).
