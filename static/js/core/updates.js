/*
 * BLOQUE AVISOS DE VERSIONES MAIN Y DEVELOP
 */

const UPDATE_CURRENT_SEEN_KEY = 'kitsunarr_seen_version';
const UPDATE_MAIN_SEEN_KEY = 'kitsunarr_seen_main_update';
const UPDATE_MARKDOWN_ALLOWED_TAGS = [
    'a', 'blockquote', 'br', 'code', 'del', 'em', 'h1', 'h2', 'h3', 'h4',
    'h5', 'h6', 'hr', 'li', 'ol', 'p', 'pre', 'strong', 'table', 'tbody',
    'td', 'th', 'thead', 'tr', 'ul',
];
const updateNoticeState = {
    data: null,
    queue: [],
    active: null,
    lastFocused: null,
    checking: false,
};

/*
 * Lee una clave local del navegador. Recibe el nombre y devuelve string vacío
 * cuando storage está bloqueado; no modifica DOM ni propaga SecurityError. Es
 * usado únicamente para no repetir bienvenida/aviso main ya confirmados.
 */
function readUpdateStorage(key) {
    try {
        return window.localStorage.getItem(key) || '';
    } catch (error) {
        return '';
    }
}

/*
 * Guarda una identidad de aviso vista. Recibe clave/valor, no devuelve datos y
 * solo muta localStorage; fallos por privacidad/cuota se ignoran para que la UI
 * siga funcionando, aunque el modal pueda reaparecer en otra navegación.
 */
function writeUpdateStorage(key, value) {
    try {
        window.localStorage.setItem(key, String(value || ''));
    } catch (error) {
    }
}

/*
 * Asigna texto seguro a un nodo fijo. Recibe id y valor, no devuelve datos y
 * usa textContent sin interpretar Markdown/HTML remoto; si falta el elemento
 * termina sin error. Lo usan todos los campos del modal de actualizaciones.
 */
function setUpdateModalText(id, value) {
    const node = document.getElementById(id);
    if (node) node.textContent = String(value || '');
}

/*
 * Escapa texto que un renderer de Marked devolverá como HTML literal. Recibe
 * cualquier valor y devuelve entidades HTML sin tocar DOM ni red; lo usan los
 * overrides de HTML e imágenes para que esas construcciones queden como texto.
 */
function escapeUpdateMarkdownText(value) {
    return String(value || '')
        .replaceAll('&', '&amp;')
        .replaceAll('<', '&lt;')
        .replaceAll('>', '&gt;')
        .replaceAll('"', '&quot;')
        .replaceAll("'", '&#39;');
}

/*
 * Convierte HTML crudo de un token Markdown en texto inerte. Recibe el token de
 * Marked y devuelve string escapado; no modifica DOM y evita que HTML escrito
 * en una release amplíe la allowlist aplicada después por DOMPurify.
 */
function renderUpdateRawHtmlToken({ text }) {
    return escapeUpdateMarkdownText(text);
}

/*
 * Sustituye una imagen Markdown remota por una etiqueta textual. Recibe el token
 * de Marked y devuelve texto escapado; no carga recursos ni conserva URL/title.
 * Se usa para impedir tracking, contenido activo y cambios de layout del modal.
 */
function renderUpdateImageToken({ text }) {
    const label = String(text || '').trim();
    return escapeUpdateMarkdownText(label ? `[Imagen: ${label}]` : '[Imagen omitida]');
}

/*
 * Crea el renderer acotado del aviso. No recibe entradas y devuelve Renderer o
 * null si Marked no está disponible; no muta configuración global. Reemplaza
 * únicamente HTML crudo e imágenes y delega el resto al parser GFM local.
 */
function createUpdateMarkdownRenderer() {
    if (!window.marked || typeof window.marked.Renderer !== 'function') return null;
    const renderer = new window.marked.Renderer();
    renderer.html = renderUpdateRawHtmlToken;
    renderer.image = renderUpdateImageToken;
    return renderer;
}

/*
 * Valida un enlace inline del Markdown. Recibe cualquier valor y devuelve una
 * URL HTTPS absoluta o string vacío; no hace red ni modifica DOM y rechaza URL
 * largas, credenciales, puertos y esquemas activos. Los enlaces footer usan el
 * validador GitHub más estricto definido aparte.
 */
