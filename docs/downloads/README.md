# Proxy de torrents y hash

`api/downloads/download.py` implementa `/api/download/{guid}_{suffix}`. La ruta
sirve metainfo del tracker; no es un proxy de URL arbitraria ni un cliente BitTorrent.

## Flujo

1. Middleware exige API key KITSUNARR o cookie web válida.
2. El endpoint exige ficha persistida y resuelve GUID fuente cerrado desde sus
   campos; no confunde variantes de presentación con IDs del tracker.
3. Carga sesión/cookie del indexador y pide `download_torrent` al adaptador.
4. Rechaza error/HTML y valida el metainfo. No transforma el contenido del torrent.
5. Calcula/persiste infohash y devuelve binario con cabeceras/nombre seguros.

`services/torrent/metainfo.calculate_metainfo_hash` decodifica `info`, lo codifica
con bencodepy y calcula SHA-1 hexadecimal v1. Esta implementación no es un parser
general de hashes BitTorrent v2 ni garantiza preservar representaciones bencode
no canónicas al reserializar `info`.

Un error de origen se transforma en diagnóstico seguro; jamás se devuelve una
cookie, passkey o cuerpo privado para explicar un 502. Un tamaño tracker válido
no demuestra que la descarga del metainfo haya terminado bien: son operaciones
separadas.

## WebUI y cliente

**Descargar .torrent** utiliza el proxy autenticado. **Mandar al cliente** obtiene
el mismo origen, calcula hash y envía metainfo a qBittorrent. La telemetría usa ese
hash exacto. El endpoint compatible de calcular hash sigue existiendo, aunque no
sea el botón principal de la ficha. Detalle: [qBittorrent](../qBittorrent/README.md).

El feed de validación/RSS sin consulta no crea fichas locales: mantiene el formato
de URL, pero no una descarga efímera para datos no persistidos.

Pruebas: `test_download_contract.py`, `test_qbittorrent_contract.py`,
`test_torznab_contract.py`. No ejecutan descargas reales ni generan tráfico tracker.
