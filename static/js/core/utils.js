/*
 * BLOQUE UTILIDADES GENERICAS
 */

/*
 * Convierte un entero de bytes a unidades binarias IEC para la WebUI
 * (1 GiB = 1.073.741.824 bytes). Recibe un valor numérico y el número de
 * decimales y devuelve texto localizado o "Desconocido". No altera estado, no
 * lanza errores por entradas inválidas y depende de Number/Intl del navegador;
 * tampoco altera el entero exacto que Torznab y la base de datos usan.
 */
function formatBytes(bytes, decimals = 2) {
    if (bytes === null || bytes === undefined || bytes === '') return 'Desconocido';
    const numericBytes = Number(bytes);
    if (!Number.isFinite(numericBytes) || numericBytes < 0) return 'Desconocido';
    if (numericBytes === 0) return '0 Bytes';
    const k = 1024;
    const dm = decimals < 0 ? 0 : decimals;
    const sizes = ['Bytes', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB'];
    const i = Math.min(Math.floor(Math.log(numericBytes) / Math.log(k)), sizes.length - 1);
    const formatted = (numericBytes / Math.pow(k, i)).toLocaleString('es-ES', {
        minimumFractionDigits: 0,
        maximumFractionDigits: dm,
    });
    return `${formatted} ${sizes[i]}`;
}

/*
 * Escapa un valor no confiable antes de interpolarlo dentro de HTML o atributos.
 * Recibe cualquier escalar, devuelve texto con cinco caracteres reservados
 * codificados y no modifica DOM ni estado. Los callers deben seguir usando
 * textContent cuando no necesiten markup; no valida URLs ni sustituye una CSP.
 */
function escapeHtml(value) {
    const replacements = {
        '&': '&amp;',
        '<': '&lt;',
        '>': '&gt;',
        '"': '&quot;',
        "'": '&#39;'
    };
    /*
     * Sustituye cada carácter reservado por su entidad fija. El callback recibe
     * una coincidencia y devuelve texto seguro, sin efectos ni errores esperados;
     * depende solo del mapa local cerrado sobre esta llamada.
     */
    return String(value ?? '').replace(/[&<>"']/g,
        /*
         * Recibe un carácter reservado de HTML y devuelve su entidad del mapping
         * replacements. Callback puro de String.replace, sin DOM, red ni efectos;
         * escapeHtml conserva como texto el resto de caracteres.
         */
        character => replacements[character]);
}

/*
 * Normaliza el contrato de temporada compartido. Recibe cualquier valor y
 * devuelve -1 para null, vacío, booleano, fracción o fuera de rango; conserva
 * enteros entre -1 e Int32, incluidos S00/años. No hace I/O ni modifica estado y evita
 * que Number(null) convierta una ficha legacy desconocida en especiales.
 */
function normalizeSeasonNumber(value) {
    if (value === null || value === undefined || value === '' || typeof value === 'boolean') {
        return -1;
    }
    const normalized = Number(value);
    return Number.isInteger(normalized) && normalized >= -1 && normalized <= 2147483647
        ? normalized
        : -1;
}

/*
 * Construye una ruta local de artwork por ID TVDB vía Sonarr. Recibe ID, tipo poster/banner y una
 * temporada opcional, devuelve el endpoint confinado o el logo si la identidad
 * no es un entero positivo; no toca DOM ni red y nunca incluye una URL remota.
 * Depende de normalizeSeasonNumber; backend resuelve caché/fallback/validación.
 */
function buildTvdbArtworkUrl(tvdbId, kind = 'poster', seasonNumber = null) {
    const normalizedId = Number(tvdbId);
    if (!Number.isSafeInteger(normalizedId) || normalizedId <= 0) {
        return '/static/img/Kitsunarr-logo-512x512.png';
    }
    if (kind === 'banner') {
        return `/api/ui/artwork/series/${normalizedId}/banner`;
    }
    if (kind === 'season_poster') {
        const normalizedSeason = normalizeSeasonNumber(seasonNumber);
        if (normalizedSeason >= 0) {
            return `/api/ui/artwork/series/${normalizedId}/poster?season=${normalizedSeason}`;
        }
    }
    return `/api/ui/artwork/series/${normalizedId}/poster`;
}

/*
 * Selecciona la imagen de una ficha torrent. Recibe el DTO de caché/detalle y
 * devuelve ruta por GUID para resolver origen/temporada/política en backend; una ficha
 * sin leer usa el logo y una que solo está en memoria, la ruta del proxy que da la API,
 * sin exponer URL Sonarr ni credenciales. DTO sin GUID conserva fallback legacy.
 * No hace peticiones ni muta el objeto; encodeURIComponent protege el segmento.
 */
function buildTorrentPosterUrl(torrent) {
    const item = torrent || {};
    if (item.unread) return '/static/img/Kitsunarr-logo-512x512.png';
    if (/^\/api\/ui\/poster\?url=[\w%.~-]+$/.test(item.artwork_url || '')) return item.artwork_url;
    if (typeof item.guid === 'string' && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$/.test(item.guid)) {
        return `/api/ui/artwork/torrent/${encodeURIComponent(item.guid)}/poster`;
    }
    const normalizedId = Number(item.tvdb_id);
    const normalizedSeason = normalizeSeasonNumber(item.parsed_season);
    if (item.metadata_source !== 'sonarr' && Number.isSafeInteger(normalizedId) && normalizedId > 0) {
        if (normalizedSeason >= 0) {
            return buildTvdbArtworkUrl(normalizedId, 'season_poster', normalizedSeason);
        }
        return buildTvdbArtworkUrl(normalizedId, 'poster');
    }
    const sourceUrl = item.poster_url || item.tvdb_poster_url;
    return sourceUrl
        ? `/api/ui/poster?url=${encodeURIComponent(sourceUrl)}`
        : '/static/img/Kitsunarr-logo-512x512.png';
}

/*
 * Selecciona ruta para maestro Sonarr, con fallback decidido en backend.
 * Los DTO compatibles usan el mismo resolvedor. Sin I/O ni credenciales remotas.
 */
function buildSeriesPosterUrl(series) {
    const item = series || {};
    const normalizedId = Number(item.tvdb_id);
    if (item.metadata_source === 'sonarr' && Number.isSafeInteger(normalizedId) && normalizedId > 0) {
        return `/api/ui/artwork/series/${normalizedId}/poster`;
    }
    if (item.metadata_source !== 'sonarr' && Number.isSafeInteger(normalizedId) && normalizedId > 0) {
        return buildTvdbArtworkUrl(normalizedId, 'poster');
    }
    return item.poster_path
        ? `/api/ui/poster?url=${encodeURIComponent(item.poster_path)}`
        : '/static/img/Kitsunarr-logo-512x512.png';
}

/*
 * Selecciona fondo, que prueba banner/portada/proveedores en backend. Solo
 * los orígenes compatibles resuelven en backend. No I/O, mutación de estado ni URLs con secretos.
 */
function buildSeriesBannerUrl(series) {
    const item = series || {};
    const normalizedId = Number(item.tvdb_id);
    if (item.metadata_source === 'sonarr' && Number.isSafeInteger(normalizedId) && normalizedId > 0) {
        return `/api/ui/artwork/series/${normalizedId}/banner`;
    }
    if (item.metadata_source !== 'sonarr' && Number.isSafeInteger(normalizedId) && normalizedId > 0) {
        return buildTvdbArtworkUrl(normalizedId, 'banner');
    }
    return item.banner_path
        ? `/api/ui/poster?url=${encodeURIComponent(item.banner_path)}`
        : buildSeriesPosterUrl(item);
}

/*
 * Convierte segundos a un texto corto de tiempo para estados de descarga y espera.
 */
function formatTime(seconds) {
    if (!seconds || seconds <= 0) return '0s';
    const d = Math.floor(seconds / (3600*24));
    const h = Math.floor(seconds % (3600*24) / 3600);
    const m = Math.floor(seconds % 3600 / 60);
    const s = Math.floor(seconds % 60);
    
    const dDisplay = d > 0 ? d + "d " : "";
    const hDisplay = h > 0 ? h + "h " : "";
    const mDisplay = m > 0 ? m + "m " : "";
    const sDisplay = s > 0 ? s + "s" : "";
    return dDisplay + hDisplay + mDisplay + sDisplay;
}

/*
 * Muestra una notificación visual reutilizable. Recibe texto y resultado lógico,
 * no devuelve valor y añade/retira DOM mediante timers; usa un icono fijo y un
 * nodo de texto para que errores remotos no se interpreten como HTML. Si falta
 * el contenedor recurre a alert y depende únicamente de APIs del navegador.
 */
function showToast(message, isSuccess = true) {
    const container = document.getElementById('toast-container');
    if (!container) return alert(message);

    const toast = document.createElement('div');
    const colorClass = isSuccess ? 'bg-green-600' : 'bg-red-600';
    const iconClass = isSuccess ? 'fa-check-circle' : 'fa-triangle-exclamation';

    toast.className = `${colorClass} text-white px-4 py-3 rounded shadow-lg flex items-center transform transition-all duration-300 translate-y-full opacity-0 z-[100] mt-2 border border-white/20 font-bold text-sm`;
    const icon = document.createElement('i');
    icon.className = `fa-solid ${iconClass} mr-2`;
    toast.appendChild(icon);
    toast.appendChild(document.createTextNode(String(message ?? '')));
    
    container.appendChild(toast);
    
    /*
     * Activa la transición de entrada después de insertar el toast. No recibe ni
     * devuelve datos, muta clases y depende del nodo local aún conectado.
     */
    setTimeout(
        /*
         * Ejecuta { toast.classList.remove('translate-y-full', 'opacity-0'); } al activarse
         * setTimeout en showToast; usa el estado capturado y la cancelación queda en el
         * controlador dueño del temporizador. Entradas: ninguna; usa su cierre léxico. Depende
         * de remove.
         */
        () => {
        toast.classList.remove('translate-y-full', 'opacity-0');
    }, 10);

    /*
     * Inicia la salida y agenda la retirada definitiva. No recibe ni devuelve
     * datos; modifica/elimina el nodo y tolera que ya se haya desconectado.
     */
    setTimeout(
        /*
         * Ejecuta { toast.classList.add('opacity-0'); /* * Retira el toast tras completar su
         * transición. Sin entradas/salida ni * errores esperados; depende del n… al activarse
         * setTimeout en showToast; usa el estado capturado y la cancelación queda en el
         * controlador dueño del temporizador. Entradas: ninguna; usa su cierre léxico. Depende
         * de add, setTimeout, remove.
         */
        () => {
        toast.classList.add('opacity-0');
        /*
         * Retira el toast tras completar su transición. Sin entradas/salida ni
         * errores esperados; depende del nodo capturado y remove idempotente.
         */
        setTimeout(
            /*
             * Ejecuta toast.remove() al activarse setTimeout en showToast; usa el estado capturado y
             * la cancelación queda en el controlador dueño del temporizador. Entradas: ninguna; usa
             * su cierre léxico. Depende de remove.
             */
            () => toast.remove(), 300);
    }, 3000);
}

/*
 * BLOQUE LAYOUT Y ACCESIBILIDAD DE POSTERS
 */

// `columns` es el máximo de cada modo y `minWidth` el ancho mínimo del póster en píxeles: con
// poco espacio caben menos columnas en lugar de encoger los pósters hasta ser ilegibles.
const POSTER_LAYOUT_CONFIG = {
    compact: { columns: 7, minWidth: 105, modeScale: 0.98 },
    normal: { columns: 5, minWidth: 130, modeScale: 1.06 },
    large: { columns: 3, minWidth: 200, modeScale: 1.18 }
};

let posterLayoutRaf = null;

/*
 * Devuelve el modo actual de tamaño de pósters guardado por el usuario.
 */
function getCurrentPosterSizeMode() {
    const savedSize = localStorage.getItem('kitsunarr_text_size') || 'normal';
    return POSTER_LAYOUT_CONFIG[savedSize] ? savedSize : 'normal';
}

/*
 * Calcula el ancho útil de una cuadrícula descontando su padding horizontal.
 */
function calculateGridInnerWidth(grid) {
    const rect = grid.getBoundingClientRect();
    const styles = window.getComputedStyle(grid);
    const paddingX = parseFloat(styles.paddingLeft || '0') + parseFloat(styles.paddingRight || '0');
    return Math.max(0, rect.width - paddingX);
}

/*
 * Ajusta columnas, separación y escala tipográfica de las cuadrículas de pósters.
 */
function applyDynamicPosterLayout() {
    const mode = getCurrentPosterSizeMode();
    const cfg = POSTER_LAYOUT_CONFIG[mode];
    const htmlEl = document.documentElement;
    const grids = document.querySelectorAll('.responsive-poster-grid');

    htmlEl.setAttribute('data-text-size', mode);
    if (!grids.length) return;

    grids.forEach(
        /*
         * Recorre los elementos en applyDynamicPosterLayout para actualizar el estado capturado;
         * no construye otra colección ni consume el valor de retorno. Entradas: grid. Depende de
         * calculateGridInnerWidth, max, min, round, toFixed, setProperty.
         */
        grid => {
        const containerWidth = calculateGridInnerWidth(grid);
        if (containerWidth <= 0) return;

        const gap = Math.max(10, Math.min(26, Math.round(containerWidth * 0.012)));
        const columns = Math.max(1, Math.min(cfg.columns, Math.floor((containerWidth + gap) / (cfg.minWidth + gap))));
        const posterWidth = (containerWidth - gap * (columns - 1)) / columns;
        const widthScale = Math.max(0.95, Math.min(1.55, posterWidth / 180));
        const fontScale = Number((cfg.modeScale * widthScale).toFixed(3));

        grid.style.setProperty('--poster-columns', String(columns));
        grid.style.setProperty('--poster-grid-gap', `${gap}px`);
        grid.style.setProperty('--poster-font-scale', `${fontScale}`);
    });

}

/*
 * Programa el recalculo de layout de pósters en el siguiente frame del navegador.
 */
function schedulePosterLayoutRefresh() {
    if (posterLayoutRaf !== null) {
        window.cancelAnimationFrame(posterLayoutRaf);
    }

    posterLayoutRaf = window.requestAnimationFrame(
        /*
         * Ejecuta { posterLayoutRaf = null; applyDynamicPosterLayout(); } al activarse
         * requestAnimationFrame en schedulePosterLayoutRefresh; usa el estado capturado y la
         * cancelación queda en el controlador dueño del temporizador. Entradas: ninguna; usa su
         * cierre léxico. Depende de applyDynamicPosterLayout.
         */
        () => {
        posterLayoutRaf = null;
        applyDynamicPosterLayout();
    });
}

/*
 * Fuerza una actualización del layout responsive de pósters.
 */
function refreshPosterLayouts() {
    schedulePosterLayoutRefresh();
}

/*
 * Cambia el modo de visualización de pósters, guarda la preferencia en el navegador y marca
 * el botón elegido en la cabecera. La usan los botones de base.html e initTextSize.
 */
function changeTextSize(size) {
    const normalizedSize = POSTER_LAYOUT_CONFIG[size] ? size : 'normal';

    localStorage.setItem('kitsunarr_text_size', normalizedSize);
    document.documentElement.setAttribute('data-text-size', normalizedSize);
    for (const button of document.querySelectorAll('.poster-size-controls [data-poster-size]')) {
        button.setAttribute('aria-pressed', String(button.dataset.posterSize === normalizedSize));
    }
    schedulePosterLayoutRefresh();
}

/*
 * Inicializa el modo visual de pósters al cargar la aplicación.
 */
function initTextSize() {
    const savedSize = getCurrentPosterSizeMode();
    changeTextSize(savedSize);
}

/*
 * Inicializa tamaño y recalculo responsive compartidos al cargar el shell. No
 * recibe ni devuelve datos; lee la preferencia local, agenda el layout y monta
 * el listener nominal de resize. Los avisos de versión viven separados en
 * core/updates.js y ya no realizan peticiones GitHub desde este fichero.
 */
function initializeCoreUtilities() {
    initTextSize();
    schedulePosterLayoutRefresh();
    window.addEventListener('resize', schedulePosterLayoutRefresh);
}

document.addEventListener("DOMContentLoaded", initializeCoreUtilities, { once: true });

/*
 * BLOQUE RENDERIZADO COMPARTIDO DE TORRENTS
 */

/*
 * Obtiene título visible sin bloques técnicos; una decisión lista/manual tiene
 * prioridad si no hay identidad. Nombre canónico/display acreditados por backend
 * prevalecen sobre IA/manual, conservando corchetes legítimos de la serie. Puro,
 * sin red/DOM; campos originales y edición manual no se modifican.
 */
function getCleanTorrentTitle(t) {
    if (!t) return "Sin título";

    if (t.metadata_source === 'sonarr' && t.tvdb_status === 'Listo' && t.tvdb_id
            && typeof t.canonical_title === 'string' && t.canonical_title.trim()) {
        return (typeof t.display_title === 'string' && t.display_title.trim()) || t.canonical_title.trim();
    }

    const sourceTitle = (t.metadata_source === 'sonarr' && ['Listo', 'Manual'].includes(t.ai_status) ? t.ai_translated_title : null)
        || t.original_title || t.tracker_title || t.enriched_title || t.ai_translated_title;
    if (!sourceTitle) return "Sin título";

    let cleaned = sourceTitle.replace(/^\s*(\[[^\]]+\]\s*)+/, '');

    cleaned = cleaned.replace(/\s*(\[[^\]]+\]\s*)+$/, '');

    cleaned = cleaned.replace(/\s{2,}/g, ' ').trim();
    return cleaned || sourceTitle;
}

