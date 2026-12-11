/*
 * BLOQUE LABORATORIO DE IA
 */

let labCacheData = [];

/*
 * Escapa texto para mostrar respuestas de IA y metadatos sin inyectar HTML.
 */
function escapeHtml(value) {
    return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

/*
 * Convierte objetos o cadenas a un JSON legible para paneles de diagnóstico.
 */
function prettyJson(value) {
    try {
        if (typeof value === 'string') return value;
        return JSON.stringify(value ?? {}, null, 2);
    } catch {
        return String(value ?? '');
    }
}

/*
 * Obtiene el valor numérico de una ficha para ordenar torrents por ID del tracker.
 */
function getGuidNumericValue(t) {
    const raw = t?.source_guid || t?.guid || '';
    const cleaned = String(raw).replace(/^[A-Za-z]{2,5}-/, '');
    const parsed = parseInt(cleaned, 10);
    return Number.isNaN(parsed) ? 0 : parsed;
}

/*
 * Genera una cápsula resumen para la previsualización del resultado de IA.
 */
function buildSummaryBadge(label, value, colorClass = 'text-cyan-300') {
    return `
        <div class="bg-black/60 border border-gray-800 rounded px-3 py-2">
            <div class="text-[10px] uppercase tracking-wider text-gray-500">${escapeHtml(label)}</div>
            <div class="text-xs font-bold ${colorClass}">${escapeHtml(value ?? '-')}</div>
        </div>
    `;
}

/*
 * Renderiza una previsualización IA sin persistirla. Recibe la respuesta y
 * devuelve HTML escapado; etiqueta -1 como no identificada, 0 como S00 y
 * depende de normalizeSeasonNumber y los helpers de badges. Distingue preview
 * sin modificar torrent de refresco del catálogo/cuota que sí puede ocurrir.
 */
function renderAITestSuccess(data) {
    const preview = data.preview || {};
    const resolution = preview.tvdb_resolution || {};

    const translatedTitle = preview.ai_translated_title || data?.result?.translated_title || data?.result?.titulo_limpio || '-';
    const acceptedTvdb = resolution.accepted_tvdb_id || '-';
    const parsedSeason = normalizeSeasonNumber(preview.parsed_season);
    const seasonText = parsedSeason >= 0
        ? `S${String(parsedSeason).padStart(2, '0')}`
        : 'Sin identificar';
    const batchText = preview.is_batch ? 'Sí' : 'No';
    const tvdbStatus = preview.tvdb_status || '-';
    const rejection = resolution.rejection_reason || 'Ninguno';

    return `
        <div class="space-y-4 w-full">
            <div class="text-green-300 font-semibold">Previsualización sin modificar la ficha torrent. Puede actualizar el catálogo Sonarr y consumir cuota IA.</div>

            <div class="grid grid-cols-2 lg:grid-cols-5 gap-2">
                ${buildSummaryBadge('Título Final', translatedTitle, 'text-green-300')}
                ${buildSummaryBadge('TVDB Final', acceptedTvdb, acceptedTvdb === '-' ? 'text-yellow-300' : 'text-cyan-300')}
                ${buildSummaryBadge('Temporada', seasonText, 'text-purple-300')}
                ${buildSummaryBadge('Pack', batchText, 'text-blue-300')}
                ${buildSummaryBadge('Identidad Sonarr', tvdbStatus, tvdbStatus === 'Listo' ? 'text-green-300' : 'text-yellow-300')}
            </div>

            <div class="grid grid-cols-1 lg:grid-cols-2 gap-3">
                <div class="bg-black/60 border border-gray-800 rounded p-3">
                    <div class="text-[11px] uppercase tracking-wider text-yellow-500 font-bold mb-2">Diagnóstico de identidad Sonarr (ID externo TVDB)</div>
                    <div class="text-xs text-gray-300 leading-relaxed">
                        <div><span class="text-gray-500">Candidato del resolvedor:</span> <span class="text-cyan-300 font-mono">${escapeHtml(resolution.suggested_tvdb_id || '-')}</span></div>
                        <div><span class="text-gray-500">Aceptado tras validación:</span> <span class="text-green-300 font-mono">${escapeHtml(resolution.accepted_tvdb_id || '-')}</span></div>
                        <div><span class="text-gray-500">Candidatos permitidos:</span> <span class="text-white font-mono">${escapeHtml((resolution.candidate_ids || []).join(', ') || '-')}</span></div>
                        <div><span class="text-gray-500">Rechazo:</span> <span class="text-red-300">${escapeHtml(rejection)}</span></div>
                    </div>
                </div>

                <div class="bg-black/60 border border-gray-800 rounded p-3">
                    <div class="text-[11px] uppercase tracking-wider text-purple-400 font-bold mb-2">JSON Devuelto por el Modelo</div>
                    <pre class="text-xs text-green-300 whitespace-pre-wrap break-words font-mono">${escapeHtml(prettyJson(data.result))}</pre>
                </div>
            </div>

            <div class="bg-black/60 border border-gray-800 rounded p-3">
                <div class="text-[11px] uppercase tracking-wider text-blue-400 font-bold mb-2">Vista Técnica Completa de la Simulación</div>
                <pre class="text-xs text-gray-300 whitespace-pre-wrap break-words font-mono">${escapeHtml(prettyJson(preview))}</pre>
            </div>
        </div>
    `;
}

/*
 * Añade una línea segura a la terminal de ping. Recibe contenedor, texto y clases
 * locales, devuelve el nodo creado y modifica solo ese DOM mediante textContent;
 * no hace red ni interpreta respuestas del proveedor como HTML. Puede propagar
 * errores DOM y depende de document.createElement.
 */
function appendAIPingLine(container, message, className) {
    const line = document.createElement('div');
    line.className = className;
    line.textContent = String(message ?? '');
    container.appendChild(line);
    return line;
}

/*
 * Ejecuta un ping contra la configuración IA temporal. No recibe ni devuelve un
 * valor útil; lee el formulario, bloquea/restaura el botón, hace POST y añade
 * diagnóstico como texto seguro. Errores HTTP/proveedor se muestran sin insertar
 * HTML remoto y fallos de red usan mensaje fijo; depende de fetch, showToast y
 * appendAIPingLine.
 */
async function runAIPing() {
    const term = document.getElementById('ping_terminal');
    const btn = document.getElementById('btn_run_ping');
    const provider = document.getElementById('ping_provider').value;
    const model = document.getElementById('ping_model').value;
    const key = document.getElementById('ping_key').value;
    const url = document.getElementById('ping_url').value;

    term.replaceChildren();
    appendAIPingLine(term, `> Iniciando ping al proveedor: ${provider}...`, 'text-yellow-400 mb-1');
    appendAIPingLine(term, `> Modelo objetivo: ${model}`, 'text-gray-500 mb-2');

    btn.disabled = true;
    btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin mr-2"></i> Conectando...';

    try {
        const start = performance.now();
        const res = await fetch('/api/ui/ai/ping', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                config: { provider: provider, model_name: model, api_key: key, base_url: url, is_enabled: true, is_automated: false }
            })
        });
        const data = await res.json();
        const ms = (performance.now() - start).toFixed(0);
        if (typeof window !== 'undefined') window.KitsunarrHealth?.refresh(true);

        if (data.success) {
            appendAIPingLine(term, `> Respuesta recibida en ${ms}ms:`, 'text-green-400');
            appendAIPingLine(
                term,
                `"${String(data.result ?? '')}"`,
                'text-green-300 ml-4 border-l-2 border-green-800 pl-2 my-2 whitespace-pre-wrap break-words',
            );
            appendAIPingLine(term, '> ESTADO: CONEXIÓN ESTABLECIDA.', 'text-blue-400 font-bold mt-2');
        } else {
            appendAIPingLine(term, `> ERROR: ${String(data.error || 'Error desconocido')}`, 'text-red-400 mt-2');
            if ((data.error || '').toLowerCase().includes('motor de ia está desactivado')) {
                showToast('Activa el switch del motor de IA en Configuración para usar Ping.', false);
            }
            if ((data.error || '').toLowerCase().includes('alta demanda')) {
                showToast('Proveedor IA con alta demanda. Reintenta en unos minutos.', false);
            }
            if ((data.error || '').toLowerCase().includes('modelo ia no disponible')) {
                showToast('El modelo no está disponible para este proveedor. Revisa modelo/API.', false);
            }
        }
    } catch (e) {
        appendAIPingLine(term, '> FALLO CRÍTICO: No se pudo alcanzar el servidor interno.', 'text-red-400 mt-2');
    } finally {
        btn.disabled = false;
        btn.innerHTML = '<i class="fa-solid fa-wifi text-yellow-500 mr-2"></i> Testear Conexión';
        term.scrollTop = term.scrollHeight;
    }
}

