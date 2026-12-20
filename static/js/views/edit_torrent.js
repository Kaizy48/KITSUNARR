/*
 * BLOQUE CARGA DE EDICION DE TORRENT
 */

/*
 * Convierte un JSON/array de tags en una lista para edición. Recibe cualquier
 * valor, devuelve array o vacío y no muta DOM/estado; captura JSON inválido y no
 * confía en su tipo. El texto se escapa posteriormente al renderizar cada tag.
 */
function parseEditTagList(value) {
    if (!value) return [];
    try {
        const parsed = typeof value === 'string' ? JSON.parse(value) : value;
        return Array.isArray(parsed) ? parsed : [];
    } catch (error) {
        return [];
    }
}

/*
 * Carga por el GUID del formulario la ficha editable, snapshot, overrides,
 * archivos y candidatos. No recibe ni devuelve valor útil; actualiza estado/DOM
 * y abre peticiones de caché/TVDB. Errores lógicos o de red muestran toast sin
 * persistir cambios; depende de formatBytes, buildTorrentPosterUrl,
 * normalizeSeasonNumber, tags, filelist y candidatos, sirviendo localmente el
 * artwork de fichas TVDB.
 */
async function loadEditData() {
    const guid = document.getElementById('edit_cache_guid').value;
    if (!guid) return;

    try {
        const res = await fetch(`/api/ui/cache/torrent/${guid}`);
        const data = await res.json();

        if (data.success) {
            const t = data.torrent;
            window.currentTorrent = t;
            window.trackerDescription = t.tracker_description || '';
            window.trackerTags = parseEditTagList(t.tracker_tags);
            window.descriptionOverrideActive = Boolean(t.has_description_override);
            window.tagsOverrideActive = Boolean(t.has_tags_override);

            const p = document.getElementById('edit_poster');
            p.src = buildTorrentPosterUrl(t);

            document.getElementById('edit_guid').innerText = t.guid;
            document.getElementById('edit_seeders').innerText = t.tracker_seeders ?? '-';
            document.getElementById('edit_leechers').innerText = t.tracker_leechers ?? '-';
            document.getElementById('edit_freeleech').innerText = t.is_freeleech ? 'Activo' : 'No activo';

            document.getElementById('edit_original_title').innerText = getCleanTorrentTitle(t);
            document.getElementById('edit_cache_title').value = t.ai_translated_title || getCleanTorrentTitle(t) || '';
            document.getElementById('edit_size').innerText = formatBytes(t.size_bytes);
            document.getElementById('edit_parsed_season').value = normalizeSeasonNumber(t.parsed_season);
            window.editCoveredEpisodes = t.covered_episodes || null;
            window.editCoveredSeries = t.tvdb_id || '';
            refreshEpisodeOptions();

            const aiStatusEl = document.getElementById('edit_ai_status');
            aiStatusEl.innerText = t.ai_status;
            aiStatusEl.className = `text-xs font-bold truncate ${t.ai_status === 'Listo' ? 'text-green-500' : 'text-yellow-500'}`;

            const tvdbStatusEl = document.getElementById('edit_tvdb_status');
            tvdbStatusEl.innerText = (t.tvdb_status === 'Listo' && t.tvdb_id) ? `TVDB-${t.tvdb_id}` : t.tvdb_status;
            tvdbStatusEl.className = `text-xs font-bold truncate ${t.tvdb_status === 'Listo' ? 'text-green-500' : 'text-blue-400'}`;

            window.currentTags = parseEditTagList(t.tags);
            renderEditTags();
            renderPalette();
            updateOverrideIndicators();

            document.getElementById('edit_cache_description').value = t.description || '';
            renderEditFileList(t.raw_filenames, t.rename_mapping);

            loadTvdbCandidates(guid, t.tvdb_id);

        } else {
            showToast("Error cargando el torrent: " + data.error, false);
        }
    } catch (e) {
        showToast("Error de red al cargar datos de edición.", false);
    }
}

/*
 * BLOQUE EDICION DE TAGS
 */

/*
 * Libera solo identidad o normalización manual tras confirmación explícita.
 * POST supervisado por el backend despierta el worker; recarga la ficha y pierde
 * el borrador local, lo que se advierte antes. Fallos seguros se muestran por toast;
 * nunca guarda simultáneamente los campos del formulario ni modifica el tracker.
 */
async function releaseManualDecision(domain, button) {
    if (!['identity', 'normalization'].includes(domain)) return;
    const label = domain === 'identity' ? 'la identidad de la serie' : 'el título y la temporada';
    if (!window.confirm(`¿Volver al modo automático para ${label}? Se descartarán los cambios sin guardar del formulario.`)) return;
    const guid = document.getElementById('edit_cache_guid').value;
    button.disabled = true;
    try {
        const response = await fetch(`/api/ui/ai/release_manual/${encodeURIComponent(guid)}`, {
            method: 'POST', headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({[domain]: true})
        });
        const result = await response.json();
        if (!response.ok || !result.success) throw new Error('release_failed');
        await loadEditData();
        showToast('Modo automático restaurado. El procesamiento se realizará en segundo plano.');
    } catch (error) {
        showToast('No se pudo restaurar el modo automático. Recarga la ficha e inténtalo de nuevo.', false);
    } finally {
        button.disabled = false;
    }
}

