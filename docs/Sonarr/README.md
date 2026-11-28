# Sonarr y metadatos TheTVDB

**Sonarr es la autoridad de identidad y numeración.** No se necesita clave TheTVDB
ni se consulta su SDK. Se conservan TVDB ID y atribución de origen.

| Contrato | Documento |
| --- | --- |
| API v3, validación, errores e imágenes | [Cliente](client.md) |
| Copia local, temporadas, episodios y frescura | [Catálogo](catalog.md) |
| Candidatos, comparación global, estados y guardas | [Identificación](identification.md) |
| S00, temporada, archivos y evidencias del foro | [Normalización](seasons-and-forum.md) |
| Carpeta, perfiles y monitorización | [Alta explícita](add-series.md) |
| Registro y errores de configuración | [Diagnóstico](../operations/connection-diagnostics.md) |

El worker solo considera series **agregadas a la biblioteca Sonarr**. Reutiliza su
índice y compara prefijos en RAM, sin una petición al buscador por cada palabra.
Los recomendados de consulta son pistas aditivas, nunca vínculos confirmados.

La búsqueda explícita de metadatos sí puede usar `/series/lookup` para mostrar
series no agregadas. El alta exige un formulario propio; no se realiza al elegir
un candidato de identidad.

Antes/después de HTTP se contrastan configuración e inputs. Fallo remoto conserva
la copia local; un lote parcial no reemplaza episodios completos. Decisiones
manuales se protegen de respuestas tardías. La galería usa catálogo local, sin
consultar Sonarr por cada tarjeta.

`tests/arr/`, `test_sonarr_catalog.py` y las suites de identidad cubren estos
contratos. Las pruebas reales fechadas describen muestras, no precisión universal.
