window.currentTorrents = [];

/*
 * BLOQUE ESTANTERIA DE SERIE
 */

/*
 * Traduce estados de Sonarr/TVDB como texto, tolerando capitalización distinta.
 * Sin efectos; desconocidos conservan el valor recibido para no inventar estado.
 */
function translateTvdbStatus(status) {
    const map = {
        Ended: 'Finalizado',
        Continuing: 'Continua',
        Planned: 'Planificada',
        Upcoming: 'Próximamente',
        InProduction: 'En producción',
        Pilot: 'Piloto',
        Rumored: 'Rumoreada',
        Canceled: 'Cancelada',
        OnHiatus: 'En pausa'
    };
    const key = Object.keys(map).find(
        /*
         * Localiza el primer elemento que cumple value.toLowerCase() === String(status ||
         * '').toLowerCase() en translateTvdbStatus; el callback devuelve su coincidencia, sin
         * cambiar el orden.
         */
        value => value.toLowerCase() === String(status || '').toLowerCase());
    return map[key] || status || 'Desconocido';
}

/*
 * BLOQUE TAGS DE LA SERIE
 */

/*
 * Renderiza etiquetas tracker como fragmento de tarjeta. Recibe JSON y devuelve
 * solo markup local con cada valor convertido a texto y escapado; no modifica el
 * DOM ni estado y degrada JSON ausente/corrupto a un placeholder. Depende de
 * sortTags, getTagData y escapeHtml; nunca interpreta una etiqueta como HTML.
 */
function renderCardTags(tagsJson) {
    if (!tagsJson) return '<span class="text-[9px] text-gray-700 italic px-1">Sin etiquetas</span>';
    try {
        const parsed = JSON.parse(tagsJson);
        if (!Array.isArray(parsed) || parsed.length === 0) return '<span class="text-[9px] text-gray-700 italic px-1">Sin etiquetas</span>';
        const normalizedTags = [];
        for (const tag of parsed) {
            const normalizedTag = String(tag ?? '').trim();
            if (normalizedTag) normalizedTags.push(normalizedTag);
        }
        if (normalizedTags.length === 0) return '<span class="text-[9px] text-gray-700 italic px-1">Sin etiquetas</span>';
        const sortedTags = normalizedTags.sort(sortTags);
        const renderedTags = [];
        for (const tag of sortedTags) {
            const tData = getTagData(tag);
            const safeTag = escapeHtml(tag);
            renderedTags.push(`
                <span class="px-1.5 py-0.5 rounded text-[9px] font-bold border ${tData.style} flex items-center shadow-sm" title="${safeTag}">
                    <span class="mr-1">${tData.icon}</span> <span>${safeTag}</span>
                </span>
            `);
        }
        return renderedTags.join('');
    } catch (e) {
        return '<span class="text-[9px] text-red-900/50 italic px-1">Error JSON</span>';
    }
}

/*
 * BLOQUE CARGA DE SERIE
 */

/*
 * Carga una serie TVDB y sus torrents vinculados. No recibe ni devuelve datos;
 * hace una petición autenticada, actualiza el estado/render o muestra un error
 * fijo con el detalle remoto escapado. Fallos de red/JSON no persisten cambios y
 * dependen de fetch, escapeHtml y los renderizadores de esta vista.
 */