/*
 * Genera los iconos de estado de IA y TVDB que acompañan a una ficha torrent.
 */
function generateWorkerIconsHtml(t) {
    let aiIcon = '';
    if (t.ai_status === 'Listo') aiIcon = '<i class="fa-solid fa-circle-check text-green-500" title="IA Lista"></i>';
    else if (t.ai_status === 'Manual') aiIcon = '<i class="fa-solid fa-user-gear text-blue-400" title="IA Editada Manualmente"></i>';
    else if (t.ai_status === 'Error') aiIcon = '<i class="fa-solid fa-circle-xmark text-red-500" title="Error IA"></i>';
    else aiIcon = '<i class="fa-solid fa-clock text-gray-500" title="IA Pendiente"></i>';

    let tvdbIcon = '';
    if (t.tvdb_status === 'Listo') tvdbIcon = '<i class="fa-solid fa-circle-check text-green-500" title="TVDB Validado"></i>';
    else if (t.tvdb_status === 'Manual' || t.tvdb_status === 'Revisión Manual') tvdbIcon = '<i class="fa-solid fa-user-gear text-blue-400" title="TVDB Editado Manualmente / Requiere Revisión"></i>';
    else if (t.tvdb_status === 'Error' || t.tvdb_status === 'No Encontrado') tvdbIcon = '<i class="fa-solid fa-circle-xmark text-red-500" title="Error TVDB / No Encontrado"></i>';
    else tvdbIcon = '<i class="fa-solid fa-clock text-gray-500" title="TVDB Pendiente"></i>';
    
    return `<div class="flex space-x-1.5 text-base z-20">${aiIcon} ${tvdbIcon}</div>`;
}

