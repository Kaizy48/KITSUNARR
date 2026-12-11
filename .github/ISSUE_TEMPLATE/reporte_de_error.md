---
name: 🐛 Reporte de Error (Bug Report)
about: Un fallo de la aplicación, la WebUI, la instalación o una integración. Para releases mal identificadas usa la plantilla de Release.
title: "[BUG] Breve descripción del problema"
labels: bug
assignees: Kaizy48
---

> [!TIP]
> Si el problema es una ficha con serie o temporada incorrecta, o una release que Sonarr rechaza, usa la plantilla **🎯 Release mal identificada o rechazada por Sonarr**.

## 📋 Lista de verificación
*Marca las casillas antes de enviar la issue.*

- [ ] He seguido la guía de la [Wiki de Kitsunarr](https://github.com/Kaizy48/KITSUNARR/wiki).
- [ ] He revisado **Logs y Eventos** y el panel de avisos (triángulo de la cabecera).
- [ ] Si vengo de la 0.5.0, he hecho una instalación limpia ([cómo actualizar](https://github.com/Kaizy48/KITSUNARR/wiki/ACTUALIZAR-A-0.6.0)).

## 📝 Descripción del problema

**Comportamiento actual:**
(Ejemplo: al pulsar «Registrar indexador» aparece un error de conexión con Sonarr).

**Comportamiento esperado:**
(Ejemplo: el indexador KITSUNARR debería aparecer en Sonarr).

## 🔍 Pasos para reproducir

1.
2.
3.

Indica en qué pantalla o paso falla. Si afecta a una ficha, incluye su GUID (`UNF-xxxxx`). Si lo sustituyes por un marcador, usa el mismo en el relato y en los logs.

## 🖥️ Información del sistema
- **Versión de Kitsunarr y etiqueta de imagen:** (ejemplo: `0.6.0` · `ghcr.io/kaizy48/kitsunarr:latest`)
- **Tipo de instalación:** (Docker / ejecución local con Python)
- **Base de datos:** (nueva / fichas importadas / base reutilizada de otra versión)
- **Versión de Sonarr:**
- **qBittorrent:** (no lo uso / versión)
- **IA:** (desactivada / activada · proveedor y modelo · procesamiento automático sí o no)
- **Navegador y dispositivo:** (solo si el fallo es de la WebUI)

## 📄 Logs
Exporta el log desde **Logs y Eventos** (la exportación censura secretos, cabeceras e IPs conocidas) y pega solo el fragmento relevante.

> [!CAUTION]
> **Seguridad:** revisa el texto antes de pegarlo y borra cualquier dato sensible que quede:
> - Claves API, cookies y URLs autenticadas.
> - Usuarios o contraseñas de trackers, Sonarr o qBittorrent.
> - IPs privadas y datos personales.
>
> No adjuntes archivos `.torrent`, bases de datos, la carpeta de secretos ni contenido protegido.

```text
(Pega tus logs censurados aquí)
```
