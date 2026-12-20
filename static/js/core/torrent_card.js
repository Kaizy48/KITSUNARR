/* Tarjeta de ficha de torrent compartida por la búsqueda interactiva y las últimas subidas. */

/*
 * Convierte JSON de tags del tracker en badges HTML seguros. Recibe texto,
 * devuelve markup/placeholder sin mutar DOM y captura JSON/estructura inválidos;
 * ordena tags y depende de getTagData, sortTags y escapeHtml.
 */
function renderCardTags(tagsJson) {
    if (!tagsJson) return '<span class="text-[9px] text-gray-700 italic px-1">Sin etiquetas</span>';

    try {
        const parsed = JSON.parse(tagsJson);
        if (!Array.isArray(parsed) || parsed.length === 0) return '<span class="text-[9px] text-gray-700 italic px-1">Sin etiquetas</span>';

        const sortedTags = parsed.sort(sortTags);
        /*
         * Convierte un tag en markup escapado. Recibe el valor iterado, devuelve
         * string, no tiene efectos y depende de getTagData/escapeHtml. Cualquier
         * error del catálogo o escape queda capturado por el try/catch exterior.
         */
        return sortedTags.map(
            /*
             * Proyecta cada entrada como { const tData = getTagData(tag); const safeTag =
             * escapeHtml(tag); return ` <span class="px-1.5 py-0.5 rounded text-[9px] font-bold
             * border ${tDat… en renderCardTags; devuelve el valor que formará la nueva colección.
             */
            tag => {
            const tData = getTagData(tag);
            const safeTag = escapeHtml(tag);
            return `
                <span class="px-1.5 py-0.5 rounded text-[9px] font-bold border ${tData.style} flex items-center shadow-sm" title="${safeTag}">
                    <span class="mr-1">${tData.icon}</span> <span>${safeTag}</span>
                </span>
            `;
        }).join('');
    } catch (e) {
        return '<span class="text-[9px] text-red-900/50 italic px-1">Error JSON</span>';
    }
}

/*
 * Crea la tarjeta de una ficha. Recibe el DTO de la API y devuelve el elemento sin
 * insertarlo. Una ficha fuera de la biblioteca (`in_library === false`) abre la vista
 * previa, no se puede editar y lo indica en lugar del estado de identificación; si aún no
 * se ha leído (`unread`), no tiene etiquetas. Todo texto remoto se escapa. Sin red propia
 * salvo la portada. Depende de getCleanTorrentTitle, generateWorkerIconsHtml, escapeHtml,
 * buildTorrentPosterUrl y renderCardTags. La usan search.js y recent.js.
 */
function createTorrentCard(t) {
    const preview = t.in_library === false;
    const isFreeleech = t.is_freeleech === true || t.freeleech_present === true || (
        t.freeleech_until && new Date(t.freeleech_until) > new Date()
    );
    const card = document.createElement('div');
    card.className = "k-card group relative flex flex-col justify-between overflow-hidden shadow-lg border border-gray-800 hover:border-yellow-500/50 transition-all bg-[#0d0415]";

    const displayName = getCleanTorrentTitle(t);
    const iconsHtml = preview
        ? '<i class="fa-solid fa-cloud text-gray-500" title="No está en tu biblioteca"></i>'
        : generateWorkerIconsHtml(t);
    const fansubName = t.fansub_name || 'TRACKER';
    const safeDisplayName = escapeHtml(displayName);
    const safeFansubName = escapeHtml(fansubName);
    const safeGuid = escapeHtml(t.guid);
    const encodedGuid = encodeURIComponent(String(t.guid ?? ''));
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
    const trackerBadge = isFreeleech
        ? '<div class="absolute top-2 left-2 bg-yellow-500 text-black text-[10px] font-black px-2 py-0.5 rounded shadow-lg z-30 tracking-wider">FREELEECH</div>'
        : '';

    const editHtml = preview ? '' : `
                <a href="/cache/edit/${encodedGuid}" title="Editar Manualmente" class="text-white hover:text-blue-500 transition transform hover:scale-125">
                    <i class="fa-solid fa-pen text-4xl drop-shadow-lg"></i>
                </a>`;
    const tagsHtml = t.unread
        ? '<span class="text-[9px] text-gray-400 italic px-1">Abre la ficha para leer sus datos</span>'
        : renderCardTags(t.tags);

    const posterUrl = buildTorrentPosterUrl(t);
    const fallbackImg = "this.onerror=null; this.src='/static/img/Kitsunarr-logo-512x512.png';";

    card.innerHTML = `
        ${trackerBadge}

        <div class="relative aspect-[2/3] w-full overflow-hidden block bg-[#05080c]">
            <img src="${posterUrl}" onerror="${fallbackImg}" alt="Poster" class="w-full h-full object-cover transition-transform duration-700 group-hover:scale-105 opacity-90 group-hover:opacity-100">

            ${fansubOverlayHtml}

            <div class="absolute inset-0 bg-black/60 opacity-0 group-hover:opacity-100 transition-opacity duration-300 flex items-center justify-center space-x-6 z-20 backdrop-blur-[2px]">
                <a href="/${preview ? 'recent' : 'cache'}/torrent/${encodedGuid}" title="Ver Ficha" class="text-white hover:text-yellow-500 transition transform hover:scale-125">
                    <i class="fa-solid fa-eye text-4xl drop-shadow-lg"></i>
                </a>${editHtml}
            </div>
        </div>

        <div class="p-3 flex flex-col flex-1 bg-gradient-to-b from-[#11051c] to-[#0a0310]">
            <div class="poster-card-title mb-2" title="${safeDisplayName}">
                ${safeDisplayName}
            </div>

            <div class="flex flex-wrap justify-between items-center gap-2 mb-3">
                <div class="poster-card-meta text-gray-400 font-mono bg-black/50 px-2 py-0.5 rounded border border-gray-800 shadow-inner flex-auto whitespace-nowrap" title="ID en el Tracker: ${safeGuid}">
                    <i class="fa-solid fa-fingerprint mr-1"></i> ${safeGuid}
                </div>
                <div class="shrink-0 bg-black/30 px-1.5 py-0.5 rounded border border-gray-800">
                    ${iconsHtml}
                </div>
            </div>

            <div class="flex flex-wrap gap-1 pt-3 border-t border-gray-800/60">
                ${tagsHtml}
            </div>
        </div>
    `;
    return card;
}
