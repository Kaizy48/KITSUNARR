# Verificación de identificación progresiva

> Registro histórico de verificación. Sus resultados y límites corresponden a la
> etapa descrita; el contrato vigente se consulta en el [índice técnico](../../README.md).

## Antecedente y contrato vigente

El catálogo ya consultaba Sonarr quitando la última palabra sucesivamente, pero
el selector comparaba únicamente el nombre completo. La protección numérica
también vetaba `The Quintessential Quintuplets 2` frente a la serie base.

Actualmente los prefijos se evalúan localmente contra la biblioteca Sonarr y la
decisión es global: todos los recomendados elegibles más cinco adicionales,
sin lookup ni peticiones por palabra. La verificación nueva está en
[comparación global](verification-global-identity.md). Se conservan guardas
numéricas, revisión/conexión, propiedad manual y confirmación de episodios.
El índice usa TTL5min; se retiró la caché de términos lookup64. Los detalles
vigentes se describen en [Identificación M5](../../Sonarr/identification.md).

Los logs de categorías SONARR/METADATA incluyen GUID, término, número de consulta,
origen red/caché, IDs obtenidos, número de comparación, similitud, motivo de decisión
y selección `N/total`. La IA recibe prefijos en un único contexto; null sigue
siendo terminal. El límite de selección es el conjunto de cinco adicionales más
recomendados; los cinco fallos de transporte con backoff son otro contador.

## Prueba real de la etapa anterior

Sonarr4.0.20.3014, llamadas exclusivamente GET. Once fichas reales copiadas desde
SQLite de origen abierta en modo lectura a una base temporal nueva. Worker y
catálogo reales, identificación sin IA, sin recomendaciones sembradas ni altas
en Sonarr. No se volvió a raspar el tracker: se utilizaron sus fichas ya guardadas.

- Lookup `The Quintessential Quintuplets 2`: los primeros diez resultados no
  incluyen355966. Lookup sin `2` y lookup `The Quintessential`: sí lo incluyen.
- Tres fichas con sufijo `2` y diferentes etiquetas confirmaron el ID `355966`.
  Sonarr acreditó S02 y `parsed_season` permaneció en `-1`.
- Otras siete fichas confirman355966, incluyendo aliases japoneses y `[Serie]`.
- Una ficha cuyo título terminaba en `Movie` quedó pendiente de vínculo.
  La comprobación cubrió la decisión automática del worker.
- Integridad SQLite `ok`, sin violaciones FK; hash del archivo original intacto.

## Verificación anterior y regresiones mantenidas

Resultado de la etapa anterior: **566/566 correctas** en14,368s; doce pruebas nuevas. Ejecutada
con conexiones de red bloqueadas, datos/secretos temporales y ResourceWarning
como error. AST válido en124 archivos Python y `git diff --check` limpio.

`tests/test_progressive_identity.py` comprueba recorrido y límites, todas las
variantes locales antes de decidir, nombres numerados, películas y Steins;Gate0,
rechazo de prefijos genéricos/empates, secuela exacta excluida, persistencia,
temporada ausente o que desaparece durante HTTP, caché, recomendación conservada,
logs correlacionados y un solo contexto IA con null respetado.

La inferencia IA de estos casos se prueba con respuestas simuladas, no con un
modelo remoto. La precisión fuera de esta muestra sigue siendo heurística.
Reiniciar la aplicación carga el código; las fichas ya bloqueadas necesitan
reproceso explícito o evidencia nueva, no se reinician masivamente al arrancar.

## Referencias

- [API Sonarr](https://sonarr.tv/docs/api/): lookup, biblioteca, serie y episodios.
- [SeriesResource v4.0.20.3014](https://github.com/Sonarr/Sonarr/blob/v4.0.20.3014/src/Sonarr.Api.V3/Series/SeriesResource.cs): temporadas disponibles.
- [difflib.SequenceMatcher](https://docs.python.org/3/library/difflib.html#difflib.SequenceMatcher): similitud textual; no prueba semántica de identidad.
