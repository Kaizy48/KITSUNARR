/*
 * BLOQUE BUSQUEDA INTERACTIVA
 */
let searchRequestRevision = 0;

/*
 * Lee consulta y ejecuta búsqueda; muestra resultados/progreso y aviso parcial.
 * Actualiza DOM/sessionStorage con helpers existentes, escapa errores remotos.
 * Libera intervalo/restaura botón ante fallo HTTP/JSON/red. Invalida restauración
 * anterior para no pisar una búsqueda nueva; guarda solo GUIDs, sin altas/descargas.
 */
async function runInteractiveSearch() {
    const query = document.getElementById('interactiveSearchInput').value.trim();
    if(!query) return showToast("Escribe un término de búsqueda.", false);
    
    ++searchRequestRevision;
    const btn = document.getElementById('btn_run_search');
    const grid = document.getElementById('search-results-grid');
    const progressContainer = document.getElementById('search_progress_container');
    const progressBar = document.getElementById('search_progress_bar');
    const progressText = document.getElementById('search_percentage');
    const statusText = document.getElementById('search_status_text');
    
    btn.disabled = true;
    btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin mr-2"></i> Buscando...';
    progressContainer.classList.remove('hidden');
    grid.innerHTML = '<div class="col-span-full p-8 text-center text-gray-500"><i class="fa-solid fa-circle-notch fa-spin mr-2 text-yellow-500"></i> Raspando páginas del foro...</div>';
    
    let progress = 8;
    progressBar.style.width = `${progress}%`;
    progressText.innerText = `${progress}%`;
    statusText.innerText = 'Conectando al Tracker y raspando páginas...';

    const fakeProgressInterval = setInterval(
        /*
         * Ejecuta { if (progress < 90) { const remaining = 90 - progress; const increment =
         * Math.max(0.25, remaining * 0.12); progress = Math.min(90, progress + i… al activarse
         * setInterval en runInteractiveSearch; usa el estado capturado y la cancelación queda en
         * el controlador dueño del temporizador. Entradas: ninguna; usa su cierre léxico.
         * Depende de max, min, floor.
         */
        () => {
        if (progress < 90) {
            const remaining = 90 - progress;
            const increment = Math.max(0.25, remaining * 0.12);
            progress = Math.min(90, progress + increment);
            const progressValue = Math.floor(progress);
            progressBar.style.width = `${progressValue}%`;
            progressText.innerText = `${progressValue}%`;
        }
    }, 600);
    
    try {
        const res = await fetch(`/api/ui/search/interactive?q=${encodeURIComponent(query)}`);
        const data = await res.json();
        
        clearInterval(fakeProgressInterval);
        progressBar.style.width = '100%';
        progressText.innerText = '100%';
        statusText.innerText = '¡Metadatos extraídos!';
        
        setTimeout(
            /*
             * Ejecuta progressContainer.classList.add('hidden') al activarse setTimeout en
             * runInteractiveSearch; usa el estado capturado y la cancelación queda en el controlador
             * dueño del temporizador. Entradas: ninguna; usa su cierre léxico. Depende de add.
             */
            () => progressContainer.classList.add('hidden'), 1500);
        
        if(data.success) {
            if (data.partial) {
                statusText.innerText = 'Búsqueda parcial: se muestran los resultados obtenidos.';
                showToast('Búsqueda parcial: algún indexador falló o se agotó el plazo de trabajo.', false);
            }
            window.currentSearchData = data.results;
            window.activeTagFilters.clear();
            rememberInteractiveSearch(query, window.currentSearchData);

            extractAndRenderSearchTags(window.currentSearchData);
            filterSearchGrid();
        } else {
            grid.innerHTML = `
                <div class="col-span-full p-8 text-center text-red-500 font-bold bg-red-900/10 border border-red-900/50 rounded-lg">
                    <i class="fa-solid fa-triangle-exclamation text-4xl mb-3 block"></i> 
                    Atención: ${escapeHtml(data.error || "No se pudo realizar la búsqueda.")}<br>
                    <span class="text-sm text-gray-400 font-normal mt-2 block">Ve a la pestaña 'Indexadores' y asegúrate de tener al menos uno añadido y habilitado.</span>
                </div>`;
            showToast(data.error, false);
        }
    } catch(e) {
        clearInterval(fakeProgressInterval);
        progressContainer.classList.add('hidden');
        grid.innerHTML = '<div class="col-span-full p-8 text-center text-red-500 font-bold">Error de red al conectar con el servidor interno.</div>';
    } finally {
        btn.disabled = false;
        btn.innerHTML = '<i class="fa-solid fa-search mr-2"></i> Buscar en Tracker';
    }
}

/*
 * BLOQUE FILTRADO DE TAGS EN BUSQUEDA
 */

/*
 * Monta el formulario compartido sobre resultados locales, sin consultar tracker.
 */
function extractAndRenderSearchTags(torrents) {
    window.TorrentFilters.mount(torrents || [], filterSearchGrid);
}

