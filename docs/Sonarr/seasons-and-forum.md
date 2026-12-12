# Identidad corta, temporadas deterministas y relaciones del foro

## Responsabilidades

- `services/metadata/identity.py`: fallback local de raíz de subtítulo cuando no
  existe elección normal suficiente; no realiza consultas por palabra.
- `normalization.py`: evidencias explícitas del título y descripciones declarativas.
- `season_resolution.py`: contraste puro con temporadas, episodios, aliases y archivos.
- `identity_store.py`: cálculo y escritura transaccional después de confirmar identidad.
- `normalization_store.py`: mismo cálculo para fichas ya identificadas y normalización
  pendiente; huella incluye archivos y vínculo para descartar snapshots obsoletos.
- `catalog_store.py`: conserva ámbitos de aliases y reabre normalización automática
  solo si cambia el contenido de episodios/scopes, no por renovar una fecha.
- `core/app/indexers/forum.py`: observaciones acotadas del primer post, sin navegación.
- `forum_resolution.py`: equivalencias locales, contraste de cobertura y procedencia.
- `forum_discovery.py`: exploración supervisada y acotada de Otros Fansubs.
- `metadata_wait.py`: señal de commits/prioridad y espera HTTP dentro del deadline.

## Fallback de nombre

El ranking global mantiene sus umbrales y vetos. Si no encuentra evidencia suficiente
permite una raíz exacta antes de `:` seguido de espacio o guion espaciado, con al menos
cinco letras significativas. Un título largo como `Campione!: Matsurowanu…` puede
coincidir con `Campione!`. No se recortan prefijos arbitrarios ni números de secuelas.
Marcadores de película/especial/OVA y referencias exactas descartadas impiden degradar
una obra distinta. Dos IDs con raíz exacta siguen siendo ambiguos.

Los sufijos de cobertura se reconocen con separador (`- Parte 2`, `: Arco 02
[014-027]`) o, solo para `Part`/`Parte`/`Cour`, sin él (`86 Eighty-Six Part 2`).
Los rangos admiten `-` y `~` (`Black Clover - Arco 01 [001~013]`). Tras quitar el
sufijo, la raíz aún puede degradarse por su subtítulo: `Dr. Stone: Science Future
Part 2` → `Dr. Stone`. El sufijo nunca atribuye temporada.

### Título común de los vídeos

Si el título de la ficha no tiene ningún candidato suficiente (no por empate), el
runner prueba el nombre común de sus vídeos (`file_identity_title`): se quitan grupo
inicial, decoraciones y puntos de nombres tipo scene, y se toma lo anterior al
marcador de episodio (`SxxEyy`, `NxNN`, ` - 01`, número final). Exige al menos dos
vídeos, todos con marcador y el mismo nombre normalizado, sin película/OVA/especial
en el nombre ni en la ficha. Solo acredita una coincidencia **exacta** con nombre o
alias de un único ID de la biblioteca, con cifras compatibles y confirmación Sonarr
como el camino principal. Caso del barrido: `2.5 Seducción Dimensional` con vídeos
`2.5 Jigen no Ririsa - 01` o `2.5.Dimensional.Seduction.S01E01`. La lista de
archivos forma parte de la huella del snapshot de identidad.

Descubrimiento incluye esa hipótesis aunque existan alternativas débiles; elección
solo utiliza el fallback sin una elección normal suficiente. La coincidencia debe
confirmarse en biblioteca Sonarr y con episodios como cualquier otro candidato.
Es una heurística, no prueba semántica de equivalencia entre todos los subtítulos.

## Fase de temporada

La fase de temporada es local. El runner confirma la serie y después
resuelve temporada con datos locales dentro de la transacción de decisión. También
puede ejecutar solo normalización pendiente de una identidad existente.

Entradas utilizadas:

- Título: `S02`, `T2`, `Season2`, `Temporada 02`, `2nd Season`, ordinales españoles.
- Descripción: etiquetas completas o introducciones como `Segunda temporada de…`
  y `Continuación de la segunda temporada…`. Una mención narrativa a otra temporada
  no acredita la ficha; el5de `Segunda temporada 5-toubun…` pertenece al nombre.
- Aliases completos con ámbito Sonarr, preservando símbolos como `∬` y `∽`.
- Vídeos por extensión; marcadores S/E y T; numeración relativa, absoluta o scene
  cuando es legible en todos los nombres. Nunca se mezclan sistemas para forzar match.
- Temporadas y episodios acreditados del mismo maestro.

