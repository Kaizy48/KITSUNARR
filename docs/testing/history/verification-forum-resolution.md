# Verificación de temporadas y equivalencias del foro

> Registro histórico de verificación. Sus resultados y límites corresponden a la
> etapa descrita; el contrato vigente se consulta en el [índice técnico](../../README.md).

## Ejecución automatizada

```bash
venv/bin/python tests/run_isolated.py
venv/bin/python tests/run_isolated.py tests.test_forum_refinement tests.test_registration_rss
```

El runner establece directorios temporales antes de importar la aplicación, bloquea
conexiones salientes y trata `ResourceWarning` como error. No lee la configuración
real de servicios. Cada prueba que escribe utiliza SQLite temporal; el engine y
los logs se cierran antes de retirar los directorios.

Las regresiones cubren checksums confundidos con ED, extras reales, temporadas
efectivas en XML/filtro, vacíos autenticados, campos estructurados del primer post,
equivalencias con títulos traducidos, cobertura, manuales, procedencias invalidadas,
importación, descubrimiento, deduplicación, prioridad, espera y cierre.

Resultado de cierre: **670 tests correctos**, incluidos 19 nuevos casos de
`test_forum_refinement.py`; 141 archivos Python analizados sintácticamente y
`git diff --check` sin errores.

## Contraste con integraciones reales

Verificado el 2026-11-03 contra Sonarr **4.0.20.3014** y Union Fansub:

1. SQLite nueva y configuración de pruebas: búsquedas Torznab por las diez series
   de la biblioteca, todos sus aliases y paginación completa. HTTP 200 en las diez.
   Se guardaron 91 fichas y 14 decisiones apoyadas en el foro.
2. Segunda SQLite nueva: reproducción de los snapshots remotos sin maestros ni
   decisiones previas, nueva visita a Old Country y repetición de las diez búsquedas.
   Permitió verificar año/episodios y detectar la carrera entre recomendaciones
   nuevas y revisiones de evidencia, corregida mediante huellas de contenido.
3. Copia independiente con la corrección: tres repeticiones de las búsquedas de
   Quintessential, Old Country, Takamine y Campione. Las doce devolvieron HTTP 200
   y resultados estables. Takamine: dos fichas identificadas con S01; Campione: tres
   con S01. Old Country: dos packs de vídeo S01 y un torrent de audio sin temporada
   de vídeo. Quintessential conserva casos que requieren revisión.

Resultado del conjunto final: **92 fichas**, 71 con identidad confirmada y 21 sin
confirmación; entre las identificadas, 36 con temporada y 35 desconocidas.
Las **17 procedencias derivadas** superaron revalidación. La generación XML incluyó
92 ítems y omitió temporada en los 14 casos con normalización bloqueada. GATE no
recupera S02 desde su título antiguo y Wistoria con contenido mixto no anuncia un
pack completo. Exportar/restaurar las 92 fichas conservó datos y retiró la autoridad
del foro hasta nueva visita. `integrity_check=ok`, sin errores de claves foráneas.

Los accesos se realizaron con pacing compartido de 0,75 segundos; consultas que
agotaron los 90 segundos respondieron parcialmente y continuaron en segundo plano.
No se usaron IA, qBittorrent, grab, altas de series ni mutaciones remotas. La huella
de las fichas de la base original permaneció idéntica en las tres pasadas.

## Interpretación de resultados

HTTP 200 y una base íntegra acreditan ejecución, no identificación infalible. Los
resultados descartados, series ausentes de la biblioteca, audios, especiales,
mezclas y partes incompletas pueden permanecer sin identidad o temporada. No se
han relajado esas guardas para aumentar artificialmente la cifra de identificados.
La muestra necesita anotación humana para medir precisión o detectar relaciones
incorrectas del foro; la navegación del grupo conserva límites operativos.

La UI consume la misma proyección efectiva, pero esta verificación no incluye una
revisión visual en navegador. Contratos y límites en
[resolución de temporadas](../../Sonarr/seasons-and-forum.md).
