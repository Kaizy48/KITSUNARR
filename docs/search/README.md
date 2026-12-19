# Búsqueda y publicación Torznab

| Documento | Contenido |
| --- | --- |
| [Flujo completo](pipeline.md) | Raspado, persistencia, identificación y lectura final. |
| [Torznab/interactiva](torznab.md) | Parámetros, aliases, filtro, supervisor y XML. |
| [Validación y RSS](registration-rss.md) | RSS desde la caché, búsquedas completas por serie y entregas tardías. |

## Decisiones independientes

1. **Merece rasparse:** filtro local al 70%, nombre contenido normalizado al 100%.
   Es deliberadamente permisivo y no acredita identidad.
2. **Qué serie es:** biblioteca Sonarr, recomendados + cinco adicionales,
   comparación global al 80% o IA cerrada y confirmación de episodios.
3. **Qué temporada contiene:** evidencia propia y numeración Sonarr; desconocida
   `-1` no se convierte en S00.

Interactiva no recomienda IDs por texto. Sonarr añade hipótesis de consulta,
también en cache hits, sin sustituir otras ni forzar vínculo.

## Plazos y paginación

Request Sonarr: 90 s; productor: 15 min. Con margen espera metadatos hasta 10 s,
reservando 5 s para responder. Relee SQL al final para publicar lo confirmado
mientras raspaba. El supervisor posee el productor después de responder.

Paginación tracker agota páginas bajo su plazo operativo; paginación Torznab aplica
`offset`/`limit` al conjunto observado/filtrado. No son el mismo límite ni un
snapshot durable entre requests. Vacías/de prueba no guardan; las deseadas sí
producen guardado progresivo y aviso inmediato al worker.
