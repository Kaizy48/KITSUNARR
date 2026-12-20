<p align="center">
  <img src="static/img/Kitsunarr-logo-512x512.png" alt="Kitsunarr Logo" width="200"/>
</p>

<h1 align="center">Kitsunarr</h1>

<p align="center">
  <strong>Indexador Torznab inteligente para trackers de anime</strong><br>
  El puente entre trackers de anime y Sonarr
</p>

<p align="center">
  <a href="https://github.com/Kaizy48/KITSUNARR/wiki">Wiki</a> ·
  <a href="docs/README.md">Documentación técnica</a> ·
  <a href="docs/releases/0.6.2.md">Novedades 0.6.2</a> ·
  <a href="https://github.com/Kaizy48/KITSUNARR/issues">Reportar un problema</a>
</p>

---

### 🦊 ¿Qué es Kitsunarr?

**Kitsunarr** es una aplicación self-hosted que conecta trackers de anime sin soporte para el ecosistema *arr con **Sonarr**, mediante el protocolo **Torznab**.

A diferencia de un proxy de indexadores convencional, Kitsunarr no se limita a reenviar los títulos del tracker. Los **identifica contra tu biblioteca de Sonarr** y los publica con el nombre oficial de la serie, su TVDB ID y la temporada cuando hay evidencia suficiente. Así Sonarr puede reconocer y descargar releases que de otra forma rechazaría con `Unable to parse release` o `Unknown Series`.

```
Sonarr ──consulta──▶ Kitsunarr ──busca por frase──▶ Tracker (y su foro)
   ▲                    │
   │                    ├─ identifica la serie con tu biblioteca de Sonarr
   │                    ├─ resuelve la temporada (título, archivos, foro)
   └───── feed RSS ◀────┘  publica: Nombre oficial S01 [tvdb-ID] [técnica]
```

---

######### 🧪 ESTADO DEL PROYECTO #########