async function loadSeriesShelf() {
    const tvdbId = document.getElementById('current_tvdb_id').value;
    const container = document.getElementById('shelves_container');

    try {
        const res = await fetch(`/api/ui/cache/series/${tvdbId}`);
        const data = await res.json();

        if (data.success) {
            window.currentTorrents = data.torrents;
            renderHeroBanner(data.series);
            extractAndRenderSeriesTags(data.torrents);
            applyFiltersAndRender();
            toggleSeriesBatchSelection();
        } else {
            const safeError = escapeHtml(data.error || 'Error al cargar la serie.');
            container.innerHTML = `<div class="text-center p-8 text-red-500"><i class="fa-solid fa-triangle-exclamation text-4xl mb-4"></i><br>${safeError}</div>`;
        }
    } catch (e) {
        console.error("Error al montar la estantería:", e);
        const safeError = escapeHtml(e?.message || 'Error inesperado');
        container.innerHTML = `<div class="text-center p-8 text-red-500"><i class="fa-solid fa-bug text-4xl mb-4"></i><br>Error interno de Javascript: <b>${safeError}</b></div>`;
    }
}
/*
 * Pinta el hero de una serie con metadatos TVDB. Recibe su DTO, no devuelve
 * datos y actualiza portada, fondo, textos, aliases y visibilidad; tolera una
 * serie ausente y JSON de aliases inválido. Depende de los endpoints locales a
 * través de buildSeriesPosterUrl/buildSeriesBannerUrl y del DOM de la vista.
 * Conserva sinopsis original si no hay traducción, sin presentarla como español.
 */
function renderHeroBanner(series) {
    const banner = document.getElementById('series_hero_banner');

    if (!series) {
        if (banner) banner.classList.add('hidden');
        return;
    }

    const posterUrl = buildSeriesPosterUrl(series);
    document.getElementById('hero_bg').src = buildSeriesBannerUrl(series);
    document.getElementById('hero_poster').src = posterUrl;
    document.getElementById('hero_tvdb_checkbox').value = series.tvdb_id;

    document.getElementById('hero_title_es').innerText = series.series_name_es || series.series_name_original || 'Serie Desconocida';
    document.getElementById('hero_title_original').innerText = series.series_name_jp || series.series_name_original || '-';

    let statusText = translateTvdbStatus(series.status);
    let statusColor = "text-gray-400";
    if (['ended', 'finished', 'canceled', 'cancelled'].includes(String(series.status || '').toLowerCase())) { statusColor = "text-red-400"; }
    else if (['continuing', 'airing', 'returning series'].includes(String(series.status || '').toLowerCase())) { statusColor = "text-green-400"; }

    const sBadge = document.getElementById('hero_status');
    sBadge.innerText = statusText;
    sBadge.className = `text-[9px] font-bold px-2 py-0.5 rounded border border-gray-600 bg-gray-900 ${statusColor}`;

    document.getElementById('hero_year').innerText = series.first_aired ? series.first_aired.substring(0, 4) : '----';

    const aliasesContainer = document.getElementById('hero_aliases');
    aliasesContainer.innerHTML = '';
    if (series.aliases) {
        try {
            const aliasList = JSON.parse(series.aliases);
            if (aliasList.length > 0) {
                aliasesContainer.classList.remove('hidden');
                for (const alias of aliasList.slice(0, 8)) {
                    const span = document.createElement('span');
                    span.className = "text-[8px] font-mono bg-purple-900/30 text-purple-300 border border-purple-800 px-1.5 py-0.5 rounded";
                    span.innerText = alias;
                    aliasesContainer.appendChild(span);
                }
            }
        } catch (e) {}
    }

    const synopsis = series.overview_es || series.overview_original || 'No hay sinopsis disponible para esta serie.';
    document.getElementById('hero_synopsis').innerText = synopsis;

    banner.classList.remove('hidden');
}

/*
 * BLOQUE FILTRADO DE TAGS EN SERIE
 */

/*
 * Construye categorías desde las fichas de esta serie; conserva filtros válidos
 * al recargar, sin red ni escritura. Depende del componente TorrentFilters.
 */
function extractAndRenderSeriesTags(torrents) {
    window.TorrentFilters.mount(torrents, applyFiltersAndRender);
}
/*
 * Aplica búsqueda y categorías a cada torrent sin alterar los grupos de temporada
 * ni la selección batch. El renderer mantiene S00 y desconocida separados.
 */
function applyFiltersAndRender() {
    renderShelves(window.currentTorrents.filter(
        /*
         * Selecciona los elementos que cumplen window.TorrentFilters.matches(row) en
         * applyFiltersAndRender; devuelve el predicado sin sustituir la colección de origen.
         */
        row => window.TorrentFilters.matches(row)));
}

