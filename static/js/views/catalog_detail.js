/* TVDB en /library/ID: arte, información estructurada y episodios a la derecha.
   Presentación local independiente de las fichas torrent, sin cambiar sus datos. */
(() => {
    'use strict';
    const root = document.getElementById('catalog_detail_page');
    if (!root) return;
    const currentId = Number(root.dataset.tvdbId), ui = window.KitsunarrUI, pageSize = 25;
    const preview = root.dataset.mode === 'preview';
    const remove = !preview && window.KitsunarrSeriesDelete && document.getElementById('btn_delete_series');
    let previewSeries = null;
    let generation = 0, busy = false, overview = '', overviewExpanded = false, rendered = false;
    const groups = new Map();
    /* Accede a IDs constantes de la plantilla; sin selectores ni datos remotos. */
    function el(id) { return document.getElementById('catalog_detail_' + id); }
    /* Crea nodo con texto seguro, sin interpretar HTML ni realizar solicitudes. */
    function node(tag, text, className = '') {
        const item = document.createElement(tag); item.textContent = text; item.className = className; return item;
    }
    /* Traduce estado Sonarr a etiqueta y color; ausencia conserva incertidumbre.
       Función pura usada por la cabecera, sin modificar la identidad guardada. */
    function state(value) {
        const key = String(value || '').toLowerCase();
        if (['continuing', 'airing', 'inproduction'].includes(key)) return ['continuing', 'En emisión'];
        if (['ended', 'canceled', 'cancelled', 'deleted'].includes(key)) return ['ended', key === 'ended' ? 'Finalizada' : 'Cancelada'];
        return ['unknown', {upcoming: 'Próximamente', planned: 'Planificada', onhiatus: 'En pausa'}[key] || 'Sin confirmar'];
    }
    /* Etiqueta oficial de temporada: cero es especiales, nunca valor por defecto.
       Solo texto local; mantiene temporadas por año sin renumerarlas. */
    function seasonLabel(number) { return number === 0 ? 'Especiales · S00' : `Temporada ${number}`; }
    /* Filas de datos/estadísticas con etiquetas y valores separados, seguros.
       Reemplaza un único dl, sin interpretar HTML ni modificar el DTO local. */
    function fields(target, pairs) {
        target.replaceChildren();
        for (const [name, value] of pairs) {
            const item = document.createElement('div'); item.append(node('dt', name), node('dd', value)); target.appendChild(item);
        }
    }
    /* Fecha de estreno sin hora ni desplazamientos de zona; una fecha ausente
       o inválida conserva desconocido. Solo formato visual, sin tocar catálogo. */
    function dateOnly(value) {
        if (!value) return 'Sin confirmar';
        const date = new Date(`${value}T00:00:00Z`);
        return Number.isNaN(date.getTime()) ? String(value) : new Intl.DateTimeFormat('es-ES', {day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC'}).format(date);
    }
    /* Limita la lectura inicial de sinopsis largas a 1000 caracteres; expansión
       local accesible conserva todo el texto, sin consultas ni HTML remoto. */
    function renderOverview() {
        const shortened = overview.length > 1000 && !overviewExpanded;
        el('overview').textContent = shortened ? `${overview.slice(0, 1000).trimEnd()}…` : overview;
        const button = el('overview_toggle'); button.hidden = overview.length <= 1000;
        button.textContent = overviewExpanded ? 'Ver menos' : 'Leer sinopsis completa';
        button.setAttribute('aria-expanded', String(overviewExpanded));
    }
    /* Fila compacta: código, título/fecha y numeración alternativa solo cuando
       añade información distinta a la ya visible. Conserva ceros y omite
       sinopsis de episodio solo en UI; nunca modifica esos datos en DB. */
    function episodeRow(episode) {
        const row = document.createElement('tr'); row.className = 'catalog-episode';
        const code = node('th', `S${String(episode.season_number).padStart(2, '0')}E${String(episode.episode_number).padStart(2, '0')}`);
        code.scope = 'row';
        const title = node('td', '', 'catalog-episode-title');
        title.appendChild(node('span', episode.title || 'Sin título'));
        const numbers = [];
        if (episode.absolute_number != null && episode.absolute_number !== episode.episode_number) numbers.push(`Absoluto ${episode.absolute_number}`);
        if (episode.scene_season_number != null && episode.scene_episode_number != null
            && (episode.scene_season_number !== episode.season_number || episode.scene_episode_number !== episode.episode_number)) numbers.push(`Escena S${String(episode.scene_season_number).padStart(2, '0')}E${String(episode.scene_episode_number).padStart(2, '0')}`);
        if (episode.scene_absolute_number != null && episode.scene_absolute_number !== (episode.absolute_number ?? episode.episode_number)) numbers.push(`Absoluto escena ${episode.scene_absolute_number}`);
        if (numbers.length) title.appendChild(node('small', numbers.join(' · '), 'catalog-episode-numbers'));
        const date = node('td', '', 'catalog-episode-date');
        if (episode.air_date) { const time = node('time', episode.air_date); time.dateTime = episode.air_date; date.appendChild(time); }
        else date.textContent = '—';
        row.append(code, title, date); return row;
    }
    /* Dibuja hasta 25 episodios de una temporada abierta; navegar no hace HTTP.
       La paginación es por temporada y restaura foco al botón tras cambiar DOM.
       Entrada grupo local, sin conservar tablas de otras temporadas cerradas. */
    function renderSeason(group, focusDirection) {
        const {body, rows, number, offset} = group; body.replaceChildren();
        if (!rows.length) { body.appendChild(node('p', 'No hay episodios locales de esta temporada.', 'catalog-empty-seasons')); return; }
        const table = document.createElement('table'); table.className = 'catalog-episode-table';
        const caption = node('caption', `Episodios de ${seasonLabel(number)}`, 'sr-only');
        const head = document.createElement('thead'), header = document.createElement('tr');
        for (const label of ['Episodio', 'Título', 'Emisión']) { const cell = node('th', label); cell.scope = 'col'; header.appendChild(cell); }
        head.appendChild(header);
        const content = document.createElement('tbody');
        for (const episode of rows.slice(offset, offset + pageSize)) content.appendChild(episodeRow(episode));
        table.append(caption, head, content); body.appendChild(table);
        if (rows.length <= pageSize) return;
        const pages = document.createElement('nav'); pages.className = 'catalog-episode-pages';
        pages.setAttribute('aria-label', `Páginas de ${seasonLabel(number)}`);
        const previous = node('button', 'Anterior', 'notification-secondary'); previous.type = 'button'; previous.disabled = offset === 0;
        const next = node('button', 'Siguiente', 'notification-secondary'); next.type = 'button'; next.disabled = offset + pageSize >= rows.length;
        const status = node('span', `${offset + 1}–${Math.min(offset + pageSize, rows.length)} de ${rows.length}`); status.setAttribute('aria-live', 'polite');
        previous.addEventListener('click',
            /*
             * Paginación local anterior; no sale de rango ni consulta al catálogo. Entradas:
             * ninguna; usa su cierre léxico. Depende de max, renderSeason.
             */
            () => { if (!previous.disabled) { group.offset = Math.max(0, group.offset - pageSize); renderSeason(group, 'previous'); } });
        next.addEventListener('click',
            /*
             * Paginación local siguiente; ninguna solicitud por episodio/temporada. Entradas:
             * ninguna; usa su cierre léxico. Depende de renderSeason.
             */
            () => { if (!next.disabled) { group.offset += pageSize; renderSeason(group, 'next'); } });
        pages.append(previous, status, next); body.appendChild(pages);
        if (focusDirection) (focusDirection === 'next' && !next.disabled || previous.disabled ? next : previous).focus();
    }
    /* Abre un único desplegable y libera nodos de los demás, también en motores
       sin soporte details[name]. Los datos locales siguen disponibles; cerrar
       no hace red y abrir siempre representa como máximo25filas de episodios. */
    function toggleSeason(group) {
        if (groups.get(group.number) !== group) return;
        if (!group.detail.open) { group.body.replaceChildren(); return; }
        for (const other of groups.values()) {
            if (other !== group) { other.detail.open = false; other.body.replaceChildren(); }
        }
        renderSeason(group);
    }
    /* Reagrupa DTO validado en hasta 1k temporadas/20k episodios. Preserva temporada
       abierta y página al refrescar; por defecto abre la primera regular, luego
       especiales. Genera solo resúmenes y una tabla, sin pósters de temporadas. */
    function renderSeasons(episodes, seasonRows) {
        const previous = [...groups.values()].find(
            /*
             * Localiza el primer elemento que cumple group.detail.open en renderSeasons; el callback
             * devuelve su coincidencia, sin cambiar el orden.
             */
            group => group.detail.open);
        const selectedNumber = previous?.number, selectedOffset = previous?.offset || 0;
        groups.clear(); const target = el('seasons'); target.replaceChildren();
        const rowsBySeason = new Map(seasonRows.map(
            /*
             * Proyecta cada entrada como [row.season_number, []] en renderSeasons; devuelve el valor
             * que formará la nueva colección.
             */
            row => [row.season_number, []]));
        for (const episode of episodes) {
            if (!rowsBySeason.has(episode.season_number)) rowsBySeason.set(episode.season_number, []);
            rowsBySeason.get(episode.season_number).push(episode);
        }
        const numbers = [...rowsBySeason.keys()].sort(
            /*
             * Compara dos elementos mediante a - b en renderSeasons; devuelve el signo de orden que
             * consume sort, no una colección nueva.
             */
            (a, b) => a - b);
        for (const number of numbers) {
            const rows = rowsBySeason.get(number), detail = document.createElement('details'); detail.className = 'catalog-season'; detail.name = 'catalog-seasons';
            const summary = document.createElement('summary'); summary.className = 'catalog-season-summary';
            summary.append(node('span', seasonLabel(number)), node('span', `${rows.length} episodio${rows.length === 1 ? '' : 's'}`, 'catalog-season-count'));
            const body = document.createElement('div'); body.className = 'catalog-season-body';
            const group = {number, rows, detail, body, offset: 0}; groups.set(number, group);
            detail.addEventListener('toggle',
                /*
                 * Apertura por ratón/teclado utiliza datos locales y libera otras tablas. Entradas:
                 * ninguna; usa su cierre léxico. Depende de toggleSeason.
                 */
                () => toggleSeason(group));
            detail.append(summary, body); target.appendChild(detail);
        }
        const selected = groups.get(selectedNumber) || groups.get(numbers.find(
            /*
             * Localiza el primer elemento que cumple number > 0 en renderSeasons; el callback
             * devuelve su coincidencia, sin cambiar el orden.
             */
            number => number > 0)) || groups.get(numbers[0]);
        if (selected) {
            selected.offset = Math.min(selectedOffset, Math.max(0, Math.floor((selected.rows.length - 1) / pageSize) * pageSize));
            selected.detail.open = true; toggleSeason(selected);
        } else target.textContent = 'No hay temporadas disponibles.';
        const regular = numbers.filter(
            /*
             * Selecciona los elementos que cumplen number > 0 en renderSeasons; devuelve el
             * predicado sin sustituir la colección de origen.
             */
            number => number > 0).length;
        el('episode_count').textContent = `${regular} temporada${regular === 1 ? '' : 's'}${groups.has(0) ? ' + especiales' : ''} · ${episodes.length} episodio${episodes.length === 1 ? '' : 's'}`;
        return regular;
    }
    /* Proyecta arte único a la izquierda, sinopsis/datos centrales y temporadas
       derechas. Agrupa métricas/IDs/procedencia sin volcar JSON o texto técnico.
       Solo arte proxificado y nodos seguros. La vista previa no señala vínculos
       inexistentes; conserva temporada/página y los datos de origen. */
    function render(row) {
        if (!row || typeof row !== 'object') throw new Error('No se pudo leer la ficha maestra.');
        const episodes = (Array.isArray(row.episodes) ? row.episodes : []).slice(0, 20000)
            .filter(
                /*
                 * Selecciona los elementos que cumplen item && Number.isInteger(item.season_number) &&
                 * item.season_number >= 0 && Number.isInteger(item.episode_number) &&
                 * item.episode_number >= 0 en render; devuelve el predicado sin sustituir la colección
                 * de origen.
                 */
                item => item && Number.isInteger(item.season_number) && item.season_number >= 0 && Number.isInteger(item.episode_number) && item.episode_number >= 0)
            .sort(
                /*
                 * Compara dos elementos mediante a.season_number - b.season_number || a.episode_number -
                 * b.episode_number en render; devuelve el signo de orden que consume sort, no una
                 * colección nueva.
                 */
                (a, b) => a.season_number - b.season_number || a.episode_number - b.episode_number);
        const seasons = (Array.isArray(row.seasons) ? row.seasons : []).slice(0, 1000)
            .filter(
                /*
                 * Selecciona los elementos que cumplen item && Number.isInteger(item.season_number) &&
                 * item.season_number >= 0 en render; devuelve el predicado sin sustituir la colección de
                 * origen.
                 */
                item => item && Number.isInteger(item.season_number) && item.season_number >= 0);
        el('title').textContent = row.title || 'Serie sin título';
        root.dataset.folder = row.folder || '';
        overview = row.overview || 'Sin sinopsis disponible.'; overviewExpanded = false; renderOverview();
        el('poster').src = `/api/ui/artwork/${preview ? 'preview' : 'series'}/${currentId}/poster`; el('poster').alt = `Póster de ${row.title || 'la serie'}`;
        const [kind, label] = state(row.status); el('state').dataset.status = kind; el('state').textContent = label;
        const aliases = el('aliases'); aliases.replaceChildren();
        for (const alias of (Array.isArray(row.aliases) ? row.aliases : []).slice(0, 200)) aliases.appendChild(node('span', alias));
        aliases.hidden = !aliases.children.length;
        el('aliases_panel').hidden = !aliases.children.length;
        el('alias_count').textContent = String(aliases.children.length);
        const regular = renderSeasons(episodes, seasons);
        const count = Number.isSafeInteger(row.linked_torrents_count) && row.linked_torrents_count >= 0 ? row.linked_torrents_count : null;
        el('linked_count').textContent = count ?? '—';
        el('linked').textContent = count === 1 ? 'Ficha torrent vinculada' : 'Fichas torrent vinculadas';
        const available = row.in_sonarr_library !== false;
        fields(el('metrics'), [['Temporadas', regular], ['Episodios', available ? episodes.length : 'Sin datos'], ['Especiales', available ? episodes.filter(
            /*
             * Selecciona los elementos que cumplen item.season_number === 0 en render; devuelve el
             * predicado sin sustituir la colección de origen.
             */
            item => item.season_number === 0).length : 'Sin datos']]);
        if (!available) el('episode_count').textContent = 'Episodios no disponibles';
        const languages = {es: 'Español', en: 'Inglés', ja: 'Japonés'};
        const data = [['Estreno', dateOnly(row.first_aired)], ['ID TheTVDB', currentId],
            ['Biblioteca Sonarr', row.in_sonarr_library === true ? 'Añadida' : row.in_sonarr_library === false ? 'Sin añadir' : 'Sin verificar']];
        if (row.overview_language) data.push(['Idioma sinopsis', languages[row.overview_language] || row.overview_language]);
        if (row.tmdb_id) data.push(['ID TMDB', row.tmdb_id]);
        if (row.imdb_id) data.push(['ID IMDb', row.imdb_id]);
        fields(el('facts'), data);
        fields(el('sync'), [['Origen', {sonarr_library: 'Biblioteca de Sonarr', sonarr_lookup: 'Búsqueda de Sonarr'}[row.origin] || 'Copia importada'],
            ['Identidad verificada', ui.date(row.identity_verified_at)], ['Metadatos', ui.date(row.metadata_synced_at)], ['Episodios', ui.date(row.episodes_synced_at)]]);
        el('status').textContent = preview && available ? 'Datos consultados en Sonarr.'
            : row.origin === 'sonarr_library' ? `Actualizado: ${ui.date(row.episodes_synced_at)}`
            : row.origin === 'sonarr_lookup' ? 'Añade la serie a Sonarr para obtener sus episodios.' : 'Copia importada; pendiente de verificar con Sonarr.';
        document.getElementById('sonarr_add_open').hidden = preview || row.in_sonarr_library === true || row.origin === 'sonarr_library';
        el('status').dataset.state = row.origin === 'sonarr_library' ? 'ready' : 'warning';
        if (remove) {
            remove.disabled = false;
            remove.classList.remove('opacity-50', 'cursor-not-allowed');
        }
        rendered = true;
    }
    /* Consulta bajo TTL o force explícito conservando copia ante error. El token
       descarta respuestas de una carga previa o navegación. No añade series ni
       cancela trabajos compartidos del servidor; KitsunarrUI posee el transporte. */
    async function refresh(force, token = generation) {
        busy = true; el('refresh').disabled = true;
        try {
            const data = await ui.request(`/api/ui/catalog/sonarr/series/${currentId}/refresh?episodes=true&force=${force}`, {method: 'POST'});
            if (generation === token) render(data.series);
        } catch (error) {
            if (generation === token) {
                const message = error.message || 'No se pudo actualizar desde Sonarr.';
                el('status').textContent = /copia local/i.test(message) ? message : `${message} Se conserva la copia local.`;
                el('status').dataset.state = 'warning';
            }
        } finally { if (generation === token) { busy = false; el('refresh').disabled = false; } }
    }
    /* Lee copia local y TTL en biblioteca, o consulta al vuelo en modo preview.
       Solo acepta el ID de esta página. Descarta respuestas de otra navegación
       y actualiza las acciones según exista una ficha guardada. */
    async function reload() {
        if (busy) return;
        if (!Number.isSafeInteger(currentId) || currentId <= 0 || currentId > 2147483647) { el('status').textContent = 'El ID TVDB no es válido.'; return; }
        const token = ++generation; busy = true; el('refresh').disabled = true;
        el('torrents').href = `/cache/series/${currentId}`;
        try {
            const url = preview ? `/api/ui/catalog/sonarr/preview/${currentId}`
                : `/api/ui/catalog/sonarr/series/${currentId}?episodes=true`;
            const data = await ui.request(url);
            if (generation !== token) return;
            render(data.series);
            if (preview) {
                previewSeries = data.series;
                el('save').hidden = data.saved === true;
                el('save').disabled = false;
                el('saved').hidden = data.saved !== true;
            } else await refresh(false, token);
        } catch (error) {
            if (generation === token) {
                el('status').textContent = error.message; el('status').dataset.state = 'warning';
                if (!rendered) el('title').textContent = 'Ficha no disponible';
            }
        }
        finally { if (generation === token) { busy = false; el('refresh').disabled = false; } }
    }

    /* Guarda después de una acción expresa. localOnly autoriza lookup cuando
       falta en Sonarr; en otro caso el servidor exige pertenencia. Refleja
       errores sin anunciar éxito y permite abrir el maestro guardado. */
    async function save(localOnly) {
        if (busy || !previewSeries) return;
        const token = generation;
        busy = true;
        el('save').disabled = true;
        try {
            await ui.request(`/api/ui/catalog/sonarr/series/${currentId}/save`, {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({local_only: localOnly})
            });
            if (generation !== token) return;
            el('save').hidden = true;
            el('saved').hidden = false;
            el('saved').focus();
            el('status').textContent = 'Ficha TVDB guardada. La galería muestra las series vinculadas.';
        } catch (error) {
            if (generation === token) {
                el('status').textContent = error.message;
                el('status').dataset.state = 'warning';
                el('save').disabled = false;
            }
        } finally { if (generation === token) busy = false; }
    }

    if (preview) {
        const choose = el('save_choice');
        el('save').addEventListener('click',
            // Escoge confirmación si falta en Sonarr, o guarda por GET-only.
            () => {
                if (busy || !previewSeries) return;
                if (previewSeries.in_sonarr_library === true) save(false);
                else choose.showModal();
            });
        el('save_cancel').addEventListener('click',
            // Cierra la elección sin escritura.
            () => choose.close());
        el('save_local').addEventListener('click',
            // Confirma guardado local; conserva la biblioteca remota.
            () => { choose.close(); save(true); });
        el('save_sonarr').addEventListener('click',
            // Abre el formulario de Sonarr sin guardar todavía.
            () => { choose.close(); document.getElementById('sonarr_add_open').click(); });
    }
    if (remove) remove.addEventListener('click',
        // Permite retirar una copia guardada aunque todavía no salga en la
        // galería. Usa la misma transacción y aviso que los pósteres de ambas vistas.
        async () => {
            if (busy || !rendered) return;
            busy = true;
            remove.disabled = true;
            try {
                if (await window.KitsunarrSeriesDelete.confirmDeletion([currentId])) {
                    window.location.assign('/library');
                }
            } catch (error) {
                el('status').textContent = error.message;
                el('status').dataset.state = 'warning';
            } finally {
                busy = false;
                remove.disabled = false;
            }
        });
    el('refresh').addEventListener('click',
        /*
         * Refresco explícito sin consultas simultáneas ni autoalta remota. Entradas: ninguna;
         * usa su cierre léxico. Depende de refresh.
         */
        () => { if (!busy) { if (preview) reload(); else refresh(true); } });
    el('overview_toggle').addEventListener('click',
        /*
         * Expansión exclusivamente local; no altera la sinopsis guardada. Entradas: ninguna; usa
         * su cierre léxico. Depende de renderOverview.
         */
        () => { overviewExpanded = !overviewExpanded; renderOverview(); });
    window.addEventListener('pagehide',
        /*
         * Navegación invalida respuestas; el transporte compartido aborta HTTP al salir. No se
         * borra el DOM para conservar restauración por historial. Entradas: ninguna; usa su
         * cierre léxico.
         */
        () => { generation++; busy = false; });
    window.addEventListener('pageshow',
        /*
         * Historial con bfcache renueva la copia local sin repetir escrituras remotas. Entradas:
         * event. Depende de reload.
         */
        event => { if (event.persisted) reload(); });
    window.KitsunarrCatalogDetail = {reload};
    reload();
})();