function getSafeUpdateMarkdownUrl(value) {
    const rawValue = String(value || '').trim();
    if (!rawValue || rawValue.length > 2048) return '';
    try {
        const parsed = new URL(rawValue);
        if (
            parsed.protocol !== 'https:'
            || parsed.username
            || parsed.password
            || parsed.port
        ) {
            return '';
        }
        return parsed.toString();
    } catch (error) {
        return '';
    }
}

/*
 * Renderiza Markdown remoto en un contenedor concreto. Recibe nodo y texto,
 * devuelve bool de éxito y reemplaza solo sus hijos; no hace red. Marked genera
 * HTML con raw HTML/imágenes neutralizados, DOMPurify devuelve DocumentFragment
 * bajo allowlist y cada enlace se revalida antes de montarlo en el DOM.
 */
function renderUpdateMarkdownMessage(node, value) {
    if (
        !node
        || !window.marked
        || typeof window.marked.parse !== 'function'
        || !window.DOMPurify
        || typeof window.DOMPurify.sanitize !== 'function'
    ) {
        return false;
    }
    const renderer = createUpdateMarkdownRenderer();
    if (!renderer) return false;
    try {
        const parsedHtml = window.marked.parse(String(value || ''), {
            async: false,
            breaks: false,
            gfm: true,
            renderer,
        });
        const fragment = window.DOMPurify.sanitize(parsedHtml, {
            ALLOWED_TAGS: UPDATE_MARKDOWN_ALLOWED_TAGS,
            ALLOWED_ATTR: ['href', 'title', 'start'],
            ALLOW_ARIA_ATTR: false,
            ALLOW_DATA_ATTR: false,
            KEEP_CONTENT: true,
            RETURN_DOM_FRAGMENT: true,
            SANITIZE_NAMED_PROPS: true,
        });
        if (!(fragment instanceof DocumentFragment)) return false;
        for (const anchor of fragment.querySelectorAll('a')) {
            const safeUrl = getSafeUpdateMarkdownUrl(anchor.getAttribute('href'));
            if (!safeUrl) {
                anchor.replaceWith(...Array.from(anchor.childNodes));
                continue;
            }
            anchor.href = safeUrl;
            anchor.target = '_blank';
            anchor.rel = 'noopener noreferrer';
        }
        node.replaceChildren(fragment);
        return true;
    } catch (error) {
        return false;
    }
}

/*
 * Añade la advertencia de cuerpo acotado. Recibe contenedor y bool, no devuelve
 * datos y solo crea un párrafo local con textContent cuando backend declaró el
 * truncado; no interpreta contenido remoto ni cambia otros elementos del modal.
 */
function appendUpdateTruncatedNotice(node, isTruncated) {
    if (!node || isTruncated !== true) return;
    const notice = document.createElement('p');
    notice.className = 'update-markdown-truncated';
    notice.textContent = 'Estas notas se han acotado por seguridad. Consulta la publicación completa en GitHub.';
    node.appendChild(notice);
}

/*
 * Presenta el cuerpo de un aviso. Recibe el DTO normalizado, no devuelve datos
 * y modifica exclusivamente update_modal_message; main/develop intentan Markdown
 * seguro y bienvenida/fallo usan texto plano. Depende del renderer y del aviso
 * de truncado, manteniendo textContent como fallback si faltan sus assets.
 */
function setUpdateModalMessage(notice) {
    const node = document.getElementById('update_modal_message');
    if (!node) return;
    const message = String(notice?.message || '');
    const usesMarkdown = (
        (notice?.kind === 'main' || notice?.kind === 'develop')
        && notice?.messageFormat === 'markdown'
    );
    node.replaceChildren();
    const renderedMarkdown = usesMarkdown && renderUpdateMarkdownMessage(node, message);
    node.classList.toggle('is-plain', !renderedMarkdown);
    if (!renderedMarkdown) {
        node.textContent = message;
    }
    appendUpdateTruncatedNotice(node, notice?.messageTruncated === true);
}

/*
 * Revalida un enlace recibido del backend. Recibe un valor y devuelve una URL
 * HTTPS de github.com dentro del repositorio KITSUNARR o string vacío; no hace
 * red ni modifica DOM y rechaza credenciales, puertos y rutas externas.
 */
