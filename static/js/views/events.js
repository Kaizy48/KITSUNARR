/*
 * BLOQUE CONSOLA ESTRUCTURADA DE EVENTOS
 */

const LOG_REFRESH_INTERVAL_MS = 5000;
const logViewState = {
    level: '',
    category: '',
    query: '',
    inFlight: false,
    exportInFlight: false,
    refreshTimer: null,
    searchTimer: null,
};

/*
 * Actualiza el estado textual de refresco. Recibe mensaje y flag de carga, no
 * devuelve valor y modifica texto/clase/icono de un nodo controlado; si la vista
 * no está montada termina sin error. No interpreta HTML remoto.
 */
function setLogRefreshStatus(message, isLoading = false) {
    const status = document.getElementById('logs_refresh_status');
    if (!status) return;
    status.classList.toggle('is-loading', Boolean(isLoading));
    const icon = status.querySelector('i');
    status.replaceChildren();
    if (icon) status.appendChild(icon);
    status.appendChild(document.createTextNode(` ${String(message || '')}`));
}

/*
 * Construye la URL de consulta desde el estado actual. No recibe argumentos,
 * devuelve ruta con URLSearchParams y no hace I/O; omite filtros vacíos, limita
 * el resultado a 300 eventos y depende únicamente de logViewState.
 */
function buildLogRequestUrl() {
    const params = new URLSearchParams({ limit: '300' });
    if (logViewState.level) params.set('level', logViewState.level);
    if (logViewState.category) params.set('category', logViewState.category);
    if (logViewState.query) params.set('query', logViewState.query);
    return `/api/ui/logs?${params.toString()}`;
}

/*
 * Rellena los contadores de severidad. Recibe el objeto counts del backend, no
 * devuelve datos y usa textContent con enteros no negativos; valores inválidos
 * caen a cero. El total incluye DEBUG/CRITICAL además de los tres destacados.
 */
function renderLogCounts(counts) {
    const safeCounts = counts && typeof counts === 'object' ? counts : {};
    const readCount =
        /*
         * Recibe una clave de severidad y devuelve su contador finito entero no
         * negativo, o cero si el DTO no es válido. Solo lee safeCounts, sin DOM ni
         * red; renderLogCounts usa el resultado para sumar y mostrar contadores.
         */
        key => {
        const value = Number(safeCounts[key]);
        return Number.isFinite(value) && value >= 0 ? Math.floor(value) : 0;
    };
    const total = ['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL']
        .reduce(
            /*
             * Acumula sum + readCount(key) en renderLogCounts; devuelve el acumulador que reduce
             * pasa a la siguiente entrada.
             */
            (sum, key) => sum + readCount(key), 0);
    const values = {
        log_count_all: total,
        log_count_info: readCount('INFO'),
        log_count_warning: readCount('WARNING'),
        log_count_error: readCount('ERROR') + readCount('CRITICAL'),
    };
    Object.entries(values).forEach(
        /*
         * Recorre los elementos en renderLogCounts para actualizar el estado capturado; no
         * construye otra colección ni consume el valor de retorno. Entradas: [id, value].
         * Depende de getElementById.
         */
        ([id, value]) => {
        const node = document.getElementById(id);
        if (node) node.textContent = String(value);
    });
}

/*
 * Sincroniza las opciones de componente. Recibe una lista cerrada devuelta por
 * el backend, no devuelve valor y reconstruye el select con textContent; conserva
 * el filtro actual si sigue disponible o lo limpia y evita HTML no confiable.
 */
function renderLogCategories(categories) {
    const select = document.getElementById('log_category_filter');
    if (!select) return;
    const normalized = Array.isArray(categories)
        ? Array.from(new Set(categories.map(String).filter(Boolean)))
        : [];
    const selected = logViewState.category;
    select.replaceChildren();
    const allOption = document.createElement('option');
    allOption.value = '';
    allOption.textContent = 'Todos los componentes';
    select.appendChild(allOption);
    normalized.forEach(
        /*
         * Recorre los elementos en renderLogCategories para actualizar el estado capturado; no
         * construye otra colección ni consume el valor de retorno. Entradas: category. Depende
         * de createElement, replaceAll, appendChild.
         */
        category => {
        const option = document.createElement('option');
        option.value = category;
        option.textContent = category.replaceAll('_', ' · ');
        select.appendChild(option);
    });
    if (selected && normalized.includes(selected)) {
        select.value = selected;
    } else if (selected) {
        logViewState.category = '';
        select.value = '';
    }
}

