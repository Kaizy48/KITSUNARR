# Backend y fronteras HTTP

## Composición

`main.py` construye FastAPI y su middleware. `api/ui/router.py` agrupa las rutas;
cada módulo define sus formularios y traduce errores de su servicio. El
[inventario de endpoints](routes.md) enlaza declaración, método y ruta. Es una
referencia de navegación: los modelos Pydantic y las funciones del código fijan
el contrato preciso de payload/respuesta.

| Frontera | Respuesta | Autenticación habitual |
| --- | --- | --- |
| `/api` | XML Torznab: caps, resultados o error | API key local en query. |
| `/api/download/...` | Metainfo validado o JSON de error | API key local o cookie web válida. |
| `/api/ui/...` | JSON, imágenes, exportaciones | Cookie de sesión, salvo rutas públicas explícitas. |
| Vistas | HTML Jinja/redirect | Cookie; Setup/Login según estado local. |
| `/static/...` | Recursos estáticos | Público. |

La lista pública del middleware incluye Setup, Login y sus endpoints.
`POST /api/ui/system/restart` requiere sesión de WebUI y solicita el apagado
ordenado del proceso. Véase [seguridad](../security/README.md).

## Configuración

`system.py` administra bloques generales, API key, Radarr y qBittorrent;
`sonarr.py` separa guardar, probar, URL interna y registrar. `indexers.py`
administra tracker/habilitación/test. `ai.py` configura IA, cuotas y laboratorio.
`artwork.py` gestiona la política de imágenes.

Guardar un bloque no demuestra conectividad. Probar un formulario no implica
guardarlo. Registrar el indexador valida Sonarr, URL interna accesible desde Arr
y tracker habilitado; los errores identificables tienen códigos específicos.
La WebUI guarda solo bloques modificados y conserva los que fallen; no hay una
transacción distribuida que abarque todos los endpoints de Ajustes.

## I/O y errores

Los servicios nuevos separan la lectura SQL, el HTTP y el commit validado. Las
sesiones cortas usan `catalog_session`/`database_call`; algunos handlers pequeños
de configuración/autenticación todavía usan `Session` directamente. Los handlers
históricos de indexadores y regeneración de API key conservan además sesiones
durante HTTP; no se han refactorizado en esta organización documental. La existencia
de una función `async` no implica que todo su cuerpo sea I/O asíncrono.

Errores tipados de integración se traducen a mensajes locales sin payload remoto.
La excepción global devuelve un 500 genérico y registra traza saneada. Una consulta
parcial con datos confirmados no se presenta como éxito completo ni como una
lista vacía que oculte un fallo. `HTTP 202` de importación/sondas indica aceptación,
no finalización del trabajo.

## Acciones con efecto

Borrado/edición local, regenerar API key, rehidratar, importar, añadir una serie a
Sonarr, registrar indexador y enviar `.torrent` a qB son operaciones distintas.
El backend no convierte una lectura del catálogo en alta remota o descarga.
La [arquitectura](../architecture/README.md) documenta quién posee las tareas
supervisadas y cómo se cancelan/drenan.
