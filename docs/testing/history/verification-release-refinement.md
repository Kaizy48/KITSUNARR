# Verificación: candidatos progresivos, ritmo y títulos Torznab

> Registro histórico de verificación. Sus resultados y límites corresponden a la
> etapa descrita; el contrato vigente se consulta en el [índice técnico](../../README.md).

Fecha: 2026-10-06. Persistencia/secretos temporales en las pruebas; sin cambios
de esquema SQLite, metainfo, configuración original ni acciones de descarga.

## Implementación

## Pruebas automatizadas

## Contraste real GET-only

Sonarr4.0.20.3014. Descubrimiento desde nombres decorados con `XMX` y `2nd Season`:

| Serie | TVDB | Prefijos | Candidatos únicos | ID esperado encontrado |
| --- | --- | --- | --- | --- |
| The Quintessential Quintuplets | 355966 | 6 | 40 | Sí |
| Wistoria: Wand and Sword | 445829 | 7 | 34 | Sí |
| GATE | 295222 | 9 | 43 | Sí |
| Rent-a-Girlfriend | 380654 | 4 | 29 | Sí |
| From Old Country Bumpkin to Master Swordsman | 452710 | 10 | 53 | Sí |
| Please Put Them On, Takamine-san | 452826 | 8 | 47 | Sí |

Todos sin recomendación generada por descubrimiento ni overflow. Encontrar un ID
en la lista no demuestra una identificación automática correcta para toda ficha.

Tracker: primera página solamente, GATE25filas→23aceptadas; Gotoubun10→4 usando
el prefiltro literal. No es una medida exhaustiva de aliases o de todas las páginas.
Una ficha de GATE pasó de título técnico provisional a un título con
`[tvdb-295222]` tras validar la biblioteca y sus episodios. Conservó el nombre
del tracker. La temporada quedó pendiente de acreditación.

Cinco GET en total (dos listados y los recursos de una ficha); intervalo mínimo
observado desde respuesta anterior hasta siguiente petición:0,7509s. Hash del
archivo DB original idéntico antes/después; toda escritura fue temporal. Sin
descargar `.torrent`, ejecutar IA, añadir series ni cambiar qBittorrent.

## Límites y revisión manual

- Revisar visualmente menú/Configuración/arte «Próximamente» en móvil/escritorio.
- Repetir una búsqueda tras identificar o editar temporada: comprobar título y
  atributos XML actuales. Sonarr puede conservar sus propias respuestas previas.
- No es una prueba de carga prolongada ni garantía frente a todos los límites del
  tracker. Un único proceso; varias réplicas no comparten el limitador.
- Identificar sigue siendo heurístico: ampliar candidatos no convierte una
  subcadena ni un prefijo corto en una identidad fiable.

## Fuentes primarias consultadas

- [asyncio.Lock y cancelación](https://docs.python.org/3/library/asyncio-sync.html#asyncio.Lock).
- [HTTPX asíncrono y lifecycle](https://www.python-httpx.org/async/).
- [Sonarr SeriesLookupController API v3](https://github.com/Sonarr/Sonarr/blob/develop/src/Sonarr.Api.V3/Series/SeriesLookupController.cs).
