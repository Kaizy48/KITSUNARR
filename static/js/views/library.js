/* Biblioteca M9: páginas locales o búsqueda explícita Sonarr; sin TVDB directo. */
(() => {
    'use strict';
    const root = document.getElementById('catalog_browser');
    if (!root) return;
    const remote = root.dataset.mode === 'remote';
    const ui = window.KitsunarrUI;
    const PAGE_SIZE = 25;
    let offset = 0, total = 0, busy = false, query = '';
    const updateSeriesDeletion = window.KitsunarrSeriesDelete?.attach(
        document.getElementById('catalog_cards'), document.getElementById('btn_delete_series'),
        // Vuelve a la primera página del filtro actual tras una eliminación.
        () => { offset = 0; return action(load); });
    /* Obtiene nodos nominales de esta vista; no interpreta selectores remotos. */
    function el(id) { return document.getElementById(id); }
    /* Un slot UI, ejecuta la operación con sus argumentos y conserva un error visible.
       Nunca anuncia éxito antes del acuse lógico ni pisa tarjetas tras un fallo. */
    async function action(operation, ...args) {
        if (busy) return;
        busy = true;
        root.querySelectorAll('button, input').forEach(
            /*
             * Recorre los elementos en action para actualizar el estado capturado; no construye otra
             * colección ni consume el valor de retorno. Entradas: node.
             */
            node => { node.disabled = true; });
        el('catalog_status').textContent = 'Procesando…';
        try { await operation(...args); }
        catch (error) { el('catalog_status').textContent = error.message; }
        finally {
            busy = false;
            root.querySelectorAll('button, input').forEach(
                /*
                 * Recorre los elementos en action para actualizar el estado capturado; no construye otra
                 * colección ni consume el valor de retorno. Entradas: node.
                 */
                node => { node.disabled = false; });
            el('catalog_previous').disabled = offset === 0;
            el('catalog_next').disabled = offset + PAGE_SIZE >= total;
            updateSeriesDeletion?.();
        }
    }
    /* Réplica del estilo de caché limitada a la biblioteca de metadatos.
       Nodos seguros, imágenes lazy por proxy y sin peticiones por tarjeta.
       Sustituye DOM paginado sin interpretar HTML ni conservar tarjetas ocultas. */
    function cards(rows) {
        const container = el('catalog_cards'); container.replaceChildren();
        for (const row of rows) {
            const card = window.KitsunarrCatalogPoster.create(row, {preview: remote, selectable: !remote});
            if (card) container.appendChild(card);
        }
        if (!container.children.length) container.textContent = 'No hay series para mostrar.';
        if (typeof refreshPosterLayouts === 'function') refreshPosterLayouts();
    }
    /* Consulta hasta 25 maestros locales o candidatos M5 y resume la cantidad.
       Confirma el desplazamiento solo tras recibir la página. Si otro cliente
       eliminó la última página, vuelve al inicio del mismo filtro.
       Remota limitada a ocho y anuncia overflow; no vincula torrents ni añade
       series Sonarr. Errores los conserva action sin borrar tarjetas previas. */
    async function load(pageOffset = offset) {
        if (remote) {
            const external = /^tvdb:([1-9][0-9]{0,9})$/i.exec(query);
            if (external) {
                const data = await ui.request('/api/ui/catalog/sonarr/preview/' + external[1] + '?episodes=false');
                cards([data.series]);
                el('catalog_status').textContent = 'Resultado de Sonarr por ID.';
                return;
            }
            const data = await ui.request('/api/ui/catalog/candidates?q=' + encodeURIComponent(query));
            cards(data.results);
            el('catalog_status').textContent = data.overflow ? 'Resultados parciales. Afina el título o consulta tvdb:ID.' : `${data.results.length} resultado(s) de Sonarr`;
        } else {
            const endpoint = '/api/ui/catalog/sonarr/browse';
            const data = await ui.request(`${endpoint}?limit=${PAGE_SIZE}&offset=${pageOffset}&q=${encodeURIComponent(query)}`);
            if (pageOffset > 0 && pageOffset >= data.total) return load(0);
            offset = pageOffset;
            total = data.total; cards(data.series);
            el('catalog_page').textContent = total ? `${offset + 1}–${Math.min(offset + PAGE_SIZE, total)} de ${total}` : 'Sin series';
            el('catalog_status').textContent = total ? `${total} serie${total === 1 ? '' : 's'} vinculada${total === 1 ? '' : 's'}` : 'No hay series vinculadas para este filtro.';
        }
    }
    el('catalog_search_form').addEventListener('submit',
        /*
         * Enviar filtro captura texto actual; conserva Enter/teclado y resetea página. Entradas:
         * event. Depende de preventDefault, el, trim, action.
         */
        event => {
        event.preventDefault(); if (busy) return;
        query = el('catalog_query').value.trim(); offset = 0;
        if (remote && !query) return;
        action(load);
    });
    el('catalog_previous').addEventListener('click',
        /*
         * Navegación local sin consultas externas; controles deshabilitados en vuelo. Entradas:
         * ninguna; usa su cierre léxico. Depende de max, action.
         */
        () => { if (!busy && offset > 0) return action(load, offset - PAGE_SIZE); });
    el('catalog_next').addEventListener('click',
        /*
         * Atiende el evento click de biblioteca de metadatos; actualiza la operación local
         * mediante los helpers indicados y el estado capturado. Entradas: ninguna; usa su cierre
         * léxico. Depende de action.
         */
        () => { if (!busy && offset + PAGE_SIZE < total) return action(load, offset + PAGE_SIZE); });
    if (!remote) {
        el('catalog_sync')?.addEventListener('click',
            /*
             * Sync explícito M4, confirmado por usuario; no añade series en Sonarr. Entradas:
             * ninguna; usa su cierre léxico. Depende de action, async, appConfirm, el, request,
             * load. Puede enviar HTTP mediante el transporte local;
             */
            () => action(
            /*
             * Tras confirmar, solicita sincronización de biblioteca Sonarr,
             * reinicia offset y recarga la galería con load. No añade series
             * remotas; delega HTTP en ui.request y errores en action, actualizando
             * texto de estado y requisitos al terminar.
             */
            async () => {
            if (!await appConfirm('Actualizar los metadatos de las fichas ya guardadas.', 'Actualizar fichas')) { el('catalog_status').textContent = 'Actualización cancelada.'; return; }
            await ui.request('/api/ui/catalog/sonarr/library/sync?force=true', {method: 'POST'});
            offset = 0; await load();
            el('catalog_status').textContent = 'Biblioteca actualizada desde Sonarr.';
            window.KitsunarrHealth.refresh(true);
        }));
        action(load);
    } else el('catalog_status').textContent = 'Escribe un título para consultar Sonarr; esta página no busca automáticamente.';
})();