/*
 * Insignia «Audio externo» para tarjetas de ficha: el torrent solo trae pistas de audio, se
 * conserva y se muestra pero nunca se publica en Sonarr. Recibe la ficha proyectada y devuelve
 * HTML estático (sin texto remoto) o cadena vacía. La usan: series.js y cache.js.
 */
function audioExternalBadgeHtml(t) {
    if (!t || t.audio_only !== true) return '';
    return '<div class="absolute top-2 left-2 bg-teal-600 text-white text-[9px] font-bold px-2 py-0.5 rounded shadow-lg z-30 uppercase tracking-wider" title="Solo pistas de audio: no se publica en Sonarr">Audio externo</div>';
}

/*
 * Insignia «Varias temporadas» para tarjetas de ficha: el torrent cruza temporadas de Sonarr
 * y aparece en la estantería de cada una, pero Sonarr no la admite. Recibe la ficha proyectada y
 * devuelve HTML estático (solo números propios) o cadena vacía. Depende de seasonSpansLabel.
 * La usa: series.js.
 */
function multiSeasonBadgeHtml(t) {
    const label = seasonSpansLabel(t?.season_spans);
    if (!label) return '';
    return `<div class="absolute top-2 left-2 max-w-[calc(100%-2.75rem)] leading-tight bg-indigo-600 text-white text-[9px] font-bold px-2 py-0.5 rounded shadow-lg z-30 uppercase tracking-wider" title="${label}: Sonarr no admite torrents de varias temporadas">Varias temporadas</div>`;
}