/*
 * Crea una fila segura para un evento. Recibe un objeto estructurado, devuelve
 * HTMLElement y solo asigna campos remotos mediante textContent/dataset; datos
 * ausentes usan placeholders y no lanza por tipos inesperados. El CSS decide la
 * apariencia de los niveles cerrados entregados por el backend.
 */
function createLogEventRow(event) {
    const item = event && typeof event === 'object' ? event : {};
    const level = String(item.level || 'INFO');
    const row = document.createElement('article');
    row.className = 'event-row';
    row.dataset.level = level;

    const timestamp = document.createElement('time');
    timestamp.className = 'event-time';
    timestamp.textContent = String(item.timestamp || 'Sin fecha');

    const levelBadge = document.createElement('span');
    levelBadge.className = 'event-level';
    levelBadge.dataset.level = level;
    levelBadge.textContent = level;

    const categoryBadge = document.createElement('span');
    categoryBadge.className = 'event-category';
    categoryBadge.textContent = String(item.category || 'GENERAL').replaceAll('_', ' · ');

    const message = document.createElement('p');
    message.className = 'event-message';
    message.textContent = String(item.message || 'Evento sin descripción.');

    row.append(timestamp, levelBadge, categoryBadge, message);
    return row;
}

/*
 * Renderiza la colección filtrada y conserva el scroll si el usuario estaba al
 * final. Recibe array, no devuelve valor y reemplaza el role=log mediante nodos
 * seguros; vacío muestra una explicación. Actualiza además el contador visible.
 */
function renderLogEvents(events) {
    const consoleElement = document.getElementById('log-console');
    const visibleCount = document.getElementById('logs_visible_count');
    if (!consoleElement) return;
    const safeEvents = Array.isArray(events) ? events : [];
    const wasAtBottom = (
        consoleElement.scrollHeight - consoleElement.clientHeight
        <= consoleElement.scrollTop + 60
    );

    consoleElement.replaceChildren();
    if (!safeEvents.length) {
        const empty = document.createElement('div');
        empty.className = 'events-empty';
        empty.textContent = 'No hay eventos que coincidan con los filtros actuales.';
        consoleElement.appendChild(empty);
    } else {
        const fragment = document.createDocumentFragment();
        safeEvents.forEach(
            /*
             * Recorre los elementos en renderLogEvents para actualizar el estado capturado; no
             * construye otra colección ni consume el valor de retorno. Entradas: event. Depende de
             * appendChild, createLogEventRow.
             */
            event => fragment.appendChild(createLogEventRow(event)));
        consoleElement.appendChild(fragment);
    }
    if (visibleCount) {
        visibleCount.textContent = `${safeEvents.length} ${safeEvents.length === 1 ? 'evento visible' : 'eventos visibles'}`;
    }
    if (wasAtBottom) consoleElement.scrollTop = consoleElement.scrollHeight;
}

/*
 * Programa el siguiente auto-refresco sin solapar peticiones. Recibe espera
 * opcional, no devuelve valor y sustituye el timeout previo; al dispararse llama
 * fetchLogs. Depende de logViewState y window.setTimeout/clearTimeout.
 */
function scheduleLogRefresh(delay = LOG_REFRESH_INTERVAL_MS) {
    if (logViewState.refreshTimer !== null) {
        window.clearTimeout(logViewState.refreshTimer);
    }
    /*
     * Ejecuta { logViewState.refreshTimer = null; fetchLogs(); } al activarse setTimeout en
     * scheduleLogRefresh; usa el estado capturado y la cancelación queda en el controlador
     * dueño del temporizador. Entradas: ninguna; usa su cierre léxico. Depende de fetchLogs.
     */
    logViewState.refreshTimer = window.setTimeout(() => {
        logViewState.refreshTimer = null;
        fetchLogs();
    }, delay);
}

/*
 * Solicita eventos estructurados y actualiza consola/filtros/resumen. No recibe
 * datos ni devuelve valor útil; usa un guard inFlight, gestiona HTTP/401 y deja
 * siempre agendado el siguiente refresco. Errores conservan el contenido actual
 * y muestran estado, sin insertar mensajes remotos como HTML.
 */