/*
 * BLOQUE RENDERIZADO DE ESTANTERIAS
 */

/*
 * Reparte las fichas en estanterías: el audio externo aparte (nunca se publica), S00 con
 * episodio concreto, S00 sin episodio (no se publica), sin temporada, y cada temporada con
 * su pack completo y sus partes agrupadas por rango cubierto (covered_episodes), ordenadas.
 * Una ficha que cruza temporadas (season_spans) va en la estantería de cada una.
 * Recibe la lista proyectada y devuelve {seasons, specials, specialsPending, audio,
 * unidentified}; no toca el DOM. Depende de normalizeSeasonNumber y seasonSpansLabel. La usa: renderShelves.
 */
function groupTorrentsForShelves(torrents) {
    const groups = { unidentified: [], specials: [], specialsPending: [], audio: [], seasons: [] };
    const bySeason = new Map();
    /*
     * Coloca una ficha en su temporada: en el pack completo si no hay rango, o en la parte
     * de ese rango. Entradas: temporada, rango [inicio, fin] o null y ficha. Escribe bySeason.
     */
    const place = (season, covered, t) => {
        if (!bySeason.has(season)) bySeason.set(season, { season, full: [], parts: new Map() });
        const entry = bySeason.get(season);
        if (!covered) { entry.full.push(t); return; }
        const key = `${covered[0]}-${covered[1]}`;
        if (!entry.parts.has(key)) entry.parts.set(key, { start: covered[0], end: covered[1], items: [] });
        entry.parts.get(key).items.push(t);
    };
    for (const t of torrents || []) {
        const season = normalizeSeasonNumber(t.parsed_season);
        const covered = Array.isArray(t.covered_episodes) && t.covered_episodes.length === 2
            && Number.isInteger(t.covered_episodes[0]) && Number.isInteger(t.covered_episodes[1])
            && t.covered_episodes[0] <= t.covered_episodes[1] ? t.covered_episodes : null;
        if (t.audio_only === true) groups.audio.push(t);
        else if (season < 0 && seasonSpansLabel(t.season_spans)) {
            for (const span of t.season_spans) place(span.season, span.full ? null : [span.start, span.end], t);
        }
        else if (season < 0) groups.unidentified.push(t);
        else if (season === 0) (covered ? groups.specials : groups.specialsPending).push(t);
        else place(season, covered, t);
    }
    groups.seasons = [...bySeason.values()].sort((a, b) => a.season - b.season).map(entry => ({
        season: entry.season, full: entry.full,
        parts: [...entry.parts.values()].sort((a, b) => a.start - b.start || a.end - b.end),
    }));
    return groups;
}

/*
 * Pinta las estanterías de la serie en el orden: temporadas (con sub-estanterías de
 * temporada completa y partes), especiales (con y sin episodio), audio externo y sin temporada. Recibe el array,
 * reemplaza el DOM de estanterías y no devuelve valor; tolera datos legacy inválidos.
 * Usa: groupTorrentsForShelves, createShelfElement y refreshPosterLayouts.
 */
