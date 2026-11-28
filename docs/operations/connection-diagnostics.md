# Diagnóstico de conexiones

Los botones de prueba y el registro Sonarr devuelven códigos estables y mensajes
locales con acciones de revisión. No devuelven cuerpos HTTP, cookies, claves ni
texto arbitrario de excepciones/proveedores. Guardar configuración no acredita
que la conexión funcione; probar no guarda los campos del formulario.

## Sonarr y URL interna

Hay dos conexiones diferentes:

| Dirección | Configuración | Verificación |
| --- | --- | --- |
| KITSUNARR → Sonarr | URL y API key de Sonarr | GET `api/v3/system/status`, nombre y versión compatibles |
| Sonarr → KITSUNARR | URL interna y API key de KITSUNARR | Validación del indexador por Sonarr durante el registro |

`api/ui/sonarr.py` comprueba primero la URL interna **guardada**. Su ausencia o
formato inválido impide iniciar el registro, sin sustituirla por `localhost`.
Después prueba el destino Sonarr y solo entonces llama al manager de registro.
No intenta demostrar accesibilidad desde Sonarr haciendo un GET desde KITSUNARR:
las redes y los DNS pueden ser distintos, especialmente entre contenedores.

| Código | Observación y revisión |
| --- | --- |
| `internal_url_missing` | Configurar y guardar la dirección de KITSUNARR que ve Sonarr. |
| `internal_url_invalid` | Revisar esquema, host, puerto y subruta; sin claves/query. |
| `sonarr_url_missing`, `sonarr_key_missing` | Completar y guardar el campo correspondiente. |
| `auth` | HTTP 401/403: revisar API key Sonarr y permisos del proxy. No demuestra por sí solo una clave incorrecta. |
| `sonarr_endpoint` | Status devolvió 404: revisar URL/puerto/subruta/proxy. |
| `protocol` | Respuesta incompatible o HTML: revisar destino y versión/formato. |
| `timeout`, `unavailable` | Disponibilidad, red y destino desde KITSUNARR. |
| `redirect` | Configurar directamente la URL final. No se reenvía la clave. |
| `internal_url_unreachable` | Sonarr rechazó campos `baseUrl`/`apiPath` al probar Torznab; revisar acceso desde Sonarr, proxy y respuesta del indexador. No se asegura que la IP sea la única causa. |
| `indexer_key` | Sonarr rechazó la clave del **indexador KITSUNARR**, distinta de la API key Sonarr. |
| `indexer_rejected` | Validación remota no identificable por un campo reconocido. |
| `unconfirmed` | Escritura remota ambigua; revisar estado antes de repetir. |

El manager solo interpreta `propertyName` de errores de validación acotados; nunca
publica `errorMessage` o `attemptedValue`. Mantiene la confirmación por GET y la
política de máscaras. El preflight tiene el límite M3 de 30 s; el registro conserva
su plazo separado de 90 s. No hay reenvío automático de POST/PUT.

## qBittorrent

`test_qbittorrent_connection` fuerza un login y comprueba `/api/v2/app/version`.
Aceptar únicamente un HTTP 204 podría confundir otro servicio con qBittorrent.
Se distingue falta de campos, credenciales rechazadas (`Fails.`), acceso prohibido
o bloqueo, timeout, red/5xx y formato/endpoint incompatible. Un 403 no se presenta
como prueba concluyente de contraseña incorrecta.

La máscara solo permite probar la URL y usuario guardados. Cambiarlos exige
introducir de nuevo la contraseña. Se conserva el login compatible (`None` ante
fallo para los callers anteriores), sesiones SID/QBT_SID y telemetría existentes.
No se añaden controles de descarga ni se cambia el comportamiento de guardar.

## IA

El ping comprueba proveedor/modelo/campos y URL Ollama antes de llamar al adapter.
Clasifica autenticación/permisos, cuota, modelo/endpoint, transporte, timeout y
respuesta incompatible. Un modelo que devuelve JSON incorrecto no implica una
conexión fallida. Cambiar de proveedor con clave enmascarada exige reintroducirla.

## Pruebas y referencias

`tests/test_connection_diagnostics.py`, `tests/test_sonarr_config_contract.py` y
`tests/arr/test_arr_registration.py`: respuestas sintéticas, campos requeridos,
preflight, máscaras, separación DB/red y ausencia de secretos en mensajes.
La ejecución aislada se describe en [cliente Sonarr](../Sonarr/client.md).

Contratos consultados: [ProviderControllerBase de Sonarr 4.0.19.2979](https://github.com/Sonarr/Sonarr/blob/v4.0.19.2979/src/Sonarr.Api.V3/ProviderControllerBase.cs),
[WebAPI qBittorrent](https://github.com/qbittorrent/qBittorrent/wiki/WebUI-API-%28qBittorrent-5.0%29),
[excepciones HTTPX](https://www.python-httpx.org/exceptions/),
[errores Ollama](https://docs.ollama.com/api/errors),
[errores Gemini](https://ai.google.dev/gemini-api/docs/troubleshooting) y
[errores OpenAI](https://developers.openai.com/api/docs/guides/error-codes).
