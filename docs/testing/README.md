# Pruebas y mantenimiento de contratos

## Ejecutar la suite

Instalar dependencias de `requirements.txt`, disponer de Node para contratos JS y
ejecutar desde la raíz:

```sh
PYTHONDONTWRITEBYTECODE=1 python tests/run_isolated.py
```

La misma entrada admite nombres unittest para una batería dirigida:

```sh
PYTHONDONTWRITEBYTECODE=1 python tests/run_isolated.py test_title_filter test_sonarr_catalog
```

El runner establece datos/secretos temporales **antes** de importar la app,
intercepta conexiones socket salientes, eleva `ResourceWarning` a error y cierra
engine/logging al salir. No retirar el bloqueo de red para resolver un fallo de
un test aislado. Los contratos que usan Node deben ejecutarse, no darse por
verificados si el intérprete falta y aparecen como omitidos.

## Cobertura por área

| Área | Suites principales |
| --- | --- |
| SQLite y portabilidad | `tests/database/`, `test_database_contract.py`, `test_catalog_import_jobs.py` |
| Cliente y registro Sonarr | `tests/arr/`, `test_sonarr_config_contract.py`, `test_connection_diagnostics.py` |
| Catálogo y API | `test_sonarr_catalog.py`, `test_catalog_api_contract.py` |
| Scraper y descarga | `tests/indexers/`, `test_download_contract.py`, `test_torznab_contract.py` |
| Prefiltro, aliases, ingesta | `test_title_filter.py`, `test_complete_search.py`, `test_progressive_ingestion.py`, `test_search_ingestion_m6.py` |
| Supervisor y plazos | `test_supervised_search.py`, `test_registration_rss.py`, `test_progressive_identity.py` |
| Identidad y reaparición | `test_identity_m5.py`, `test_identity_flow_m5.py`, `test_global_identity.py`, `test_identity_rediscovery.py` |
| Temporadas y foro | `test_normalization_m5.py`, `test_season_resolution.py`, `test_forum_refinement.py`, `test_release_refinement.py` |
| IA y cuotas | `test_identity_runtime_m5.py`, `test_settings_polish.py`, `test_connection_checks_periodic.py` |
| qBittorrent y rehydrate | `test_qbittorrent_contract.py`, `test_ui_rehydrate_contract.py` |
| Arte/proxy | `test_artwork_m7.py`, `test_image_proxy_contract.py` |
| WebUI y seguridad | `test_frontend_*`, `test_webui_m9.py`, `test_feedback_m9.py`, `test_torrent_detail_view_contract.py` |
| Galería TVDB/publicación | `test_catalog_design.py`, `test_canonical_publication.py` |
| Logs y versiones | `test_logs_contract.py`, `test_update_*`, contratos frontend asociados |

Las regresiones de catálogo y borrado comprueban consulta sin altas implícitas,
guardado confirmado, impacto que cambia entre lectura y confirmación,
productores activos y conservación de fichas ajenas. La decisión por año se
verifica con los dos ThunderCats. La publicación durante reproceso se verifica
con Sonarr simulado detenido entre lecturas, comprobando el XML en ese intervalo.
Para las dimensiones y los idiomas de #28, se contrastó el título anterior y
el nuevo con `GET /api/v3/parse` en Sonarr 4.0.20.3014.

Las pruebas de reinicio comprueban el primer guardado de metadatos y el del
worker contra series que ya estaban agrupadas. La recuperación usa Sonarr
simulado y comprueba el reintento, la presencia en biblioteca y la conservación
de la temporada. Los contratos WebUI ejercitan páginas de 25 tarjetas mixtas
en Caché y de 25 series en TVDB, incluyendo la última página y filtros por alias.

El [mapa de módulos](../reference/modules.md) inventaría todos los archivos propios.
Los sufijos M1/M5/M6 de tests son nombres de suites conservados, no motores
alternativos ni funcionalidades pendientes por sí mismos.

## Fixtures y verificación

`tests/fixtures/unionfansub/` modela contratos HTML, incluyendo login HTTP 200.
`tests/database/fixtures/legacy_060.json` prueba la lectura offline de un formato
anterior, sin migrador. Los `.cjs` ejercitan controladores frontend con DOM/fetch
simulados; no sustituyen comprobar accesibilidad y diseño en un navegador.

Una prueba real necesita instancia/datos aislados y autorización para sus efectos.
Registrar versión del servicio, muestra, consultas y límites. No presentar mock
como descarga real ni precisión de una muestra como garantía universal.