function getSafeUpdateGithubUrl(value) {
    try {
        const parsed = new URL(String(value || ''));
        const expectedPrefix = '/Kaizy48/KITSUNARR/'.toLowerCase();
        if (
            parsed.protocol !== 'https:'
            || parsed.hostname.toLowerCase() !== 'github.com'
            || parsed.username
            || parsed.password
            || parsed.port
            || !parsed.pathname.toLowerCase().startsWith(expectedPrefix)
        ) {
            return '';
        }
        parsed.hash = '';
        return parsed.toString();
    } catch (error) {
        return '';
    }
}

/*
 * Formatea una fecha ISO remota. Recibe cualquier valor y devuelve fecha/hora
 * local o texto vacío; no hace I/O ni lanza por fechas inválidas y depende solo
 * de Date/Intl del navegador para presentación.
 */
function formatUpdateNoticeDate(value) {
    const date = new Date(String(value || ''));
    if (Number.isNaN(date.getTime())) return '';
    return date.toLocaleString('es-ES', {
        dateStyle: 'medium',
        timeStyle: 'short',
    });
}

/*
 * Construye la bienvenida de la versión ya instalada. Recibe identidad local y
 * devuelve un aviso estático sin URL; no hace I/O ni muta estado. Se muestra una
 * vez por versión únicamente cuando no hay una actualización estable prioritaria.
 */
function buildInstalledVersionNotice(current) {
    const version = String(current?.version || '').trim();
    if (!version) return null;
    return {
        kind: 'welcome',
        identity: version,
        title: 'Kitsunarr actualizado',
        badge: 'INSTALADA',
        currentLabel: version,
        remoteLabel: version,
        message: 'Gracias por instalar esta versión de KITSUNARR. Tus comentarios e issues ayudan a mejorar el proyecto.',
        messageFormat: 'plain',
        messageTruncated: false,
        dateLabel: '',
        url: '',
        linkLabel: '',
    };
}

/*
 * Construye el aviso estable main. Recibe rama remota e identidad local y
 * devuelve un DTO de modal o null sin modificar DOM. Muestra tag o VERSION
 * remota y las notas de la publicación seleccionada por el backend.
 */
function buildMainUpdateNotice(remote, current) {
    if (!remote || remote.available !== true || !remote.identity) return null;
    const remoteLabel = String(remote.tag || remote.version || remote.short_sha || remote.identity);
    const message = String(remote.display_message || remote.message || remote.title || 'Hay una actualización estable disponible.');
    return {
        kind: 'main',
        identity: String(remote.identity),
        title: 'Actualización estable disponible',
        badge: 'MAIN',
        currentLabel: String(current?.version || current?.short_sha || 'Desconocida'),
        remoteLabel,
        message,
        messageFormat: String(remote.display_format || 'markdown'),
        messageTruncated: remote.display_truncated === true,
        dateLabel: formatUpdateNoticeDate(remote.release_published_at || remote.committed_at),
        url: getSafeUpdateGithubUrl(remote.display_url || remote.release_url || remote.url),
        linkLabel: remote.tag ? 'Ver release en GitHub' : 'Ver commit en GitHub',
    };
}

/*
 * Construye el aviso experimental develop. Recibe rama remota e identidad
 * local y devuelve DTO o null; no hace I/O ni marca la notificación como vista.
 * Usa VERSION y las notas del commit, con SHA para ramas anteriores que carecen
 * del archivo. Se abre solo al pulsar el triángulo.
 */
function buildDevelopUpdateNotice(remote, current) {
    if (!remote || remote.available !== true || !remote.identity) return null;
    const installed = remote.version ? current?.version : current?.short_sha || current?.version;
    return {
        kind: 'develop',
        identity: String(remote.identity),
        title: 'Nueva compilación de desarrollo',
        badge: 'DEVELOP',
        currentLabel: String(installed || 'Desconocida'),
        remoteLabel: String(remote.version || remote.short_sha || remote.identity),
        message: String(remote.display_message || remote.message || remote.title || 'Hay cambios disponibles en develop.'),
        messageFormat: String(remote.display_format || 'markdown'),
        messageTruncated: remote.display_truncated === true,
        dateLabel: formatUpdateNoticeDate(remote.committed_at),
        url: getSafeUpdateGithubUrl(remote.display_url || remote.url),
        linkLabel: 'Ver commit en GitHub',
    };
}

/*
 * Muestra u oculta el indicador develop. Recibe disponibilidad y título remoto,
 * no devuelve datos y actualiza hidden/ARIA/title de un botón separado del
 * logout; no inserta HTML ni abre el modal automáticamente.
 */