/*
 * Renderiza la lista editable de tags. No recibe ni devuelve datos; reemplaza el
 * contenedor desde currentTags, usa estilos fijos y escapa cada texto no confiable.
 * Una lista vacía muestra placeholder y errores DOM/catálogo se propagan. Depende de
 * getTagData, escapeHtml y removeTag.
 */
function renderEditTags() {
    const container = document.getElementById('edit_tags_container');
    container.innerHTML = '';

    if (window.currentTags.length === 0) {
        container.innerHTML = '<span class="text-[10px] text-gray-600 italic py-1">Ninguna etiqueta asignada...</span>';
    }

    /*
     * Construye un badge y su botón por tag. Recibe valor/índice, no devuelve
     * valor, añade DOM y no muta la colección. Los errores DOM/catálogo/escape se
     * propagan a renderEditTags; depende de getTagData, escapeHtml y removeTag.
     */
    window.currentTags.forEach(
        /*
         * Recorre los elementos en renderEditTags para actualizar el estado capturado; no
         * construye otra colección ni consume el valor de retorno. Entradas: tag, index. Depende
         * de createElement, getTagData, escapeHtml, removeTag, appendChild.
         */
        (tag, index) => {
        const span = document.createElement('span');
        const tagData = getTagData(tag);

        span.className = `flex items-center px-2 py-0.5 rounded border text-[9px] font-bold shadow-sm ${tagData.style}`;
        span.innerHTML = `
            <span class="mr-1.5">${tagData.icon}</span> ${escapeHtml(tag)}
            <button onclick="removeTag(${index})" class="ml-2 opacity-70 hover:opacity-100 hover:text-red-400 transition">
                <i class="fa-solid fa-circle-xmark"></i>
            </button>
        `;
        container.appendChild(span);
    });
}
/*
 * Renderiza la paleta estándar y convierte clics en override local. No recibe ni
 * devuelve datos; reemplaza DOM y muta currentTags solo desde el callback. Depende
 * de STANDARD_TAGS, getTagData, escapeHtml, renderEditTags y
 * updateOverrideIndicators. No hace I/O/persistencia y propaga errores DOM/helpers.
 */
function renderPalette() {
    const container = document.getElementById('edit_palette_container');
    container.innerHTML = '';

    /*
     * Crea un botón por tag estándar. Recibe el texto iterado, no devuelve valor,
     * añade DOM y asigna un callback sin hacer red. Los errores se propagan a
     * renderPalette; depende de getTagData, escapeHtml y el contenedor resuelto.
     */
    STANDARD_TAGS.forEach(
        /*
         * Recorre los elementos en renderPalette para actualizar el estado capturado; no
         * construye otra colección ni consume el valor de retorno. Entradas: tag. Depende de
         * createElement, getTagData, escapeHtml, includes, push, renderEditTags.
         */
        tag => {
        const btn = document.createElement('button');
        const tagData = getTagData(tag);

        btn.className = `flex items-center text-[9px] font-bold px-2 py-0.5 rounded border shadow-sm hover:opacity-70 transition ${tagData.style}`;
        btn.innerHTML = `<span class="mr-1.5">${tagData.icon}</span> ${escapeHtml(tag)}`;

        /*
         * Añade el tag del botón si no existe. Sin entradas/salida; muta ownership
         * y currentTags y repinta la UI. Los errores de render se propagan al
         * navegador; depende de renderEditTags y updateOverrideIndicators.
         */
        btn.onclick =
            /*
             * Al pulsar el tag, lo añade si no existía, activa su override y
             * repinta etiquetas/indicadores. No recibe argumentos ni devuelve
             * datos; depende del tag capturado, currentTags, renderEditTags y
             * updateOverrideIndicators, sin guardar aún el formulario.
             */
            () => {
            if (!window.currentTags.includes(tag)) {
                window.tagsOverrideActive = true;
                window.currentTags.push(tag);
                renderEditTags();
                updateOverrideIndicators();
            }
        };
        container.appendChild(btn);
    });
}
/*
 * Añade la etiqueta escrita en el input y marca que los tags dejan de seguir al
 * tracker. No recibe ni devuelve valor; muta currentTags/DOM y devuelve el foco.
 * Ignora valores vacíos o duplicados, no lanza errores esperados y depende de
 * renderEditTags/updateOverrideIndicators.
 */
function addTag() {
    const input = document.getElementById('edit_new_tag');
    const val = input.value.trim();
    if (val && !window.currentTags.includes(val)) {
        window.tagsOverrideActive = true;
        window.currentTags.push(val);
        renderEditTags();
        updateOverrideIndicators();
    }
    input.value = '';
    input.focus();
}
/*
 * Retira una etiqueta por índice y activa el override local, incluida la lista
 * vacía deliberada. Recibe un índice, no devuelve valor, muta currentTags/DOM y
 * depende de renderEditTags/updateOverrideIndicators; splice tolera índices sin
 * coincidencia y no se espera otra excepción.
 */
