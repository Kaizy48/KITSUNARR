# Verificación del flujo de identificación

> Registro histórico de verificación. Sus resultados y límites corresponden a la
> etapa descrita; el contrato vigente se consulta en el [índice técnico](../../README.md).

Fecha: 2026-09-29.

## Pruebas automatizadas

561 pruebas correctas, con SQLite/secretos temporales, sockets bloqueados y
`ResourceWarning` tratado como error. Incluyen:

- Búsqueda interactiva sin consulta ni semillas Sonarr; prefiltro previo al raspado.
- Hipótesis aditivas por GUID, revisión y conexión, sin maestros preliminares.
- Diez resultados de lookup y aliases desde biblioteca, con caché RAM acotada.
- Comparación determinista al80%, empates, nombres entre corchetes y GATE/Steins.
- IA restringida a candidatos, null terminal y máximo cinco selecciones.
- Ausencia de biblioteca/episodios frente a fallo de transporte; conservación
  de hipótesis y backoff en el segundo caso.
- Guardas de configuración/edición, decisiones manuales y cancelación.
- Materialización de serie/episodios antes del vínculo de identidad.
- Formato Torznab con fansub, nombre canónico, marcador/atributo TVDB y técnica.
- Exclusión de IDs legacy no confirmados y eliminación de hipótesis al borrar fichas.
- Export/import de hipótesis sin credenciales, huellas privadas ni autoridad copiada.
- Sondas habilitadas, qB opcional, IA OFF, cloud sin generación, coalescencia
  de rondas y apagado. Fixture DOM ejecuta el botón y comprueba POST/progreso.

Comprobaciones adicionales:125 archivos Python parseados,29 JavaScript válidos,
25 plantillas Jinja válidas y `git diff --check` sin incidencias.

## Integración real

Sonarr4.0.20.3014 y Union Fansub, con persistencia nueva desechable. Solo consultas
de lectura a los servicios; no altas en Sonarr ni descargas de torrents.

| Muestra | Resultado |
| --- | --- |
| Wistoria: Wand and Sword | 2 fichas vinculadas a445829;27 episodios recuperados. |
| The Quintessential Quintuplets | 4 fichas vinculadas a355966;29 episodios recuperados. |
| GATE, alias japonés completo | 4 fichas vinculadas a295222;24 episodios recuperados. |
| Consulta genérica GATE: resultados Steins;Gate/Gate Keepers | 4 fichas sin vínculo; ninguna atribuida a295222. |

Antes del worker, las fichas publicaban título tracker enriquecido sin TVDB.
Después de confirmar, se verificó la composición con nombre canónico, TVDB,
fansub y bloques técnicos. Las consultas por aliases recuperaron fichas que
no estaban en la muestra inicial de la consulta genérica.

La prueba independiente de conexión qBittorrent (login y versión) fue correcta.
No se modificó el estado de ningún torrent. El hash de la DB origen permaneció
igual durante los recorridos reales; las escrituras pertenecían a la DB temporal.

## Límites y comprobación manual

- Ollama configurado no estuvo accesible: el adaptador devolvió `unavailable`.
  Se verificó `transient_error` sin identidad asignada. La elección real con ese
  modelo queda pendiente; su contrato, errores y reintentos sí tienen tests simulados.
- La similitud80% no certifica contenido: una película puede parecerse a su serie.
  Esta fase no demuestra equivalencia de temporadas/episodios ni renombrado final.
- Una serie sin episodios en Sonarr puede estar pendiente de sincronización o estreno;
  queda no confirmada, sin afirmar que su identidad sea necesariamente incorrecta.
- El prefiltro70% no evita todo el ruido de consultas cortas como GATE; las hipótesis
  de consulta no se convierten por ello en asignaciones directas.
- Reiniciar KITSUNARR crea la tabla adicional de hipótesis. No requiere borrar la DB
  por este cambio puntual ni migra tablas antiguas. Los cambios incompatibles previos
  de M1–M9 mantienen su política propia de instalación limpia.
- Las identidades existentes no se reprocesan masivamente: usar la acción explícita
  sobre las fichas que se quieran verificar con el nuevo flujo.
- Comprobar visualmente notificaciones/progreso en navegador real, con las opciones
  de cada servicio. La prueba DOM no sustituye esa revisión visual.

## Referencias primarias

- [Sonarr SeriesController: biblioteca por TVDB ID y aliases](https://github.com/Sonarr/Sonarr/blob/develop/src/Sonarr.Api.V3/Series/SeriesController.cs).
- [Sonarr EpisodeController: episodios de biblioteca](https://github.com/Sonarr/Sonarr/blob/develop/src/Sonarr.Api.V3/Episodes/EpisodeController.cs).
- [Torznab: atributos de torrents](https://torznab.github.io/spec-1.3-draft/revisions/1.0-Torznab-Torrent-Support.html).

Contratos funcionales: [identificación](../../Sonarr/identification.md), [búsqueda](../../search/torznab.md),
[persistencia](../../database/README.md) y [notificaciones](library-feedback.md).