function setDevelopUpdateIndicator(available, title = '') {
    const indicator = document.getElementById('develop_update_indicator');
    if (!indicator) return;
    const isAvailable = available === true;
    indicator.hidden = !isAvailable;
    indicator.setAttribute('aria-hidden', isAvailable ? 'false' : 'true');
    indicator.title = isAvailable
        ? `Nueva versión develop: ${String(title || 'commit disponible')}`
        : 'Sin novedades en develop';
}

/*
 * Renderiza y abre el modal compartido. Recibe un aviso normalizado, no devuelve
 * datos y actualiza texto, Markdown saneado, enlace revalidado, ARIA y foco;
 * solo main/develop interpretan Markdown mediante setUpdateModalMessage y nunca
 * confía en HTML remoto. Depende de los IDs y assets locales de base.html.
 */
function renderUpdateNoticeModal(notice) {
    const modal = document.getElementById('updateVersionModal');
    if (!modal || !notice) return;
    updateNoticeState.active = notice;
    if (!updateNoticeState.lastFocused?.isConnected) {
        updateNoticeState.lastFocused = document.activeElement instanceof HTMLElement
            ? document.activeElement
            : null;
    }

    modal.dataset.noticeKind = notice.kind;
    setUpdateModalText('update_modal_title', notice.title);
    setUpdateModalText('update_modal_channel', notice.badge);
    setUpdateModalText('update_modal_current', notice.currentLabel);
    setUpdateModalText('update_modal_remote', notice.remoteLabel);
    setUpdateModalMessage(notice);
    setUpdateModalText('update_modal_date', notice.dateLabel);

    const dateRow = document.getElementById('update_modal_date_row');
    if (dateRow) dateRow.hidden = !notice.dateLabel;

    const link = document.getElementById('update_modal_link');
    const safeUrl = getSafeUpdateGithubUrl(notice.url);
    if (link) {
        link.hidden = !safeUrl;
        link.href = safeUrl || '#';
        link.textContent = notice.linkLabel || 'Ver en GitHub';
    }

    modal.classList.remove('hidden');
    modal.setAttribute('aria-hidden', 'false');
    document.getElementById('update_modal_close')?.focus();
}

/*
 * Abre el siguiente aviso pendiente si no hay otro activo. No recibe ni devuelve
 * datos; consume una cola acotada a bienvenida/main/develop y llama al renderer.
 * No hace red y evita que respuestas asíncronas pisen un modal visible.
 */
function showNextQueuedUpdateNotice() {
    if (updateNoticeState.active || updateNoticeState.queue.length === 0) return;
    const nextNotice = updateNoticeState.queue.shift();
    renderUpdateNoticeModal(nextNotice);
}

/*
 * Añade un aviso si su tipo/identidad no está activo ni pendiente. Recibe DTO,
 * no devuelve datos y muta una cola de máximo tres elementos antes de intentar
 * mostrarla; entradas inválidas se ignoran. Depende de showNextQueuedUpdateNotice.
 */
function enqueueUpdateNotice(notice) {
    if (!notice || !notice.kind || !notice.identity) return;
    if (
        updateNoticeState.active
        && updateNoticeState.active.kind === notice.kind
        && updateNoticeState.active.identity === notice.identity
    ) {
        return;
    }
    for (const queued of updateNoticeState.queue) {
        if (queued.kind === notice.kind && queued.identity === notice.identity) return;
    }
    if (updateNoticeState.queue.length < 3) updateNoticeState.queue.push(notice);
    showNextQueuedUpdateNotice();
}

/*
 * Cierra el modal y registra la identidad vista cuando corresponde. No recibe ni
 * devuelve datos; muta clases/ARIA/localStorage, restaura foco cuando no quedan
 * avisos y abre el siguiente en cola. Es el handler global usado por base.html.
 */
function closeVersionModal() {
    const modal = document.getElementById('updateVersionModal');
    const notice = updateNoticeState.active;
    if (notice?.kind === 'main') {
        writeUpdateStorage(UPDATE_MAIN_SEEN_KEY, notice.identity);
    } else if (notice?.kind === 'welcome') {
        writeUpdateStorage(UPDATE_CURRENT_SEEN_KEY, notice.identity);
    }

    if (modal) {
        modal.classList.add('hidden');
        modal.setAttribute('aria-hidden', 'true');
    }
    updateNoticeState.active = null;
    if (updateNoticeState.queue.length > 0) {
        showNextQueuedUpdateNotice();
        return;
    }
    if (updateNoticeState.lastFocused?.isConnected) {
        updateNoticeState.lastFocused.focus();
    }
    updateNoticeState.lastFocused = null;
}