async function fetchLogs() {
    if (logViewState.inFlight) return;
    logViewState.inFlight = true;
    setLogRefreshStatus('Actualizando…', true);
    try {
        const response = await fetch(buildLogRequestUrl(), { headers: { Accept: 'application/json' } });
        const data = await response.json().catch(
            /*
             * Recupera un fallo al interpretar JSON devolviendo un objeto vacío. No
             * convierte la petición en éxito: fetchLogs valida después HTTP y
             * events y muestra el error; no hace otra solicitud ni retiene la
             * excepción.
             */
            () => ({}));
        if (response.status === 401 && data.redirect) {
            window.location.href = data.redirect;
            return;
        }
        if (!response.ok || data.success === false || !Array.isArray(data.events)) {
            throw new Error('Respuesta de eventos no válida.');
        }
        renderLogCounts(data.counts);
        renderLogCategories(data.available_categories);
        renderLogEvents(data.events);
        const now = new Date().toLocaleTimeString('es-ES', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
        setLogRefreshStatus(`Actualizado ${now}`);
    } catch (error) {
        setLogRefreshStatus('No se pudo actualizar');
    } finally {
        logViewState.inFlight = false;
        scheduleLogRefresh();
    }
}

/*
 * Activa un nivel desde su chip. Recibe el botón pulsado, no devuelve valor y
 * actualiza estado, clases y aria-pressed del grupo antes de refrescar; valores
 * proceden de data-log-level estático. Depende de fetchLogs y del DOM de filtros.
 */
function selectLogLevel(button) {
    if (!(button instanceof HTMLElement)) return;
    logViewState.level = button.dataset.logLevel || '';
    document.querySelectorAll('[data-log-level]').forEach(
        /*
         * Recorre los elementos en selectLogLevel para actualizar el estado capturado; no
         * construye otra colección ni consume el valor de retorno. Entradas: candidate. Depende
         * de toggle, setAttribute.
         */
        candidate => {
        const active = candidate === button;
        candidate.classList.toggle('is-active', active);
        candidate.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
    fetchLogs();
}

/*
 * Vacía logs tras confirmación. No recibe datos ni devuelve valor útil; llama al
 * endpoint DELETE, muestra toast y refresca. Errores HTTP/red son genéricos y no
 * cambian la consola. Depende de appConfirm/showToast/fetchLogs globales.
 */
async function clearLogs() {
    const accepted = await appConfirm(
        '¿Estás seguro de que quieres vaciar el registro activo y sus copias rotadas?',
        'Confirmar limpieza de logs'
    );
    if (!accepted) return;
    try {
        const response = await fetch('/api/ui/logs', { method: 'DELETE' });
        const data = await response.json().catch(
            /*
             * Devuelve objeto vacío si el DELETE no contiene JSON interpretable.
             * clearLogs comprueba después HTTP/success y conserva el diagnóstico de
             * fallo; no reintenta ni informa borrado correcto por esta
             * recuperación.
             */
            () => ({}));
        if (!response.ok || !data.success) throw new Error('No se pudo limpiar.');
        showToast('Registro de eventos limpiado.');
        await fetchLogs();
    } catch (error) {
        showToast('No se pudo limpiar el registro de eventos.', false);
    }
}


/*
 * Confirma y descarga una copia censurada del historial de logs. No recibe
 * datos ni devuelve valor útil; bloquea dobles clics, exige respuesta text/plain,
 * crea/revoca un ObjectURL local y muestra errores genéricos. Depende del
 * endpoint /api/ui/logs/export y de appConfirm/showToast, sin insertar HTML remoto.
 */
async function exportSafeLogs() {
    if (logViewState.exportInFlight) return;
    const accepted = await appConfirm(
        'Se generará un archivo de diagnóstico con el historial activo y rotado.\n\n'
        + 'KITSUNARR censurará direcciones IPv4/IPv6 y sus puertos, API keys, tokens, '
        + 'cabeceras Authorization, cookies, usuarios o contraseñas incluidas en URLs '
        + 'y contraseñas etiquetadas.\n\n'
        + 'Revisa manualmente el archivo antes de compartirlo: ningún filtro automático '
        + 'puede reconocer todos los datos sensibles escritos como texto libre.',
        'Exportar diagnóstico censurado'
    );
    if (!accepted) return;

    const button = document.getElementById('btn_export_logs');
    logViewState.exportInFlight = true;
    if (button) {
        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
    }
    try {
        const response = await fetch('/api/ui/logs/export', {
            headers: { Accept: 'text/plain' },
            cache: 'no-store',
        });
        if (response.status === 401) {
            window.location.href = '/login';
            return;
        }
        const contentType = String(response.headers.get('content-type') || '').toLowerCase();
        if (!response.ok || !contentType.startsWith('text/plain')) {
            throw new Error('Respuesta de exportación no válida.');
        }
        const payload = await response.blob();
        const downloadUrl = URL.createObjectURL(payload);
        const downloadLink = document.createElement('a');
        const timestamp = new Date().toISOString().replace(/[:.]/g, '-');
        downloadLink.href = downloadUrl;
        downloadLink.download = `kitsunarr-diagnostico-${timestamp}.log`;
        downloadLink.hidden = true;
        document.body.appendChild(downloadLink);
        downloadLink.click();
        downloadLink.remove();
        URL.revokeObjectURL(downloadUrl);
        showToast('Log de diagnóstico censurado preparado. Revísalo antes de compartirlo.');
    } catch (error) {
        showToast('No se pudo exportar el registro de eventos.', false);
    } finally {
        logViewState.exportInFlight = false;
        if (button) {
            button.disabled = false;
            button.removeAttribute('aria-busy');
        }
    }
}


/*
 * Selecciona la severidad asociada al botón pulsado. Recibe MouseEvent, no
 * devuelve valor y delega estado/consulta en selectLogLevel; ignora targets que
 * no sean botones para mantener el contrato accesible.
 */
function handleLogLevelClick(event) {
    const button = event.currentTarget;
    if (button instanceof HTMLButtonElement) selectLogLevel(button);
}

/*
 * Cambia el componente de log filtrado. Recibe Event, no devuelve valor, muta el
 * estado local y solicita datos; tolera un target ajeno sin lanzar excepciones.
 */
function handleLogCategoryChange(event) {
    logViewState.category = event.currentTarget?.value || '';
    fetchLogs();
}

/*
 * Aplica debounce al texto de búsqueda. Recibe InputEvent, no devuelve valor y
 * reemplaza un timeout previo; tras 250 ms actualiza estado y consulta backend.
 */
function handleLogSearchInput(event) {
    if (logViewState.searchTimer !== null) window.clearTimeout(logViewState.searchTimer);
    const value = String(event.currentTarget?.value || '').trim();
    /*
     * Ejecuta { logViewState.searchTimer = null; logViewState.query = value; fetchLogs(); }
     * al activarse setTimeout en handleLogSearchInput; usa el estado capturado y la
     * cancelación queda en el controlador dueño del temporizador. Entradas: ninguna; usa su
     * cierre léxico. Depende de fetchLogs.
     */
    logViewState.searchTimer = window.setTimeout(() => {
        logViewState.searchTimer = null;
        logViewState.query = value;
        fetchLogs();
    }, 250);
}

/*
 * Libera los timeouts al abandonar la vista. Recibe Event, no devuelve valor y
 * cancela polling/debounce existentes; no hace red ni altera el DOM.
 */
function cleanupEventsView() {
    if (logViewState.refreshTimer !== null) window.clearTimeout(logViewState.refreshTimer);
    if (logViewState.searchTimer !== null) window.clearTimeout(logViewState.searchTimer);
}

/*
 * Monta listeners y primera consulta de la vista. No recibe ni devuelve datos;
 * solo actúa si existe #log-console, aplica debounce de 250 ms a la búsqueda y
 * enlaza refresco, limpieza y exportación; cancela el polling al abandonar la
 * página. Depende de todos los helpers y evita setInterval/peticiones simultáneas.
 */
function initializeEventsView() {
    if (!document.getElementById('log-console')) return;
    /*
     * Conecta cada botón de severidad con el handler nominal. Recibe botón, no
     * devuelve datos y añade un listener DOM; depende de handleLogLevelClick.
     */
    document.querySelectorAll('[data-log-level]').forEach(
        /*
         * Recorre los elementos en initializeEventsView para actualizar el estado capturado; no
         * construye otra colección ni consume el valor de retorno. Entradas: button. Depende de
         * addEventListener.
         */
        button => {
        button.addEventListener('click', handleLogLevelClick);
    });
    document.getElementById('log_category_filter')?.addEventListener('change', handleLogCategoryChange);
    document.getElementById('log_search_filter')?.addEventListener('input', handleLogSearchInput);
    document.getElementById('btn_refresh_logs')?.addEventListener('click', fetchLogs);
    document.getElementById('btn_clear_logs')?.addEventListener('click', clearLogs);
    document.getElementById('btn_export_logs')?.addEventListener('click', exportSafeLogs);
    window.addEventListener('beforeunload', cleanupEventsView, { once: true });
    fetchLogs();
}

document.addEventListener('DOMContentLoaded', initializeEventsView);
