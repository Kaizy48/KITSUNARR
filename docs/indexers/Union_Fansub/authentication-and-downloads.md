# Autenticación y descarga de Union Fansub

## Sesión

`IndexerConfig` admite cookie o usuario/contraseña. Los secretos persistentes se
cifran con la clave maestra local. No se devuelve el secreto descifrado a la WebUI.
`test_connection` exige respuesta autenticada reconocible; `login` envía claves al
destino permitido y obtiene sesión. Los callers con renovación la comprueban y
guardan solo si la configuración no cambió durante HTTP.

Un 200 no demuestra autenticación; un 403 no demuestra contraseña incorrecta.
Los [diagnósticos](../../operations/connection-diagnostics.md) distinguen
configuración, transporte, acceso y protocolo sin mostrar cuerpos remotos.

## Metainfo

1. Resolver GUID fuente cerrado desde la ficha local, no una variante ni una URL
   arbitraria aportada por el cliente.
2. Abrir cliente HTTP de la operación e incorporar sesión tracker.
3. Probar `download.php?torrent=<id>`. Si Union Fansub redirige a
   `aviso.php?torrent=<id>` en su propio host y para el mismo ID, confirmar una
   vez con `download.php?torrent=<id>&aviso=1` por HTTPS. La URL del aviso puede
   llegar por HTTP. La solicitud de confirmación se construye localmente.
   Si el intento falla, probar `download.php?id=<id>`. Se mantienen los límites
   de redirección y las cookies solo se envían al host del tracker por HTTPS.
4. Rechazar HTML/login y validar bencode como metainfo con límites.
5. Devolver bytes: el proxy calcula infohash y sirve el archivo; una acción
   explícita diferente puede enviarlo a qBittorrent.

`TorrentDownloadError` ofrece errores locales seguros. El endpoint traduce fallos
de origen sin filtrar respuestas privadas. `services/torrent/metainfo.py` también
valida metainfo. Los enlaces Torznab requieren autenticación KITSUNARR y ficha
local; el feed efímero no crea una descarga especial para fichas no persistidas.

`tests/test_download_contract.py` cubre autenticación, GUID, errores y binarios.
Los tests del parser distinguen HTML de login; la suite aislada no descarga
torrents privados.
