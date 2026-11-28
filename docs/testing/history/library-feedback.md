# Biblioteca torrent y comprobaciones de conexión

> Registro histórico de verificación. Sus resultados y límites corresponden a la
> etapa descrita; el contrato vigente se consulta en el [índice técnico](../../README.md).

## Componentes y límites

- `services/connection_checks.py`: ronda secuencial supervisada cada8h;
  `HealthState.connection_checks` mantiene cuatro resultados y último éxito.
  No se realizan sondas al abrir notificaciones. Sin persistencia del historial.
  «Actualizar estado» solicita una ronda mediante POST `/api/ui/system/health/check`.
  La tarea de lifespan la ejecuta sin solaparse con la periódica; GET devuelve
  `checks_running` y la UI muestra avance. Se omiten IA desactivada y servicios
  no configurados. qBittorrent solo prueba conexión; no añade torrents.
- `services/catalog_import.py`: un job de importación con fases restauración,
  rehydrate y checker. Contrato, datos portables, conflictos y límites en
  [catálogo portable](../../database/portability.md). No modifica el esquema de SQLite.
- `templates/components/torrent_filters.html` y `static/js/core/torrent_filters.js`:
  formulario compartido con búsqueda y dropdowns por categorías. OR dentro de una
  categoría, AND entre categorías; nunca combina datos de torrents distintos.
  Audio/subtítulos separados, S00/desconocida, limpieza y contador de filtros.
  Se utiliza también en búsqueda tracker; filtrar resultados locales no vuelve
  a consultar la red. El prefiltro remoto se describe en [búsqueda](../../search/torznab.md).
- `api/ui/views.py`: `/cache/series/{id}` estantería limpia;
  `/library/{id}` herramientas de metadatos. Misma cabecera y origen de datos.
- Detalle torrent: nombre «Union Fansub», título de presentación limpio sin
  preferir el release técnico si no existe decisión preparada; no cambia el RSS.

## Torznab: presentación y contrato de release

El título visible de una ficha y el título de release consumido por Sonarr son
proyecciones diferentes. Se limpia el primero sin quitar información del segundo.
El parser Torznab de Sonarr admite `language` y atributos como tamaño, TVDB ID,
hash y swarm. No trata cualquier atributo arbitrario como sustituto universal
de calidad, fuente, codec o subtítulos; su parser de calidad analiza el título.
Por tanto no se han trasladado todos los bloques técnicos fuera del título RSS.
Una eventual exportación de `language` debe usar audio confirmado, no inferirlo
desde tags de subtítulos. Requiere casos reales para comprobar reglas de idioma
y custom formats; esta revisión no promete resolver sus ambigüedades.

Fuentes primarias consultadas el2026-09-27:

- [Parser Torznab de Sonarr](https://github.com/Sonarr/Sonarr/blob/main/src/NzbDrone.Core/Indexers/Torznab/TorznabRssParser.cs).
- [Parser de títulos de Sonarr](https://github.com/Sonarr/Sonarr/blob/main/src/NzbDrone.Core/Parser/Parser.cs).
- [OpenAI: consultar un modelo](https://developers.openai.com/api/reference/resources/models/methods/retrieve).
- [Gemini: consultar modelos](https://ai.google.dev/api/models#method:-models.get).

## Verificación manual

Verificación automatizada: **555/555 pruebas** con SQLite/secretos temporales,
red bloqueada y ResourceWarning tratado como error. Node cubre OR/AND, audio/subs,
XSS, S00, paginación de episodios, copia offline y cierre con petición pendiente.
Sintaxis de29 scripts propios y25 plantillas Jinja comprobada. Smoke adicional
en Brave headless a1440 y375px con servidor/datos ficticios: sin errores JS ni
desbordamiento horizontal móvil. No sustituye la prueba con el catálogo real.

## Referencias de la presentación y contratos

- Diseño clásico: [biblioteca TVDB en develop 9ca95bc4](https://github.com/Kaizy48/KITSUNARR/blob/9ca95bc4a38f4ed54a7edbc5ac783398996b5318/templates/views/tvdb_cache.html).
  Se reutiliza la composición visual; no sus llamadas TVDB ni su HTML dinámico.
- [Episodios de Sonarr API v3](https://github.com/Sonarr/Sonarr/blob/main/src/Sonarr.Api.V3/Episodes/EpisodeController.cs):
  datos por serie de biblioteca, no por candidatos lookup.
- [Diálogo nativo](https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/dialog):
  modalidad, Escape y foco.
- [SQLite json_each](https://www.sqlite.org/json1.html#the_json_each_and_json_tree_table_valued_functions)
  y [SQLAlchemy table_valued](https://docs.sqlalchemy.org/en/20/core/functions.html#sqlalchemy.sql.functions.FunctionElement.table_valued):
  búsqueda parametrizada sobre aliases JSON.

No hay cambios de esquema, import/export, título Torznab ni tráfico directo TVDB
en esta revisión visual. Los avisos de versiones permanecen independientes.

## Verificación del prefiltro y consulta Sonarr

Dos GET de listado por nombre, sin descargar fichas rechazadas, dieron los mismos
GUID en ambas lecturas. Aplicando el predicado real a la segunda lectura:

| Consulta | Sin filtro | Conservados | Descartados |
| --- | ---: | ---: | ---: |
| Rent a girlfriend | 5 | 1 | 4 |
| Kanojo Okarishimasu | 42 | 7 | 35 |

Las cuatro descartadas de la primera prueba pertenecían a Girlfriend, Girlfriend
y Girlfriend (Kari). El alias japonés conserva temporadas 1–4; la variante inglesa
aparece en la consulta inglesa. No son traducciones deducibles mediante similitud.

Sonarr 4.0.20.3014 devolvió `alternateTitles` para las series de su biblioteca.
El lookup externo de Rent-a-Girlfriend devolvió el ID 380654 sin aliases; el japonés
no produjo un exacto inequívoco. No se infiere equivalencia con su adaptación de
acción real. La prueba de catálogo escribió exclusivamente una SQLite temporal,
sin añadir series a Sonarr ni modificar la DB original (huella verificada).
Estos resultados son una muestra, no una garantía para todos los títulos.

Las pruebas automatizadas cubren descarte anterior a details, variantes de
temporada/puntuación, guardas de conexión y evidencia, propiedad manual, ambigüedad,
seeding sin lookup repetido y opt-in sin ejecución de IA.
