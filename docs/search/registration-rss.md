# Validación de indexador y consultas vacías

Sonarr comprueba Torznab mediante capacidades y una petición del feed reciente.
Este feed también puede solicitarse periódicamente; no existe un marcador fiable
que permita distinguir su primera validación del resto de consultas vacías.

## Contrato

- `caps` responde inmediatamente, sin scraper ni escrituras.
- Consulta sin texto, ID TVDB ni nombre resuelto: scraper normal, primera página,
  pacing normal y resultados reales, **sin guardar en base de datos**.
- No crea/actualiza fichas, candidatos ni maestros y no despierta workers.
- Búsqueda por nombre o ID resuelto sigue guardando progresivamente, aunque una
  consulta por ID no incluya `q` textual.
- Se mantienen las opciones de registro de Sonarr, incluido RSS, y el formato de
  enlaces actual. El feed de comprobación no garantiza descargar un GUID ausente
  de la biblioteca; la descarga normal sigue requiriendo ficha persistida.

## Espera y recursos

`SearchJobs.collect(first_result=True, retain_results=True)` espera un resultado
publicable, concede 1 s para reunir progreso rápido y responde como máximo en 25 s.
Los buffers efímeros se limitan a 128 proyecciones/1 MiB por trabajo, no se guardan en
ventanas de paginación y se liberan al terminar. Exceso marca respuesta parcial.
El trabajo de este feed comparte el plazo corto; no continúa 15 min.

Se conservan tamaño real en bytes, escape XML y atributos conocidos. Los audios
externos reconocidos se excluyen. No se inventan releases ni tamaños centinela.
Una respuesta vacía/fallo despierta la espera sin fabricar un resultado válido.
El apagado cancela/drena el productor; no deja tareas ni respuestas huérfanas.

Las búsquedas deseadas conservan su plazo HTTP de 90 s y productor supervisado de 15 min,
paginación completa, guardado progresivo y lectura actualizada antes de responder.

## Pruebas y fuentes

`test_registration_rss.py`, `test_beta_polish.py` y `test_search_m6.py` verifican
respuesta progresiva, no persistencia, no wake, exclusión de audio, buffers,
consulta por ID/nombre, cierre y errores sin secretos.

Fuentes: [TestConnection de Sonarr](https://github.com/Sonarr/Sonarr/blob/v4.0.20.3014/src/NzbDrone.Core/Indexers/HttpIndexerBase.cs),
[petición del feed reciente](https://github.com/Sonarr/Sonarr/blob/v4.0.20.3014/src/NzbDrone.Core/Indexers/Newznab/NewznabRequestGenerator.cs).