/*
 * Temporadas de un torrent que cruza varias, en notación de Sonarr: «S01E20-E35 + S02», o
 * «S01-S05» si están todas completas. Recibe
 * season_spans ([{season, start, end, full}]) y devuelve texto, o cadena vacía si falta o
 * no es válido. Sin efectos. La usan: multiSeasonBadgeHtml y tracker_torrent.js.
 */
function seasonSpansLabel(spans) {
    if (!Array.isArray(spans) || spans.length < 2) return '';
    /* Recibe un número y devuelve su texto con dos cifras como mínimo (`01`). Pura. */
    const pad = value => String(value).padStart(2, '0');
    if (!spans.every(
        /* True si temporada, inicio y fin del tramo son enteros. Pura. */
        span => [span?.season, span?.start, span?.end].every(Number.isInteger))) return '';
    if (spans.every(
        /* True si el tramo cubre su temporada completa. Pura. */
        span => span.full)) return `S${pad(spans[0].season)}-S${pad(spans.at(-1).season)}`;
    return spans.map(
        /* Texto de un tramo: `S02` si es completo, `S01E20` o `S01E20-E35` si no. Usa pad. */
        span => `S${pad(span.season)}` + (span.full ? '' : span.start === span.end
            ? `E${pad(span.start)}` : `E${pad(span.start)}-E${pad(span.end)}`)).join(' + ');
}

