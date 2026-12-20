# Documentación técnica de KITSUNARR

Referencia del código 0.6.2. KITSUNARR convierte resultados de un tracker en
releases Torznab para Sonarr, conserva fichas locales y completa su identificación
en segundo plano. **Sonarr es la autoridad de identidad y numeración**; el tracker
aporta el contenido. Los datos TheTVDB llegan a través de Sonarr, sin conexión
directa ni clave propia de TheTVDB.

## Lectura por áreas

| Área | Contenido |
| --- | --- |
| [Arquitectura](architecture/README.md) | Capas, arranque, recursos y concurrencia. |
| [Raíz del repositorio](architecture/repository-root.md) | Entradas, dependencias, VERSION y empaquetado. |
| [Mapa del código](reference/modules.md) | Todos los módulos propios de backend, frontend, plantillas y pruebas. |
| [Backend y API](backend/README.md) | Fronteras HTTP, configuración e [inventario de rutas](backend/routes.md). |
| [Base de datos](database/README.md) | Modelos, estados, relaciones y transacciones. |
| [Portabilidad](database/portability.md) | Exportación de fichas e importación supervisada. |
| [Indexadores](indexers/README.md) | Registro, interfaz, ritmo y deduplicación. |
| [Union Fansub](indexers/Union_Fansub/README.md) | [Raspado](indexers/Union_Fansub/scraping.md), [autenticación y descarga](indexers/Union_Fansub/authentication-and-downloads.md), [foro](indexers/Union_Fansub/forum.md). |
| [Búsqueda y Torznab](search/README.md) | Peticiones, aliases, prefiltro, plazos y publicación. |
| [Sonarr](Sonarr/README.md) | Cliente, catálogo, identificación, temporadas y alta de series. |
| [IA](AI/README.md) | Proveedores, contrato de elección, cuotas y laboratorio. |
| [Descargas](downloads/README.md) | Proxy de metainfo, GUID fuente y cálculo de hash. |
| [qBittorrent](qBittorrent/README.md) | Sesión, envío al cliente y telemetría. |
| [Arte](artwork/README.md) | Fuentes y modos de peticiones, RAM o disco. |
| [WebUI](WebUI/README.md) | Bibliotecas, fichas, navegación y [Ajustes](WebUI/settings.md). |
| [Operación](operations/README.md) | Despliegue, versiones, eventos y conexiones. |
| [Seguridad](security/README.md) | Sesiones, secretos y recursos remotos. |
| [Pruebas](testing/README.md) | Ejecución aislada, cobertura y [herramientas de barrido](testing/barrido.md). |
| [Novedades 0.6.2](releases/0.6.2.md) | RSS propio, últimas subidas, prioridad de Sonarr y especiales; se actualiza sobre la 0.6.1. |
| [Novedades 0.6.1](releases/0.6.1.md) | Worker determinista refinado; requiere instalación limpia. |
| [Novedades 0.6.0](releases/0.6.0.md) | Cambios funcionales y condiciones de actualización. |

## Recorrido de una ficha

1. Torznab resuelve serie y aliases en Sonarr; una búsqueda interactiva conserva
   literalmente el texto escrito.
2. El prefiltro compara títulos del listado antes de solicitar detalles. Las
   fichas cacheadas no vuelven a rasparse.
3. Cada ficha nueva válida se guarda y despierta al worker. Las recomendaciones
   de consulta son hipótesis, nunca vínculos automáticos.
4. El worker reúne candidatos de la biblioteca Sonarr, elige con reglas o IA y
   confirma serie/episodios antes de acreditar la identidad local.
5. La normalización contrasta temporadas, archivos y evidencias de foro.
   Temporada desconocida es `-1`; `0` corresponde a especiales.
6. Torznab y WebUI proyectan las decisiones confirmadas al leer, sin destruir
   el título original del tracker ni las decisiones manuales.
7. El proxy descarga y valida el `.torrent`; la WebUI también puede enviarlo al
   cliente y consultar su estado por hash.

La respuesta HTTP tiene un plazo propio y el productor puede continuar después.
Las consultas vacías/de comprobación producen XML sin guardar fichas ni activar
identificación. Véase el [flujo completo](search/pipeline.md).

## Datos y mantenimiento

**La 0.6.2 arranca sobre una base 0.6.1** (solo añade tablas); desde la 0.6.0 hace
falta una base nueva. `create_all()` no migra una instalación anterior.
Respaldar datos y secretos conjuntamente antes de actualizar. La portabilidad de
fichas no exporta configuración ni claves.

Los documentos por área describen contratos vigentes; los cambios entre versiones
están en las notas de cada versión, en `releases/`; la última es la [0.6.2](releases/0.6.2.md).

Desde la raíz, con dependencias instaladas y Node disponible:

```sh
PYTHONDONTWRITEBYTECODE=1 python tests/run_isolated.py
```

El runner prepara datos y secretos temporales antes de importar la app, bloquea
conexiones de red y cierra recursos al terminar.
