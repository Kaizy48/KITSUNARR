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

`pacing.paced_get` comparte lock/reloj para browse, detalles, AJAX y foro: 0,75 s
tras cada GET, incluso con error. Hasta 32 solicitudes admitidas por proceso;
HTTP 429 activa enfriamiento compartido. La espera no se aplica al prefiltro local,
binario `.torrent` o imágenes.

`deduplication.ficha_guard` excluye raspados simultáneos por ficha/DB hasta confirmar
su guardado. El conjunto de GUIDs por búsqueda evita repetir entre aliases.
Los cache hits aportan evidencia de consulta sin descargar sus detalles.

## Extensión

Un adaptador nuevo debe implementar contrato, origen/GUID estable, errores seguros,
recursos/cancelación y anunciar solo capacidades reales. Probar autenticación,
listados vacíos, login HTTP 200, fichas incompletas, paginación y binarios.
Referencias de contrato: `tests/indexers/` y tests de búsqueda/Torznab.
