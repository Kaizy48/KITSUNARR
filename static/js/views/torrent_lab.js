/*
 * BLOQUE LABORATORIO DE TORRENTS
 */

let kitsunarrTorrents = [];
let qbittorrentTorrents = [];

/*
 * Carga en paralelo las fichas locales de Kitsunarr y los torrents visibles en qBittorrent.
 */
async function loadData() {
    await Promise.all([fetchKitsunarrOrphans(), fetchQbittorrentList()]);
}

/*
 * Obtiene fichas de Kitsunarr sin info hash para poder vincularlas manualmente.
 */
async function fetchKitsunarrOrphans() {
    try {
        const res = await fetch('/api/ui/cache');
        const data = await res.json();
        kitsunarrTorrents = data.torrents.filter(
            /*
             * Selecciona los elementos que cumplen !t.info_hash en fetchKitsunarrOrphans; devuelve
             * el predicado sin sustituir la colección de origen.
             */
            t => !t.info_hash);
        renderKitDropdown(kitsunarrTorrents);
    } catch (e) {
        showToast("Error cargando fichas de Kitsunarr", false);
    }
}

/*
 * Obtiene la lista de torrents de qBittorrent para emparejamiento manual.
 */
async function fetchQbittorrentList() {
    try {
        const res = await fetch('/api/ui/qbittorrent/list');
        const data = await res.json();
        if (data.success) {
            qbittorrentTorrents = data.torrents;
            renderQbDropdown(qbittorrentTorrents);
        } else {
            showToast(data.error, false);
        }
    } catch (e) {
        showToast("Error conectando con qBittorrent", false);
    }
}

/*
 * BLOQUE DESPLEGABLES DE EMPAREJAMIENTO
 */

/*
 * Renderiza fichas locales pendientes de vincular. Recibe una colección, no
 * devuelve datos y reemplaza hasta cincuenta opciones del desplegable; título y
 * GUID se escriben como texto, conserva cada DTO en clausura y delega la
 * selección en selectKitTorrent. No hace red y los errores DOM se propagan.
 */
function renderKitDropdown(items) {
    const list = document.getElementById('kit_dropdown_list');
    if (!list) return;
    list.replaceChildren();
    for (const t of items.slice(0, 50)) {
        const div = document.createElement('div');
        div.className = "p-3 border-b border-gray-800 hover:bg-gray-800 cursor-pointer text-sm text-gray-300 flex justify-between items-center transition w-full";

        const title = document.createElement('span');
        title.className = 'truncate flex-1 min-w-0 pr-4';
        title.textContent = String(t.enriched_title || t.original_title || 'Torrent sin título');
        const guid = document.createElement('span');
        guid.className = 'text-[10px] text-gray-500 font-mono';
        guid.textContent = String(t.guid ?? 'GUID desconocido');
        div.append(title, guid);

        /*
         * Selecciona la ficha Kitsunarr asociada al pulsar esta opción. No recibe
         * ni devuelve datos; delega el cambio de formulario en selectKitTorrent,
         * conserva el DTO en clausura y no interpreta HTML ni captura errores.
         */
        div.addEventListener('click', function handleKitTorrentClick() {
            selectKitTorrent(t);
        });
        list.appendChild(div);
    }
}

/*
 * Renderiza torrents encontrados en qBittorrent. Recibe una colección, no
 * devuelve datos y reemplaza hasta cincuenta opciones; nombre e info hash se
 * escriben con textContent y cada opción delega su DTO en selectQbTorrent. No
 * hace red y los errores DOM se propagan.
 */
function renderQbDropdown(items) {
    const list = document.getElementById('qb_dropdown_list');
    if (!list) return;
    list.replaceChildren();
    for (const t of items.slice(0, 50)) {
        const div = document.createElement('div');
        div.className = "p-3 border-b border-gray-800 hover:bg-gray-800 cursor-pointer text-sm text-gray-300 flex flex-col transition w-full";

        const name = document.createElement('span');
        name.className = 'truncate font-bold';
        name.textContent = String(t.name || 'Torrent sin nombre');
        const infoHash = document.createElement('span');
        infoHash.className = 'text-[10px] text-blue-500 font-mono truncate';
        infoHash.textContent = String(t.info_hash ?? 'Hash desconocido');
        div.append(name, infoHash);

        /*
         * Selecciona el torrent qBittorrent asociado al pulsar esta opción. No
         * recibe ni devuelve datos; delega en selectQbTorrent, conserva el DTO en
         * clausura y no construye código/HTML ni captura errores.
         */
        div.addEventListener('click', function handleQbTorrentClick() {
            selectQbTorrent(t);
        });
        list.appendChild(div);
    }
}

/*
 * Filtra el desplegable de fichas de Kitsunarr por título o GUID.
 */
function filterKitDropdown() {
    const q = document.getElementById('kit_search_input').value.toLowerCase();
    const filtered = kitsunarrTorrents.filter(
        /*
         * Selecciona los elementos que cumplen (t.enriched_title &&
         * t.enriched_title.toLowerCase().includes(q)) || (t.guid && t.guid.includes(q)) en
         * filterKitDropdown; devuelve el predicado sin sustituir la colección de origen.
         */
        t =>
        (t.enriched_title && t.enriched_title.toLowerCase().includes(q)) || 
        (t.guid && t.guid.includes(q))
    );
    renderKitDropdown(filtered);
}

