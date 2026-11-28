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