La numeración scene se convierte solo cuando los episodios ofrecen un destino
único; sin mapping puede usarse el número oficial existente. Si no hay equivalencia,
no se crea una temporada nueva. La mera cantidad de archivos no elige entre varias
temporadas. Una única temporada normal S01 permite fallback con vídeos y recuento/
numeración compatibles, sin evidencia contraria. Un catálogo sin episodios suficientes
no habilita ese fallback.

OP/ED/NCOP/NCED/trailers reconocibles se separan. Los bloques de checksum
hexadecimales de7–8caracteres se excluyen del análisis
semántico y los tokens usan límites alfanuméricos. Un episodio SxxExx positivo o
un título de episodio numerado «12 - Ending» no se elimina por esa palabra.
Con temporada positiva, ese marcador SxxExx/NxNN también prevalece ante palabras
como «especial» en el título del episodio (`S03E14 – Hagan ataques especiales`).
Los nombres originales se conservan sin cambios. No se aplica tolerancia ciega de
dos/cuatro vídeos: pueden ser OVA o capítulos alternativos. Rangos, contradicciones,
duplicados numerados, archivos sobrantes y packs parciales quedan
`parsed_season=-1`, `normalization_status=blocked` cuando requieren revisión.

**Modelo híbrido de especiales (0.7.0).** Un pack cuyos vídeos regulares cubren
exactamente una temporada normal (misma cantidad y numeración compatible) y cuyo
resto son especiales marcados (OVA/OAD/especial/película/β) acredita esa temporada
con motivo `temporada_con_especiales`; los especiales no cuentan para la cobertura.
Un único vídeo `00` en un pack `00–12`/`00–25` se trata igual: no implica S00 ni
otra serie (High School DxD Hero sigue siendo la temporada 4). Si los regulares no
cubren la temporada, hay dos `00` o el título de la ficha ya anuncia un especial,
sigue siendo `conflicto_o_contenido_mixto`. Publicar qué episodios S00 incluye el
pack queda para la fase de renombrado.

**Fecha de publicación.** Sin alias, declaración, foro ni numeración concluyente,
si al publicarse la ficha solo había emitida una temporada normal (fecha de la ficha
frente a `air_date` de Sonarr, margen de un día) y los vídeos la cubren completa y
compatible, se acredita con `unica_temporada_emitida_al_publicar` (barrido: 100
Girlfriends 2023 antes de S2 2025). Sin fecha de ficha o de algún episodio no se
descarta ninguna temporada.

**Año de la obra.** Con la misma ausencia de evidencia, si el año de producción del
primer post del foro (`work_year`) coincide con el estreno de una sola temporada
normal de Sonarr y los vídeos la cubren completa y compatible, se acredita con
`temporada_por_ano_de_obra` (Date A Live 2013 → S1; Visitor Arc 2020 → S2; Kimetsu
no Yaiba Aldea de los Herreros 2023 → S4). Dos temporadas estrenadas ese año o
cobertura parcial se abstienen. La huella de normalización incluye fecha de
publicación y metadatos del foro para recalcular si cambian.
Ausencia de evidencia suficiente conserva-1 y termina sin sondeo repetitivo.
S00 requiere contenido especial respaldado por catálogo o marcador explícito.

La cobertura parcial/mixta no tiene representación publicable en esta entrega.
Por ejemplo, GATE «2nd Season» no se publica como S02 si Sonarr solo tiene S01/24;
ReZero S02 Part2 no se anuncia como pack completo de25episodios teniendo12vídeos.
La identidad de serie puede estar ready aunque la temporada necesite revisión.

Si falta el marcador de temporada y todos los vídeos tienen un número único,
el worker compara la secuencia con los episodios completos de Sonarr. Puede
confirmar una temporada cuando esa es la única numeración compatible y se
cubren todos sus episodios. Si los mismos números también encajan en parte
de otra temporada, se deja pendiente. Los rótulos de arco o parte acreditan
la serie por su raíz exacta y la cobertura se comprueba por separado.

### Partes de temporada

Sonarr marca en cada episodio el final de un bloque emitido (`finaleType`:
`midseason`, `season` o `series`), que se guarda como `Episode.finale_type`. Cada
marca cierra un bloque, así que una temporada de dos cours tiene dos bloques. Un pack
parcial se acredita como **parte de temporada** solo si sus vídeos forman
exactamente uno de esos bloques, por numeración relativa o absoluta:

- Con temporada declarada (título, archivos, alias o foro), el motivo es
  `parte_de_temporada`. Si el título dice «Part/Parte/Cour N», solo vale el bloque N,
  y una numeración que reinicia en 1 dentro de la parte se traduce a ese bloque.
