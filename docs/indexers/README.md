# Indexadores

`core/app/indexers/manager.py` instancia adaptadores integrados y los resuelve por
`identifier`. Actualmente incluye [Union Fansub](Union_Fansub/README.md).
`IndexerConfig` decide cuáles están habilitados y su autenticación; construir el
registro no inicia sesión.

## Contrato y responsabilidades

`base.py` define `BaseIndexer`: clave, nombre visible, prueba de conexión, login,
búsqueda y descarga de metainfo. `SearchResults` es una lista compatible con
indicador de parcialidad. `IndexerSearchError` y `IndexerResultError` distinguen
fallos de consulta y de ficha.

El dispatcher comprueba capacidades antes de pasar contexto, aliases de filtro
o callback progresivo. No obliga a adaptadores legacy a aceptar argumentos propios
de Union Fansub. `snapshots.py` define DTOs inmutables de ficha, captura y archivo
y reglas de validación/fusión; no decide identidad Sonarr ni edición manual.

## Protección del origen

`pacing.paced_get` comparte lock/reloj para browse, detalles, AJAX y foro: una
pausa fija de 0,5 s tras cada GET (`pacing.DEFAULT_INTERVAL`, constante del código),
incluso con error. Hasta 32 solicitudes admitidas por proceso; HTTP 429, o 503 con
Retry-After, activa enfriamiento compartido. La espera no se aplica al prefiltro local,
binario `.torrent` o imágenes.

## Tracker caído

`availability.py` distingue tres situaciones:

| Situación | Cómo se detecta | Efecto |
| --- | --- | --- |
| Tracker caído | Error de transporte, 5xx o página sin marco del sitio, confirmados por una sonda al explorador sin consulta que también falla | `TrackerUnavailable`; el tracker queda en pausa 30 s, 60 s, 120 s… hasta 10 min, sin peticiones hasta que vence la espera |
| Consulta rechazada | La página de error aparece pero la sonda responde bien (p. ej. operadores de búsqueda que el tracker no admite) | `TrackerQueryRejected`; se pasa al siguiente alias y el tracker sigue disponible |
| Fallo aislado | 5xx o error de red de una sola petición con la sonda sana | Solo falla esa petición |

Una página es «del sitio» si trae el marco de navegación de una sesión iniciada
(enlaces a `browse.php` y a cerrar sesión) o una de sus estructuras de contenido.
El login devuelto con 200 sigue siendo un problema de sesión, no una caída. La
sonda solo se lanza tras un fallo, nunca en el camino normal. Con el tracker caído
la búsqueda no prueba los aliases restantes, la rehidratación se detiene entera y
las pruebas de conexión no intentan renovar la sesión. El estado vive en memoria y
se pierde al reiniciar.

`deduplication.ficha_guard` excluye raspados simultáneos por ficha/DB hasta confirmar
su guardado. El conjunto de GUIDs por búsqueda evita repetir entre aliases.
Los cache hits aportan evidencia de consulta sin descargar sus detalles.

## Extensión

Un adaptador nuevo debe implementar contrato, origen/GUID estable, errores seguros,
recursos/cancelación y anunciar solo capacidades reales. Probar autenticación,
listados vacíos, login HTTP 200, fichas incompletas, paginación y binarios.
Referencias de contrato: `tests/indexers/` y tests de búsqueda/Torznab.