function removeTag(index) {
    window.tagsOverrideActive = true;
    window.currentTags.splice(index, 1);
    renderEditTags();
    updateOverrideIndicators();
}

/*
 * Actualiza las etiquetas visuales que indican si descripción y tags siguen el
 * snapshot remoto o un override local. No recibe ni devuelve valor; muta solo DOM,
 * tolera nodos ausentes, no persiste datos ni realiza peticiones y depende de los
 * flags globales de ownership.
 */
function updateOverrideIndicators() {
    const descriptionStatus = document.getElementById('description_override_status');
    const tagsStatus = document.getElementById('tags_override_status');
    if (descriptionStatus) {
        descriptionStatus.innerText = window.descriptionOverrideActive ? 'Override local' : 'Sincronizado con tracker';
        descriptionStatus.className = window.descriptionOverrideActive
            ? 'text-[9px] font-bold text-yellow-400'
            : 'text-[9px] font-bold text-purple-300';
    }
    if (tagsStatus) {
        tagsStatus.innerText = window.tagsOverrideActive ? 'Override local' : 'Sincronizado con tracker';
        tagsStatus.className = window.tagsOverrideActive
            ? 'text-[9px] font-bold text-yellow-400'
            : 'text-[9px] font-bold text-purple-300';
    }
}

/*
 * Marca la descripción como edición local cuando el usuario escribe. No recibe ni
 * devuelve valor; muta el flag/indicador, no hace I/O ni lanza errores esperados y
 * depende de updateOverrideIndicators. La marca viaja en el PUT posterior.
 */
function markDescriptionOverride() {
    window.descriptionOverrideActive = true;
    updateOverrideIndicators();
}

/*
 * Restaura en el formulario la descripción remota y ordena al backend guardar
 * NULL como override. No recibe/devuelve valor, muta formulario/flag y depende de
 * trackerDescription/updateOverrideIndicators; requiere los nodos de la plantilla
 * y el cambio solo se persiste al pulsar Guardar.
 */
function restoreDescriptionFromTracker() {
    window.descriptionOverrideActive = false;
    document.getElementById('edit_cache_description').value = window.trackerDescription || '';
    updateOverrideIndicators();
}

/*
 * Restaura la lista remota de tags y ordena al backend guardar NULL como override.
 * No recibe/devuelve valor, muta estado/DOM y depende de renderEditTags e
 * updateOverrideIndicators; una fuente no-array se convierte en lista vacía sin
 * lanzar error y se clona para no mutar el snapshot en memoria.
 */
function restoreTagsFromTracker() {
    window.tagsOverrideActive = false;
    window.currentTags = Array.isArray(window.trackerTags) ? [...window.trackerTags] : [];
    renderEditTags();
    updateOverrideIndicators();
}

/*
 * BLOQUE ARCHIVOS Y RENOMBRADO
 */

/*
 * Renderiza archivos y campos de rename. Recibe JSON remoto/manual, no devuelve
 * valor y reemplaza lista/count; escapa texto y atributos antes de innerHTML.
 * Ausencia/corrupción produce mensajes fijos y depende de escapeHtml.
 */
function renderEditFileList(rawJson, mappingJson) {
    const list = document.getElementById('edit_file_list');
    const countBadge = document.getElementById('edit_file_count');
    list.innerHTML = '';

    if (!rawJson) {
        list.innerHTML = '<li class="p-6 text-center text-gray-600 text-xs italic">No hay archivos.</li>';
        return;
    }

    try {
        const files = JSON.parse(rawJson);
        let mapping = mappingJson ? JSON.parse(mappingJson) : {};
        countBadge.innerText = `${files.length} archivos`;

        /*
         * Crea una fila por archivo. Recibe nombre/índice, no devuelve valor, añade
         * DOM y no modifica los JSON; depende de escapeHtml y del mapping parseado.
         * Cualquier error queda capturado por el try/catch de renderEditFileList.
         */
        files.forEach(
            /*
             * Recorre los elementos en renderEditFileList para actualizar el estado capturado; no
             * construye otra colección ni consume el valor de retorno. Entradas: filename, idx.
             * Depende de createElement, endsWith, escapeHtml, toString, padStart, appendChild.
             */
            (filename, idx) => {
            filename = String(filename ?? '');
            const li = document.createElement('li');
            li.className = "p-3 flex flex-col gap-2 hover:bg-white/5 transition";

            const isVideo = filename.endsWith('.mkv') || filename.endsWith('.mp4');
            const renamedVal = mapping[filename] || '';
            const safeFilename = escapeHtml(filename);
            const safeRenamedVal = escapeHtml(renamedVal);

            let html = `
                <div class="flex items-start space-x-3">
                    <span class="text-[9px] font-mono text-gray-600 mt-1 shrink-0">${(idx + 1).toString().padStart(2, '0')}</span>
                    <span class="text-[11px] text-gray-500 break-all leading-tight font-mono">${safeFilename}</span>
                </div>
            `;

            if (isVideo) {
                html += `
                    <div class="flex items-center space-x-3 ml-4">
                        <i class="fa-solid fa-arrow-turn-up fa-rotate-90 text-[10px] text-blue-500"></i>
                        <input type="text" data-original="${safeFilename}" class="file-rename-input flex-1 bg-black border border-gray-700 focus:border-blue-500 rounded px-2 py-1 text-blue-300 font-mono text-[11px] outline-none"
                               placeholder="Nombre para Sonarr..." value="${safeRenamedVal}">
                    </div>
                `;
            }

            li.innerHTML = html;
            list.appendChild(li);
        });
    } catch (e) {
        list.innerHTML = '<li class="p-4 text-red-500 text-xs text-center">Error en JSON de archivos.</li>';
    }
}

