# Archivos de la raíz y empaquetado

## Archivos necesarios

| Archivo | Uso comprobado |
| --- | --- |
| `main.py` | Entrada FastAPI, lifespan, middleware, routers y Uvicorn local. |
| `VERSION` | Número de versión instalado y anunciado por cada rama. CI lo valida también en builds de tag. |
| `requirements.txt` | Dependencias directas fijadas; usa las restricciones transitivas del lock. |
| `requirements.lock.txt` | Restricciones transitivas para instalación local, CI y Docker. |
| `dockerfile` | Imagen Python 3.12; su ruta en minúsculas está referenciada por CI. |
| `docker-compose.yml` | Servicio, imagen, volúmenes persistentes y puerto publicado. |
| `.env.example` | Ejemplo sin secretos para puerto, directorio persistente y zona horaria. |
| `.gitignore` | Excluye datos, secretos, entornos, generados y contexto privado. |
| `.dockerignore` | Excluye datos, secretos y otros archivos del contexto de build. |
| `README.md` | Entrada pública del proyecto; el índice técnico la amplía. |
| `LICENSE.txt` | Texto de licencia GNU GPL versión 3. |
| `contexto.md` | Referencia privada de arquitectura y trabajo, excluida de Git. |

### Por qué se conserva VERSION

GitHub informa de la versión **disponible**, pero no conoce qué código ejecuta una
instalación local. `core/app/version.py` obtiene la versión instalada por orden:
`KITSUNARR_APP_VERSION`, alias `APP_VERSION`, `VERSION`, respaldo del código si
falta el archivo o el valor es inválido. SHA y canal completan esa identidad.

La ejecución fuente, el build manual y los builds CI siguen `VERSION`. El tag de
una release debe coincidir con ese número. El comprobador lee el archivo remoto
en `main` y `develop`, usando el SHA correspondiente para vincularlo a las notas
del commit. Véase [despliegue](../operations/deployment.md).

## Directorios

| Directorio | Función |
| --- | --- |
| `api/` | Rutas HTTP. |
| `core/` | Infraestructura, modelos, portabilidad, indexadores y worker. |
| `services/` | Integraciones y aplicación. |
| `templates/`, `static/` | Interfaz Jinja, estilos, scripts y recursos. |
| `tests/` | Pruebas y fixtures sintéticos/HTML de contrato. |
| `docs/` | Contratos por subsistema e historial de verificación separado. |
| `.github/` | CI/build/publicación y plantilla de reporte. |
| `data/` | SQLite, logs y arte reconstruible, fuera de Git. |
| `secrets/` | Clave maestra, fuera de Git. |
| `venv/`, `__pycache__/` | Dependencias y bytecode ignorados y reconstruibles. |
| `.git/` | Metadatos del repositorio. |
| `.agents/`, `.codex/`, `.aws/` si existen | Herramientas locales; no son módulos de la app. |

`.env` es local y opcional; no versionar claves. Cambiar rutas después de importar
engine/cifrado no cambia las instancias ya creadas.

## Limpieza conservadora

Se retiró `templates/components/modal_edit.html`: ninguna vista lo incluía y sus
handlers `closeCacheModal`/`saveCacheEdit` no tenían implementación ni consumidores.
La edición vigente utiliza `views/edit_torrent.html` y su script.

Se conservan `views/torrent_lab.html` y `views/torrent_lab.js`: la ruta antigua
redirige a `/cache`, pero contratos de regresión aún consumen el script. Retirarlos
requiere revisar esos consumidores. Un nombre antiguo no demuestra que sobre.

`docs/catalog-portability.md` conserva el enlace del README publicado; el contenido
está en `docs/database/portability.md`.