Para cambios solo de comentarios, comparar AST Python y JavaScript con la captura
inicial evita alterar instrucciones/expresiones accidentalmente. Verificar además
hashes de estilos, plantillas y configuración que no deban cambiar. Los tests
estáticos pueden depender del formato; conservar sus aserciones y colocar los
comentarios sin romper los contratos textuales existentes.

## Evidencias

[Historial de verificación](history/README.md) conserva ensayos de etapas anteriores.
[Novedades 0.6.0](../releases/0.6.0.md) resume resultados del cierre y sus límites.
Un conteo histórico no debe reemplazar ejecutar la suite del checkout actual.

## Barrido real de la biblioteca de Sonarr

Desde la raíz, con el entorno Python del proyecto y el Sonarr instalado en el mismo equipo Linux, ejecutar:

```sh
venv/bin/python tools/barrido/ejecutar.py
```

El script crea `data/barrido-sonarr-AAAAMMDD-HHMMSS-…/` con la hora local y un sufijo único. Cada ejecución nueva parte de un catálogo vacío y conserva un inventario fijo con la versión de Sonarr y la huella del código. `--preparar` comprueba el arranque y el inventario antes del barrido. Para continuar esa carpeta, o una prueba pausada, ejecutar:

```sh
venv/bin/python tools/barrido/ejecutar.py --reanudar data/NOMBRE-DE-LA-CARPETA
```

La herramienta verifica el inventario con la URL y la clave configuradas en KITSUNARR. Requiere acceso de lectura a la base de Sonarr y a la cookie de Union Fansub y su clave de cifrado. En el clon se usan el ejecutable local de Sonarr, una copia de episodios, perfiles y reglas, un solo indexador interactivo y unas credenciales propias. Las opciones `--sonarr-bin`, `--sonarr-db`, `--kits-db`, `--secreto` y `--data` permiten adaptar las rutas. Los puertos locales 24081 y 24989 deben estar libres.

Se solicita S01 serie por serie, con 20 segundos entre búsquedas, todos los aliases y sin límite de lectura del GET de temporada. Sonarr decide las consultas por episodio; cada petición Torznab mantiene los plazos y la regulación de tráfico normales de KITSUNARR. Si falta S01 o Sonarr omite el indexador, una consulta Torznab por TVDB permite observar el worker y queda marcada por separado. Sonarr evalúa el grab mediante su búsqueda interactiva. Los clientes de descarga y RSS quedan desactivados en el clon. Un primer Ctrl+C pide una pausa entre series y espera el drenaje. Cada búsqueda terminada queda en `decisiones/`; al reanudar se conservan el inventario y el catálogo y solo se solicitan las pendientes.

Al terminar se espera a los productores Torznab, el descubrimiento del foro, la cola de identidad, la normalización y los reintentos programados. El informe muestra dos medidas con numerador y denominador explícitos:

- **Acierto** = GUID únicos con TVDB publicable / GUID únicos raspados. Mide la proporción que el worker logra vincular. Para estimar la precisión frente a la serie real se necesita revisar una muestra etiquetada.
- **Identificación de temporada** = GUID únicos con TVDB y temporada publicable / GUID únicos con TVDB. S00 cuenta como temporada identificada. Un denominador vacío se muestra como indeterminado.

`informe.md`, `metricas.json`, `series.csv`, `fichas-por-serie.json` y la SQLite portable `kitsunarr.db` contienen los resultados. Se distinguen los GUID globales de las apariciones en varias consultas, los rechazos del grab y las consultas sin respuesta útil. La base portable solo incluye tablas de catálogo pobladas. `privado/` contiene configuración y secretos de trabajo y debe mantenerse local. Al comparar dos ejecuciones también pueden variar los perfiles, la biblioteca y la disponibilidad del tracker.

### Barrido directo contra el Sonarr real (solo lectura)

Cuando no se puede clonar Sonarr ni abrir otros puertos, `tools/barrido/directo.py` usa un KITSUNARR aislado en `127.0.0.1:4080` (datos en `privado/kits`) y el Sonarr instalado solo con `GET` y `/api/v3/parse`; nunca hace grab ni modifica series:

```sh
KITSUNARR_BARRIDO_SONARR_KEY=… venv/bin/python tools/barrido/directo.py
venv/bin/python tools/barrido/directo.py --reanudar data/barrido-directo-NOMBRE
```