/*
 * BLOQUE OMNIBOX TVDB
 */

/*
 * Carga candidatos Sonarr locales y de la revisión de la ficha, por rutas
 * compatibles. Refresca arrays y selección; un ID vacío limpia el vínculo visual
 * anterior. Fallos no persisten datos; los nombres se renderizan escapados.
 */
async function loadTvdbCandidates(guid, currentTvdbId) {
    try {
        const [resLocal, resSpecific] = await Promise.all([
            fetch('/api/ui/tvdb/local_candidates'),
            fetch(`/api/ui/torrent/${guid}/candidates`)
        ]);
        const dataLocal = await resLocal.json();
        const dataSpecific = await resSpecific.json();

        if (dataLocal.success) window.currentLocalCandidates = dataLocal.results;
        if (dataSpecific.success) window.currentSpecificCandidates = dataSpecific.results;

        if (currentTvdbId) {
            const show = window.currentLocalCandidates.find(
                /*
                 * Localiza el primer elemento que cumple s.tvdb_id === currentTvdbId en
                 * loadTvdbCandidates; el callback devuelve su coincidencia, sin cambiar el orden.
                 */
                s => s.tvdb_id === currentTvdbId);
            if (show) selectOmniboxItem(show.tvdb_id, show.series_name_es || show.series_name_original);
            else selectOmniboxItem(currentTvdbId, `ID: ${currentTvdbId}`);
        } else {
            clearOmniboxSelection();
        }
    } catch (e) {}
}
/*
 * mostrar el selector de candidatos TVDB de la ficha editable. Entradas: ninguna; usa su
 * cierre léxico. Depende de filterOmnibox, getElementById, remove.
 */
function showOmnibox() {
    filterOmnibox();
    document.getElementById('omnibox_dropdown').classList.remove('hidden');
}
/*
 * ocultar el selector TVDB despues de permitir la seleccion del usuario. Entradas:
 * ninguna; usa su cierre léxico. Depende de setTimeout, getElementById, add.
 */
function hideOmniboxDelayed() {
    setTimeout(
        /*
         * Ejecuta { const d = document.getElementById('omnibox_dropdown'); if (d)
         * d.classList.add('hidden'); } al activarse setTimeout en hideOmniboxDelayed; usa el
         * estado capturado y la cancelación queda en el controlador dueño del temporizador.
         * Entradas: ninguna; usa su cierre léxico. Depende de getElementById, add.
         */
        () => {
        const d = document.getElementById('omnibox_dropdown');
        if (d) d.classList.add('hidden');
    }, 200);
}
/*
 * Filtra candidatos locales por texto/alias/ID y actualiza solo el desplegable.
 * Un ID escrito necesita acreditación Sonarr explícita; no se guarda como vínculo
 * por el mero hecho de ser numérico. Depende de createOmniboxItem/resolveManualId.
 */