* **Versión actual:** `0.6.2` (beta). Novedades en las [notas de la 0.6.2](docs/releases/0.6.2.md).
* **Tracker soportado:** Union Fansub.
* **Aplicación Arr soportada:** Sonarr (v3 y v4). Los controles de Radarr se mantienen, pero Kitsunarr solo publica categorías de TV y Anime.
* **Uso recomendado:** empieza con la **búsqueda interactiva** de Sonarr y contrasta los resultados antes de dejar activos RSS y la búsqueda automática.
* **¿Encuentras un error?** Abre una [issue](https://github.com/Kaizy48/KITSUNARR/issues) con la versión, el GUID de la ficha (`UNF-xxxxx`), la temporada buscada, el título publicado y el motivo de rechazo que muestra Sonarr.

> [!IMPORTANT]
> **Desde la 0.6.1, la 0.6.2 se actualiza sin instalación limpia.** Desde la 0.6.0 o la 0.5.0 sigue siendo necesaria una instalación limpia: el esquema cambió en la 0.6.1 y no hay migración automática. Consulta [Actualizar a la 0.6.2](#-actualizar-a-la-062) antes de cambiar de versión.

---

######### 🔎 CÓMO FUNCIONA UNA BÚSQUEDA #########

1. **Sonarr pregunta** por una serie (por TVDB ID o por texto). Las búsquedas de un episodio suelto se responden desde la caché, porque en el tracker solo se suben temporadas completas, partes y especiales; si la serie no se ha buscado entera en las últimas 6 horas, se lanza en segundo plano una única búsqueda de la serie completa. Las peticiones de Sonarr pasan por delante de cualquier otra tarea que esté usando el tracker.
2. **Kitsunarr amplía la búsqueda** con el nombre y todos los alias que Sonarr conoce de esa serie, cada uno como frase exacta (y variantes cortas de reserva), solo en categorías de anime y sin torrents muertos.
3. **Prefiltro local:** descarta en el listado los títulos que no se parecen a la consulta antes de abrir ninguna ficha, para no cargar el tracker, y deja de paginar cuando las páginas ya solo traen otras series. Entre peticiones al tracker hay una pausa fija de 0,5 s.
4. **Guardado progresivo:** cada ficha nueva se guarda en la base local y se identifica en segundo plano mientras sigue la búsqueda.
5. **Identificación:** el worker compara la ficha con las series de tu biblioteca de Sonarr (con reglas deterministas o con IA opcional) y confirma serie, temporadas y episodios antes de vincularla. Si el título está traducido, prueba el «Título original» del hilo del foro; la temporada puede salir también de la cadena de secuelas del foro. Un especial se asigna a su episodio S00 por el título de Sonarr o, si no basta, por el año y la duración que da el hilo del foro.
6. **Publicación:** Sonarr recibe el título reescrito. Si la búsqueda tarda más de lo que Sonarr espera, recibe lo que ya está listo y Kitsunarr sigue trabajando para la siguiente consulta. Si el tracker está caído, responde con lo que ya tiene en caché.

Ejemplo de título publicado:

```
[Union Fansub | Fansub] The Quintessential Quintuplets S02 [tvdb-355966] [HEVC, 1080p (Blu-ray)] [Audio: Japanese] [Subs: SUBESPCAST, SUBENG] [MKV]
```

* `[tvdb-ID]` solo aparece cuando la serie está confirmada.
* `Snn` va justo tras el nombre y solo aparece cuando la temporada tiene evidencia suficiente; si es desconocida no se añade marcador.
* Una **parte de temporada** se publica como rango (`S04E13-E24`) y un **especial** solo con su episodio concreto (`S00E04`) o, en un pack de especiales, con su rango (`S00E01-E09`): un `S00` suelto Sonarr lo leería como todos los especiales, así que no se publica.
* El **audio externo** (fichas de solo pistas de audio) se conserva y se muestra en la WebUI, pero nunca se publica.
* Los marcadores `SUBESPCAST`, `SUBESPLAT`, `SUBESP`, `SUBENG`… permiten puntuar subtítulos con **Custom Formats** de tipo *Release Title* en Sonarr.

---

######### 📺 SONARR COMO FUENTE DE VERDAD #########

* **Sin clave de TheTVDB:** los nombres, alias, temporadas, episodios y pósteres de TheTVDB llegan a través de la API de Sonarr.
* **Solo tu biblioteca:** la identificación automática únicamente vincula series que ya están añadidas en Sonarr. Una coincidencia de búsqueda es una pista, nunca un vínculo automático.
* **Conservador ante la duda:** una secuela no suma una temporada, un recuento parecido de archivos no acredita un pack completo y los empates entre series distintas quedan para revisión.
* **Registro automático del indexador:** Kitsunarr crea o actualiza su indexador Torznab en Sonarr con la URL interna que configures.
* **Alta de series:** desde la búsqueda de metadatos puedes previsualizar una serie y añadirla a Sonarr con un formulario explícito (carpeta raíz, perfil, monitorización).

---

######### 📡 INDEXADOR Y SCRAPING #########

* **Autenticación:** cookie o usuario/contraseña (Auto-Login) para Union Fansub.
* **Búsqueda completa:** recorre todas las páginas de resultados del nombre y de cada alias, sin límites artificiales de páginas.
* **Respeto al tracker:** pausa compartida de 0,5 s entre peticiones, cola con prioridad para Sonarr, enfriamiento ante HTTP 429 y prefiltro local antes de abrir fichas.
* **Fichas completas:** título, fansub, descripción, tamaño real en bytes, fecha de publicación, semillas y pares, freeleech, portada, capturas, lista de archivos y primer mensaje del hilo del foro.
* **Foro como evidencia:** las relaciones del hilo y la sección Otros Fansubs ayudan a confirmar series y temporadas equivalentes.
* **Validación sin efectos:** al añadir o probar el indexador en Sonarr, Kitsunarr responde desde la caché, sin consultar el tracker ni guardar nada.
* **Últimas subidas y RSS:** consulta el listado del tracker cada 8 horas (configurable de 4 a 24 h en el asistente del indexador) y da de alta las fichas de series de tu biblioteca. El RSS de Sonarr se sirve desde la caché con cada novedad y todas las versiones de su temporada, para que Sonarr elija la mejor y aplique la mejora automática. Una serie entra en el RSS cuando ya se ha buscado entera.
* **Versiones tardías:** si una búsqueda de Sonarr recibe una respuesta cortada por tiempo, el RSS le ofrece durante un día la temporada que pidió, con las versiones que llegaron después.
* **Sin visitas de más:** las fichas se leen sin sumar visitas al contador del tracker y las imágenes se piden sin `Referer`.

---

######### 🧠 INTELIGENCIA ARTIFICIAL (OPCIONAL) #########

* **No es obligatoria:** sin IA, Kitsunarr identifica con un comparador determinista sobre tu biblioteca de Sonarr.
* **Proveedores:** Ollama (local), OpenAI y Google Gemini.
* **Lista cerrada:** la IA solo puede elegir entre los candidatos de Sonarr o responder que ninguno encaja. Sonarr confirma igualmente la elección.
* **Límites por modelo:** peticiones por minuto, tokens estimados por minuto y peticiones diarias, también para Ollama. `0` desactiva cada límite.
* **Laboratorio IA:** prueba de conexión y simulación sobre una ficha sin guardar cambios.
* **Instrucciones personalizadas:** puedes añadir preferencias al prompt, que se tratan como pistas y nunca sustituyen las reglas de identificación.

---

######### 📚 BIBLIOTECAS Y FICHAS #########

* **Biblioteca Fichas Torrent:** galería de pósteres (25 por página), agrupación por serie, filtros por nombre, alias y etiquetas técnicas, y estanterías por temporada.
* **Biblioteca de metadatos TVDB:** las series de Sonarr que ya tienen fichas vinculadas, con una página propia por serie (sinopsis, estado, alias, temporadas, episodios y fichas).
* **Búsqueda de metadatos:** consulta series al vuelo, sin llenar la biblioteca, y guárdalas o añádelas a Sonarr cuando quieras.
* **Ficha torrent:** nombre del tracker, título publicado, temporada, archivos, capturas, datos técnicos y edición manual protegida frente a cambios automáticos, con elección del primer y último episodio.
* **Varias temporadas:** un torrent que cruza temporadas aparece en la estantería de cada una con la insignia «Varias temporadas».
* **Últimas subidas:** pestaña con las 25 últimas fichas del tracker, vista previa de las que no están en la biblioteca y opción de guardarlas. El icono RSS de la cabecera muestra la última y la próxima consulta.
* **Lote IA y reproceso:** vuelve a identificar fichas concretas o en bloque.
* **Borrado de series:** elimina la serie y sus fichas vinculadas en una sola confirmación, mostrando antes el impacto real.

---

######### 🧲 QBITTORRENT (OPCIONAL) #########

* **Mandar al cliente** o **Descargar .torrent** desde la ficha.
* **Telemetría:** estado, progreso, velocidades, ETA, semillas, pares y ratio, emparejados por info hash.
* **Aviso del tracker:** si el torrent está en marcha y ningún tracker funciona, la ficha muestra el mensaje del tracker, sin enlaces ni claves personales.
* **Compatibilidad:** qBittorrent 4.x y 5.x, incluidas las cookies de sesión de cada versión.

---

######### 🖼️ IMÁGENES #########

* **Prioridad:** póster de Sonarr, después el del tracker y, en último lugar, el logo de Kitsunarr.
* **Tres modos:** peticiones bajo demanda, caché temporal en memoria (32 MiB, 5 min, recomendado) o descarga local en disco (256 MiB, renovación cada 24 h).
* **Proxy seguro:** las imágenes y capturas se sirven a través del backend con destinos validados.

---

######### 🔔 OPERACIÓN Y DIAGNÓSTICO #########

* **Panel de notificaciones:** el triángulo superior (rojo, naranja o verde) resume requisitos, pruebas de conexión y avisos. Sonarr y el indexador son críticos; qBittorrent es opcional.
* **Pruebas periódicas:** primera ronda 30 s después de arrancar y después cada 8 horas.
* **Logs y Eventos:** filtrables por nivel, categoría y GUID, con exportación que censura secretos, cabeceras e IPs conocidas.
* **Avisos de versión:** Kitsunarr compara tu versión con `main` y `develop` y muestra las notas de la nueva versión.
* **Rehidratación:** vuelve a consultar el tracker para refrescar las fichas, completas o solo las más antiguas, sin tocar tus decisiones manuales. Las fichas que fallan se repiten una vez al final.
* **Catálogo portable:** exporta e importa fichas, series y relaciones (JSON, hasta 16 MiB) sin configuración, credenciales ni telemetría. Una ficha que no supera la revisión de la importación se vuelve a pedir al tracker.

---

######### 🔐 SEGURIDAD #########

* **Base de datos local:** SQLite en modo WAL con claves foráneas activas.
* **Secretos cifrados:** cookies, API keys y contraseñas cifradas con Fernet. La llave maestra vive en el directorio de secretos, legible solo por el usuario que ejecuta Kitsunarr.
* **WebUI protegida:** usuario administrador con contraseña Argon2 y sesión JWT ligada al administrador: solo vale mientras el usuario y la contraseña guardados sean los mismos con los que se emitió.
* **Torznab protegido:** Sonarr accede con la API key que genera Kitsunarr. Puedes regenerarla desde Configuración.
* **Sin registro de accesos HTTP:** las consultas que incluyen la API key no quedan escritas en los logs de Uvicorn.
* **Despliegue:** la cookie de sesión no fuerza `Secure`. Si expones Kitsunarr fuera de tu red, hazlo detrás de un proxy inverso con TLS.

---

### 🐳 Instalación con Docker

#### 1. Preparar el archivo `.env`

Copia `.env.example` como `.env` y ajusta tus valores:

```env
# Puerto en el que accederás desde tu navegador
KITSUNARR_PORT=4080

# Carpeta persistente para la base de datos, logs, imágenes y la llave maestra
KITSUNARR_CONFIG=./data

# Zona horaria (se usa para interpretar las fechas del tracker)
TZ=Europe/Madrid
```

#### 2. Preparar el archivo `docker-compose.yml`

```yaml
services:
  kitsunarr:
    image: ghcr.io/kaizy48/kitsunarr:latest
    container_name: kitsunarr
    restart: unless-stopped
    env_file:
      - .env
    ports:
      - "${KITSUNARR_PORT}:4080"
    environment:
      - KITSUNARR_DATA_DIR=/app/data
      - KITSUNARR_SECRETS_DIR=/app/secrets
      - TZ=${TZ}
    volumes:
      - ${KITSUNARR_CONFIG}:/app/data
      - ${KITSUNARR_CONFIG}:/app/secrets
```

Puedes separar datos y secretos en dos carpetas distintas cambiando cada volumen. En ese caso respalda siempre **las dos juntas**: la base de datos no se puede descifrar sin su llave maestra.

Etiquetas de imagen disponibles: `latest` (rama `main`), `develop` (en desarrollo) y `X.Y.Z` (versión concreta).

Valida la configuración con `docker compose config --quiet` y arranca con `docker compose up -d`.

#### 3. Primer arranque

1. Abre `http://IP_DEL_SERVIDOR:4080` y crea el usuario administrador.
2. En **Indexadores**, añade Union Fansub (Auto-Login recomendado) y pulsa **Guardar y Probar**.
3. En **Configuración › Sonarr**, introduce la URL y la clave API de Sonarr y la **URL interna de Kitsunarr** (la dirección con la que Sonarr llega a Kitsunarr, por ejemplo `http://kitsunarr:4080`).
4. Pulsa **Probar conexión**, guarda los cambios y después **Registrar indexador**.
5. En Sonarr, empieza con la búsqueda interactiva de una serie que tengas en la biblioteca.
6. Opcional: configura qBittorrent, la IA y el modo de imágenes.

La guía paso a paso está en la [Wiki](https://github.com/Kaizy48/KITSUNARR/wiki).

---

### ⬆️ Actualizar a la 0.6.2

**Desde la 0.6.1** basta con cambiar la imagen y arrancar: la 0.6.2 solo añade tablas nuevas a la base, que se crean al arrancar, y conserva fichas, configuración y credenciales.

1. Detén el contenedor y guarda una copia de la carpeta de datos y secretos, junto con la etiqueta de la imagen que usabas.
2. Arranca la 0.6.2 sobre la misma carpeta.
3. Inicia sesión otra vez en la WebUI: las sesiones abiertas con versiones anteriores dejan de valer.
4. Si Sonarr marcó el indexador como fallido mientras estaba parado, pulsa **Test** en su ficha para reactivarlo.

**Desde la 0.6.0 o la 0.5.0** la base no se migra (el esquema cambió en la 0.6.1). Kitsunarr no borra nunca la base existente por su cuenta.

1. Detén el contenedor y guarda una copia de la carpeta de datos y secretos, junto con la etiqueta de la imagen que usabas.
2. Arranca la 0.6.2 sobre una carpeta vacía.
3. Crea de nuevo el usuario, el indexador y las conexiones. Configuración y credenciales no se trasladan.
4. Vuelve a registrar el indexador en Sonarr desde Kitsunarr.

> [!WARNING]
> Las exportaciones de catálogo de la **0.6.0** y la **0.6.1** se pueden importar en la 0.6.2 (los campos nuevos son opcionales), pero las fichas de la 0.6.0 no traen el rango de partes: se recomienda dejar que se reidentifiquen con nuevas búsquedas. Las exportaciones de la **0.5.0** no se pueden importar.

Para volver atrás, restaura la imagen anterior **junto con** su carpeta de datos y secretos. No abras una base de la 0.6.2 con una versión anterior.

---

### 📖 Documentación

* [Wiki](https://github.com/Kaizy48/KITSUNARR/wiki): guía de uso y configuración.
* [docs/](docs/README.md): documentación técnica por subsistema (arquitectura, base de datos, búsqueda, Sonarr, IA, WebUI, seguridad y pruebas).
* [Novedades de la 0.6.2](docs/releases/0.6.2.md).
* [Novedades de la 0.6.1](docs/releases/0.6.1.md).
* [Novedades de la 0.6.0](docs/releases/0.6.0.md).

---

### ⚖️ Licencia y Transparencia

Este proyecto es de **Código Abierto** bajo la licencia **GNU GPL v3**. Creemos en la transparencia total: el código es auditable para que cualquier usuario sepa exactamente cómo se manejan sus sesiones y datos.

**Desarrollo Asistido por IA**: Este software utiliza herramientas de Inteligencia Artificial en su proceso de creación para optimizar la lógica y el flujo de trabajo. No obstante, **todo el código es revisado, editado y validado manualmente por programadores con conocimientos técnicos** para garantizar que el sistema sea seguro, eficiente y cumpla con los estándares de calidad necesarios.

**Nota sobre Atribución**: Tienes derecho a ver, modificar y usar este código. Sin embargo, para cualquier clon o proyecto derivado, **se exige la mención expresa de Kitsunarr como el proyecto original**, manteniendo los créditos del autor de forma visible y clara en todo momento.

**Metadatos**: los metadatos e imágenes de series proceden de [TheTVDB](https://thetvdb.com) a través de Sonarr. Kitsunarr no está afiliado a TheTVDB, Sonarr ni a los trackers compatibles.

#####################

⚠️ Disclaimer (Aviso Legal)

Kitsunarr es una herramienta de software diseñada exclusivamente como un proxy de metadatos, organizador de información e integrador local para uso personal.

* **No aloja contenido**: Kitsunarr no almacena archivos multimedia protegidos por derechos de autor.
* **No comparte archivos**: Kitsunarr no distribuye contenido ni opera como tracker.
* **No es un cliente de descarga**: la aplicación no descarga contenido multimedia; solo comunica metadatos y enlaces gestionados por servicios externos configurados por el usuario.
* **Responsabilidad**: el usuario es el único responsable del uso que haga de esta herramienta, de respetar las condiciones de cada fuente y de asegurar que su actividad cumple con las leyes locales.

#####################

**Desarrollado con ❤️ para hacer el self-hosting de anime más inteligente y sencillo. Firmado Kaizy_48** 🦊✨
