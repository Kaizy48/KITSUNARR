# Operación y diagnóstico

| Área | Documento |
| --- | --- |
| Entorno, Docker, datos y rollback | [Despliegue](deployment.md) |
| Versión instalada, GitHub, caché y Markdown | [Actualizaciones](updates.md) |
| Eventos, correlación, rotación y exportación | [Logging](logging.md) |
| Requisitos y sondas periódicas/manuales | [Salud](health.md) |
| URL interna, destino, API key y errores | [Diagnóstico de conexiones](connection-diagnostics.md) |
| Rehidratar fichas | [Rehidratación](rehydration.md) |

Configuración guardada, última prueba exitosa y estado del trabajo son conceptos
distintos. Un icono sin errores locales no sustituye la prueba de conexión de la
integración ni confirma una descarga.

No hay migrador de esquema ni borrado automático. El arte es reconstruible;
SQLite y la clave maestra no lo son. El [formato portable](../database/portability.md)
sirve para fichas, no para restaurar una instalación completa.