function filterOmnibox() {
    const q = document.getElementById('edit_tvdb_search').value.toLowerCase().trim();
    const dropdown = document.getElementById('omnibox_dropdown');
    dropdown.innerHTML = '';
    let hasResults = false;

    const findAliasMatch =
        /*
         * Recibe una serie y devuelve el primer alias que contiene la consulta en
         * minúsculas, o null si no hay consulta/coincidencia. Usa
         * extractShowAliases y el texto q capturado; es local y no consulta Sonarr
         * ni muta la ficha.
         */
        (show) => {
        const aliases = extractShowAliases(show.aliases);
        if (!q) return null;
        return aliases.find(
            /*
             * Localiza el primer elemento que cumple a.toLowerCase().includes(q) en filterOmnibox;
             * el callback devuelve su coincidencia, sin cambiar el orden.
             */
            a => a.toLowerCase().includes(q)) || null;
    };

    const matchesShowQuery =
        /*
         * Recibe una serie y devuelve matches/aliasMatch según título, TVDB ID o
         * alias respecto a q. Comparación local sin red, guardado ni mutación;
         * depende de findAliasMatch para conservar qué alias produjo el acierto.
         */
        (show) => {
        const nameMatch = !q ||
            show.series_name_es?.toLowerCase().includes(q) ||
            show.series_name_original?.toLowerCase().includes(q) ||
            show.tvdb_id?.includes(q);

        const aliasMatch = findAliasMatch(show);
        return {
            matches: Boolean(nameMatch || aliasMatch),
            aliasMatch,
        };
    };

    const filteredSpecific = window.currentSpecificCandidates
        .map(
            /*
             * Proyecta cada entrada como { const meta = matchesShowQuery(s); return { ...s,
             * _aliasMatch: meta.aliasMatch, _matches: meta.matches }; } en filterOmnibox; devuelve
             * el valor que formará la nueva colección.
             */
            s => {
            const meta = matchesShowQuery(s);
            return { ...s, _aliasMatch: meta.aliasMatch, _matches: meta.matches };
        })
        .filter(
            /*
             * Selecciona los elementos que cumplen s._matches en filterOmnibox; devuelve el
             * predicado sin sustituir la colección de origen.
             */
            s => s._matches);
    if (filteredSpecific.length > 0) {
        dropdown.innerHTML += `<div class="px-3 py-1 bg-yellow-900/40 text-yellow-500 text-[9px] font-bold uppercase border-b border-yellow-700/50 sticky top-0">Candidatos Sonarr</div>`;
        filteredSpecific.forEach(
            /*
             * Recorre los elementos en filterOmnibox para actualizar el estado capturado; no
             * construye otra colección ni consume el valor de retorno. Entradas: s. Depende de
             * appendChild, createOmniboxItem.
             */
            s => dropdown.appendChild(createOmniboxItem(s, true)));
        hasResults = true;
    }

    const specificIds = window.currentSpecificCandidates.map(
        /*
         * Proyecta cada entrada como s.tvdb_id en filterOmnibox; devuelve el valor que formará
         * la nueva colección.
         */
        s => s.tvdb_id);
    const filteredLocal = window.currentLocalCandidates
        .filter(
            /*
             * Selecciona los elementos que cumplen !specificIds.includes(s.tvdb_id) en
             * filterOmnibox; devuelve el predicado sin sustituir la colección de origen.
             */
            s => !specificIds.includes(s.tvdb_id))
        .map(
            /*
             * Proyecta cada entrada como { const meta = matchesShowQuery(s); return { ...s,
             * _aliasMatch: meta.aliasMatch, _matches: meta.matches }; } en filterOmnibox; devuelve
             * el valor que formará la nueva colección.
             */
            s => {
            const meta = matchesShowQuery(s);
            return { ...s, _aliasMatch: meta.aliasMatch, _matches: meta.matches };
        })
        .filter(
            /*
             * Selecciona los elementos que cumplen s._matches en filterOmnibox; devuelve el
             * predicado sin sustituir la colección de origen.
             */
            s => s._matches);
    if (filteredLocal.length > 0) {
        dropdown.innerHTML += `<div class="px-3 py-1 bg-blue-900/40 text-blue-400 text-[9px] font-bold uppercase border-b border-blue-800/50 sticky top-0">Biblioteca Local</div>`;
        filteredLocal.slice(0, 10).forEach(
            /*
             * Recorre los elementos en filterOmnibox para actualizar el estado capturado; no
             * construye otra colección ni consume el valor de retorno. Entradas: s. Depende de
             * appendChild, createOmniboxItem.
             */
            s => dropdown.appendChild(createOmniboxItem(s, false)));
        hasResults = true;
    }

    if (/^\d+$/.test(q)) {
        const div = document.createElement('div');
        div.className = "p-3 bg-gray-800 text-white text-xs font-bold hover:bg-gray-700 cursor-pointer border-t border-gray-600 transition flex items-center";
        div.innerHTML = `<i class="fa-solid fa-bolt mr-2 text-yellow-500"></i> Verificar ID en Sonarr: ${q}`;
        // Acredita el ID elegido; no guarda el formulario ni inicia altas remotas.
        div.onclick =
            /*
             * Al pulsar un ID numérico escrito, delega su verificación explícita en
             * Sonarr mediante resolveManualId(q). No guarda el torrent ni crea una
             * serie remota; usa la consulta capturada y el helper administra
             * HTTP/errores.
             */
            () => resolveManualId(q);
        dropdown.appendChild(div);
        hasResults = true;
    }

    if (!hasResults) dropdown.innerHTML = '<div class="p-4 text-xs text-gray-500 italic text-center">Sin resultados.</div>';
}

/*
 * Consulta manualmente candidatos Sonarr, sin elegir ni guardar el torrent.
 * Mantiene máximo ocho opciones escapadas; una consulta obsoleta no pisa el texto
 * actual. Backend supervisa red/SQLite; fallos muestran mensaje local seguro.
 */
async function searchSonarrCandidates(button) {
    const input = document.getElementById('edit_tvdb_search');
    const query = input.value.trim();
    if (!query || query.length > 500) return showToast('Escribe un nombre de hasta 500 caracteres.', false);
    button.disabled = true;
    try {
        const response = await fetch(`/api/ui/catalog/candidates?q=${encodeURIComponent(query)}`);
        const data = await response.json();
        if (!response.ok || !data.success) return showToast(data.error || 'No se pudo consultar Sonarr.', false);
        if (input.value.trim() !== query) return;
        const dropdown = document.getElementById('omnibox_dropdown');
        dropdown.replaceChildren();
        for (const item of (data.results || []).slice(0, 8)) dropdown.appendChild(createOmniboxItem(item, true));
        if (!dropdown.children.length) dropdown.textContent = 'Sin candidatos plausibles en Sonarr.';
        dropdown.classList.remove('hidden');
        if (data.overflow) showToast('Hay más candidatos. Afina el nombre antes de elegir.', false);
    } catch (error) {
        showToast('No se pudo consultar Sonarr. Comprueba su configuración.', false);
    } finally {
        button.disabled = false;
    }
}