function renderShelves(torrents) {
    const container = document.getElementById('shelves_container');
    container.innerHTML = '';

    if (!torrents || torrents.length === 0) {
        container.innerHTML = '<div class="text-center p-8 text-gray-500 italic"><i class="fa-solid fa-ghost text-4xl mb-3"></i><br>Ningún torrent coincide con los filtros actuales.</div>';
        return;
    }

    const groups = groupTorrentsForShelves(torrents);
    const mono = text => `<span class="text-gray-500 text-[10px] ml-2 font-mono">${text}</span>`;
    const note = text => `<span class="text-gray-500 text-[10px] ml-2 italic">${text}</span>`;
    const pad = value => String(value).padStart(2, '0');

    groups.seasons.forEach(
        /*
         * Añade la estantería de una temporada. Si tiene partes, la divide en sub-estanterías:
         * temporada completa y Parte N por orden de rango cubierto. Entradas: entrada
         * {season, full, parts}. Depende de createShelfElement, mono y pad.
         */
        entry => {
        const code = `S${pad(entry.season)}`;
        const items = [...entry.full, ...entry.parts.flatMap(part => part.items)];
        const blocks = entry.parts.length === 0 ? null : [
            { titleHtml: 'Temporada completa', items: entry.full },
            ...entry.parts.map((part, index) => ({
                titleHtml: `Parte ${index + 1} · E${pad(part.start)}–E${pad(part.end)} ${mono(`(${code}E${pad(part.start)}-E${pad(part.end)})`)}`,
                items: part.items,
            })),
        ];
        container.appendChild(createShelfElement(`Temporada ${entry.season} ${mono(`(${code})`)}`, items, 'fa-tv', 'text-blue-400', blocks));
    });

    const specials = [...groups.specials, ...groups.specialsPending];
    if (specials.length > 0) {
        const blocks = groups.specialsPending.length === 0 ? null : [
            { titleHtml: `Con episodio ${mono('(S00Exx)')}`, items: groups.specials },
            { titleHtml: `Sin episodio ${note('No se publican: falta el episodio S00 concreto')}`, items: groups.specialsPending },
        ];
        const title = `Especiales / OVAs / Películas ${mono('(S00)')}`;
        container.appendChild(createShelfElement(title, specials, 'fa-star', 'text-yellow-500', blocks));
    }

    if (groups.audio.length > 0) {
        const title = `Audio externo ${note('Solo informativo: Sonarr no lo recibe')}`;
        container.appendChild(createShelfElement(title, groups.audio, 'fa-volume-high', 'text-teal-400'));
    }

    if (groups.unidentified.length > 0) {
        const title = `Sin Temporada Identificada ${note('Requiere revisión manual')}`;
        container.appendChild(createShelfElement(title, groups.unidentified, 'fa-circle-question', 'text-red-400'));
    }

    if (typeof refreshPosterLayouts === 'function') {
        refreshPosterLayouts();
    }
}
/*
 * Crea una estantería con tarjetas de una temporada. Recibe título HTML interno,
 * lista, icono y color controlados por la aplicación y, opcionalmente, sub-bloques
 * [{titleHtml, items}] que se pintan como sub-estanterías dentro de la misma
 * (temporada completa, parte 1, parte 2…); sin bloques pinta una sola rejilla.
 * Devuelve un nodo DOM y configura navegación/selección; datos opcionales degradan a
 * placeholders. Usa buildTorrentPosterUrl para priorizar artwork TVDB local y helpers
 * de badges. La usa: renderShelves.
 */
