/* Presentación canónica y búsqueda restaurada: DOM nominal, sin red real. */
const assert = require('node:assert/strict');
const fs = require('node:fs'), vm = require('node:vm');

class Element {
    /* Conserva texto/listeners sin parsear HTML remoto; no abre recursos. */
    constructor() {
        this.events = {}; this.children = []; this.value = ''; this.dataset = {};
        this.style = {}; this.textContent = ''; this.classList = {
            /*
             * Fixture add: devuelve o registra el estado simulado para verificar fixture de prueba;
             * su resultado se contrasta con las aserciones, sin servicios reales. Entradas: ninguna;
             * usa su cierre léxico.
             */
            add() {},
            /*
             * Fixture remove: devuelve o registra el estado simulado para verificar fixture de
             * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
             * ninguna; usa su cierre léxico.
             */
            remove() {}};
    }
    /* Captura un handler para disparar eventos reales del formulario. */
    addEventListener(name, handler) { this.events[name] = handler; }
    /* Construcción nominal de árbol; no ejecuta HTML. */
    append(...items) { this.children.push(...items); }
    /* Inserta nodo sin parser ni efectos externos. */
    appendChild(item) { this.children.push(item); }
    /* Descarta controles anteriores al reconstruir filtros. */
    replaceChildren() { this.children = []; }
}
const nodes = new Map(), saved = new Map(), requests = [], toasts = [];
/* Nodo estable por ID, suficiente para renderers y controles del test. */
function node(id) {
    if (!nodes.has(id)) nodes.set(id, new Element());
    return nodes.get(id);
}
const context = {console, URL, URLSearchParams, Set, Map, WeakMap,
    /* Timers inertes: no intervalos ni tareas persistentes en Node. */
    setInterval() { return 1; },
        /*
         * Fixture clearInterval: devuelve o registra el estado simulado para verificar fixture
         * de prueba; su resultado se contrasta con las aserciones, sin servicios reales.
         * Entradas: ninguna; usa su cierre léxico.
         */
        clearInterval() {},
        /*
         * Fixture setTimeout: devuelve o registra el estado simulado para verificar fixture de
         * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
         * ninguna; usa su cierre léxico.
         */
        setTimeout() { return 1; },
        /*
         * Fixture clearTimeout: devuelve o registra el estado simulado para verificar fixture de
         * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
         * ninguna; usa su cierre léxico.
         */
        clearTimeout() {},
    window: {currentSearchData: [], activeTagFilters: new Set(),
        /*
         * Fixture addEventListener: devuelve o registra el estado simulado para verificar
         * fixture de prueba; su resultado se contrasta con las aserciones, sin servicios reales.
         * Entradas: ninguna; usa su cierre léxico.
         */
        addEventListener() {}},
    document: {
        /*
         * Fixture addEventListener: devuelve o registra el estado simulado para verificar
         * fixture de prueba; su resultado se contrasta con las aserciones, sin servicios reales.
         * Entradas: ninguna; usa su cierre léxico.
         */
        addEventListener() {}, getElementById: node,
        /*
         * Fixture createElement: devuelve o registra el estado simulado para verificar fixture
         * de prueba; su resultado se contrasta con las aserciones, sin servicios reales.
         * Entradas: ninguna; usa su cierre léxico. Depende de Element.
         */
        createElement() { return new Element(); }},
    sessionStorage: {
        /* Almacenamiento nominal sin disco ni secretos. */
        getItem(key) { return saved.get(key) ?? null; },
        /* Observa si persistimos IDs o snapshots obsoletos. */
        setItem(key, value) { saved.set(key, value); },
    }};
vm.createContext(context);
for (const file of ['static/js/core/utils.js', 'static/js/core/torrent_filters.js',
        'static/js/views/tracker_torrent.js', 'static/js/views/search.js']) {
    vm.runInContext(fs.readFileSync(file, 'utf8'), context);
}

/* Ejecuta código de cliente con respuestas locales controladas; rechazos fallan
   el proceso de test. Comprueba fallback, XSS, frescura y respuestas tardías. */