/*
 * Verifica ID externo mediante catálogo GET-only antes de seleccionarlo en el
 * borrador. No vincula ni añade series a Sonarr. Validación Int32, error seguro
 * y comprobación de consulta vigente impiden aceptar una respuesta obsoleta.
 */
async function resolveManualId(value) {
    const id = Number(value);
    if (!Number.isSafeInteger(id) || id < 1 || id > 2147483647) return showToast('ID externo no válido.', false);
    try {
        const response = await fetch(`/api/ui/catalog/sonarr/preview/${id}?episodes=false`);
        const data = await response.json();
        if (!response.ok || !data.success || !data.series) return showToast(data.error || 'Sonarr no acredita ese ID.', false);
        if (document.getElementById('edit_tvdb_search').value.trim() !== value) return;
        selectOmniboxItem(String(id), data.series.title || `ID: ${id}`);
    } catch (error) {
        showToast('No se pudo verificar el ID mediante Sonarr.', false);
    }
}
/*
 * Renderiza una opción TVDB sin interpretar sus campos como HTML. Recibe ficha y
 * flag de sugerencia, devuelve un div interactivo y solo escribe nombres, ID,
 * fecha y alias mediante textContent; no hace red ni persiste cambios. Al pulsar
 * delega en selectOmniboxItem y tolera valores remotos ausentes convirtiéndolos
 * en placeholders; depende exclusivamente del DOM y del selector local.
 */
function createOmniboxItem(s, isSuggested) {
    const div = document.createElement('div');
    div.className = `p-2 cursor-pointer border-b border-gray-800 transition ${isSuggested ? 'hover:bg-yellow-900/20' : 'hover:bg-blue-900/20'}`;
    const title = document.createElement('div');
    title.className = 'text-xs text-white font-bold truncate';
    title.textContent = String(s.series_name_es || s.series_name_original || 'Serie sin título');

    const metadata = document.createElement('div');
    metadata.className = 'text-[10px] text-gray-500 font-mono mt-1';
    const airedYear = s.first_aired ? String(s.first_aired).substring(0, 4) : '----';
    metadata.textContent = `ID: ${String(s.tvdb_id ?? '----')} • ${airedYear}`;
    div.append(title, metadata);

    if (s._aliasMatch) {
        const alias = document.createElement('div');
        alias.className = 'text-[10px] text-cyan-300 font-bold mt-1';
        const icon = document.createElement('i');
        icon.className = 'fa-solid fa-link mr-1';
        icon.setAttribute('aria-hidden', 'true');
        alias.append(icon, document.createTextNode(` Coincidencia por alias: ${String(s._aliasMatch)}`));
        div.appendChild(alias);
    }

    /*
     * Selecciona la ficha asociada a esta opción. No recibe ni devuelve datos;
     * muta el formulario mediante selectOmniboxItem, conserva el DTO en clausura,
     * no construye código/HTML y no tiene errores esperados propios.
     */
    div.addEventListener('click', function handleOmniboxItemClick() {
        selectOmniboxItem(
            s.tvdb_id,
            s.series_name_es || s.series_name_original || `ID: ${String(s.tvdb_id ?? '')}`,
        );
    });
    return div;
}
/*
 * normalizacion de alias TVDB para que el selector pueda buscar en diferentes formatos
 * guardados. Entradas: rawAliases. Depende de isArray, map, trim, filter, parse, split.
 */
function extractShowAliases(rawAliases) {
    if (!rawAliases) return [];

    if (Array.isArray(rawAliases)) {
        return rawAliases.map(
            /*
             * Proyecta cada entrada como String(a).trim() en extractShowAliases; devuelve el valor
             * que formará la nueva colección.
             */
            a => String(a).trim()).filter(Boolean);
    }

    if (typeof rawAliases === 'string') {
        try {
            const parsed = JSON.parse(rawAliases);
            if (Array.isArray(parsed)) {
                return parsed.map(
                    /*
                     * Proyecta cada entrada como String(a).trim() en extractShowAliases; devuelve el valor
                     * que formará la nueva colección.
                     */
                    a => String(a).trim()).filter(Boolean);
            }
        } catch (e) {
            return rawAliases
                .split(',')
                .map(
                    /*
                     * Proyecta cada entrada como a.trim() en extractShowAliases; devuelve el valor que
                     * formará la nueva colección.
                     */
                    a => a.trim())
                .filter(Boolean);
        }
    }

    return [];
}
/*
 * aplicar el candidato TVDB elegido a la ficha editable del torrent. Entradas: tvdbId,
 * displayName. Depende de getElementById, remove, add.
 */
