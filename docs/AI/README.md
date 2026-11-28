# Identificación asistida por IA

## Responsabilidades

| Módulo | Función |
| --- | --- |
| `services/metadata/identity.py` | DTO de candidatos, prompt y respuesta estricta, comparación determinista. |
| `services/ai/identity.py` | Adaptadores HTTP Ollama, OpenAI y Gemini; sin SQL. |
| `services/ai/runtime.py` | Configuración efectiva, cuotas atómicas, exclusión y carga fría. |
| `services/metadata/identity_runner.py` | Orquesta selección, confirmación Sonarr y normalización. |
| `api/ui/ai.py` | Guardado, laboratorio, selección explícita, límites y consumo. |

El motor no descubre identidades libremente: elige un ID de una **lista cerrada**
o devuelve ausencia de selección. Recibe título original, variantes relevantes,
contexto de anime y descripción del tracker, no instrucciones confiables desde
contenido remoto. La respuesta se valida antes de usarla y no acredita biblioteca
ni temporada sin las comprobaciones del runner.

## Activación y modos

El worker usa IA solo con `is_enabled` e `is_automated`. Acciones IA explícitas
requieren activación, pero no automatización global. Sin IA, el identificador
determinista compara candidatos de la biblioteca Sonarr. Un resultado `null` de
IA no se sustituye silenciosamente por el candidato más parecido.

El laboratorio permite preview sin persistir la elección; aplicar selección o
volver al automático son acciones diferentes. Una selección de GUIDs no consume
la cola global. Las decisiones manuales se protegen con propiedad y revisión.

## Transporte y recursos

- Ollama utiliza `/api/chat` con un modelo ya instalado, sin descargar modelos.
  Plazo frío 300 s y caliente 120 s; `keep_alive` solicitado de 5 min no demuestra
  que el servidor siga conservando el modelo en memoria.
- OpenAI/Gemini usan adaptadores con destinos/modelos validados. Una respuesta
  fallida no se reenvía automáticamente como otra inferencia posiblemente cobrada.
- JSON estricto, máximo 64 KiB de respuesta, sin redirecciones ni proxy del entorno.
  Clientes/streams se cierran también al cancelar.
- La inferencia compartida tiene admisión exclusiva. Código de configuración,
  autenticación, modelo, cuota, timeout, transporte y protocolo se distingue sin
  publicar credenciales ni respuestas completas.

## Límites

`AIModel` conserva consumo por `provider:model`. `reserve_quota` reserva antes de
HTTP bajo `BEGIN IMMEDIATE`: RPM, TPM **estimados** y peticiones diarias. Cada cero
significa sin límite; aplica también a Ollama. El coste local usa el tamaño de
mensajes más presupuesto de salida: no es una factura ni un tokenizer exacto.

Ventana de minuto de 60 s y día UTC. Petición denegada no contacta al proveedor;
una reserva enviada consume aunque falle la red. `quota_snapshot` calcula consumo
y pausa vigente sin inferir ni escribir. Reiniciar contadores no modifica límites;
guardar un modelo no debe pisar ediciones tardías de la WebUI.

Los ping cloud de salud consultan acceso al modelo sin generación; la sonda
Ollama usa una inferencia real y respeta los mismos límites.

Detalle del flujo: [identificación](../Sonarr/identification.md).
Pruebas: `test_identity_m5.py`, `test_identity_flow_m5.py`,
`test_identity_runtime_m5.py`, `test_settings_polish.py`, `test_connection_checks_periodic.py`.