/*
 * Carga las fichas torrent disponibles para probar una normalización de IA.
 */
async function populateAITestDropdown() {
    if (!document.getElementById('test_ai_dropdown_list')) return;
    try {
        const res = await fetch('/api/ui/cache');
        const data = await res.json();

        if (data.success) {
            labCacheData = data.torrents;

            labCacheData.sort(
                /*
                 * Compara dos elementos mediante { const weights = { 'Pendiente': 3, 'Error': 2,
                 * 'Manual': 1, 'Listo': 0 }; const wA = weights[a.ai_status] || 0; const wB =
                 * weights[b.ai_status]… en populateAITestDropdown; devuelve el signo de orden que
                 * consume sort, no una colección nueva.
                 */
                (a, b) => {
                const weights = { 'Pendiente': 3, 'Error': 2, 'Manual': 1, 'Listo': 0 };
                const wA = weights[a.ai_status] || 0;
                const wB = weights[b.ai_status] || 0;

                if (wB !== wA) return wB - wA;
                return getGuidNumericValue(b) - getGuidNumericValue(a);
            });

            renderAITestDropdown(labCacheData);
        }
    } catch (e) {
        console.error("Error cargando caché para IA:", e);
    }
}

/*
 * Renderiza el desplegable de torrents para pruebas IA. Recibe una colección, no
 * devuelve datos y reemplaza hasta cincuenta opciones; títulos tracker se escriben
 * con textContent y estados usan clases de una tabla local cerrada. Cada opción
 * conserva su DTO en clausura y delega la selección; errores DOM se propagan y
 * depende de selectAITestTorrent.
 */
