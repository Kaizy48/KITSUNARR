# Flujo de búsqueda, identificación y publicación

## Contrato y orden de ejecución

1. **Contexto Sonarr.** Torznab separa texto, TVDB, temporada, episodio/absoluto,
   fecha y paginación. Por ID obtiene nombre y aliases del índice de biblioteca
   Sonarr; por texto solo recomienda ante exacto inequívoco. No asigna identidad
   por consultar. Interactiva conserva texto literal, sin aliases ni recomendaciones
   automáticas por consulta. ID no resuelto no se transforma en browse general.
2. **Trabajo supervisado.** La consulta original, el nombre principal y todos los
   aliases válidos distintos se consultan secuencialmente. No se generan consultas
   extra por episodio o temporada. Trabajos equivalentes activos se comparten.
   Sonarr espera hasta 90 s, trabajo hasta 15 min desde admisión incluyendo cola;
   hasta 8 trabajos admitidos/2 activos. Timeout/desconexión HTTP no cancela productor.
   Feed sin texto/TVDB: respuesta al primer commit válido + 1 s de gracia, máximo 25 s;
   el resto de la primera página continúa. [Validación RSS](registration-rss.md).
3. **Listados y prefiltro.** `browse.php` recorre todas las páginas hasta acabar
   paginador o presupuesto, sin máximos de 20 páginas/1000 fichas. Páginas de ruido no
   detienen recorrido. RSS sin texto conserva una página. Consulta y todos los
   aliases usan idéntico comparador: nombre normalizado contenido 100% o cobertura
   aproximada 70%, sin penalizar texto adicional. Se aplica antes de SQL/details.
   GATE puede admitir Steins;Gate: es un prefiltro permisivo, no identificación.
4. **Obtención y persistencia.** Si el GUID existe se sirve su caché actual sin
   renovar `last_scraped_at` ni repetir details. Si falta se obtiene/valida snapshot
   (incluido tamaño). Exclusión por GUID cubre relectura, HTTP y commit. Cada ficha
   se guarda inmediatamente, añade sus hipótesis de consulta y despierta el worker.
   IDs compartidos entre aliases no se raspan/entregan otra vez.
5. **Worker en paralelo.** Evento de commit despierta identificación con cualquier
   cantidad de pendientes; 50 es máximo por lote, no cupo mínimo. Ready/manual no se
   reasignan por otra consulta. Recomendación nueva de otra consulta puede reabrir
   una no identificada; repetir idéntica evidencia no produce un ciclo infinito.
6. **Candidatos.** Exclusivamente biblioteca Sonarr: índice hasta 5.000 series/5 min,
   aislado por conexión. Prefijos se comparan localmente, no se envía lookup por
   palabra. Todos los recomendados vigentes/elegibles más hasta 5 adicionales, distintos
   y fuera de exclusiones. Umbral 0,5 solo reúne hipótesis. Pool acotado a 100 DTOs;
   sobrepasarlo requiere revisión, sin truncar recomendaciones silenciosamente.
7. **Comparación y confirmación.** Sin IA, todos los IDs y prefijos se evalúan antes
   de decidir: mínimo 80% textual y puntuación global ponderada por texto conservado.
   Aliases se agrupan por TVDB; empate entre IDs no se resuelve por orden ni marca
   recomendada. Números, secuelas 0, película/OVA/especiales y prefijos genéricos están
   protegidos. Con IA se conserva el conjunto cerrado/null terminal existente.
   Un elegido necesita serie/temporadas/episodios no vacíos y contraste antes/después
   en Sonarr. Solo después se crean maestros y se vincula bajo guardas de revisión,
   configuración y propiedad manual. Ausencia/incompleto excluye ese ID y permite
   otro: una selección por candidato de 5+recomendados. Transporte tiene cinco fallos
   con backoff independientes. Sin elección suficiente termina revisable.
   Sin elección suficiente hay un fallback exacto de raíz de subtítulo, con vetos
   y ambigüedad conservados; véase [temporadas y raíces](../Sonarr/seasons-and-forum.md).
8. **Temporada sin IA.** Tras confirmar identidad, la fase local contrasta título,
   descripción declarativa, aliases scoped y archivos con episodios Sonarr. Reutiliza
   el runner y las guardas; conflictos, mezclas y packs parciales no se publican como
   temporadas completas. Manuales permanecen protegidos.
