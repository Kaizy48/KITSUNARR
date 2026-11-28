# Aliases, paginación completa y prefiltro uniforme

> Registro histórico de verificación. Sus resultados y límites corresponden a la
> etapa descrita; el contrato vigente se consulta en el [índice técnico](../../README.md).

## Funcionamiento

`search_names` conserva consulta, título principal y todos los aliases válidos
disponibles de la serie elegida en Sonarr. Deduplica caja, Unicode y espacios;
preserva puntuación distinta porque el buscador tracker puede interpretarla de
forma diferente. No toma nombres de otros candidatos ni inventa traducciones.
Los contratos remotos mantienen sus validaciones de estructura/longitud.

`search_context_indexer` consulta esos nombres secuencialmente, bajo el presupuesto
del trabajo supervisado. No construye consultas de episodios/temporadas. Cada alias
recorre todas sus páginas hasta acabar el paginador o agotar el plazo operativo;
las páginas con todos sus resultados descartados también continúan. RSS sin
texto mantiene una sola página. Un alias fallido marca parcial y permite probar
los siguientes; almacenamiento fallido o cancelación no generan más consultas.

El prefiltro usa el mismo comparador para consulta y todos los aliases: contenido
normalizado 100%, o cobertura aproximada 70%. Omite aliases vacíos/inválidos y toma
la mejor puntuación. Conserva números, límites de palabra, repeticiones y guardas
contra ruido. Un sufijo que omite al menos tres letras iniciales de una palabra
compuesta no acredita esa palabra (`RentAGirlfriend`/`Girlfriend`). No identifica
TVDB ni temporadas. Se aplica antes de SQL/details y no introduce esperas de red.

Se retiran los recortes de 20 páginas/1000 fichas en scraper, dispatcher, productores y
supervisor. `max_results=None` indica ausencia de máximo numérico; el parámetro
sigue disponible para callers directos que soliciten un máximo explícito.
Torznab pagina la respuesta hasta 100 filas, sin limitar con ello el recorrido.

Después del callback de guardado, las capas progresivas conservan referencias
GUID en vez de payloads completos. Los descartes no engordan la deduplicación del
scraper. Sigue habiendo RAM proporcional a IDs únicos, con vida limitada por los
15 min de trabajo, registros acotados y ventanas de 120 s. La WebUI conserva respuesta
de lista; no se añade cola persistida ni otro esquema de base de datos.

Pacing sin cambios: un GET de páginas activo y 0,75 s después de terminar. Esto
incluye aliases, browse, details, AJAX y foro; no se retrasa el filtro. Los90s
de espera Torznab siguen independientes del plazo de trabajo de 15 min.

## Pruebas aisladas

`tests/test_complete_search.py` añade 12 casos, con SQLite temporal, productores
controlados y HTTPX MockTransport:

- Selección completa de 80 aliases, dedupe y variantes de puntuación conservadas.
- Mismo resultado aproximado en consulta principal y alias situado después del 50.
- Agotamiento de 67 nombres, incluidos los primeros sin resultados y el último útil.
- Errores por alias, fallo total, cancelación y almacenamiento fallido.
- Interactiva literal sin expandir aliases ni recibir hipótesis de otra consulta.
- 25 páginas/1205 fichas con scraper y caché SQL reales, sin duplicar entregas.
- Páginas de ruido que no llegan a caché/details ni interrumpen el paginador.
- RSS de una página y enlaces de paginación propios/ajenos/inválidos.
- Alias con errata aceptado antes de SQL, aunque se sitúe tras 60 otros nombres.
- Ambos endpoints/supervisor superan 1000 IDs; Torznab responde al offset 1200 y
  WebUI reconstruye 1205 DTOs de SQL.

Las pruebas de pacing existentes comprueban serialización y 0,75 s con reloj virtual;
las pruebas masivas evitan esperas reales. Suite global **602/602 correcta**,
red bloqueada y `ResourceWarning` como error. No equivalen a carga prolongada.
AST de 129 archivos Python válido y `git diff --check` limpio.

## Contraste real de listados

Sonarr 4.0.20.3014, biblioteca de 8 series. Se obtuvieron nombres de biblioteca para
TVDB 355966 y se agotaron sus nueve nombres distintos. Solo GET de Sonarr y
`browse.php` autenticado real, manteniendo el pacing nativo:

| Nombre consultado, por orden | Páginas | Apariciones en listado | Nuevos GUIDs entregados |
| --- | ---: | ---: | ---: |
| 1 | 1 | 7 | 7 |
| 2 | 1 | 5 | 2 |
| 3 | 1 | 7 | 2 |
| 4 | 1 | 5 | 0 |
| 5 | 1 | 5 | 0 |
| 6 | 1 | 6 | 0 |
| 7 | 1 | 5 | 0 |
| 8 | 1 | 7 | 0 |
| 9 | 1 | 10 | 0 |
| Total | 9 | 57 | 11 |

57 son apariciones, no GUIDs únicos; las repeticiones entre aliases se deduplican.
Se conservaron 11 GUIDs tras prefiltro/dedupe, con `partial=false`. Este contraste
omite deliberadamente details/SQL por ficha: no descargó fichas, imágenes ni
torrents y no ejecutó IA, qBittorrent, altas o búsquedas comandadas en Sonarr.
La persistencia y los volúmenes superiores se verifican en las pruebas aisladas.
Configuración leída en modo solo lectura, secretos solo en RAM, entorno temporal
y hash de la base de datos original conservado.

## Límites y referencias

El recorrido no es ilimitado en tiempo: plazo operativo de 15 min, cortes por errores
y pausas del tracker siguen vigentes; los cortes se comunican como parciales.
La evolución posterior del origen de candidatos, comparación global y publicación
canónica está documentada en [flujo completo](../../search/pipeline.md).

- [Flujo de búsqueda y contratos](../../search/torznab.md).
- [SequenceMatcher, Python 3.12](https://docs.python.org/3.12/library/difflib.html#difflib.SequenceMatcher).
- [BeautifulSoup: búsqueda de enlaces](https://www.crummy.com/software/BeautifulSoup/bs4/doc/#find-all).