function renderAITestDropdown(torrents) {
    const list = document.getElementById('test_ai_dropdown_list');
    if (!list) return;
    list.replaceChildren();

    const statusStyles = {
        Listo: 'text-xs bg-green-900/50 text-green-400 px-2 py-0.5 rounded border border-green-700',
        Pendiente: 'text-xs bg-yellow-900/50 text-yellow-400 px-2 py-0.5 rounded border border-yellow-700',
        Error: 'text-xs bg-red-900/50 text-red-400 px-2 py-0.5 rounded border border-red-700',
        Manual: 'text-xs bg-blue-900/50 text-blue-400 px-2 py-0.5 rounded border border-blue-700',
    };
    for (const t of torrents.slice(0, 50)) {
        const div = document.createElement('div');
        div.className = "p-3 border-b border-gray-800 hover:bg-gray-800 cursor-pointer text-sm text-gray-300 flex justify-between items-center transition w-full";

        const title = document.createElement('span');
        title.className = 'truncate flex-1 min-w-0 pr-4';
        title.textContent = String(t.enriched_title || t.original_title || 'Torrent sin título');
        const statusContainer = document.createElement('div');
        statusContainer.className = 'shrink-0';
        if (statusStyles[t.ai_status]) {
            const statusBadge = document.createElement('span');
            statusBadge.className = statusStyles[t.ai_status];
            statusBadge.textContent = String(t.ai_status);
            statusContainer.appendChild(statusBadge);
        }
        div.append(title, statusContainer);

        div.addEventListener('click',
            /*
             * Selecciona el torrent asociado al pulsar su opción. No recibe ni devuelve datos;
             * delega la mutación del formulario en selectAITestTorrent, mantiene el DTO en clausura
             * y no interpreta texto ni espera errores propios. Entradas: ninguna; usa su cierre
             * léxico. Depende de selectAITestTorrent.
             */
            function handleAITestTorrentClick() {
            selectAITestTorrent(t);
        });
        list.appendChild(div);
    }
}

/*
 * Filtra el desplegable de torrents del laboratorio de IA por título o GUID.
 */
function filterAITestDropdown() {
    const q = document.getElementById('test_ai_search_input').value.toLowerCase();
    if (!q) {
        renderAITestDropdown(labCacheData);
        return;
    }
    const filtered = labCacheData.filter(
        /*
         * Selecciona los elementos que cumplen (t.enriched_title &&
         * t.enriched_title.toLowerCase().includes(q)) || (t.guid && t.guid.includes(q)) en
         * filterAITestDropdown; devuelve el predicado sin sustituir la colección de origen.
         */
        t =>
        (t.enriched_title && t.enriched_title.toLowerCase().includes(q)) ||
        (t.guid && t.guid.includes(q))
    );
    renderAITestDropdown(filtered);
}

/*
 * Muestra el desplegable de selección de torrents del laboratorio de IA.
 */
function showAITestDropdown() { document.getElementById('test_ai_dropdown_list').classList.remove('hidden'); }

/*
 * Oculta el desplegable de selección de torrents tras permitir el clic de selección.
 */
function hideAITestDropdownDelayed() {
    setTimeout(
        /*
         * Ejecuta { const l = document.getElementById('test_ai_dropdown_list'); if (l)
         * l.classList.add('hidden'); } al activarse setTimeout en hideAITestDropdownDelayed; usa
         * el estado capturado y la cancelación queda en el controlador dueño del temporizador.
         * Entradas: ninguna; usa su cierre léxico. Depende de getElementById, add.
         */
        () => {
        const l = document.getElementById('test_ai_dropdown_list');
        if (l) l.classList.add('hidden');
    }, 200);
}