/*
 * Aplica texto y categorías del formulario compartido; renderiza sin I/O remoto.
 */
function filterSearchGrid() {
    const filtered = (window.currentSearchData || []).filter(
        /*
         * Selecciona los elementos que cumplen window.TorrentFilters.matches(t) en
         * filterSearchGrid; devuelve el predicado sin sustituir la colección de origen.
         */
        t => window.TorrentFilters.matches(t));

    renderSearchResults(filtered);
}

/*
 * BLOQUE RENDERIZADO DE RESULTADOS DE BUSQUEDA
 */

/*
 * Objetivo: renderizar la galería de resultados de la búsqueda interactiva.
 * Recibe la colección normalizada, no devuelve valor y reemplaza el grid; usa
 * la tarjeta compartida createTorrentCard. Tolera vacío, pero presupone objetos
 * validados y propaga errores DOM/helpers; no hace I/O adicional. Depende también
 * de refreshPosterLayouts.
 */
function renderSearchResults(results) {
    const grid = document.getElementById('search-results-grid');
    if(!grid) return;
    grid.innerHTML = '';
    
    if(results.length === 0) {
        grid.innerHTML = '<div class="col-span-full p-8 text-center text-gray-500">No se encontraron resultados en el tracker.</div>';
        return;
    }
    
    for (const t of results) grid.appendChild(createTorrentCard(t));

    if (typeof refreshPosterLayouts === 'function') {
        refreshPosterLayouts();
    }
}

/*
 * Abre la ficha detallada de un resultado de búsqueda usando su GUID.
 */
function openInfoModalFromSearch(guid) {
    const t = window.currentSearchData.find(
        /*
         * Localiza el primer elemento que cumple x.guid === guid en openInfoModalFromSearch; el
         * callback devuelve su coincidencia, sin cambiar el orden.
         */
        x => x.guid === guid);
    if (t) window.location.href = `/cache/torrent/${t.guid}`;
}

/*
 * BLOQUE RESTAURACION DE BUSQUEDA
 */

/*
 * Conserva consulta y GUIDs, nunca snapshots/títulos obsoletos. La cuota o bloqueo
 * de sessionStorage no convierte una búsqueda correcta en error de red. Sin HTTP
 * ni efectos sobre DB; devuelve bool para diagnosticar persistencia opcional.
 */
function rememberInteractiveSearch(query, rows) {
    try {
        const guids = [];
        for (const row of rows) guids.push(row.guid);
        sessionStorage.setItem('interactiveSearchQuery', query);
        sessionStorage.setItem('interactiveSearchResults', JSON.stringify(guids));
        return true;
    } catch (_) { return false; }
}

/*
 * Restaura consulta y relee GUIDs guardados en lotes 200 desde SQLite mediante
 * endpoint local sin tracker/qB/IA. Acepta formato antiguo de objetos. Omite
 * borrados y publica solo al completar; revisión evita pisar búsquedas nuevas.
 * Error de red no reutiliza nombres obsoletos como si fueran actuales. No polling
 * ni tareas/intervalos persistentes; dependencias fetch/SessionStorage/renderers.
 */
async function restoreInteractiveSearchState() {
    const input = document.getElementById('interactiveSearchInput');
    if (!input) return;
    const revision = ++searchRequestRevision;
    let requested = false;
    try {
        const savedQuery = sessionStorage.getItem('interactiveSearchQuery') || '';
        const savedResultsRaw = sessionStorage.getItem('interactiveSearchResults');
        if (savedQuery) input.value = savedQuery;
        if (!savedResultsRaw) return;
        const saved = JSON.parse(savedResultsRaw);
        if (!Array.isArray(saved) || !saved.length) return;
        const identifiers = new Set();
        for (const row of saved) {
            const guid = typeof row === 'string' ? row : row?.guid;
            if (typeof guid === 'string' && guid.length > 0 && guid.length <= 500) identifiers.add(guid);
        }
        const guids = [...identifiers];
        const refreshed = [];
        for (let offset = 0; offset < guids.length; offset += 200) {
            if (revision !== searchRequestRevision) return;
            requested = true;
            const response = await fetch('/api/ui/search/cached', {method: 'POST',
                headers: {'Content-Type': 'application/json'}, body: JSON.stringify({guids: guids.slice(offset, offset + 200)})});
            const data = await response.json();
            if (!response.ok || !data.success || !Array.isArray(data.results)) throw new Error('cache_refresh');
            refreshed.push(...data.results);
        }
        if (revision !== searchRequestRevision) return;
        window.currentSearchData = refreshed;
        rememberInteractiveSearch(savedQuery, refreshed);
        extractAndRenderSearchTags(refreshed);
        filterSearchGrid();
    } catch (_) {
        if (requested && revision === searchRequestRevision) {
            showToast('No se pudieron actualizar las fichas guardadas. Repite la búsqueda o inténtalo de nuevo.', false);
        }
    }
}

document.addEventListener('DOMContentLoaded', restoreInteractiveSearchState, {once: true});
