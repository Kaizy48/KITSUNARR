# Arquitectura y ciclo de vida

## Capas

| Capa | Código | Contrato |
| --- | --- | --- |
| Composición | `main.py`, `core/app/background.py` | Construir servicios compartidos, autenticar y poseer tareas hasta su cierre. |
| HTTP | `api/torznab`, `api/downloads`, `api/ui` | Validar solicitudes y devolver XML, JSON, HTML o binarios. |
| Adaptadores | `core/app/indexers`, `services/arr`, `services/torrent`, `services/ai` | Hablar con servicios externos mediante entradas y respuestas validadas. |
| Aplicación | `services/metadata`, `services/catalog_import.py`, `services/artwork` | Orquestar búsquedas, decisiones, catálogo, importaciones y arte. |
| Persistencia | `core/database`, `core/app/catalog_*.py` | Modelos, integridad, transacciones y formato portable. |
| Presentación | `templates`, `static/js`, `static/css` | Acciones sobre contratos del backend, sin acceso directo a secretos. |

El [mapa de módulos](../reference/modules.md) relaciona cada archivo con su
responsabilidad. Las dependencias están fijadas en `requirements.txt` y el lock;
no hay un proceso de compilación JavaScript para servir la interfaz.

## Arranque

1. Importar módulos configura logging, prepara el engine SQLite y carga la clave
   maestra. Algunos crean directorios o el archivo de secretos al importarse:
   el entorno aislado debe establecerse **antes** de ese paso.
2. `main.lifespan` llama a `create_db_and_tables()`, crea configuración y API key
   local si faltan. Sin administrador se ofrece Setup.
3. Construye `SonarrCatalog`, `CatalogTasks`, `SearchJobs`, `IdentityAI`,
   `IdentityRunner`, `ArtworkResolver`, `HealthState` y `CatalogImportJobs` en
   `app.state`. Las acciones de identidad tienen supervisor propio.
4. Inicia sondas de conexión, `ForumDiscovery` y worker de identidad/normalización.
   Construir catálogo y arte no descarga la biblioteca completa.
5. FastAPI atiende peticiones bajo el middleware de seguridad.

`main.py` incluye Torznab directamente y también a través de `api/ui/router.py`.
Esta duplicidad de composición existe en el código; el inventario documental
muestra una vez cada declaración y no cambia su registro.

## Propiedad de tareas

| Recurso | Dueño | Fin de vida |
| --- | --- | --- |
| Búsquedas | `SearchJobs` | Resultado/expiración; HTTP puede dejar de esperar sin abandonar el productor. |
| Catálogo | `CatalogTasks` | Referencia hasta terminar, deduplicación por clave y admisión acotada. |
| Identidad/inferencia | `IdentityRunner` y supervisor propio | Procesamiento exclusivo; lotes y acciones explícitas mantienen su ámbito. |
| Descubrimiento de foro | `ForumDiscovery` | Cola de 16 y consumidor único; no crawler recursivo. |
| Rehidratación | `api/ui/torrents.py` | Un activo y un resultado terminal, sin historial creciente. |
| Importación | `CatalogImportJobs` | Un trabajo y último resultado; cierre cancela/espera la tarea poseída. |
| Sondas | Tarea `run_checks` del lifespan | Cancelada y esperada al apagar. |
| Arte | `ArtworkResolver`/`ArtworkCache` | I/O bajo demanda; liberar RAM al cerrar, disco reconstruible. |

El cierre detiene búsquedas y foro, importaciones y sondas, worker y rehidratación,
supervisores de identidad/catálogo y referencias/cachés. Las escrituras SQLite
iniciadas se drenan: cancelar no significa abandonar un thread en transacción.

## Concurrencia y consistencia

`catalog_session` abre/cierra sesiones y delimita transacciones. Las escrituras
reservan `BEGIN IMMEDIATE`; `database_call` lleva trabajo SQLite síncrono fuera
del event loop y espera su salida incluso ante cancelación. Los servicios leen
snapshots de configuración/entradas antes de HTTP y vuelven a contrastarlos al
escribir, rechazando respuestas de revisiones antiguas.

El worker se despierta tras cada commit útil. **50 es el máximo de lote, no la
cantidad necesaria para comenzar.** Los terminales no reintentan la misma evidencia;
una hipótesis nueva útil o acción explícita puede reabrirlos. La temporada se
normaliza independientemente de acreditar la serie.

Los locks, colas y pacing en RAM son por proceso. El despliegue previsto es
**un proceso Uvicorn**. SQLite protege su transacción, pero no coordina los
supervisores de varias réplicas.

## Fronteras

- Snapshot tracker, decisiones manuales y proyecciones tienen escritores distintos.
- La biblioteca Sonarr es autoridad automática; lookup general queda para acciones
  explícitas de metadatos.
- El foro aporta evidencia invalidable. Secuela no significa temporada +1.
- Éxito de transporte no acredita identidad ni cobertura de episodios.
- Exportación, cachés de arte y telemetría no sustituyen una copia consistente de
  la base de datos y su clave maestra.
