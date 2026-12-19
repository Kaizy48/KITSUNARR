# qBittorrent: sesión, envío y telemetría

`services/torrent/qbittorrent.py` encapsula WebAPI v2; `api/ui/torrents.py` conecta
sus resultados con las fichas. Configuración y prueba de conexión están en
`api/ui/system.py`. No se modifica qB por consultar el catálogo.

## Sesión

Login usa URL administrativa normalizada y usuario/contraseña guardados. La caché
de sesión es O(1), ligada a URL, usuario y huella de contraseña; no conserva un
diccionario indefinido por cuenta. Admite cookies de sesión reconocidas por
versiones distintas (`SID`/`QBT_SID`) y reautentica una vez ante rechazo de sesión.
Probar conexión contrasta login y versión, sin enviar un torrent.

Los errores diferencian configuración, autenticación, prohibición, timeout,
transporte y protocolo. Un 403 por proxy/política no se atribuye automáticamente a
contraseña incorrecta. Las credenciales no aparecen en DTO, logs ni nombres.

## Acciones

| Función | Efecto |
| --- | --- |
| `test_qbittorrent_connection` | Login y lectura de versión; no inicia descargas. |
| `add_torrent` | POST multipart del metainfo original a `/torrents/add`; inicia según configuración qB. |
| `get_torrent_telemetry` | GET `/torrents/info` por hash y coincidencia exacta de la respuesta. |
| `get_tracker_failure` | GET `/torrents/trackers` de un torrent en marcha; devuelve el mensaje del tracker si ninguno funciona. |
| `stop_torrent` | Detención de un hash para verificaciones; usa contrato stop de qB 5.x, sin botón WebUI. |
| `get_all_unionfansub_torrents` | Lista torrents válidos del cliente; el nombre es histórico y **no filtra por tracker**. |

El alta no impone carpeta/categoría por defecto propia; qB decide según su
configuración. Aceptar el POST no sustituye comprobar después la presencia/estado.

## Estado local

Se proyectan progreso, estado, velocidades, ETA, seeds/peers y ratio del cliente.
Son datos distintos de las semillas/pares del tracker. `None` significa ausencia
confirmada por una respuesta válida; un fallo de transporte conserva diagnóstico
y no borra métricas previas como si el torrent hubiera desaparecido.

### Aviso del tracker

Con el torrent en marcha, la telemetría consulta también sus trackers. Hay aviso si
ninguno funciona (estado 2) y alguno falla (estado 4 o superior).
No cuentan DHT, PeX ni LSD (nivel negativo), ni los que se están actualizando, y el
texto del mensaje nunca decide. Parado o en cola no se consulta nada.

El mensaje se muestra sin enlaces (`[enlace oculto]`) ni cadenas de 32 caracteres o
más (`[clave oculta]`), porque la URL de anuncio lleva el passkey, y con 200
caracteres como máximo. Un mensaje vacío se muestra como «El tracker no dio más
detalles». Si falla la consulta de los trackers, el resto de la telemetría sigue
igual.

Hashes aceptados por telemetría son hexadecimales de 40/64 caracteres. El hash
calculado por el helper actual de metainfo es v1; admitir 64 caracteres en el
cliente no convierte ese helper en implementación de v2.

Pruebas principales: `test_qbittorrent_contract.py`, `test_download_contract.py`,
`test_connection_diagnostics.py`, `test_connection_checks_periodic.py`.
