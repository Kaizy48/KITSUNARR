/* Alta deliberada: opciones remotas leídas al abrir y formulario sin secretos. */
(() => {
    'use strict';
    /* Acceso nominal del diálogo; no IDs construidos desde datos remotos. */
    function el(id) { return document.getElementById(id); }
    const dialog = el('sonarr_add_dialog'), trigger = el('sonarr_add_open');
    if (!dialog || !trigger) return;
    let busy = false, ready = false, languages = false;
    /* Llena select con texto seguro y placeholder para campos requeridos.
       Etiquetas múltiples no llevan placeholder ni selección implícita. */
    function choices(id, rows, field, placeholderRequired = true) {
        const select = el(id); select.replaceChildren();
        if (placeholderRequired) {
            const placeholder = document.createElement('option'); placeholder.value = ''; placeholder.textContent = 'Selecciona…'; select.appendChild(placeholder);
        }
        for (const row of rows) { const option = document.createElement('option'); option.value = String(row.id); option.textContent = row[field]; select.appendChild(option); }
    }
    /* Muestra solo la subcarpeta prevista por el lookup validado. No combina
       rutas arbitrarias ni altera lo que Sonarr calcula para el alta. */
    function showFolder() {
        const folder = el('catalog_detail_page')?.dataset.folder;
        el('sonarr_add_folder').textContent = folder && el('sonarr_add_root').value
            ? `Subcarpeta prevista: ${folder}` : 'Sonarr calcula la subcarpeta según su configuración.';
    }
    /* Cierre nativo restaura foco al punto de entrada visible. Un alta en curso
       se mantiene hasta que el servidor devuelva su estado. */
    function close() {
        if (busy) return;
        dialog.close();
        (trigger.hidden ? el('catalog_detail_save') : trigger)?.focus();
    }
    el('sonarr_add_root').addEventListener('change', showFolder);
    trigger.addEventListener('click',
        /*
         * Apertura consulta opciones una vez, sin escribir Sonarr ni cargar rutas de la app.
         * Errores quedan en el diálogo y no habilitan Confirmar. Entradas: ninguna; usa su
         * cierre léxico. Depende de showModal, el, request, choices. Puede enviar HTTP mediante
         * el transporte local;
         */
        async () => {
        if (busy) return;
        const name = el('catalog_detail_title') || el('hero_title_es');
        el('sonarr_add_title').textContent = name?.textContent
            ? `Añadir ${name.textContent.trim()} a Sonarr` : 'Añadir serie a Sonarr';
        const cover = el('catalog_detail_poster') || el('hero_poster');
        if (cover?.src) el('sonarr_add_poster').src = cover.src;
        el('sonarr_add_overview').textContent = (el('catalog_detail_overview') || el('hero_synopsis'))?.textContent || '';
        el('sonarr_add_search').checked = false;
        el('sonarr_add_cutoff').checked = false;
        dialog.showModal(); ready = false; busy = true;
        el('sonarr_add_submit').disabled = true;
        el('sonarr_add_status').textContent = 'Leyendo carpetas y perfiles de Sonarr…';
        try {
            const data = await window.KitsunarrUI.request('/api/ui/catalog/sonarr/add-options');
            choices('sonarr_add_root', data.roots, 'path'); choices('sonarr_add_profile', data.profiles, 'name'); choices('sonarr_add_language', data.languages, 'name');
            choices('sonarr_add_tags', data.tags, 'label', false);
            el('sonarr_add_tags_row').hidden = !data.tags.length;
            const monitor = el('sonarr_add_monitor');
            for (const option of monitor.options) {
                option.hidden = !data.monitoring.includes(option.value);
                option.disabled = option.hidden;
            }
            monitor.value = data.default_monitor;
            showFolder();
            languages = data.languages.length > 0;
            el('sonarr_add_language_row').hidden = !languages; el('sonarr_add_language').required = languages;
            ready = data.roots.length > 0 && data.profiles.length > 0;
            el('sonarr_add_status').textContent = ready ? 'Revisa las opciones y confirma el alta.' : 'Configura primero una carpeta raíz y un perfil de calidad en Sonarr.';
            el('sonarr_add_submit').disabled = !ready;
        } catch (error) { el('sonarr_add_status').textContent = error.message; }
        finally { busy = false; }
    });
    el('sonarr_add_form').addEventListener('submit',
        /*
         * Submit validado, selección capturada antes del await y botón bloqueado. Refresca
         * estantería o ficha maestra al confirmar el alta. No reintenta POST; ante error ambiguo
         * exige comprobar biblioteca remota. Entradas: event. Depende de preventDefault,
         * reportValidity, el, request, stringify, loadSeriesShelf. Puede enviar HTTP mediante el
         * transporte local;
         */
        async event => {
        event.preventDefault(); if (busy || !ready || !event.target.reportValidity()) return;
        busy = true; el('sonarr_add_submit').disabled = true;
        const body = {root_folder_id: Number(el('sonarr_add_root').value), quality_profile_id: Number(el('sonarr_add_profile').value),
            language_profile_id: languages ? Number(el('sonarr_add_language').value) : null, monitor: el('sonarr_add_monitor').value,
            series_type: el('sonarr_add_type').value, season_folder: el('sonarr_add_folders').checked,
            search_missing: el('sonarr_add_search').checked, search_cutoff: el('sonarr_add_cutoff').checked,
            tags: Array.from(el('sonarr_add_tags').selectedOptions,
                // Solo IDs de etiquetas que devolvió Sonarr y eligió el usuario.
                option => Number(option.value)), confirmed: true};
        try {
            const id = Number(el('current_tvdb_id').value);
            const result = await window.KitsunarrUI.request(`/api/ui/catalog/sonarr/series/${id}/add`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
            el('sonarr_add_status').textContent = (result.already_exists ? 'La serie ya está en Sonarr; no se han cambiado sus opciones.' : 'Serie añadida a Sonarr.') + (result.catalog_refreshed ? '' : ' La copia local está pendiente de actualizar.');
            ready = false;
            if (typeof loadSeriesShelf === 'function') await loadSeriesShelf();
            else if (window.KitsunarrCatalogDetail) await window.KitsunarrCatalogDetail.reload();
        } catch (error) { el('sonarr_add_status').textContent = error.message + ' Comprueba Sonarr antes de repetir: el alta podría haberse completado.'; }
        finally { busy = false; el('sonarr_add_submit').disabled = !ready; }
    });
    /* Cancelar/Escape no interrumpe escritura en curso ni pierde su confirmación. */
    el('sonarr_add_close').addEventListener('click', close);
    dialog.addEventListener('cancel',
        /*
         * Recibe cancel del diálogo nativo: previene su cierre automático y delega
         * en close, que respeta un alta en curso. No añade otra serie ni cancela la
         * escritura remota; mantiene confirmación y estado del formulario.
         */
        event => { event.preventDefault(); close(); });
})();
