/* Réplica visual del póster de caché solo para metadatos. No modifica el
   renderer ni los estilos de la Biblioteca Fichas Torrent. Todo dato remoto es texto y el arte utiliza el proxy local. */
(() => {
    'use strict';
    /* Elemento nominal con texto seguro; no interpreta HTML ni hace red. */
    function node(tag, text = '', className = '') {
        const item = document.createElement(tag); item.textContent = text; item.className = className; return item;
    }
    /* Icono decorativo fijo de FontAwesome; nunca recibe clases del tracker. */
    function icon(name) { const item = node('i', '', 'fa-solid ' + name); item.setAttribute('aria-hidden', 'true'); return item; }
    /* Etiqueta de temporadas del DTO legacy/neutro. Datos incompletos muestran
       desconocido; no convierten temporadas ausentes en S00. Sin mutación/HTTP. */
    function seasons(row) {
        try {
            const data = typeof row.seasons_data === 'string' ? JSON.parse(row.seasons_data) : row.seasons_data;
            const numbers = Object.keys(data || {}).map(Number).filter(
                /*
                 * Selecciona los elementos que cumplen Number.isSafeInteger(n) && n >= 0 en seasons;
                 * devuelve el predicado sin sustituir la colección de origen.
                 */
                n => Number.isSafeInteger(n) && n >= 0).sort(
                /*
                 * Compara dos elementos mediante a - b en seasons; devuelve el signo de orden que
                 * consume sort, no una colección nueva.
                 */
                (a, b) => a - b);
            if (numbers.length) {
                const first = numbers[0], last = numbers[numbers.length - 1];
                const range = numbers.every(
                    /*
                     * Comprueba si todos los elementos satisfacen i === 0 || n === numbers[i - 1] + 1 en
                     * seasons; devuelve una condición lógica.
                     */
                    (n, i) => i === 0 || n === numbers[i - 1] + 1);
                return range && numbers.length > 1 ? `T${first}-T${last}` : `T${numbers.join(', T')}`;
            }
        } catch (_) { /* DTO legacy defectuoso conserva resto de la tarjeta. */ }
        return Number.isInteger(row.season_count) && row.season_count >= 0 ? `${row.season_count} temp.` : 'T?';
    }
    /* Construye el póster TVDB con el estilo de la caché. Usa el ID externo
       positivo para galería o vista previa y selección solo en la galería.
       Imagen lazy por proxy y fallback único; conserva los enlaces nativos.
       Devuelve nodo o null; no consulta APIs ni conserva datos entre renders. */
    function create(row, {preview = false, selectable = false} = {}) {
        const id = Number(row.tvdb_id);
        if (!Number.isSafeInteger(id) || id <= 0 || id > 2147483647) return null;
        const name = row.series_name_es || row.title || row.series_name_original || 'Serie sin título';
        const href = `/${preview ? 'series_search' : 'library'}/${id}`;
        const card = node('article', '', 'k-card group series-poster-card');
        const cover = node('a', '', 'series-poster-cover'); cover.href = href; cover.setAttribute('aria-label', `Ver serie: ${name}`);
        const image = document.createElement('img'); image.src = `/api/ui/artwork/${preview ? 'preview' : 'series'}/${id}/poster`;
        image.alt = ''; image.width = 240; image.height = 360; image.loading = 'lazy'; image.decoding = 'async';
        image.addEventListener('error',
            /*
             * Fallback solo una vez ante error, sin HTML inline ni URL remota. Entradas: ninguna;
             * usa su cierre léxico.
             */
            () => { image.src = '/static/img/Kitsunarr-logo-512x512.png'; }, {once: true});
        const overlay = node('span', '', 'series-poster-overlay');
        const open = node('span', '', 'series-poster-open'); open.append(icon('fa-book-open'), node('span', 'Ver Serie')); overlay.appendChild(open);
        cover.append(image, overlay);
        const body = node('div', '', 'series-poster-body');
        const title = node('a', name, 'poster-card-title series-poster-title'); title.href = href; title.title = name; body.appendChild(title);
        if (row._matched_by_alias) {
            const alias = node('span', `Coincidencia por alias: ${row._matched_alias || 'Alias'}`, 'series-poster-alias'); body.appendChild(alias);
        }
        const footer = node('div', '', 'series-poster-footer');
        const meta = node('span', '', 'poster-card-meta series-poster-meta'); meta.title = 'Temporadas y estreno';
        meta.append(icon('fa-layer-group'), node('span', `${seasons(row)} · ${row.first_aired ? String(row.first_aired).slice(0, 4) : '----'}`));
        const status = String(row.status || '').toLowerCase();
        const dot = node('span', '', 'series-poster-dot');
        dot.dataset.status = ['continuing', 'airing', 'inproduction', 'returning series'].includes(status) ? 'continuing'
            : ['ended', 'finished', 'canceled', 'cancelled', 'deleted'].includes(status) ? 'ended' : 'unknown';
        dot.title = dot.dataset.status === 'continuing' ? 'En emisión' : dot.dataset.status === 'ended' ? 'Finalizada' : 'Estado sin confirmar';
        dot.setAttribute('role', 'img'); dot.setAttribute('aria-label', dot.title);
        const value = Number.isSafeInteger(row.linked_torrents_count) && row.linked_torrents_count >= 0 ? row.linked_torrents_count : null;
        const count = node('span', '', 'series-poster-count'); count.title = value === null ? 'Fichas vinculadas sin comprobar' : `${value} fichas torrent vinculadas`;
        count.setAttribute('aria-label', count.title); count.append(icon('fa-link'), node('span', value ?? '—'));
        footer.append(meta, dot);
        if (!preview) footer.appendChild(count);
        body.appendChild(footer);
        card.append(cover, body);
        const select = selectable && window.KitsunarrSeriesDelete?.checkbox(id, name);
        if (select) card.appendChild(select);
        return card;
    }
    window.KitsunarrCatalogPoster = {create};
})();