9. **Publicación y relectura.** Al terminar la búsqueda o vencer espera HTTP se
   releen sus GUIDs/maestros desde SQL. Se filtran identidades/numeraciones conocidas
   incompatibles y tamaños inválidos, se ordena por publicación tracker y se pagina.
   Provisional usa nombre tracker; confirmado usa principal Sonarr. La respuesta
   puede esperar al worker hasta10s dentro del plazo90s, con reserva5s; terminales
   no esperan. RSS/registro mantiene su política rápida. Relee tras esperar.
   Equivalencias verificadas del foro pueden aportar fichas con título traducido
   a consultas por ID, limitadas a trackers activos y misma identidad acreditada.

El pacing compartido conserva un GET de páginas activo y 0,75 s después de terminar
entre browse/details/AJAX/foro. No retrasa el prefiltro. El apagado cancela/drena
trabajos antes del worker; no hay reanudación durable tras reiniciar. Las ventanas
de paginación guardan GUIDs hasta 120 s, no nombres/DTOs obsoletos.

## Nombre publicado

| Estado | Nombre publicable |
| --- | --- |
| Sin identidad | `[Union Fansub | Fansub] Alias del tracker [HEVC] [Audio: Japonés] [Subs: Español] [MKV]` |
| TVDB confirmado | `[Union Fansub | Fansub] Nombre principal Sonarr [tvdb-355966] [HEVC] [Audio: Japonés] [Subs: Español] [MKV]` |
| TVDB y temporada conocida | `[Union Fansub | Fansub] Nombre principal Sonarr S02 [tvdb-355966] [HEVC] [Audio: Japonés] [Subs: Español] [MKV]` |
| Parte de temporada | `[Union Fansub | Fansub] Nombre principal Sonarr S02E13-E24 [tvdb-355966] [HEVC] [Audio: Japonés] [Subs: Español] [MKV]` |
| Especial con episodio | `[Union Fansub | Fansub] Nombre principal Sonarr S00E04 [tvdb-355966] [HEVC] [Audio: Japonés] [Subs: Español] [MKV]` (sin episodio no se publica) |

Temporada e identidad son independientes: una temporada conocida puede publicarse
sin TVDB; -1 no añade marcador, 0 produce S00. No se deduce temporada de la consulta
ni de que Sonarr tenga S02. El caso de entero positivo final como Quintuplets 2
exige validar la temporada en Sonarr para identificar; no acredita el contenido
del torrent ni asigna por sí solo su temporada.

`services/metadata/publication.py` compone el título y se comparte entre Torznab
y WebUI. Conserva prefijo/fansub, técnica y bloques raros del scraper, sin duplicar
marcadores antiguos. Nombre oficial conserva Unicode/puntuación/corchetes legítimos.
Las salidas HTML/XML se escapan al renderizar. Atributos de episodios/rangos siguen
procediendo del snapshot, para no perderlos ni inferirlos del nombre canónico.

`torrent_projection` aporta tres campos calculados:

- `canonical_title`: nombre principal del maestro acreditado.
- `display_title`: nombre canónico con temporada conocida para tarjetas/cabecera.
- `publication_title`: título completo compartido con Torznab.

Solo vínculo ready con maestro acreditado publica canónico. Importado, hipótesis,
ID legacy aislado y desvínculo explícito no bastan. No se reescriben `original_title`,
`tracker_title`, `enriched_title`, `normalized_title`, título manual ni sus fechas.
Un título manual sigue disponible en edición; una identidad confirmada se presenta
con nombre canónico. GUID, bytes, swarm, freeleech, infohash, descargas y contenido
del `.torrent` mantienen sus contratos. No requiere cambio de esquema o import/export.

## Restauración WebUI

Tarjetas de búsqueda/biblioteca/estantería y cabecera usan el nombre canónico
confirmado; la ficha muestra también nombre tracker y título publicado. Filtros
encuentran tanto nombre oficial como alias original.

