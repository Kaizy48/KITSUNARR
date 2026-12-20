# Entorno, construcción y datos persistentes

## Dependencias

La imagen usa Python 3.12. Instalar `requirements.txt` aplica las restricciones
transitivas de `requirements.lock.txt`; no sustituirlas por instalaciones sin
versión. Node se usa para los contratos de pruebas frontend, no para servir la UI.
`static/vendor/README.md` documenta las bibliotecas locales de Markdown y licencias.

## Variables

| Variable | Efecto |
| --- | --- |
| `KITSUNARR_DATA_DIR` | SQLite, logs y arte; respaldo `data`. Se lee al importar módulos. |
| `KITSUNARR_LOG_LEVEL` | Nivel del log (`INFO` por defecto; `DEBUG` añade el detalle por página, descarte y comparación). |
| `KITSUNARR_SECRETS_DIR` | Directorio de `secrets.xml`; respaldo `secrets`. |
| `KITSUNARR_HOST`, `KITSUNARR_PORT` | Host/puerto de `python main.py`; respaldos `0.0.0.0`/4080. |
| `KITSUNARR_CONFIG` | Interpolación de Compose para montar datos/secretos; no es una ruta leída directamente por el engine. |
| `TZ` | Zona IANA para fechas del tracker/entorno; ejemplo `Europe/Madrid`. |
| `KITSUNARR_APP_VERSION` | Versión instalada explícita, antes de VERSION. |
| `KITSUNARR_BUILD_SHA`, `KITSUNARR_BUILD_CHANNEL` | Identidad de build usada al comparar ramas. |

El módulo de versión acepta también `APP_VERSION`, `BUILD_SHA` y `BUILD_CHANNEL`.
Los secretos de servicios se configuran por la aplicación, no en el ejemplo `.env`.

## Ejecución

`python main.py` usa Uvicorn con recarga para desarrollo. El CMD de Docker
sirve `main:app` en el puerto interno fijo 4080. Ambas entradas desactivan el
registro de accesos de Uvicorn y conservan la Consola de Eventos. El valor
`KITSUNARR_PORT` de Compose selecciona el puerto del host.
La URL interna guardada en Ajustes debe ser alcanzable **desde Sonarr**.

El Compose suministrado monta la misma ruta `KITSUNARR_CONFIG` en `/app/data` y
`/app/secrets`. Otras instalaciones pueden separar esas rutas, conservando ambas.
La coordinación de tareas y pacing espera un único proceso de aplicación.
Para un despliegue nuevo, copia `.env.example` como `.env` y adapta el puerto
y el directorio persistente. Valida la configuración con `docker compose config --quiet`.

Construcción manual de una imagen, sin publicación:

```sh
docker build -f dockerfile -t kitsunarr:local .
```

Si el builder local no alcanza los repositorios de paquetes y el host sí,
comprueba la red del builder. En un host Linux compatible puedes repetir el
build local con `--network=host` para utilizar su conectividad.

Edita `VERSION` con una sola línea `X.Y.Z` antes de construir o preparar una
publicación. Una ejecución fuente y el build manual de arriba toman ese valor.
`KITSUNARR_APP_VERSION` permite indicar una versión explícita en el build o en
el entorno del contenedor. Para identificar un commit, indica también SHA y canal.

El workflow ejecuta la suite con Python 3.12 y Node antes de construir. En
`develop` publica `:develop` y en `main` publica `:latest`. Ambas ramas usan
`VERSION` para la identidad instalada y para los [avisos de nuevas versiones](updates.md).
Los builds de tag publican `:X.Y.Z` con el canal `main`. CI comprueba que el tag
`vX.Y.Z` coincida con el valor de `VERSION`. El build local produce una imagen
en el daemon y el push activa el workflow de publicación.

La imagen copia las entradas de ejecución, los módulos Python, las plantillas y
los recursos estáticos, junto con `VERSION` y la licencia. Los patrones recursivos
de `.dockerignore` excluyen datos locales, credenciales, respaldos y capturas en
el contexto de build. Las pruebas y los documentos se conservan en Git. Para
ejecutar la suite dentro de un contenedor, monta el checkout en solo lectura.

## Cambio de esquema y rollback

La 0.6.1 requiere instalación limpia: añade columnas de partes de temporada, marcas de
final de Sonarr y la caché de hilos del foro. La 0.6.2 solo añade tablas y arranca
sobre una base 0.6.1; las sesiones de la WebUI emitidas antes dejan de valer. No reutilizar SQLite antiguo esperando que
`create_all()` añada columnas/constraints. Respaldar con la app detenida el conjunto
de datos y secretos, conservar la imagen anterior y verificar el respaldo.
Con SQLite activo no basta copiar solo `.db` ignorando WAL/SHM.

Configurar de nuevo la instalación y usar export/import de fichas cuando sea
compatible. Revertir implica recuperar **imagen y datos/secretos anteriores**,
no abrir el esquema nuevo con código viejo. No borrar automáticamente la DB ante
un error de arranque.
