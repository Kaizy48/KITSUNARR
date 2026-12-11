# Seguridad y límites operativos

## Acceso

`main.security_middleware` protege la WebUI con JWT HS256 en cookie
`kitsunarr_session`; Torznab usa API key y la descarga admite API key o cookie.
Setup/Login y estáticos tienen tratamiento público explícito. Argon2 guarda la
contraseña del administrador, no su texto original.

La sesión dura siete días. Logout borra la cookie del navegador; no hay lista de
revocación de JWT emitidos. La cookie actual usa `HttpOnly` y `SameSite=Lax`; no
activa `Secure` expresamente. La seguridad de red/TLS debe resolverla el despliegue.

`POST /api/ui/system/restart` requiere una sesión válida. Tras responder, pide
el apagado de Uvicorn por SIGTERM. El lifespan cierra el worker y sus tareas.
La política de reinicio del supervisor se encarga de volver a arrancar el servicio.

## Secretos y copias

`core/app/encrypt.py` carga/crea `secrets.xml` y un Fernet usado para credenciales.
La misma clave participa en firma de sesión; debe respaldarse con la DB y no
publicarse. `decrypt_secret` conserva compatibilidad devolviendo el valor original
si no descifra: no demuestra que una clave maestra equivocada sea recuperable.

La portabilidad de fichas usa listas cerradas y excluye configuración/secretos.
Su SHA-256 detecta corrupción, **no autoría**. No importar un archivo de origen
desconocido suponiendo que el checksum lo convierte en confiable.

Git y el contexto Docker excluyen credenciales, bases, logs, metainfo descargada
y capturas privadas. La imagen copia una lista explícita de fuentes y recursos
de ejecución. Las pruebas publicadas usan datos inventados y transportes simulados.

## Datos tratados y uso de fuentes

KITSUNARR es autogestionado y organiza metadatos de las fuentes configuradas.
Sirve fichas mediante Torznab, puede guardar carátulas localmente y entrega
metainfo `.torrent` a petición autenticada. El cliente de descargas configurado
gestiona la transferencia de archivos de contenido.

Las consultas y fichas se envían a las integraciones que activa el operador.
Con un proveedor de IA configurado y habilitado, una inferencia puede enviar
título, descripción y candidatos al proveedor seleccionado. El comprobador
de versiones consulta metadatos públicos de GitHub. Las credenciales de servicios
se gestionan localmente y se usan para autenticar frente al servicio correspondiente.

Utiliza fuentes a las que tengas acceso autorizado. Sus condiciones y los permisos
aplicables determinan cómo se pueden tratar, conservar y compartir sus imágenes,
catálogos y metainfo. La WebUI acredita los metadatos de TheTVDB obtenidos a
través de Sonarr y enlaza al proveedor. Véanse
[las condiciones de TheTVDB](https://thetvdb.com/tos) y la
[procedencia de los logotipos](../../static/img/README.md).

## Fronteras remotas

- URLs administrativas Sonarr/qB/Ollama admiten LAN/loopback para uso doméstico,
  con validación; no equivalen a proxies abiertos controlados por datos del tracker.
- Descargas e imágenes tracker validan esquema/host/redirecciones y no reenvían
  cookies a otro origen. Límites de bytes, tiempos y tipos rechazan cuerpos ajenos.
- Sonarr entrega imágenes mediante cliente validado. Las rutas de caché de disco
  son propias, confinadas y no siguen symlinks para leer assets.
- Markdown de actualización pasa por Marked y DOMPurify locales y se restringe
  al modal. Otras vistas escapan texto remoto en su contexto HTML/XML.
- Errores HTTP/proveedor se traducen a códigos locales; no publicar respuestas
  completas, cabeceras privadas, prompts ni URLs autenticadas.

## Logs y exposición

El registro de accesos de Uvicorn está desactivado en Docker y en `python main.py`
para que sus consultas HTTP queden fuera de la salida del servidor. La Consola de
Eventos conserva el logger estructurado de la aplicación. Exportar añade censura
IPv4/IPv6 y aviso; texto libre no reconocido puede seguir conteniendo información
sensible. La [exportación de eventos](../operations/logging.md) exige revisión
manual antes de compartir.

`ProxyHeadersMiddleware` confía actualmente en los proxies (`trusted_hosts="*"`),
y el arranque local permite forwarded headers de cualquier origen. El perímetro
de despliegue debe limitar quién puede acceder directamente al servicio. Esto no
es una garantía de protección de un puerto expuesto públicamente.

Las pruebas aisladas cubren contratos y ataques de regresión concretos; no son
una auditoría externa ni prueban toda política de un proxy instalado por terceros.