Barrido **completo**, sin límite de tiempo por serie, reanudable y reutilizando la caché del tracker:

```sh
KITSUNARR_BARRIDO_SONARR_KEY=TU_CLAVE venv/bin/python tools/barrido/directo.py --limite 0 --pausa 20
```

Si se corta (Ctrl+C una vez = pausa al acabar la serie en curso; dos veces = parada inmediata), se continúa con la carpeta que imprime al empezar:

```sh
KITSUNARR_BARRIDO_SONARR_KEY=TU_CLAVE venv/bin/python tools/barrido/directo.py --limite 0 --reanudar data/barrido-directo-NOMBRE
```

Parámetros: `--limite N` segundos por serie (búsqueda + drenaje, 0 = sin límite; por defecto 1200); `--pausa N` segundos entre series (20); `--max-series N` para una muestra; `--sonarr-key` en lugar de la variable; `--bruto reutilizar|grabar|no` y `--bruto-dir` (por defecto `data/tracker-bruto`); `--permitir-codigo` para reanudar tras cambiar el código.

**Caché en bruto del tracker.** `tools/barrido/bruto.py` envuelve dentro del KITSUNARR aislado la puerta única de raspado (`ScrapePacer.get`): listados `browse.php`, fichas `details`, listas AJAX de archivos y foro. Cada respuesta 200 se guarda comprimida en `data/tracker-bruto/cuerpos/` con una línea en `indice.jsonl` (URL saneada sin parámetros con aspecto de credencial, tipo, consulta, página, fecha y tamaño); no guarda cookies ni cabeceras de petición. Con `reutilizar` un acierto no toca la red ni espera el pacing; `grabar` vuelve a consultar y sobrescribe (refresco); `no` la desactiva. Las fichas que KITSUNARR ya tiene en su SQLite de campaña no se vuelven a pedir.

**Consultas cortadas.** Cada serie que agota `--limite` queda como `cortada por tiempo` (lectura) o `cortada por tiempo (drenaje)`; si la corta una pausa del usuario, `interrumpida (pausa)`. Se listan con páginas, filas, fichas raspadas/de caché/publicadas y duración en `cortadas.json`, `cortadas.csv` y al final de `informe.md`. Para repetir una, borrar su `decisiones/<id>.json` y reanudar.

Por serie lanza una consulta Torznab `tvsearch` por TVDB (con S01 si existe), limita la lectura con `--limite` (1200 s), espera el drenaje del worker y pausa `--pausa` segundos. Los títulos publicados pasan por `/api/v3/parse`. La clave puede darse por entorno si la guardada en KITSUNARR está desfasada. Genera el mismo informe y, además, `datos-tracker.jsonl` y `datos-tracker-resumen.json` (`volcado.py`): título, fansub, descripción, foro y relaciones, archivos de vídeo/extras y decisión final por ficha, para estudiar nomenclatura y renombrado.

### Reproducción offline del worker

`tools/barrido/reproducir.py CAMPAÑA/kitsunarr.db salida.json [--db-salida X.db]` reinicia la identidad automática de una copia temporal, borra maestros y evidencias del foro (se recalculan) y ejecuta el `IdentityRunner` real sin IA ni tracker contra la biblioteca Sonarr (solo GET), con `revalidate_derived` antes de cada lote como el worker. Sirve para comparar GUID a GUID el efecto de un cambio sobre los datos ya raspados. Si la captura es anterior a un cambio de esquema, la copia temporal recibe las columnas nullable nuevas (una obligatoria ausente aborta); la base de la aplicación sigue exigiendo instalación limpia. Diferencias que no dependen del código: series ausentes en la biblioteca actual y mapeos scene que Sonarr ya no devuelve.

`tools/barrido/comparar.py` trabaja sobre esas salidas (JSON de `reproducir.py` o SQLite de campaña): `diff A B` lista los GUID cuyo TVDB o temporada cambia; `precision P.json P.db` enumera los vínculos cuyo título no coincide exactamente con un nombre o alias de Sonarr para revisarlos a mano (un GET de la biblioteca); `motivos P.json P.log` agrupa las fichas vinculadas sin temporada por el motivo del resolvedor; `metricas P.json [--db P.db]` da fichas, con TVDB y con temporada, y con `--db` excluye del denominador las fichas de solo audio, que Torznab no publica, y separa la temporada completa, la parte de temporada (rango cubierto) y los especiales S00 con o sin episodio. La reproducción guarda el log completo, rotaciones incluidas, junto a la SQLite de salida.