/*
 * Abre al pulsar el indicador el detalle develop ya cargado. No recibe ni
 * devuelve datos; construye/encola el aviso sin consultar GitHub de nuevo. Si no
 * existe snapshot disponible termina sin error. Depende del estado y builders.
 */
function openDevelopUpdateNotice() {
    const data = updateNoticeState.data;
    const notice = buildDevelopUpdateNotice(data?.develop, data?.current);
    if (notice) enqueueUpdateNotice(notice);
}

/*
 * Confina Tab dentro del modal y permite cerrarlo con Escape. Recibe KeyboardEvent,
 * no devuelve datos y puede prevenir navegación de foco; solo actúa con un aviso
 * activo. Depende de closeVersionModal y controles focusables de base.html.
 */
function handleUpdateModalKeyboard(event) {
    if (!updateNoticeState.active) return;
    if (event.key === 'Escape') {
        event.preventDefault();
        closeVersionModal();
        return;
    }
    if (event.key !== 'Tab') return;
    const modal = document.getElementById('updateVersionModal');
    if (!modal) return;
    const focusable = modal.querySelectorAll('button:not([hidden]), a[href]:not([hidden])');
    if (focusable.length === 0) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
    }
}

/*
 * Lee JSON de una Response sin propagar errores de parseo. Recibe Response y
 * devuelve objeto o {}; no modifica estado ni DOM y permite clasificar 401/HTTP
 * de forma homogénea en loadUpdateNotices.
 */
async function parseUpdateResponseJson(response) {
    try {
        const data = await response.json();
        return data && typeof data === 'object' ? data : {};
    } catch (error) {
        return {};
    }
}

/*
 * Consulta el endpoint local una vez al montar cada página. No recibe ni devuelve
 * valor útil; evita solapamiento, gestiona redirect 401, actualiza indicador y
 * muestra main automáticamente una vez por identidad. GitHub nunca se consulta
 * desde el navegador: TTL/backoff/stale pertenecen al backend.
 */
async function loadUpdateNotices() {
    if (updateNoticeState.checking) return;
    updateNoticeState.checking = true;
    try {
        const response = await fetch('/api/ui/updates', {
            headers: { Accept: 'application/json' },
            cache: 'no-store',
        });
        const data = await parseUpdateResponseJson(response);
        if (response.status === 401 && data.redirect) {
            window.location.href = data.redirect;
            return;
        }
        if (!response.ok || !data.current || !data.main || !data.develop) return;

        updateNoticeState.data = data;
        setDevelopUpdateIndicator(data.develop.available, data.develop.title);

        const mainNotice = buildMainUpdateNotice(data.main, data.current);
        const seenMainIdentity = readUpdateStorage(UPDATE_MAIN_SEEN_KEY);
        if (mainNotice && seenMainIdentity !== mainNotice.identity) {
            enqueueUpdateNotice(mainNotice);
            return;
        }

        const welcomeNotice = buildInstalledVersionNotice(data.current);
        const seenCurrentVersion = readUpdateStorage(UPDATE_CURRENT_SEEN_KEY);
        if (welcomeNotice && seenCurrentVersion !== welcomeNotice.identity) {
            enqueueUpdateNotice(welcomeNotice);
        }
    } catch (error) {
        setDevelopUpdateIndicator(false);
    } finally {
        updateNoticeState.checking = false;
    }
}

/*
 * Monta el checker y sus controles globales al cargar el shell autenticado. No
 * recibe ni devuelve datos; registra listeners nominales, inicia la consulta
 * local y evita inicialización duplicada mediante data-update-ready.
 */
function initializeUpdateNotices() {
    const modal = document.getElementById('updateVersionModal');
    if (!modal || modal.dataset.updateReady === 'true') return;
    modal.dataset.updateReady = 'true';
    document.getElementById('develop_update_indicator')?.addEventListener('click', openDevelopUpdateNotice);
    document.getElementById('update_modal_close')?.addEventListener('click', closeVersionModal);
    document.addEventListener('keydown', handleUpdateModalKeyboard);
    loadUpdateNotices();
}

document.addEventListener('DOMContentLoaded', initializeUpdateNotices, { once: true });