La búsqueda guardada en `sessionStorage` conserva solo consulta/GUIDs. Al volver
se releen fichas actuales mediante `POST /api/ui/search/cached`, hasta 200 IDs por
lote: solo SQL, sin tracker, qB, IA ni trabajos nuevos. Se aceptan resultados
antiguos guardados como objetos, pero solo se aprovechan sus GUIDs. Borrados se
omiten; la respuesta no se cachea. La revisión del cliente evita que una restauración
lenta sobrescriba una búsqueda posterior y la falta de storage no oculta resultados
correctos. Un fallo de refresh se informa sin hacer pasar snapshots viejos por actuales.

No hay push ni polling de títulos sobre pantallas ya abiertas. Un cambio posterior
a una respuesta se observa al consultar/abrir de nuevo, no modifica XML/JSON ya enviado.

## Verificación

Verificación del cierre de publicación: **624/624 correcta**, SQLite/secretos temporales, sockets bloqueados y
`ResourceWarning` como error. Nueve pruebas nuevas en `test_canonical_publication.py`
y fixture Node `canonical_publication.cjs`, además de regresiones actualizadas.

- Matriz identidad/temporada, S00/años y técnica rara.
- Corchetes legítimos, Unicode y entradas HTML/XML hostiles escapadas.
- Atributos de episodio tomados del snapshot tras sustituir alias por canónico.
- Relectura de maestro renombrado, preservando snapshot/título manual completos.
- Importados, IDs legacy y desvínculos sin canónico resucitado.
- API cache-only validada, límites, duplicados/borrados y ausencia de red remota.
- Ventana de paginación con GUIDs estables pero nombre actual en página posterior.
- Identidad confirmada durante segunda página visible en XML y JSON finales.
- Node ejecuta helpers de título, filtros, restauración de 401 fichas en lotes de 200,
  almacenamiento de GUIDs, fallos de cuota/red y carrera contra consulta nueva.

### Contraste con Sonarr real

Sonarr 4.0.20.3014, biblioteca de 8 series. Tracker simulado con parser real de details
y alias japonés `Go-Toubun no Hanayome`; descubrimiento/worker/serie/episodios Sonarr
reales, sin mocks de candidatos. Entorno SQLite/secretos temporal.

1. Con espera HTTP de 2 s, se devuelve 200 parcial con una ficha y búsqueda activa.
2. Repetición durante trabajo no repite details del primer GUID.
3. Se libera segunda página después de responder; se guarda la segunda ficha.
4. Siguiente respuesta devuelve ambas con TVDB 355966 y nombre principal inglés.
5. API WebUI devuelve idéntico título publicable, canónico y alias original intacto.

Tamaño conservado: 5.209.240.670 bytes; dos details simulados, uno por ficha.
`integrity_check=ok`, cero errores FK y hash de DB original idéntico. No se accedió
al tracker privado ni se ejecutaron IA/qB/altas/grabs. El scraping remoto/pacing y
los otros cuatro casos reales de identidad tienen evidencia en las etapas previas.

Node/DOM nominal y Jinja no equivalen a validación visual en navegador. El prompt
maestro IA no se rediseña. La ampliación posterior de
[temporadas y raíces](../Sonarr/seasons-and-forum.md) incorpora20regresiones nuevas:
**644/644** correctas. Contraste adicional Sonarr4.0.20.3014 y tres fichas tracker
reales en copia SQLite:Campione3fichasS01,QuintupletsS01/S02,TakamineS01;
GATE/ReZeroPart2 revisables,2manuales protegidos. Export/import conserva12scopes
y relaciones; integridad/FKs correctas y fuente intacta. Sin IA/grabs/altas.
La precisión de las heurísticas requiere muestras/reportes de uso.

## Referencias

- [Búsqueda y recursos](torznab.md).
- [Guardado progresivo](../testing/history/verification-progressive-ingestion.md).
- [Separación de plazos](../testing/history/verification-supervised-search.md).
- [Aliases/paginación/prefiltro](../testing/history/verification-complete-search.md).
- [Candidatos y comparación global](../testing/history/verification-global-identity.md).
- [Identificación y propiedad](../Sonarr/identification.md).
- [SQLAlchemy: sesiones y lecturas](https://docs.sqlalchemy.org/en/20/orm/session_basics.html#expiring-refreshing).
- [Pydantic: campos y límites](https://docs.pydantic.dev/latest/concepts/fields/#field-constraints).