function selectOmniboxItem(tvdbId, displayName) {
    document.getElementById('edit_tvdb_id').value = tvdbId;
    document.getElementById('edit_tvdb_search').value = '';
    document.getElementById('omnibox_selected_text').innerText = displayName;
    document.getElementById('omnibox_selected_badge').classList.remove('hidden');
    document.getElementById('omnibox_dropdown').classList.add('hidden');
    refreshEpisodeOptions();
}
/*
 * limpiar la vinculacion TVDB seleccionada en el formulario. Entradas: ninguna; usa su
 * cierre léxico. Depende de getElementById, add.
 */
function clearOmniboxSelection() {
    document.getElementById('edit_tvdb_id').value = '';
    document.getElementById('omnibox_selected_badge').classList.add('hidden');
    refreshEpisodeOptions();
}

/*
 * BLOQUE EPISODIOS DE LA TEMPORADA
 */

/*
 * Episodios guardados de una serie, pedidos una sola vez por serie. Recibe el ID TVDB y
 * devuelve una lista, vacía si la serie aún no está guardada o la lectura falla. Solo
 * consulta el catálogo local. La usa refreshEpisodeOptions.
 */
async function loadSeriesEpisodes(tvdbId) {
    if (!tvdbId) return [];
    window.editSeriesEpisodes = window.editSeriesEpisodes || {};
    if (!window.editSeriesEpisodes[tvdbId]) {
        try {
            const response = await fetch(`/api/ui/catalog/sonarr/series/${encodeURIComponent(tvdbId)}?episodes=true`);
            const data = await response.json();
            if (!response.ok || !data.series) return [];
            window.editSeriesEpisodes[tvdbId] = data.series.episodes || [];
        } catch (error) {
            return [];
        }
    }
    return window.editSeriesEpisodes[tvdbId];
}

/*
 * Rellena los dos selectores con los episodios de la temporada y serie elegidas, y
 * conserva window.editCoveredEpisodes ([inicio, fin] o null) aunque el catálogo no los
 * tenga; elegir otra serie lo descarta. Ignora respuestas de una elección anterior.
 * Depende de loadSeriesEpisodes y
 * describeEpisodeChoice. La usan la carga, el cambio de temporada y el cambio de serie.
 */
async function refreshEpisodeOptions() {
    const selects = [document.getElementById('edit_episode_start'), document.getElementById('edit_episode_end')];
    const choice = [document.getElementById('edit_tvdb_id').value, Number(document.getElementById('edit_parsed_season').value)];
    window.editEpisodeChoice = choice;
    if (choice[0] && choice[0] !== window.editCoveredSeries) {
        window.editCoveredSeries = choice[0];
        window.editCoveredEpisodes = null;
    }
    const episodes = choice[1] >= 0 ? await loadSeriesEpisodes(choice[0]) : [];
    if (window.editEpisodeChoice !== choice) return;
    const titles = new Map();
    for (const episode of episodes) {
        if (episode.season_number === choice[1] && episode.episode_number > 0) titles.set(episode.episode_number, episode.title || '');
    }
    const covered = choice[1] >= 0 ? window.editCoveredEpisodes : null;
    for (const number of covered || []) if (!titles.has(number)) titles.set(number, '');
    const numbers = [...titles.keys()].sort(
        /* Orden numérico ascendente de los episodios. */
        (a, b) => a - b);
    selects.forEach(
        /* Reconstruye un selector; los títulos remotos entran como texto. */
        (select, index) => {
            select.replaceChildren(new Option(choice[1] === 0 ? 'Sin elegir' : 'Temporada completa', ''));
            for (const number of numbers) {
                select.add(new Option(`E${String(number).padStart(2, '0')} · ${titles.get(number) || 'sin título'}`, number));
            }
            select.disabled = !numbers.length;
            select.value = covered ? covered[index] : '';
        });
    describeEpisodeChoice();
}

/*
 * Explica bajo los selectores qué recibirá Sonarr con la elección actual. Solo texto.
 */
function describeEpisodeChoice() {
    const season = Number(document.getElementById('edit_parsed_season').value);
    const start = document.getElementById('edit_episode_start');
    let text = '';
    if (season < 0) text = 'Elige primero la temporada.';
    else if (start.disabled) text = 'No hay episodios guardados de esta serie y temporada. Guarda la serie y vuelve a abrir el editor para elegirlos.';
    else if (start.value) text = 'Sonarr recibirá solo los episodios elegidos.';
    else if (season === 0) text = 'Un especial sin episodio no se ofrece a Sonarr: elige cuál es, o el primero y el último si es un pack.';
    else text = 'Déjalo así si la ficha trae la temporada completa.';
    document.getElementById('edit_episode_help').textContent = text;
}

/*
 * Guarda la elección de los selectores y mantiene el rango coherente: elegir uno solo
 * significa un único episodio, vaciar cualquiera quita el rango y nunca queda invertido.
 * Recibe el evento change; depende de describeEpisodeChoice.
 */
