# Identificación desde biblioteca y comparación global

> Registro histórico de verificación. Sus resultados y límites corresponden a la
> etapa descrita; el contrato vigente se consulta en el [índice técnico](../../README.md).

## Fuente y candidatos

La identificación automática usa exclusivamente series instaladas en Sonarr.
`SonarrCatalog._library_hypotheses` comparte un índice ligero de hasta 5.000
series/nombres/aliases, TTL cinco minutos y aislamiento por huella de conexión.
No escribe maestros ni solicita episodios mientras descubre hipótesis. Errores
HTTP/configuración/protocolo no se convierten en biblioteca vacía.

Lecturas concurrentes comparten GET con cola máxima 16. `query_hypothesis` tiene
plazo total 15 s; si falta un ID en una copia cacheada refresca una vez para ver
altas recientes. La generación del índice evita refrescar por cada consumidor
concurrente del mismo miss. No se conserva historial por término ni se llama
`series/lookup` para descubrir o recomendar identidades automáticas.

El worker carga recomendaciones y exclusiones vigentes de `torrent_candidate_pool`.
Contra la biblioteca evalúa título/prefijos localmente y reúne:

- Todos los recomendados que siguen presentes y elegibles.
- Hasta cinco adicionales distintos, fuera de recomendaciones/rechazos,
  ordenados globalmente por evidencia plausible, con umbral textual 0,5.

Ese umbral solo reúne hipótesis: no asigna TVDB. La similitud tampoco crea una
recomendación. Renovar adicionales retira extras anteriores no recomendados ni
rechazados; conserva recomendaciones e historial de exclusiones. El contrato
de 100 DTOs por ficha sigue siendo un límite de seguridad: desborde requiere revisión,
sin descartar recomendaciones silenciosamente. No cambia esquema ni formato portable.

## Decisión global y confirmación

Sin IA se evalúan todos los candidatos y todas las variantes antes de decidir.
Cada TVDB conserva su mejor evidencia; aliases del mismo ID no crean empates.
Requisitos independientes:

- Similitud textual de al menos 80%.
- Prefijos con al menos 50% del nombre original y palabras significativas;
  entre 50–70% necesitan exacto y dos palabras útiles.
- Puntuación global = similitud × fracción del título conservada.
- Empate entre TVDB distintos queda sin elección, aunque uno sea recomendado.
- Números propios, secuelas 0, Movie/OVA/especiales y exactos descartados mantienen
  sus vetos. Entero final positivo solo permite una base exacta si no existe otra
  serie exacta al título completo y exige contrastar esa temporada en Sonarr.

`rank_variants` prepara nombres/números una vez por candidato. Ranking se ejecuta
fuera del event loop mediante `database_call`; el lock/presupuesto del catálogo
siguen delimitando recursos. Una prueba sintética con 5.000 candidatos y cuatro
variantes terminó en 0,239 s en el entorno de verificación; no garantiza ese tiempo
para otras bibliotecas, tamaños de aliases o equipos.

Con IA se mantiene elección cerrada sobre ese mismo conjunto, null terminal y
validación posterior. No se modifica el prompt maestro ni se prueba precisión
de un modelo remoto en esta entrega.

El elegido necesita confirmación en vivo: biblioteca, temporadas y episodios no
vacíos, identidad comprobada antes/después. Solo entonces se crean metadatos y
se vincula el torrent bajo guardas de revisión, conexión y propiedad manual.
Si falta contenido se excluye el ID y se vuelve a elegir entre restantes, una
vez por candidato: el máximo es cinco adicionales más recomendados, no cinco
totales. Transporte conserva su propio límite de cinco fallos con backoff.
Sin elección suficiente no se repite idéntica evidencia.

## Verificación aislada

Suite completa **615/615 correcta**, 13 casos nuevos en `test_global_identity.py`.
SQLite/secretos temporales, sockets bloqueados y `ResourceWarning` como error.
Las regresiones existentes ahora simulan biblioteca en las rutas automáticas;
los tests de lookup manual permanecen para sus propios contratos.
AST de 130 archivos Python válido y `git diff --check` limpio.

Casos nuevos:

- Un primer match suficiente pierde frente a evidencia global superior.
- Un exacto corto no vence a un título completo más significativo.
- Aliases de un ID no empatan; IDs distintos con igual evidencia sí.
- Steins;Gate/base/0, Quintuplets 2 y protección de película.
- Dos recomendados más cinco adicionales; no se sustituyen por los adicionales.
- ID ausente de biblioteca, alta posterior y ausencia de fallback lookup.
- Biblioteca vacía y recomendaciones obsoletas no fuerzan vínculo.
- Éxito en séptima selección tras seis rechazos, con episodios y SQL reales.
- GET compartido, cola 16, rechazo 17 y limpieza de contador/lock.
- Conexión cambiada durante GET y origen incorrecto rechazados.
- Caída recuperable no cacheada como ausencia.
- Renovación de extras conservando recomendaciones/rechazos.
- Misses concurrentes con un solo refresco.

## Contraste con Sonarr real

Sonarr 4.0.20.3014, biblioteca de ocho series. GET reales, sin mocks de candidatos,
sin consultas al tracker, IA, qBittorrent, altas, grabs ni modificaciones remotas.
Todo el estado de KITSUNARR se escribió en SQLite temporal.

| Título probado | TVDB esperado y confirmado |
| --- | ---: |
| The Quintessential Quintuplets 2 | 355966 |
| Go-Toubun no Hanayome | 355966 |
| Gate: Jieitai Kanochi nite, Kaku Tatakaeri | 295222 |
| Wistoria | 445829 |
| Steins;Gate | 244061 |

Las cinco fichas terminaron `ready`; la primera incluía GATE como recomendación
incorrecta y aun así eligió Quintuplets. Una descarga del índice por el catálogo,
cero lookups y cinco consultas de episodios. Steins;Gate0 no estaba en esa muestra
real; su separación se verifica con fixtures.

Integridad SQLite `ok`, cero errores de FK y hash de DB original conservado.
Las credenciales se leyeron en modo solo lectura y no figuran en este documento.

## Límites y referencias

Los umbrales son heurísticos. Series no instaladas no se identifican hasta añadirlas
y aportar evidencia nueva o reproceso; una identidad ready/manual no se vuelve a
asignar por recibir otra consulta. El buscador general sigue en la búsqueda manual
de metadatos y `resolve`. La publicación canónica posterior se documenta en
[flujo completo de búsqueda e identidad](../../search/pipeline.md).

- [Identificación y contratos M5](../../Sonarr/identification.md).
- [Sonarr API v3](https://sonarr.tv/docs/api/).
- [SeriesController: biblioteca y aliases](https://github.com/Sonarr/Sonarr/blob/develop/src/Sonarr.Api.V3/Series/SeriesController.cs).
- [SequenceMatcher](https://docs.python.org/3.12/library/difflib.html#difflib.SequenceMatcher).
