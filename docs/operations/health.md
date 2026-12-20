# Requisitos, notificaciones y pruebas de conexión

`services/health.py` separa configuración local, resultados de formularios y
últimas sondas de configuración guardada. Su snapshot local dura 5 s y leerlo no
contacta proveedores ni genera tokens.

Sin Sonarr o sin indexador habilitado hay aviso crítico. URL interna ausente,
tracker con prueba fallida o IA activa incompleta generan avisos específicos.
qB es opcional; ausencia no significa avería del indexador. Con el tracker
marcado como caído aparece el aviso crítico «El tracker no responde» y el
snapshot incluye `tracker_availability` (desde cuándo, motivo y segundos hasta
la próxima sonda), leído de memoria sin red. La prueba de conexión del indexador
devuelve entonces `tracker_unavailable` y no renueva la sesión. Las capacidades de
búsqueda, identificación, registro, cliente e IA se representan por separado.
`recent_feeds` resume, por indexador, el calendario de las últimas subidas
(intervalo, última y próxima consulta y código del último error); de él
sale el indicador RSS de la cabecera.

## Sondas

`services/connection_checks.py` inicia una ronda tras unos 30 s y repite cada
ocho horas después de la ronda. `POST /api/ui/system/health/check` solicita otra
de forma asíncrona; el estado indica pendiente/en ejecución. Probar cada servicio
aplica su configuración y distingue no configurado/desactivado de fallo.

| Servicio | Prueba |
| --- | --- |
| Indexador | Método existente `test_connection`; renovación de login acotada y guardada solo si no cambió configuración. |
| Sonarr | Estado/versión por cliente API. |
| qBittorrent | Login y versión si está configurado. |
| Ollama | Inferencia diagnóstica real por el runtime compartido; respeta cuotas/carga fría. |
| OpenAI/Gemini | Acceso al modelo sin inferencia ni consumo de tokens de generación. |

La ronda comprueba entradas vigentes después de HTTP. Un error en un servicio
no impide probar los restantes. Hay cuatro slots de resultados, sin historial
creciente; último intento y último éxito tienen timestamps distintos.

## Presentación

El triángulo superior siempre está visible, rojo/naranja/verde según avisos, y
abre un panel amplio con estado y acciones de configuración. Los avisos de nueva
versión conservan su sistema separado. Los resultados de un formulario no
acreditan que esos valores estén guardados.

Pruebas: `test_tracker_availability.py`, `test_connection_checks_periodic.py`, `test_connection_diagnostics.py`,
`test_feedback_m9.py`, `test_webui_m9.py`.