function createShelfElement(titleHtml, torrentsList, iconClass, colorClass, blocks = null) {
    const shelfWrapper = document.createElement('div');
    shelfWrapper.className = "w-full border border-gray-800 rounded-lg bg-black/40 overflow-hidden shadow-lg mb-8";

    const header = document.createElement('div');
    header.className = "bg-gray-900/80 px-5 py-3 border-b border-gray-800 flex items-center justify-between";
    header.innerHTML = `
        <h3 class="text-white font-bold text-sm flex items-center">
            <i class="fa-solid ${iconClass} ${colorClass} mr-3"></i> ${titleHtml}
        </h3>
        <span class="bg-black text-gray-400 text-[10px] font-bold px-2 py-1 rounded border border-gray-700">${torrentsList.length} items</span>
    `;

    /*
     * Construye una rejilla de pósters con las tarjetas de la lista recibida. Entradas: list.
     * Devuelve el nodo; reutiliza el renderizado de tarjeta de esta estantería.
     */
    const buildGrid = list => {
    const grid = document.createElement('div');
    grid.className = "p-5 responsive-poster-grid";

    for (const t of list) {
        const card = document.createElement('div');
        card.className = "k-card group relative flex flex-col justify-between overflow-hidden shadow-lg border border-gray-800 hover:border-yellow-500/50 transition-all bg-[#0d0415] cursor-pointer";

        const isFreeleech = t.freeleech_until && new Date(t.freeleech_until) > new Date();
        const displayName = getCleanTorrentTitle(t);
        const posterUrl = buildTorrentPosterUrl(t);
        const fallbackImg = "this.onerror=null; this.src='/static/img/Kitsunarr-logo-512x512.png';";

        const iconsHtml = generateWorkerIconsHtml(t);
        const fansubName = t.fansub_name || 'TRACKER';
        const safeGuid = escapeHtml(t.guid);
        const encodedGuid = encodeURIComponent(String(t.guid ?? ''));
        const safeDisplayName = escapeHtml(displayName);
        const safeFansubName = escapeHtml(fansubName);
        const safePosterUrl = escapeHtml(posterUrl);

        card.addEventListener('click',
            /*
             * Navega a la ficha al pulsar el cuerpo de la tarjeta. Recibe MouseEvent, no devuelve
             * datos y cambia location solo fuera de controles interactivos; usa el GUID ya
             * codificado y no inserta texto remoto ni espera errores. Entradas: event. Depende de
             * closest.
             */
            function handleSeriesTorrentCardClick(event) {
            if (event.target.closest('button') || event.target.closest('a') || event.target.tagName === 'INPUT') return;
            window.location.href = `/cache/torrent/${encodedGuid}`;
        });

        const fansubOverlayHtml = `
            <div class="absolute bottom-0 left-0 w-full bg-gradient-to-t from-black via-black/80 to-transparent p-2 pt-8 z-20 pointer-events-none">
                <div class="text-[10px] font-bold uppercase tracking-widest drop-shadow-[0_2px_4px_rgba(0,0,0,0.6)]">
                    <div class="mb-1">
                        <span class="fansub-badge inline-flex items-center rounded-sm bg-yellow-500/15 border border-yellow-500/50 text-yellow-300 font-black tracking-widest">FANSUB</span>
                    </div>
                    <div class="fansub-shell inline-block rounded">
                        <span class="fansub-label text-yellow-300 tracking-widest">${safeFansubName}</span>
                    </div>
                </div>
            </div>
        `;

        let trackerBadge = isFreeleech ? `<div class="absolute top-2 left-2 bg-yellow-500 text-black text-[10px] font-black px-2 py-0.5 rounded shadow-lg z-30 tracking-wider">FREELEECH</div>` : '';
        if (t.is_batch && !isFreeleech) {
            trackerBadge = `<div class="absolute top-2 left-2 bg-blue-600 text-white text-[9px] font-bold px-2 py-0.5 rounded shadow-lg z-30 uppercase tracking-wider">LOTE</div>`;
        }
        trackerBadge = multiSeasonBadgeHtml(t) || trackerBadge;
        // El audio externo prevalece: es lo primero que debe saberse de esa ficha.
        if (t.audio_only === true) trackerBadge = audioExternalBadgeHtml(t);

        card.innerHTML = `
            ${trackerBadge}
            
            <div class="absolute top-2 right-2 z-30">
                <input type="checkbox" value="${safeGuid}" data-type="torrent" onchange="syncRepeatedCards(this)" class="series-batch-checkbox w-5 h-5 accent-yellow-500 bg-gray-900 border-gray-600 rounded cursor-pointer shadow-md" onclick="event.stopPropagation()">
            </div>
            
            <div class="relative aspect-[2/3] w-full overflow-hidden block bg-[#05080c]">
                <img src="${safePosterUrl}" onerror="${fallbackImg}" alt="Poster" class="w-full h-full object-cover transition-transform duration-700 group-hover:scale-105 opacity-90 group-hover:opacity-100">
                
                ${fansubOverlayHtml}

                <div class="absolute inset-0 bg-black/60 opacity-0 group-hover:opacity-100 transition-opacity duration-300 flex items-center justify-center space-x-6 z-20 backdrop-blur-[2px]">
                    <a href="/cache/torrent/${encodedGuid}" title="Ver Ficha" class="text-white hover:text-yellow-500 transition transform hover:scale-125">
                        <i class="fa-solid fa-eye text-4xl drop-shadow-lg"></i>
                    </a>
                    <a href="/cache/edit/${encodedGuid}" title="Editar Manualmente" class="text-white hover:text-blue-500 transition transform hover:scale-125 bg-transparent border-none">
                        <i class="fa-solid fa-pen text-4xl drop-shadow-lg"></i>
                    </a>
                </div>
            </div>
            
            <div class="p-3 flex flex-col flex-1 bg-gradient-to-b from-[#11051c] to-[#0a0310]">
                
                <div class="poster-card-title mb-2" title="${safeDisplayName}">
                    ${safeDisplayName}
                </div>
                
                <div class="flex justify-between items-center mb-3">
                    <div class="poster-card-meta text-gray-400 font-mono bg-black/50 px-2 py-0.5 rounded border border-gray-800 shadow-inner flex-1 mr-2" title="ID en el Tracker: ${safeGuid}">
                        <i class="fa-solid fa-fingerprint mr-1"></i> ${safeGuid}
                    </div>
                    <div class="flex space-x-1.5 text-sm shrink-0 bg-black/30 px-1.5 py-0.5 rounded border border-gray-800">
                        ${iconsHtml}
                    </div>
                </div>

                <div class="flex flex-wrap gap-1 pt-3 border-t border-gray-800/60">
                    ${renderCardTags(t.tags)}
                </div>
            </div>
        `;
        grid.appendChild(card);
    }
    return grid;
    };

    shelfWrapper.appendChild(header);
    const sections = Array.isArray(blocks) ? blocks.filter(block => block.items.length > 0) : [];
    if (sections.length === 0) {
        shelfWrapper.appendChild(buildGrid(torrentsList));
        return shelfWrapper;
    }
    // Sub-estanterías: cada bloque lleva su rótulo (texto de la aplicación) y su rejilla.
    for (const block of sections) {
        const subHeader = document.createElement('div');
        subHeader.className = "shelf-subheader px-5 pt-4 pb-0 flex items-center justify-between";
        subHeader.innerHTML = `
            <h4 class="text-gray-300 font-semibold text-xs uppercase tracking-wider flex items-center border-l-2 border-yellow-500/60 pl-2">${block.titleHtml}</h4>
            <span class="text-gray-500 text-[10px] font-bold">${block.items.length} items</span>
        `;
        shelfWrapper.appendChild(subHeader);
        shelfWrapper.appendChild(buildGrid(block.items));
    }
    return shelfWrapper;
}