- Sin temporada declarada, `parte_por_bloque_unico` exige que el título, sin el
  sufijo de parte, sea el nombre exacto de la serie o uno de sus alias, y que el
  bloque sea el único posible. Un subtítulo propio (montaje, película, spin-off) o
  unos números que forman otra temporada completa se abstienen.
- Una temporada sin marcas intermedias no tiene partes: un pack parcial sigue
  pendiente (`pack_parcial_o_sobrantes`).
- Si el fansub declara una temporada N que Sonarr no tiene (dos cours emitidos bajo
  S01), `temporada_del_fansub_como_parte` la acepta como el bloque N de una única
  temporada cuando los vídeos coinciden exactamente con ese bloque (numeración
  relativa, absoluta o reiniciada). Exige N ≥ 2, un único candidato y, si el título
  declara también una parte, que sea la misma N.

La ficha guarda la temporada y el rango cubierto (`covered_episode_start/end`).
Torznab la publica como rango multiepisodio `Nombre S01E13-E25 [tvdb-N]`, con la E
repetida (`S01E13-25` lo lee Sonarr como episodio 13 y absoluto 25), anuncia esos
episodios en los atributos y la búsqueda compara el episodio pedido con el rango.
Nunca se publica una parte como pack `S01`, que Sonarr tomaría como temporada
completa. Dos partes complementarias no se solapan, así que Sonarr puede aceptar las
dos. Cambiar la temporada a mano descarta el rango automático.

Decisiones manuales, hash, bytes originales, snapshot y datos qBittorrent se conservan.
Los logs por GUID incluyen temporada calculada, motivo, vídeos, extras y revisión;
el evento de estado persistido del runner acredita el resultado del commit.

## Activación y actualización

Las nuevas identificaciones ejecutan la fase inmediatamente. Cambios reales de
episodios/scopes reabren solo normalización automática y despiertan el worker tras
commit. Una rehidratación explícita recalcula normalización aunque el contenido no
haya cambiado, permitiendo aplicar reglas nuevas sin reidentificar identidades ready.
Un cache hit de búsqueda no vuelve a raspar ni reabre trabajo por sí mismo.

Las fichas bloqueadas por identificación anterior necesitan reproceso explícito o
nueva recomendación elegible, conforme al contrato de terminales. Reiniciar no
resetea automáticamente decisiones ni vuelve a procesar toda la biblioteca.

`series_season_alias` es una tabla auxiliar con FK al maestro, posición0–199, título
y ámbitos oficial/scene opcionales. No se añaden columnas ni se alteran las tablas
existentes. El arranque registra/crea la tabla ausente mediante la inicialización
habitual. Esto no convierte bases históricas incompatibles con el esquema actual en compatibles:
no existe ALTER, checker ni migrador. Reiniciar la aplicación antes de usar esta revisión.

Exportación nativa incluye `series[].season_aliases`; archivos anteriores sin ese
campo siguen admitidos. Importar restaura scopes de maestros nuevos como datos
importados, sin acreditar identidad; los maestros existentes y sus scopes se conservan.
Un lector anterior estricto puede rechazar el nuevo campo opcional del formato v1.

## Foro

El scraper solo acepta el hilo de una fila/enlace rotulado de descarga directa,
con host/path y `tid` numérico validados. Nunca toma el primer `showthread.php`
general: puede ser ayuda para abrir puertos. Una ausencia observada limpia una
URL legacy incorrecta al rehidratar. El primer post debe incluir el ID de torrent
solicitado para prestar portada o relaciones; replies y páginas de ayuda se excluyen.

El mismo GET de portada aporta `tracker_metadata_json.forum`:

- Versión, verificación de correspondencia, URL y título de hilo.
- IDs de torrents del primer post (un hilo puede contener serie y audios externos).
- Año de producción y cantidad de episodios si los campos estructurados están
  presentes (`span.produccion`, `span.episodios` o etiquetas exactas).
- Relaciones con tipo, título, `thread_id` y URL canónica: secuela, precuela, otros
  fansubs, historia paralela, capítulo/versión/entorno alternativo y relacionado.

Hasta100aristas/20torrents por observación, texto acotado y URLs HTTPS allowlisted;
login, mismatch y payload excesivo no se interpretan como correspondencia válida.
Fallos de transporte no borran silenciosamente observaciones previas válidas.
Los datos se incluyen en export/import por el snapshot JSON existente.