/*
 * Genera la marca visual del fansub o tracker sobre el póster del torrent.
 */
function generateFansubWatermarkHtml(t) {
    const fansub = t.fansub_name || 'Tracker Desconocido';

    return `
        <div class="absolute bottom-0 left-0 w-full p-2 pt-8 z-20 pointer-events-none">
            <div class="text-[10px] font-bold uppercase tracking-widest drop-shadow-[0_2px_4px_rgba(0,0,0,0.6)]">
                <div class="mb-1">
                    <span class="fansub-badge inline-flex items-center rounded-sm bg-yellow-500/15 border border-yellow-500/50 text-yellow-300 font-black tracking-widest">FANSUB</span>
                </div>
                <div class="fansub-shell inline-block rounded">
                    <span class="fansub-label block max-w-full text-yellow-300 tracking-widest">${fansub}</span>
                </div>
            </div>
        </div>
    `;
}

/*
 * Cierra la sesión del usuario y redirige a la pantalla de login.
 */
async function handleLogout() {
    try {
        const res = await fetch('/api/ui/auth/logout', { method: 'POST' });
        const data = await res.json();
        if (data.success) {
            window.location.href = "/login";
        }
    } catch (e) {
        showToast("Error al cerrar la sesión.", false);
    }
}

const appConfirmState = {
    cancelActive: null,
};