/*
 * BLOQUE ACCIONES DE SERIE
 */

/*
 * abrir la edicion manual de un torrent vinculado a la serie. Entradas: guid.
 */
function openEditModal(guid) {
    window.location.href = `/cache/edit/${guid}`;
}
/*
 * eliminar un torrent concreto desde la estanteria de serie. Entradas: guid. Depende de
 * appConfirm, fetch, json, showToast, clear, loadSeriesShelf. Puede enviar HTTP mediante
 * el transporte local;
 */
async function deleteCacheEntry(guid) {
    const accepted = await appConfirm(
        '¿Estás seguro de que quieres eliminar este torrent de la caché local?',
        'Confirmar eliminación'
    );
    if (!accepted) return;
    try {
        const res = await fetch(`/api/ui/cache/${guid}`, { method: 'DELETE' });
        const data = await res.json();
        if (data.success) {
            showToast("Torrent eliminado.");
            window.activeTagFilters.clear();
            loadSeriesShelf();
        } else {
            showToast("Error al eliminar: " + data.error, false);
        }
    } catch (e) {
        showToast("Error de red.", false);
    }
}

/*
 * BLOQUE SELECCION Y BORRADO EN SERIE
 */

/*
 * seleccionar o deseleccionar la serie completa desde el banner. Entradas: e. Depende de
 * getElementById, toggleSeriesBatchSelection.
 */
