/* Últimas subidas del tracker: las guardadas, sin red, y páginas anteriores a petición. */
(() => {
    'use strict';
    const grid = document.getElementById('recent-grid');
    const feeds = document.getElementById('recent_feeds');
    const more = document.getElementById('recent_more');
    const help = document.getElementById('recent_more_help');
    const shown = new Set();
    let page = 0;

    /*
     * Añade a la cuadrícula las fichas que aún no están. Recibe DTOs de la API. Depende de
     * createTorrentCard y refreshPosterLayouts. La usan load y loadOlder.
     */
    function append(torrents) {
        for (const torrent of torrents) {
            if (shown.has(torrent.guid)) continue;
            shown.add(torrent.guid);
            grid.appendChild(createTorrentCard(torrent));
        }
        refreshPosterLayouts();
    }

    /*
     * Muestra u oculta el botón de páginas anteriores con su explicación.
     */
    function offerMore(visible) {
        more.hidden = help.hidden = !visible;
    }

    /*
     * Muestra el estado de la consulta de cada indexador, o cómo activar uno. Solo texto.
     * Depende de KitsunarrUI.feedText. La usa load.
     */
    function renderFeeds(rows) {
        feeds.replaceChildren();
        for (const feed of rows) {
            const line = document.createElement('p');
            const name = document.createElement('strong');
            name.className = 'text-white';
            name.textContent = feed.name;
            line.append(name, ` · ${window.KitsunarrUI.feedText(feed)}`);
            if (feed.error) line.classList.add('text-yellow-500');
            feeds.appendChild(line);
        }
        if (!rows.length) feeds.textContent = 'No hay indexadores activos. Añade o activa uno en Indexadores.';
    }

    /*
     * Pide las últimas subidas guardadas y las pinta. No consulta el tracker. Un fallo se
     * muestra en el propio recuadro de estado.
     */
    async function load() {
        try {
            const response = await fetch('/api/ui/recent', {cache: 'no-store'});
            const data = await response.json();
            if (!response.ok || !data.success) throw new Error();
            renderFeeds(data.feeds);
            append(data.torrents);
            offerMore(data.torrents.length > 0);
            if (data.feeds.length && !data.torrents.length) {
                grid.innerHTML = '<p class="col-span-full p-8 text-center text-gray-500">Todavía no hay subidas guardadas. Aparecerán tras la primera consulta.</p>';
            }
        } catch (_) {
            feeds.textContent = 'No se pudieron cargar las últimas subidas. Recarga la página.';
        }
    }

    /*
     * Pide al servidor la página anterior siguiente del listado: una petición al tracker
     * por pulsación. Con error conserva la página para poder reintentar.
     */
    async function loadOlder() {
        const label = more.textContent;
        more.disabled = true;
        more.textContent = 'Consultando el tracker…';
        try {
            const response = await fetch(`/api/ui/recent/page/${page + 1}`, {cache: 'no-store'});
            const data = await response.json();
            if (!response.ok || !data.success) throw new Error(data.error);
            page += 1;
            append(data.torrents);
            offerMore(data.more);
        } catch (error) {
            showToast(error.message || 'No se pudo leer el tracker.', false);
        } finally {
            more.disabled = false;
            more.textContent = label;
        }
    }

    more.addEventListener('click', loadOlder);
    load();
})();