/*
 * Selecciona una ficha para el laboratorio IA. Recibe el DTO, no devuelve valor
 * y rellena campos/previsualización sin persistir; datos ausentes usan textos
 * seguros. Depende de buildTorrentPosterUrl y JSON.stringify para asignar una
 * URL CSS local/proxificada sin permitir que comillas alteren su token url().
 */
function selectAITestTorrent(t) {
    document.getElementById('test_ai_search_input').value = t.enriched_title;
    document.getElementById('test_ai_selected_guid').value = t.guid;
    document.getElementById('test_ai_original_title').innerText = t.original_title;
    document.getElementById('test_ai_enriched_title').innerText = t.enriched_title;
    document.getElementById('test_ai_description').innerText = t.description || 'Sin sinopsis proporcionada...';

    const poster = document.getElementById('test_ai_poster');
    poster.style.backgroundImage = `url(${JSON.stringify(buildTorrentPosterUrl(t))})`;
    poster.innerHTML = '';

    document.getElementById('test_ai_result_title').innerHTML = '<span class="text-gray-500">Pulsa "Procesar Ficha" para ver la simulación completa del post-proceso IA.</span>';
}

/*
 * Ejecuta la prueba de normalización de IA sobre la ficha seleccionada.
 */
async function runAITest() {
    const guid = document.getElementById('test_ai_selected_guid').value;
    if (!guid) return showToast("Selecciona un torrent.", false);

    const provider = document.getElementById('ping_provider').value;
    const model = document.getElementById('ping_model').value;
    const key = document.getElementById('ping_key').value;
    const url = document.getElementById('ping_url').value;

    const btn = document.getElementById('btn_run_test');
    const resultBox = document.getElementById('test_ai_result_title');
    const progressContainer = document.getElementById('test_ai_progress_container');
    const progressBar = document.getElementById('test_ai_progress_bar');
    const progressText = document.getElementById('test_ai_percentage');

    btn.disabled = true;
    btn.classList.add('opacity-50');
    progressContainer.classList.remove('hidden');
    resultBox.innerHTML = '<i class="fa-solid fa-circle-notch fa-spin text-yellow-500 mr-2"></i> Analizando metadatos y comunicando con IA...';
    progressBar.style.width = "30%";
    progressText.innerText = "30%";

    try {
        const res = await fetch('/api/ui/ai/test', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                guid: guid,
                config: { provider, model_name: model, api_key: key, base_url: url, is_enabled: true, is_automated: false }
            })
        });
        progressBar.style.width = "80%";
        progressText.innerText = "80%";
        const data = await res.json();
        progressBar.style.width = "100%";
        progressText.innerText = "100%";
        setTimeout(
            /*
             * Ejecuta { progressContainer.classList.add('hidden'); progressBar.style.width = "0%"; }
             * al activarse setTimeout en runAITest; usa el estado capturado y la cancelación queda
             * en el controlador dueño del temporizador. Entradas: ninguna; usa su cierre léxico.
             * Depende de add.
             */
            () => { progressContainer.classList.add('hidden'); progressBar.style.width = "0%"; }, 1000);

        if (data.success) {
            resultBox.innerHTML = renderAITestSuccess(data);
        } else {
            const rawBlock = data.raw ? `<pre class="mt-2 text-xs text-red-300 whitespace-pre-wrap break-words font-mono">${escapeHtml(prettyJson(data.raw))}</pre>` : '';
            resultBox.innerHTML = `<span class="text-red-500 font-bold">Error:</span> <span class="text-red-400">${escapeHtml(data.error || 'Error desconocido')}</span>${rawBlock}`;
            if ((data.error || '').toLowerCase().includes('motor de ia está desactivado')) {
                showToast('Activa el switch del motor de IA en Configuración para procesar fichas.', false);
            }
            if ((data.error || '').toLowerCase().includes('alta demanda')) {
                showToast('Proveedor IA con alta demanda. Reintenta en unos minutos.', false);
            }
            if ((data.error || '').toLowerCase().includes('modelo ia no disponible')) {
                showToast('El modelo no está disponible para este proveedor. Revisa modelo/API.', false);
            }
        }
    } catch (e) {
        progressContainer.classList.add('hidden');
        resultBox.innerHTML = `<span class="text-red-500 font-bold">Error de Red. Revisa si el LLM local está encendido.</span>`;
    } finally {
        btn.disabled = false;
        btn.classList.remove('opacity-50');
    }
}

/*
 * BLOQUE INICIALIZACION DEL LABORATORIO DE IA
 */

document.addEventListener("DOMContentLoaded",
    /*
     * Inicializa el listado de torrents cuando la vista del laboratorio está cargada.
     * Entradas: ninguna; usa su cierre léxico. Depende de getElementById,
     * populateAITestDropdown.
     */
    () => {
    if (document.getElementById('test_ai_dropdown_list')) {
        populateAITestDropdown();
    }
});