/*
 * Muestra un modal de confirmación reutilizable. Recibe mensaje/título no
 * confiables, devuelve Promise<boolean> y cancela limpiamente cualquier modal
 * anterior; crea texto solo con textContent, confina Tab/Escape y restaura foco.
 * Depende del DOM y mantiene como máximo una promesa/listener activos.
 */
function appConfirm(message, title = 'Confirmar acción') {
    if (typeof appConfirmState.cancelActive === 'function') {
        appConfirmState.cancelActive(false);
    }

    return new Promise(
        /*
         * Resuelve la operación local en appConfirm a través de los callbacks recibidos;
         * registra el flujo { const previouslyFocused = document.activeElement instanceof
         * HTMLElement ? document.activeElement : null; let settled = false; const overlay = … y
         * delega su cierre en los handlers internos. Entradas: resolve. Depende de
         * createElement, setAttribute, appendChild, append, removeEventListener, remove.
         */
        resolve => {
        const previouslyFocused = document.activeElement instanceof HTMLElement
            ? document.activeElement
            : null;
        let settled = false;

        const overlay = document.createElement('div');
        overlay.id = 'app_confirm_modal_overlay';
        overlay.className = 'fixed inset-0 bg-black/80 flex items-center justify-center z-[120] backdrop-blur-sm p-4';

        const dialog = document.createElement('section');
        dialog.className = 'k-panel w-full max-w-lg overflow-hidden shadow-2xl border border-gray-700';
        dialog.setAttribute('role', 'dialog');
        dialog.setAttribute('aria-modal', 'true');
        dialog.setAttribute('aria-labelledby', 'app_confirm_title');
        dialog.setAttribute('aria-describedby', 'app_confirm_message');

        const header = document.createElement('header');
        header.className = 'px-6 py-4 border-b border-gray-800 bg-[#120a1b]';
        const titleNode = document.createElement('h2');
        titleNode.id = 'app_confirm_title';
        titleNode.className = 'text-white font-bold text-lg';
        titleNode.textContent = String(title ?? 'Confirmar acción');
        header.appendChild(titleNode);

        const body = document.createElement('div');
        body.className = 'px-6 py-5 max-h-[55vh] overflow-auto';
        const messageNode = document.createElement('p');
        messageNode.id = 'app_confirm_message';
        messageNode.className = 'text-sm text-gray-300 whitespace-pre-line leading-relaxed';
        messageNode.textContent = String(message ?? '');
        body.appendChild(messageNode);

        const footer = document.createElement('footer');
        footer.className = 'px-6 py-4 border-t border-gray-800 bg-black flex justify-end gap-3';
        const cancelButton = document.createElement('button');
        cancelButton.id = 'app_confirm_cancel';
        cancelButton.type = 'button';
        cancelButton.className = 'px-4 py-2 bg-gray-800 hover:bg-gray-700 text-gray-200 rounded border border-gray-700 font-bold text-sm transition';
        cancelButton.textContent = 'Cancelar';
        const acceptButton = document.createElement('button');
        acceptButton.id = 'app_confirm_accept';
        acceptButton.type = 'button';
        acceptButton.className = 'px-4 py-2 bg-yellow-500 hover:bg-yellow-400 text-black rounded border border-yellow-600 font-black text-sm transition';
        acceptButton.textContent = 'Aceptar';
        footer.append(cancelButton, acceptButton);
        dialog.append(header, body, footer);
        overlay.appendChild(dialog);

        const cleanup =
            /*
             * Recibe la decisión de confirmación; una sola vez retira
             * listeners/overlay, limpia cancelActive, restaura foco si procede y
             * resuelve la promesa booleana. No hace red; depende de los nodos y
             * resolve capturados, tolerando doble evento.
             */
            result => {
            if (settled) return;
            settled = true;
            document.removeEventListener('keydown', onKeydown);
            cancelButton.removeEventListener('click', onCancel);
            acceptButton.removeEventListener('click', onAccept);
            overlay.removeEventListener('click', onOverlayClick);
            overlay.remove();
            if (appConfirmState.cancelActive === cleanup) {
                appConfirmState.cancelActive = null;
            }
            if (previouslyFocused?.isConnected) previouslyFocused.focus();
            resolve(Boolean(result));
        };

        const onKeydown =
            /*
             * Recibe KeyboardEvent: Escape cancela mediante cleanup(false), Tab
             * mantiene foco entre los botones y otros eventos no tienen efecto.
             * Previene el comportamiento nativo solo cuando corresponde; no
             * devuelve datos ni inicia HTTP.
             */
            event => {
            if (event.key === 'Escape') {
                event.preventDefault();
                cleanup(false);
                return;
            }
            if (event.key !== 'Tab') return;
            const target = event.shiftKey ? acceptButton : cancelButton;
            if (
                (event.shiftKey && document.activeElement === cancelButton)
                || (!event.shiftKey && document.activeElement === acceptButton)
                || !dialog.contains(document.activeElement)
            ) {
                event.preventDefault();
                target.focus();
            }
        };

        const onCancel =
            /*
             * Sin argumentos: cancela la confirmación con cleanup(false). La
             * función compartida resuelve la promesa, retira nodos/listeners y
             * devuelve foco; este callback no realiza ninguna acción remota.
             */
            () => cleanup(false);

        const onAccept =
            /*
             * Sin argumentos: acepta mediante cleanup(true). Resuelve y desmonta el
             * diálogo; el caller de appConfirm decide después si ejecuta la
             * operación. No guarda datos ni inicia HTTP directamente.
             */
            () => cleanup(true);

        const onOverlayClick =
            /*
             * Recibe click: cancela con cleanup(false) solo si event.target es el
             * overlay. Conserva clicks dentro del diálogo, no devuelve valor ni
             * ejecuta la operación que el caller esperaba confirmar.
             */
            event => {
            if (event.target === overlay) cleanup(false);
        };

        appConfirmState.cancelActive = cleanup;
        cancelButton.addEventListener('click', onCancel);
        acceptButton.addEventListener('click', onAccept);
        overlay.addEventListener('click', onOverlayClick);
        document.addEventListener('keydown', onKeydown);
        document.body.appendChild(overlay);
        acceptButton.focus();
    });
}