function handleEpisodeChange(event) {
    const start = document.getElementById('edit_episode_start');
    const end = document.getElementById('edit_episode_end');
    const other = event.target === start ? end : start;
    if (!event.target.value) other.value = '';
    else if (!other.value || Number(start.value) > Number(end.value)) other.value = event.target.value;
    window.editCoveredEpisodes = start.value ? [Number(start.value), Number(end.value)] : null;
    describeEpisodeChoice();
}

/*
 * Al cambiar la temporada, descarta el rango de la anterior y recarga los episodios.
 */
function handleSeasonChange() {
    window.editCoveredEpisodes = null;
    refreshEpisodeOptions();
}

/*
 * retorno inteligente desde la edicion hacia la vista anterior o la cache. Entradas:
 * ninguna; usa su cierre léxico. Depende de back.
 */
function goBackSmart() {
    if (window.history.length > 1) {
        window.history.back();
        return;
    }
    window.location.href = '/cache';
}

/*
 * BLOQUE GUARDADO DE EDICION
 */

/*
 * Persiste edición manual, renombrados y ownership de descripción/tags por GUID.
 * No recibe argumentos y devuelve Promise<void>; lee el formulario, bloquea el
 * botón, realiza un PUT y puede mostrar toast o navegar. Los errores HTTP/lógicos
 * se muestran y restauran el botón, mientras errores inesperados del DOM previos
 * al try se propagan. Valida temporada entera -1..Int32 y depende de fetch,
 * showToast, currentTags y la plantilla.
 */
async function saveTorrentEdit() {
    const guid = document.getElementById('edit_cache_guid').value;
    const title = document.getElementById('edit_cache_title').value.trim();
    const season = document.getElementById('edit_parsed_season').value;
    const description = document.getElementById('edit_cache_description').value.trim();
    const tvdbId = document.getElementById('edit_tvdb_id').value;

    if (!title) return showToast("El título no puede estar vacío.", false);
    const parsedSeason = Number(season);
    if (!Number.isInteger(parsedSeason) || parsedSeason < -1 || parsedSeason > 2147483647) {
        return showToast("La temporada debe ser -1, 0 o un entero positivo hasta 2147483647.", false);
    }

    const renameMapping = {};
    document.querySelectorAll('.file-rename-input').forEach(
        /*
         * Recorre los elementos en saveTorrentEdit para actualizar el estado capturado; no
         * construye otra colección ni consume el valor de retorno. Entradas: input. Depende de
         * getAttribute, trim.
         */
        input => {
        const original = input.getAttribute('data-original');
        const renamed = input.value.trim();
        if (renamed) renameMapping[original] = renamed;
    });

    const btn = document.getElementById('btn_save_edit');
    const ogHtml = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin mr-2"></i> Guardando...';

    try {
        const res = await fetch(`/api/ui/cache/${guid}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                ai_translated_title: title,
                parsed_season: parsedSeason,
                covered_episodes: parsedSeason >= 0 ? window.editCoveredEpisodes : null,
                description: description,
                tvdb_id: tvdbId || null,
                is_batch: Boolean(window.currentTorrent && window.currentTorrent.is_batch),
                tags: JSON.stringify(window.currentTags),
                reset_description_override: !window.descriptionOverrideActive,
                reset_tags_override: !window.tagsOverrideActive,
                rename_mapping: JSON.stringify(renameMapping)
            })
        });

        const data = await res.json();
        if (data.success) {
            showToast("Torrent actualizado correctamente.");

            if (tvdbId) {
                setTimeout(
                    /*
                     * Ejecuta { window.location.href = '/cache'; } al activarse setTimeout en
                     * saveTorrentEdit; usa el estado capturado y la cancelación queda en el controlador
                     * dueño del temporizador. Entradas: ninguna; usa su cierre léxico.
                     */
                    () => {
                    window.location.href = '/cache';
                }, 700);
                return;
            }

            setTimeout(
                /*
                 * Ejecuta { window.location.href = `/cache/torrent/${guid}`; } al activarse setTimeout
                 * en saveTorrentEdit; usa el estado capturado y la cancelación queda en el controlador
                 * dueño del temporizador. Entradas: ninguna; usa su cierre léxico.
                 */
                () => {
                window.location.href = `/cache/torrent/${guid}`;
            }, 700);
        } else {
            showToast("Error: " + data.error, false);
            btn.disabled = false;
            btn.innerHTML = ogHtml;
        }
    } catch (e) {
        showToast("Error de red.", false);
        btn.disabled = false;
        btn.innerHTML = ogHtml;
    }
}

/*
 * BLOQUE INICIALIZACION
 */

document.addEventListener("DOMContentLoaded",
    /*
     * Al montar el DOM, llama loadEditData solo si existe edit_cache_guid. No
     * devuelve datos ni guarda ediciones; el controlador carga la ficha y muestra
     * errores sin iniciar otras vistas. Enlaza también la temporada y sus episodios.
     */
    () => {
    if (!document.getElementById('edit_cache_guid')) return;
    document.getElementById('edit_parsed_season').addEventListener('change', handleSeasonChange);
    document.getElementById('edit_episode_start').addEventListener('change', handleEpisodeChange);
    document.getElementById('edit_episode_end').addEventListener('change', handleEpisodeChange);
    loadEditData();
});