async function verify() {
    const canonical = '[Oshi no Ko] <img src=x onerror=alert(1)>';
    const row = {guid: '1', metadata_source: 'sonarr', tvdb_status: 'Listo', tvdb_id: '123',
        canonical_title: canonical, display_title: canonical + ' S00',
        original_title: 'Alias japonés', ai_status: 'Manual', ai_translated_title: 'Edición personal', parsed_season: 0};
    assert.equal(context.getCleanTorrentTitle(row), canonical + ' S00');
    assert.equal(context.getBestDetailTitle(row), canonical + ' S00');
    assert.match(context.escapeHtml(context.getCleanTorrentTitle(row)), /&lt;img/);
    context.setDetailText('safe_title', context.getBestDetailTitle(row));
    assert.equal(node('safe_title').textContent, canonical + ' S00');
    assert.equal(context.getCleanTorrentTitle({...row, canonical_title: null, display_title: null}), 'Edición personal');

    const getElementById = context.document.getElementById;
    /* Monta solo el campo del título RSS y deja ausentes los demás bloques. */
    context.document.getElementById = id => id === 'detail_enriched_title' ? node(id) : null;
    const detail = {...row, publication_title: 'Anime [Subs: Español (Castellano)]',
        torznab_title: `${canonical} [Subs: SUBESPCAST]`};
    context.renderTorrentDetail(detail);
    assert.equal(node('detail_enriched_title').textContent, detail.torznab_title);
    context.renderTorrentDetail({...detail, torznab_title: null});
    assert.equal(node('detail_enriched_title').textContent, '—');
    context.document.getElementById = getElementById;

    context.window.TorrentFilters.mount([row],
        /*
         * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
         * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
         * ninguna; usa su cierre léxico.
         */
        () => {});
    node('torrent_filter_query').value = 'Oshi'; node('torrent_filter_query').events.input();
    assert.equal(context.window.TorrentFilters.matches(row), true);
    node('torrent_filter_query').value = 'Alias japonés'; node('torrent_filter_query').events.input();
    assert.equal(context.window.TorrentFilters.matches(row), true);

    /* Evita grid complejo: se comprueba estado entregado a renderers reales. */
    context.extractAndRenderSearchTags =
        /*
         * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
         * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
         * ninguna; usa su cierre léxico.
         */
        () => {};
    context.filterSearchGrid =
        /*
         * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
         * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
         * ninguna; usa su cierre léxico.
         */
        () => {};
    context.showToast =
        /*
         * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
         * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
         * message. Depende de push.
         */
        message => { toasts.push(message); };
    const previous = Array.from({length: 401},
        /*
         * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
         * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
         * _, index.
         */
        (_, index) => ({guid: String(index), canonical_title: 'OBSOLETO'}));
    previous.push({guid: 'deleted'}, {guid: '0'});
    saved.set('interactiveSearchQuery', 'Consulta');
    saved.set('interactiveSearchResults', JSON.stringify(previous));
    /* Solo endpoint de caché permitido: refleja nombre actualizado y borrados. */
    context.fetch =
        /*
         * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
         * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
         * url, options. Depende de equal, parse, push, ok, async, filter.
         */
        async (url, options) => {
        assert.equal(url, '/api/ui/search/cached');
        const guids = JSON.parse(options.body).guids;
        requests.push(guids);
        assert.ok(guids.length <= 200);
        return {ok: true, json:
            /*
             * Fixture json: devuelve o registra el estado simulado para verificar fixture de prueba;
             * su resultado se contrasta con las aserciones, sin servicios reales. Entradas: ninguna;
             * usa su cierre léxico. Depende de filter, map.
             */
            async () => ({success: true,
            results: guids.filter(
                /*
                 * Selecciona los elementos que cumplen guid !== 'deleted' en verify; devuelve el
                 * predicado sin sustituir la colección de origen.
                 */
                guid => guid !== 'deleted').map(
                /*
                 * Proyecta cada entrada como {...row, guid, canonical_title: 'Actual', display_title:
                 * 'Actual S00'} en verify; devuelve el valor que formará la nueva colección.
                 */
                guid => ({...row, guid, canonical_title: 'Actual', display_title: 'Actual S00'}))})};
    };
    await context.restoreInteractiveSearchState();
    assert.equal(requests.length, 3);
    assert.equal(context.window.currentSearchData.length, 401);
    assert.equal(context.window.currentSearchData[0].canonical_title, 'Actual');
    assert.equal(typeof JSON.parse(saved.get('interactiveSearchResults'))[0], 'string');
    assert.ok(!saved.get('interactiveSearchResults').includes('OBSOLETO'));

    /* Una restauración lenta no puede pisar una consulta interactiva nueva. */
    saved.set('interactiveSearchResults', JSON.stringify(['race']));
    let release;
    context.fetch =
        /*
         * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
         * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
         * url. Depende de Promise, ok, startsWith, async.
         */
        async (url) => {
        if (url === '/api/ui/search/cached') return new Promise(
            /*
             * Resuelve la operación local en verify a través de los callbacks recibidos; registra el
             * flujo { release = resolve; } y delega su cierre en los handlers internos. Entradas:
             * resolve.
             */
            resolve => { release = resolve; });
        assert.ok(url.startsWith('/api/ui/search/interactive?q='));
        return {ok: true, json:
            /*
             * Fixture json: devuelve o registra el estado simulado para verificar fixture de prueba;
             * su resultado se contrasta con las aserciones, sin servicios reales. Entradas: ninguna;
             * usa su cierre léxico.
             */
            async () => ({success: true, results: [{...row, guid: 'latest'}]})};
    };
    const restoring = context.restoreInteractiveSearchState();
    node('interactiveSearchInput').value = 'Nueva búsqueda';
    await context.runInteractiveSearch();
    release({ok: true, json:
        /*
         * Fixture json: devuelve o registra el estado simulado para verificar fixture de prueba;
         * su resultado se contrasta con las aserciones, sin servicios reales. Entradas: ninguna;
         * usa su cierre léxico.
         */
        async () => ({success: true, results: [{guid: 'old'}]})});
    await restoring;
    assert.equal(context.window.currentSearchData[0].guid, 'latest');
    assert.equal(saved.get('interactiveSearchQuery'), 'Nueva búsqueda');
    assert.equal(saved.get('interactiveSearchResults'), '["latest"]');

    /* Un fallo local no presenta datos guardados como si estuvieran actualizados. */
    context.fetch =
        /*
         * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
         * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
         * ninguna; usa su cierre léxico. Depende de Error. Los rechazos explícitos permanecen en
         * el contrato del handler.
         */
        async () => { throw new Error('offline'); };
    await context.restoreInteractiveSearchState();
    assert.equal(context.window.currentSearchData[0].guid, 'latest');
    assert.equal(toasts.length, 1);
    context.sessionStorage.setItem =
        /*
         * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
         * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
         * ninguna; usa su cierre léxico. Depende de Error. Los rechazos explícitos permanecen en
         * el contrato del handler.
         */
        () => { throw new Error('quota'); };
    assert.equal(context.rememberInteractiveSearch('query', [row]), false);
    console.log('canonical-publication: OK');
}
verify().catch(
    /*
     * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
     * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
     * error. Depende de error.
     */
    error => { console.error(error); process.exitCode = 1; });
