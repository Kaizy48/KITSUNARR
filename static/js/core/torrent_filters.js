/* Filtros compartidos caché/estantería: datos locales, sin red ni HTML remoto. */
(() => {
    'use strict';
    const categories = {resolution: 'Resolución', source: 'Fuente', codec: 'Códec de vídeo',
        audio: 'Audio', subtitles: 'Subtítulos', container: 'Contenedor', video: 'Color / profundidad',
        tracker: 'Tracker', fansub: 'Fansub', season: 'Temporada', freeleech: 'Freeleech', other: 'Otras etiquetas'};
    const selected = new Map();
    let query = '', onChange = null, indexed = new WeakMap(), initialized = false, currentRows = [];
    /* JSON defensivo; ausencia/corrupción queda vacía, no lanza ni escribe. */
    function parse(value, fallback) {
        try { return typeof value === 'string' ? JSON.parse(value) : value ?? fallback; }
        catch (_) { return fallback; }
    }
    /* Compara sin mayúsculas/tildes; no interpreta texto como HTML. */
    function normalize(value) { return String(value ?? '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim(); }
    /* Proyecta categorías desde tags efectivos y campos reales. El snapshot solo
       completa audio/subs/contenedor sin override manual. Un torrent de varias
       temporadas (season_spans) cuenta en cada una. Índice débil por objeto
       descartado al recargar; ningún dato desconocido se interpreta como idioma. */
    function values(row) {
        if (indexed.has(row)) return indexed.get(row);
        const result = {};
        for (const key of Object.keys(categories)) result[key] = new Set();
        const tags = parse(row.tags, []);
        for (const tag of Array.isArray(tags) ? tags : []) {
            if (typeof tag !== 'string' || !tag.trim()) continue;
            const value = tag.trim(), weight = getTagWeight(value);
            if (/^audio\s*:/i.test(value)) result.audio.add(value.replace(/^audio\s*:\s*/i, ''));
            else if (/^(subs?|subtitulos?)\s*:/i.test(normalize(value))) result.subtitles.add(value.replace(/^[^:]*:\s*/, ''));
            else {
                const key = weight < 20 ? 'resolution' : weight < 30 ? 'source' : weight < 40 ? 'video' : weight < 50 ? 'codec' : weight < 60 ? 'audio' : weight < 70 ? 'subtitles' : weight < 80 ? 'container' : /^(divx|mpeg2|wmv)$/i.test(value) ? 'codec' : 'other';
                result[key].add(value);
            }
        }
        const metadata = parse(row.tracker_metadata_json, {});
        if (!row.tags_override && row.tags_source !== 'manual') {
            for (const key of ['audio', 'subtitles', 'container']) {
                const raw = metadata?.technical?.[key];
                if (!result[key].size && typeof raw === 'string' && raw.trim()) result[key].add(raw.trim());
            }
        }
        if (row.indexer) result.tracker.add(row.indexer === 'unionfansub' ? 'Union Fansub' : String(row.indexer));
        if (row.fansub_name || row.fansub) result.fansub.add(String(row.fansub_name || row.fansub));
        const season = Number(row.parsed_season);
        const spans = Array.isArray(row.season_spans) ? row.season_spans : [];
        for (const span of spans) result.season.add(`Temporada ${span.season}`);
        if (!spans.length) result.season.add(row.parsed_season == null || !Number.isInteger(season) || season < 0 ? 'Sin identificar' : season === 0 ? 'Especiales · S00' : `Temporada ${season}`);
        result.freeleech.add(row.is_freeleech === true ? 'Sí' : row.is_freeleech === false ? 'No' : 'Desconocido');
        indexed.set(row, result); return result;
    }
    /* AND entre categorías, OR dentro de cada una, en una única ficha. Texto
       separado permite alias de un maestro sin combinar datos de releases. */
    function matches(row, includeText = true) {
        const fields = values(row);
        for (const [key, options] of selected) {
            if (options.size && ![...fields[key]].some(
                /*
                 * Comprueba si al menos un elemento satisfacen options.has(value) en matches; devuelve
                 * una condición lógica.
                 */
                value => options.has(value))) return false;
        }
        return !includeText || textMatches(row);
    }
    /* Busca canónico/publicación, snapshot e IDs como texto: coinciden nombres
       nuevos y aliases originales sin cambiar fichas ni consultar red. */
    function textMatches(row) {
        return !query || ['canonical_title', 'display_title', 'publication_title', 'tvdb_series_name_original', 'original_title', 'enriched_title', 'ai_translated_title', 'guid', 'source_guid', 'tvdb_id', 'title', 'series_name_es', 'series_name_original', 'aliases']
            .some(
                /*
                 * Comprueba si al menos un elemento satisfacen normalize(row[key]).includes(query) en
                 * textMatches; devuelve una condición lógica.
                 */
                key => normalize(row[key]).includes(query));
    }
    /* Actualiza contador y callback local sin cambiar selección de torrents.
       Ausencia de DOM es válida para pruebas puras de predicados. */
    function changed() {
        const count = [...selected.values()].reduce(
            /*
             * Acumula sum + values.size en changed; devuelve el acumulador que reduce pasa a la
             * siguiente entrada.
             */
            (sum, values) => sum + values.size, query ? 1 : 0);
        const badge = document.getElementById('torrent_filter_count');
        if (badge) badge.textContent = count ? `${count} activo${count === 1 ? '' : 's'}` : 'Sin filtros';
        if (onChange) onChange();
    }
    /* Dropdown multiselección con checkboxes nativos/tabulables. Recibe opciones
       remotas y crea nodos de texto; no concatena HTML ni necesita Ctrl/Cmd. */
    function dropdown(key, options) {
        const details = document.createElement('details'); details.className = 'torrent-filter-select';
        const summary = document.createElement('summary');
        const title = document.createElement('span'); title.textContent = categories[key];
        const count = document.createElement('small');
        const choices = document.createElement('div'); choices.className = 'torrent-filter-options custom-scrollbar';
        summary.append(title, count); details.append(summary, choices);
        const selection = selected.get(key) || new Set(); selected.set(key, selection);
        /* Actualiza resumen sin reconstruir controles ni perder foco. */
        function label() { count.textContent = selection.size ? `${selection.size} seleccionado(s)` : 'Todos'; }
        label();
        for (const value of [...options].sort(
            /*
             * Compara dos elementos mediante a.localeCompare(b, 'es', {numeric: true}) en dropdown;
             * devuelve el signo de orden que consume sort, no una colección nueva.
             */
            (a, b) => a.localeCompare(b, 'es', {numeric: true}))) {
            const line = document.createElement('label'); const input = document.createElement('input');
            input.type = 'checkbox'; input.checked = selection.has(value);
            const text = document.createElement('span'); text.textContent = value;
            input.addEventListener('change',
                /*
                 * Cambia el conjunto capturado y repinta únicamente resultados locales. Entradas:
                 * ninguna; usa su cierre léxico. Depende de add, delete, label, changed.
                 */
                () => { if (input.checked) selection.add(value); else selection.delete(value); label(); changed(); });
            line.append(input, text); choices.appendChild(line);
        }
        if (!options.size) choices.textContent = 'Sin datos en esta biblioteca';
        return details;
    }
    /* Reconstruye opciones desde fichas cargadas, preservando filtros válidos.
       Listeners únicos; el callback conserva la agrupación propia de la vista.
       Reset libera selección y reconstruye solo esta colección en memoria. */
    function mount(rows, callback) {
        const container = document.getElementById('filter_tags_container'); if (!container) return;
        currentRows = rows; onChange = callback; indexed = new WeakMap();
        const options = {};
        for (const key of Object.keys(categories)) options[key] = new Set();
        for (const row of rows) for (const [key, list] of Object.entries(values(row))) for (const value of list) options[key].add(value);
        for (const [key, list] of selected) for (const value of list) if (!options[key].has(value)) list.delete(value);
        container.replaceChildren();
        for (const key of Object.keys(categories)) container.appendChild(dropdown(key, options[key]));
        const input = document.getElementById('torrent_filter_query');
        if (!initialized) {
            initialized = true;
            input.addEventListener('input',
                /*
                 * Entrada inmediata y Enter sin petición/navegación del formulario. Entradas: ninguna;
                 * usa su cierre léxico. Depende de normalize, changed.
                 */
                () => { query = normalize(input.value); changed(); });
            document.getElementById('torrent_filter_form').addEventListener('submit',
                /*
                 * Atiende el evento submit en mount; actualiza la operación local mediante los helpers
                 * indicados y el estado capturado. Entradas: event. Depende de preventDefault, changed.
                 */
                event => { event.preventDefault(); changed(); });
            document.getElementById('torrent_filter_reset').addEventListener('click',
                /*
                 * Limpia controles y devuelve foco al buscador, sin mutar la DB. Entradas: ninguna; usa
                 * su cierre léxico. Depende de clear, mount, focus.
                 */
                () => {
                selected.clear(); input.value = ''; query = ''; mount(currentRows, onChange); input.focus();
            });
        }
        changed();
    }
    window.TorrentFilters = {mount, matches, textMatches, values,
        /* Estado mínimo para agrupaciones; no expone selección mutable. */
        active:
            /*
             * Sin argumentos: devuelve si hay búsqueda textual o algún conjunto de
             * valores seleccionado. Solo lee query/selected del cierre; permite
             * saber si la agrupación está filtrada sin exponer ni modificar esos
             * conjuntos.
             */
            () => Boolean(query || [...selected.values()].some(
            /*
             * Comprueba si al menos un elemento satisfacen list.size de filtros locales; devuelve
             * una condición lógica.
             */
            list => list.size))};
})();
