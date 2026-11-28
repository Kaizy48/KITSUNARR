/* Selección y confirmación de series compartidas por las bibliotecas. */
(() => {
    'use strict';

    // Crea el selector sobre el póster sin introducirlo en su enlace. ID y
    // etiqueta nunca se interpretan como HTML. No registra eventos ni borra.
    function checkbox(tvdbId, name) {
        const id = Number(tvdbId);
        if (!Number.isSafeInteger(id) || id < 1 || id > 2147483647) return null;
        const input = document.createElement('input');
        input.type = 'checkbox';
        input.value = String(id);
        input.className = 'series-delete-checkbox absolute top-2 right-2 z-30 w-4 h-4 accent-yellow-500 rounded focus:ring-2 focus:ring-yellow-500 cursor-pointer shadow-md';
        input.setAttribute('aria-label', `Seleccionar serie ${name}`);
        return input;
    }

    // Prepara una selección validada por el servidor y muestra todos los
    // recuentos reales. Solo después de confirmar envía una escritura. Devuelve
    // el acuse de la transacción o null al cancelar; propaga errores tipados UI.
    async function confirmDeletion(tvdbIds) {
        const params = {tvdb_ids: tvdbIds};
        const options = {method: 'POST', headers: {'Content-Type': 'application/json'}};
        const api = '/api/ui/catalog/sonarr/series/delete';
        const impact = await window.KitsunarrUI.request(api + '-preview', {...options, body: JSON.stringify(params)});
        const lines = impact.series.map(
            // Una línea por serie, con su recuento directo. appConfirm usa
            // texto seguro y conserva los saltos de línea.
            entry => `• ${entry.title} · ${entry.torrents} ficha${entry.torrents === 1 ? '' : 's'} torrent`);
        if (!await appConfirm(`Se eliminarán de KITSUNARR estas series y todas sus fichas vinculadas.\n\n${lines.join('\n')}`, 'Eliminar series y fichas')) return null;
        return window.KitsunarrUI.request(api, {...options, body: JSON.stringify({...params, revision: impact.revision})});
    }

    // Enlaza el botón común al conjunto de pósteres de la vista. Selección
    // acotada a tarjetas visibles; bloquear evita dobles envíos. Tras el commit
    // recarga con el callback del caller y mantiene selección si falla/cancela.
    function attach(grid, button, reload) {
        if (!grid || !button) return;
        let busy = false;

        // Comprueba solo la cuadrícula actual y combina selección con el
        // estado de petición. No cambia la selección independiente de GUIDs.
        function update() {
            button.disabled = busy || !grid.querySelector('.series-delete-checkbox:checked');
            button.classList.toggle('opacity-50', button.disabled);
            button.classList.toggle('cursor-not-allowed', button.disabled);
        }

        grid.addEventListener('change', update);
        button.addEventListener('click',
            // Captura la selección antes de abrir el modal. Invoca reload
            // exclusivamente tras un commit y siempre restaura el botón.
            async () => {
                if (busy) return;
                const selected = Array.from(grid.querySelectorAll('.series-delete-checkbox:checked'),
                    // Convierte únicamente los IDs que generó checkbox.
                    node => Number(node.value));
                if (!selected.length) return;
                if (selected.length > 48) {
                    showToast('Selecciona como máximo 48 series por operación.', false);
                    return;
                }
                busy = true;
                update();
                try {
                    const result = await confirmDeletion(selected);
                    if (result) {
                        showToast(`Series eliminadas: ${result.series} · Fichas: ${result.torrents}`);
                        await reload();
                    }
                } catch (error) {
                    showToast(error.message, false);
                } finally {
                    busy = false;
                    update();
                }
            });
        return update;
    }

    window.KitsunarrSeriesDelete = {checkbox, attach, confirmDeletion};
})();
