# Verificación del runtime de identificación

> Registro histórico de verificación. Sus resultados y límites corresponden a la
> etapa descrita; el contrato vigente se consulta en el [índice técnico](../../README.md).

## Resultado

Fecha: 2026-09-25. **391 pruebas automatizadas correctas**, incluidas 67 de M5.
Se ejecutaron con SQLite y secretos temporales, sockets bloqueados y
ResourceWarning como error. Se validaron 98 fuentes Python por AST, 22 scripts
JavaScript con Node, 20 plantillas Jinja y git diff --check.

## Cobertura

- Exactos, aliases Unicode, años, candidatos plausibles/ambiguos y overflow.
- IDs inventados, JSON duplicado/incompleto, campos extras y salida truncada.
- Normalización offline, S00, temporadas por año, contradicciones y rangos.
- Persistencia atómica, rollback, revisión, borrados y cambios de configuración.
- Identidad manual y normalización manual independientes, desvinculación y
  vuelta al automático; maestro importado no se publica como acreditado.
- Ollama frío/caliente, caducidad y fallo; límites cloud atómicos, cero sin límite,
  cuota diaria UTC y Retry-After. OpenAI/Gemini usan transportes simulados.
- Cola finita, selección vacía/específica, ausencia de configuración, pausa,
  reanudación, cancelación, más de un lote fallido y espera sin sondeo.
- Desconexión HTTP con trabajo supervisado, saturación y cierre del lifespan.
- Laboratorio sin escrituras torrent, prompt guardado y configuración temporal.
- Caché neutral, selección manual, temporadas indexadas por número, portadas
  sin llamadas TVDB y salida Torznab con identidad y bytes íntegros.
- Acciones JavaScript del editor ejecutadas con DOM/fetch simulados en Node.
- Regresiones previas de M1–M4, descarga, rehidratación, logs, seguridad y UI.

## Prueba real aislada

Servicios consultados: Sonarr **4.0.20.3014** y Ollama **0.34.4**, modelo instalado
**qwen2.5-coder:7b**. La app se ejecutó mediante su lifespan y transporte ASGI sobre
una base temporal independiente, con una copia de seis snapshots reales del
tracker y una ficha de control. No se consultó nuevamente el tracker en este smoke.

| Comprobación | Resultado |
| --- | --- |
| Worker automático | 7 fichas terminadas: 4 ready, 2 not_found, 1 blocked. |
| Normalización | 7 ready; las 7 conservan temporada desconocida (-1), sin inventarla. |
| Tiempo del lote en repetición | Aproximadamente 16 s; no es un benchmark. |
| Control Gotoubun no Hanayome | Alias acreditado por biblioteca, ID externo 355966. |
| Laboratorio autenticado | Previsualización correcta con Sonarr/Ollama. |
| Lectura de caché | 7 fichas visibles, agrupadas en 3 series identificadas. |
| Publicador Torznab | enclosure y atributo size: exactamente 5.209.240.670 bytes. |
| Preservación | Snapshot original copiado intacto; sin doble escritura en campos legacy. |
| Apagado | Runner/supervisores drenados y referencias app.state liberadas. |

Sonarr recibió solo lecturas. No se crearon series, no se enviaron torrents a
qBittorrent, no se descargaron modelos y no se modificó la persistencia original.
Los estados sin coincidencia/revisión son terminales válidos, no fallos del proceso.
La muestra no acredita precisión general de las identidades ni temporadas.

## Reproducir la suite aislada

Requiere el entorno Python del proyecto y Node para los contratos frontend.
Desde la raíz, con el entorno virtual activado:

```bash
python -W error::ResourceWarning - <<'PY'
import os, tempfile, unittest, logging
from unittest.mock import patch

logging.disable(logging.CRITICAL)
with tempfile.TemporaryDirectory(prefix='kitsunarr-tests-') as root:
    os.environ['KITSUNARR_DATA_DIR'] = root + '/data'
    os.environ['KITSUNARR_SECRETS_DIR'] = root + '/secrets'
    with patch('socket.socket.connect', side_effect=AssertionError('Red prohibida')):
        result = unittest.TextTestRunner().run(
            unittest.defaultTestLoader.discover('tests'))
    from core.database.engine import engine
    engine.dispose()
    logging.shutdown()
    raise SystemExit(not result.wasSuccessful())
PY
```

Para verificación manual, usar DB nueva/aislada con credenciales de pruebas:

1. Sin Sonarr: comprobar normalización offline y ausencia de peticiones repetidas.
2. Configurar Sonarr: comprobar identificación de un alias conocido, de un título
   ambiguo y de otro inexistente. Revisión/ausencia no deben reintentarse sin motivo.
3. Activar Ollama con un modelo ya instalado: probar carga fría y laboratorio.
   El laboratorio no debe guardar cambios en la ficha.
4. Guardar vínculo y título manuales; reprocesar y comprobar que se conservan.
   Liberar solo identidad y comprobar que no se pierde el título manual, y viceversa.
5. Consultar candidatos o verificar un ID en el editor: no debe vincular hasta
   guardar. Probar cancelación y rechazos de configuración de Sonarr.
6. Rehidratar sin cambiar contenido: no debe invalidar identidad solo por fecha.
   Con contenido efectivo nuevo, revisar que se genera una revisión nueva.
7. Comparar caché y Torznab: identidad acreditada, título neutral y tamaño idéntico;
   ninguna petición al SDK TVDB desde este flujo.
8. Apagar durante una operación y reiniciar: sin trabajos huérfanos ni propiedad
   manual perdida. No ejecutar varios workers Uvicorn sobre la misma cola.

## Límites pendientes

No hay nueva certificación de qBittorrent en M5 ni cierre automático de issues.
Contratos y límites operativos: [identidad M5](../../Sonarr/identification.md).