### Equivalencias y cobertura

Una ficha con identidad Sonarr/episodios acreditados y temporada confirmada es un
ancla. El mismo hilo u Otros Fansubs permiten vincular otra ficha aunque su nombre
esté traducido. Ambos primeros posts deben incluir sus IDs; se contrasta el archivo
propio con el catálogo, no se copian metadatos técnicos. Identidades confirmadas
distintas, contradicciones, manuales, audios sin vídeo y packs parciales/mixtos no
se sobrescriben mediante una equivalencia. Anclas incompatibles dejan revisión.
Una relación unidireccional puede validarse al explorar desde el ancla.

La ausencia de precuela no demuestra S01. El caso de primera temporada con secuela
requiere conjuntamente año de producción igual al estreno Sonarr, cantidad de
episodios, secuela con alias scoped inequívoco de Sonarr haciaS02, archivos completos
y ausencia de contradicciones/Part/Cour. No se usa fecha de subida. No hay regla
general de sumar/restar temporadas: secuelas pueden ser películas u otras series.

`torrent_forum_evidence` conserva GUID destino/ancla, serie, temporada, causa y
huellas de entradas/decisiones/catálogo, fuera del snapshot remoto. Las cadenas
tienen validación recursiva hasta16y rechazo de ciclos. Editar/borrar el ancla o
cambiar catálogo impide publicarla inmediatamente; el worker reabre solo trabajo
automático derivado tras señal. Borrado del ancla conserva marcador inválido vía
SET NULL; borrar destino elimina su evidencia. Actualizar únicamente frescura/swarm
no invalida las entradas. Son tablas auxiliares nuevas, sin ALTER/migrador.

Añadir una recomendación de búsqueda puede cambiar la revisión de hipótesis,
pero no invalida por sí mismo el contenido ni la decisión del ancla. La espera
considera también evidencias derivadas inválidas, evitando publicar el hueco
transitorio mientras el worker las revalida.

Exportación conserva las observaciones, no la acreditación derivada local. Importar
mantiene aristas/año/cantidad, pero pone `forum.verified=false` hasta rehydrate; una
copia importada nunca prueba que se haya visitado ese hilo desde esta instancia.

### Descubrimiento de otros fansubs

El lifespan posee un consumidor y cola16con semillas deduplicadas. Cada grupo recorre
solo Otros Fansubs, hasta16hilos/64GUIDs/90s, con visitados y cache local primero.
No recorre secuelas/precuelas como una franquicia. Nuevos IDs pasan el pipeline
normal details/filelist/foro, exclusión por GUID, pertenencia al hilo, tamaño válido,
commit progresivo y wake. Fichas existentes no se raspan ni renuevan su fecha.
Hasta32observaciones por grupo evitan duplicar GET de hilo audio/vídeo. Todos los
GET comparten pacing0,75s. Hilos no verificables tienen cooldown5min en LRU128;
403no implica automáticamente contraseña errónea ni asignación por suposición.

Saturación/plazo conserva altas confirmadas y registra parcial; no hay reanudación
durable tras reiniciar. Apagado cancela/draina consumidor, SQL y cliente. Una ficha
ya derivada y acreditada del mismo TVDB puede incorporarse a la respuesta Torznab
por ID aunque el tracker no la encuentre por su título traducido; se mantienen
trackers activos y filtros de temporada/episodio. Texto interactivo/RSS no se amplían.

### Contrato efectivo y espera

XML, filtro y WebUI usan la decisión efectiva. Una temporada rechazada o desconocida
ya evaluada no reaparece desde el título original. Solo el snapshot sin evaluar o
legacy conserva fallback textual; una temporada automática positiva y una manual
prevalecen. El estado desconocido no supone reintentos indefinidos.

Torznab por serie puede esperar hasta10s al worker dentro del plazo90s, reservando5s
para releer/publicar. No hay polling: señal rotatoria por runner tras commits,
máximo8intereses/500GUIDs cada uno; cola automática revisada entre fichas alterna
prioridad y trabajo ordinario sin resets/manuales/backoff saltados. Terminales,
pausa o falta de configuración no justifican esperar; desconexión retira interés,
no cancela productores/workers. RSS/registro conserva primer resultado+1s/max25s.
SQL iniciado se drena: los plazos no son una garantía de corte duro de un thread.
Logs finales correlacionan respuesta/GUID/TVDB/temporada/fuente, sin claves ni XML.

## Verificación y fuentes