/*
 * Filtra el desplegable de qBittorrent por nombre o info hash.
 */
function filterQbDropdown() {
    const q = document.getElementById('qb_search_input').value.toLowerCase();
    const filtered = qbittorrentTorrents.filter(
        /*
         * Selecciona los elementos que cumplen (t.name && t.name.toLowerCase().includes(q)) ||
         * (t.info_hash && t.info_hash.toLowerCase().includes(q)) en filterQbDropdown; devuelve
         * el predicado sin sustituir la colección de origen.
         */
        t =>
        (t.name && t.name.toLowerCase().includes(q)) || 
        (t.info_hash && t.info_hash.toLowerCase().includes(q))
    );
    renderQbDropdown(filtered);
}

/*
 * Selecciona una ficha local para emparejar. Recibe el DTO, no devuelve valor y
 * rellena formulario/previsualización; datos ausentes muestran placeholders y
 * no persiste nada. Depende de buildTorrentPosterUrl y JSON.stringify para usar
 * artwork local/proxificado sin que comillas alteren el token CSS url().
 */
function selectKitTorrent(t) {
    document.getElementById('kit_search_input').value = t.enriched_title;
    document.getElementById('kit_selected_guid').value = t.guid;
    document.getElementById('kit_guid_display').innerText = t.guid;
    document.getElementById('kit_title_display').innerText = t.enriched_title;
    document.getElementById('kit_fansub_display').innerText = t.fansub_name || 'Desconocido';
    const poster = document.getElementById('kit_poster');
    poster.style.backgroundImage = `url(${JSON.stringify(buildTorrentPosterUrl(t))})`;
    poster.innerHTML = '';
}

/*
 * Selecciona un torrent de qBittorrent para el emparejamiento.
 */
function selectQbTorrent(t) {
    document.getElementById('qb_search_input').value = t.name;
    document.getElementById('qb_selected_hash').value = t.info_hash;
    document.getElementById('qb_hash_display').innerText = t.info_hash;
    document.getElementById('qb_name_display').innerText = t.name;
    document.getElementById('qb_size_display').innerText = formatBytes(t.size);
    document.getElementById('qb_progress_display').innerText = (t.progress * 100).toFixed(1) + '%';
}

/*
 * BLOQUE EMPAREJAMIENTO MANUAL
 */

/*
 * Envía el vínculo entre ficha Kitsunarr e info hash de qBittorrent.
 */
async function pairTorrents() {
    const guid = document.getElementById('kit_selected_guid').value;
    const hash = document.getElementById('qb_selected_hash').value;
    if (!guid || !hash) return showToast("Selecciona una ficha y un torrent", false);
    const btn = document.getElementById('btn_pair_torrents');
    const originalText = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin mr-2"></i> Emparejando...';
    try {
        const res = await fetch('/api/ui/torrent/pair', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({ guid: guid, info_hash: hash })
        });
        const data = await res.json();
        if (data.success) {
            showToast("¡Emparejamiento exitoso!");
            setTimeout(
                /*
                 * Ejecuta location.reload() al activarse setTimeout en pairTorrents; usa el estado
                 * capturado y la cancelación queda en el controlador dueño del temporizador. Entradas:
                 * ninguna; usa su cierre léxico. Depende de reload.
                 */
                () => location.reload(), 1500);
        } else {
            showToast(data.error, false);
            btn.disabled = false;
            btn.innerHTML = originalText;
        }
    } catch (e) {
        showToast("Error de red", false);
        btn.disabled = false;
        btn.innerHTML = originalText;
    }
}

/*
 * Muestra el desplegable de fichas Kitsunarr.
 */
function showKitDropdown() { document.getElementById('kit_dropdown_list').classList.remove('hidden'); }

/*
 * Oculta el desplegable de fichas Kitsunarr tras permitir selección.
 */
function hideKitDropdownDelayed() { setTimeout(
    /*
     * Ejecuta { const l = document.getElementById('kit_dropdown_list'); if(l)
     * l.classList.add('hidden'); } al activarse setTimeout en hideKitDropdownDelayed; usa el
     * estado capturado y la cancelación queda en el controlador dueño del temporizador.
     * Entradas: ninguna; usa su cierre léxico. Depende de getElementById, add.
     */
    () => { const l = document.getElementById('kit_dropdown_list'); if(l) l.classList.add('hidden'); }, 200); }

/*
 * Muestra el desplegable de torrents qBittorrent.
 */
function showQbDropdown() { document.getElementById('qb_dropdown_list').classList.remove('hidden'); }

/*
 * Oculta el desplegable de torrents qBittorrent tras permitir selección.
 */
function hideQbDropdownDelayed() { setTimeout(
    /*
     * Ejecuta { const l = document.getElementById('qb_dropdown_list'); if(l)
     * l.classList.add('hidden'); } al activarse setTimeout en hideQbDropdownDelayed; usa el
     * estado capturado y la cancelación queda en el controlador dueño del temporizador.
     * Entradas: ninguna; usa su cierre léxico. Depende de getElementById, add.
     */
    () => { const l = document.getElementById('qb_dropdown_list'); if(l) l.classList.add('hidden'); }, 200); }

document.addEventListener("DOMContentLoaded",
    /*
     * Inicializa el laboratorio de torrents cuando la vista está cargada. Entradas: ninguna;
     * usa su cierre léxico. Depende de loadData.
     */
    () => {
    loadData();
});
