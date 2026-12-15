# Barrido de la biblioteca de Sonarr

`tools/barrido/` contiene herramientas de desarrollo para ejecutar KITSUNARR contra
toda la biblioteca de Sonarr y analizar el resultado. No forman parte de la aplicación
ni de la imagen. Cada ejecución (campaña) trabaja con una base vacía y propia.

| Archivo | Función |
| --- | --- |
| `ejecutar.py` | Barrido completo con un clon local de Sonarr. |
| `directo.py` | Barrido contra el Sonarr instalado, solo lectura. |
| `bruto.py` | Caché en bruto de las respuestas del tracker. |
| `sonda.py` | Observa los eventos del KITSUNARR aislado durante la campaña. |
| `informe.py` | Genera el informe y la SQLite portable. |
| `volcado.py` | Vuelca los datos del tracker por ficha. |
| `reproducir.py` | Repite la identificación sobre una base ya raspada. |
| `comparar.py` | Compara dos resultados. |
| `entorno.py` | Rutas, puertos y preparación comunes. |

## Barrido con clon de Sonarr

Requiere Linux, el entorno Python del proyecto y Sonarr instalado en el mismo equipo:

```sh
venv/bin/python tools/barrido/ejecutar.py
venv/bin/python tools/barrido/ejecutar.py --reanudar data/NOMBRE-DE-LA-CARPETA
```

Crea `data/barrido-sonarr-AAAAMMDD-HHMMSS-…/` con un inventario fijo, la versión de
Sonarr y la huella del código. `--preparar` comprueba el arranque y el inventario y
termina. `--sonarr-bin`, `--sonarr-db`, `--kits-db`, `--secreto` y `--data` adaptan las
rutas. Los puertos locales 24081 y 24989 deben estar libres.

Necesita acceso de lectura a la base de Sonarr, a la cookie de Union Fansub y a su clave
de cifrado. El clon usa una copia de episodios, perfiles y reglas, un solo indexador
interactivo y credenciales propias, con los clientes de descarga y RSS desactivados.

Se solicita S01 serie por serie, con 20 segundos entre búsquedas. Si falta S01 o Sonarr
omite el indexador, una consulta Torznab por TVDB permite observar el worker y queda
marcada por separado. Un primer Ctrl+C pide una pausa entre series y espera el drenaje.
Cada búsqueda terminada queda en `decisiones/`; al reanudar solo se solicitan las
pendientes.

## Barrido directo

Usa un KITSUNARR aislado en `127.0.0.1:4080` (datos en `privado/kits`) y el Sonarr
instalado solo con `GET`, incluido `/api/v3/parse` para los títulos publicados. Nunca
descarga ni modifica series:

```sh
KITSUNARR_BARRIDO_SONARR_KEY=TU_CLAVE venv/bin/python tools/barrido/directo.py
KITSUNARR_BARRIDO_SONARR_KEY=TU_CLAVE venv/bin/python tools/barrido/directo.py --reanudar data/barrido-directo-NOMBRE
```

Por serie lanza una consulta `tvsearch` por TVDB (con S01 si existe) y espera el drenaje
del worker. Ctrl+C una vez pausa al acabar la serie en curso; dos veces detiene de
inmediato.

| Opción | Efecto | Defecto |
| --- | --- | --- |
| `--limite N` | Segundos por serie, búsqueda y drenaje; `0` sin límite. | 1200 |
| `--pausa N` | Segundos entre series. | 20 |
| `--max-series N` | Procesa solo N series; `0` todas. | 0 |
| `--sonarr-key` | Clave de Sonarr, en lugar de la variable de entorno. | — |
| `--bruto` | `reutilizar`, `grabar` o `no`. | `reutilizar` |
| `--bruto-dir` | Carpeta de la caché en bruto. | `data/tracker-bruto` |
| `--permitir-codigo` | Reanuda aunque haya cambiado el código. | — |

Las series que agotan `--limite` o se interrumpen se listan en `cortadas.json`,
`cortadas.csv` y al final de `informe.md`. Para repetir una, borrar su
`decisiones/<id>.json` y reanudar.

### Caché en bruto del tracker

`bruto.py` envuelve dentro del KITSUNARR aislado la puerta única de raspado
(`ScrapePacer.get`): listados, detalles, listas AJAX de archivos y foro. Cada respuesta
200 se guarda comprimida en `cuerpos/` con una línea en `indice.jsonl` (URL saneada,
tipo, consulta, página, fecha y tamaño). No guarda cookies ni cabeceras de petición.

Con `reutilizar`, un acierto no toca la red ni espera el pacing; `grabar` vuelve a
consultar y sobrescribe; `no` la desactiva.

## Resultados

Al terminar se espera a los productores Torznab, el descubrimiento del foro, la cola de
identidad, la normalización y los reintentos programados. La carpeta contiene
`informe.md`, `metricas.json`, `series.csv`, `fichas-por-serie.json` y la SQLite portable
`kitsunarr.db`, que solo incluye tablas de catálogo. El barrido directo añade
`datos-tracker.jsonl` y `datos-tracker-resumen.json`. `privado/` contiene configuración y
secretos de trabajo y debe mantenerse local.

| Métrica | Definición |
| --- | --- |
| Acierto | GUID únicos con TVDB publicable / GUID únicos raspados. Mide vinculación, no que la serie sea la correcta. |
| Identificación de temporada | GUID únicos con TVDB y temporada publicable / GUID únicos con TVDB. S00 cuenta. |

Un denominador vacío se muestra como indeterminado. La sección «Búsqueda y foro» incluye
páginas de listado, consultas en modo amplio, fichas identificadas por el «Título
original» o por el nombre de los vídeos y equivalencias del foro por motivo.

## Reproducción offline

```sh
venv/bin/python tools/barrido/reproducir.py CAMPAÑA/kitsunarr.db salida.json --db-salida salida.db
```

Reinicia la identidad automática de una copia temporal, borra maestros y evidencias del
foro y ejecuta el `IdentityRunner` sin IA ni tracker contra la biblioteca de Sonarr (solo
GET). Permite comparar ficha a ficha el efecto de un cambio sobre los mismos datos. Si la
captura es anterior a un cambio de esquema, la copia recibe las columnas nuevas que
admiten nulo; una obligatoria ausente aborta.

## Comparación

`comparar.py` trabaja con el JSON de `reproducir.py` o la SQLite de una campaña:

| Orden | Resultado |
| --- | --- |
| `diff A B` | GUID cuyo TVDB o temporada cambia. |
| `precision P.json P.db` | Vínculos cuyo título no coincide con un nombre o alias de Sonarr, para revisarlos a mano. |
| `motivos P.json P.log` | Fichas vinculadas sin temporada, agrupadas por motivo del resolvedor. |
| `metricas P.json [--db P.db]` | Fichas, con TVDB y con temporada; con `--db` excluye el audio externo y separa temporada completa, parte y especiales. |

Las diferencias entre ejecuciones también pueden deberse a cambios en la biblioteca, en
los perfiles o en los mapeos scene de Sonarr, y a la disponibilidad del tracker.