`tests/test_season_resolution.py` cubre raíces/ambigüedad/vetos, ordinales y falsas
cifras, single-season, archivos/extras/mezclas/parciales, scopes, propiedad manual,
invalidaciones, rehidratación, export/import, primer post y un solo GET del foro.
La suite ejecuta ejemplos sintéticos con SQLite temporal, sockets bloqueados y
`ResourceWarning` como error.

`tests/test_forum_refinement.py` añade corpusCRC, contrato efectivo XML/filtro,
vacío autenticado, campos estructurados, equivalencia/traducción, invalidación/FKs,
fechas/scopes, protecciones audio/part/manual, importación, descubrimiento/dedupe,
prioridad, espera/cancelación y cooldown/cierre.

Contratos consultados: [API Sonarr](https://sonarr.tv/docs/api/),
[AlternateTitleResource](https://github.com/Sonarr/Sonarr/blob/develop/src/Sonarr.Api.V3/Series/AlternateTitleResource.cs)
y [EpisodeResource](https://github.com/Sonarr/Sonarr/blob/develop/src/Sonarr.Api.V3/Episodes/EpisodeResource.cs).
Coordinación: [asyncio.Event](https://docs.python.org/3/library/asyncio-sync.html#event)
y [sesiones SQLAlchemy](https://docs.sqlalchemy.org/en/20/orm/session_basics.html).

Evidencia y comandos reproducibles: [verificación](../testing/history/verification-forum-resolution.md).

## Cierre 0.6.0: audio y especiales

`audio_only` distingue una lista observada de audio/auxiliares de un listado
desconocido. Audio conocido no se publica como vídeo ni acredita cobertura de
una temporada de otro fansub. Se conserva su identidad y metadatos descriptivos.
Archivos comprimidos o listas incompletas no se clasifican automáticamente como audio.

`specials.py` contrasta subtítulos de película/especial con episodios S00 del mismo
padre Sonarr. Un padre adicional es solo hipótesis hasta ese contraste. Se exige
coincidencia de franquicia y evidencia del título del episodio; un sufijo numérico
aislado no convierte Steins;Gate0 en especial de Steins;Gate.

S01 por fecha/recuento/secuela scoped admite precuela narrativa cuando un hilo ya
observado acredita un especial S00 del mismo padre. No basta la ausencia de precuela
ni un recuento coincidente. Las variantes Season2/2ndSeason y Re:Zero/ReZero se
normalizan solo con ámbito de temporada equivalente. Cambiar o borrar el hilo de
precuela invalida inmediatamente esa procedencia derivada al presentar la ficha.

`test_beta_polish.py` cubre estos casos y preserva los vetos de partes/mixtos.

## Audio externo con temporada informativa (0.7.0)

Una ficha `audio_only` resuelve su temporada con las mismas reglas que el vídeo, leyendo
sus pistas como si fueran episodios: se quita el sufijo de idioma (`.es-419`, `.lat`), se
conserva una pista por número de episodio aunque haya varios idiomas y se descartan los
auxiliares. El motivo lleva el prefijo `audio_` y el recuento de vídeos es 0.

Esa temporada es **solo informativa**: Torznab sigue sin publicar audio externo. La WebUI
muestra la insignia «Audio externo» en las tarjetas de serie y de caché y en la ficha, cuya
temporada se marca «informativa» y cuyo título Torznab se rotula «no se publica».

## Especiales S00 con episodio (0.7.0)

Sonarr lee un `S00` suelto como **todos** los especiales de la serie, así que un
especial solo se publica si se acredita su episodio concreto (`especial_con_episodio`,
rango `covered_episode_start = end`). El worker determinista lo hace únicamente con
coincidencias seguras de un especial de un solo vídeo:

- El archivo trae `S00Exx` y ese episodio existe en el catálogo S00.
- La parte distintiva del título de un único episodio S00 de Sonarr aparece, con
  límites de palabra, en el título de la ficha o en el nombre del vídeo. De ese título
  se quitan el nombre de la serie o un alias y las palabras genéricas iniciales
  (película, OVA, especial, artículos), y lo que queda debe tener al menos dos palabras
  y ocho caracteres. Si coinciden varios, vale el más específico (el que contiene a los
  demás).

Si las dos vías discrepan, si hay varios candidatos o el pack tiene varios vídeos, la
ficha queda en S00 **sin episodio**. Se conserva en caché y en la WebUI (estantería de
especiales) pero Torznab no la publica; la IA o una edición manual pueden completar el
episodio más adelante. Numeraciones propias del fansub («OVA 2») no se traducen al
número de Sonarr porque no son equivalentes.