function toggleHeroCheckbox(e) {
    if (e.target.tagName === 'INPUT') return;
    const cb = document.getElementById('hero_tvdb_checkbox');
    cb.checked = !cb.checked;
    toggleSeriesBatchSelection();
}
/*
 * Marca o desmarca a la vez todas las tarjetas de una misma ficha (la que cruza temporadas
 * sale en varias estanterías) y actualiza las acciones. Entradas: la casilla pulsada.
 * Depende de toggleSeriesBatchSelection. La usan las casillas de tarjeta.
 */
function syncRepeatedCards(checkbox) {
    for (const other of document.querySelectorAll('.series-batch-checkbox[data-type="torrent"]')) {
        if (other.value === checkbox.value) other.checked = checkbox.checked;
    }
    toggleSeriesBatchSelection();
}
/*
 * habilitar acciones en lote segun la seleccion de la serie. Entradas: ninguna; usa su
 * cierre léxico. Depende de querySelectorAll, getElementById, remove, add.
 */
function toggleSeriesBatchSelection() {
    const checkedBoxes = document.querySelectorAll('.series-batch-checkbox:checked');
    const btnDelete = document.getElementById('btn_batch_delete_series');
    if (!btnDelete) return;

    if (checkedBoxes.length > 0) {
        btnDelete.disabled = false;
        btnDelete.classList.remove('opacity-50', 'cursor-not-allowed');
    } else {
        btnDelete.disabled = true;
        btnDelete.classList.add('opacity-50', 'cursor-not-allowed');
    }
}
/*
 * Determina si se eligió la serie o fichas individuales. Para la serie usa el
 * mismo diálogo y commit indivisible que las bibliotecas; en caso contrario
 * borra una vez cada GUID seleccionado, aunque esté en varias estanterías, con sus acuses separados. No opera en Sonarr.
 */
async function deleteSelectedItems() {
    const button = document.getElementById('btn_batch_delete_series');
    if (button.dataset.busy === 'true') return;
    const selected = [...document.querySelectorAll('.series-batch-checkbox:checked')];
    if (!selected.length) return;
    button.dataset.busy = 'true'; button.disabled = true;
    try {
        const series = document.getElementById('hero_tvdb_checkbox');
        if (series?.checked) {
            const result = await window.KitsunarrSeriesDelete.confirmDeletion([Number(series.value)]);
            if (result) {
                series.checked = false;
                window.location.href = '/library';
            }
            return;
        }
        if (!await appConfirm('Eliminar las fichas torrent seleccionadas de KITSUNARR.', 'Confirmar eliminación')) return;
        let failed = 0;
        for (const guid of new Set(selected.map(
            /* GUID de una casilla marcada; las copias de una ficha de varias temporadas
             * comparten valor y el Set las reduce a un solo borrado. Pura. */
            checkbox => checkbox.value))) {
            try {
                await window.KitsunarrUI.request('/api/ui/cache/' + encodeURIComponent(guid), {method: 'DELETE'});
                for (const checkbox of selected) if (checkbox.value === guid) checkbox.checked = false;
            } catch (_) { failed += 1; }
        }
        if (failed) {
            showToast('Algunas fichas siguen seleccionadas porque no se pudieron eliminar.', false);
        } else {
            showToast('Fichas locales eliminadas.');
            await loadSeriesShelf();
        }
    } catch (error) {
        showToast(error.message, false);
    } finally {
        button.dataset.busy = 'false';
        toggleSeriesBatchSelection();
    }
}

/*
 * BLOQUE INICIALIZACION
 */

document.addEventListener("DOMContentLoaded",
    /*
     * Al montar el DOM, comprueba shelves_container y llama loadSeriesShelf si
     * existe. No devuelve datos; la carga y sus errores pertenecen al controlador de
     * estantería y no se ejecuta en otras páginas.
     */
    () => {
    if (document.getElementById('shelves_container')) loadSeriesShelf();
});
