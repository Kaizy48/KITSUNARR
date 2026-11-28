/* Pruebas DOM aisladas: formulario categorizado y ficha Sonarr; ninguna red. */
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
class Element {
    /* Nodo nominal sin parser HTML, listeners/atributos observables. */
    constructor(tag = '') { this.tag = tag; this.children = []; this.events = {}; this.dataset = {}; this.value = ''; this.open = false; }
    /* Texto seguro: sustituye hijos, nunca ejecuta markup. */
    set textContent(value) { this.text = String(value); this.children = []; }
    /* Texto acumulado para aserciones sobre la jerarquía. */
    get textContent() { return (this.text || '') + this.children.map(
        /*
         * Proyecta cada entrada como child.textContent de fixture de prueba; devuelve el valor
         * que formará la nueva colección.
         */
        child => child.textContent).join(''); }
    /* Captura callback real. */
    addEventListener(event, handler) { this.events[event] = handler; }
    /* DOM nominal sin inserción remota de HTML. */
    append(...children) { this.children.push(...children); }
    /* Añade un único hijo simulado mediante append y deja su estado disponible para las aserciones. */
    appendChild(child) { this.append(child); }
    /* Limpia texto y elementos anteriores. */
    replaceChildren(...children) { this.text = ''; this.children = children; }
    /* Conserva atributos accesibles para las comprobaciones. */
    setAttribute(key, value) { this[key] = value; }
    /* Apertura/cierre de diálogo simulados sin navegador. */
    showModal() { this.open = true; }
    /* Marca el diálogo simulado como cerrado para que el test observe el cambio de estado. */
    close() { this.open = false; }
    /* Registra la petición de foco en el nodo simulado para verificar la navegación. */
    focus() { this.focused = true; }
    /* Sinks HTML no permitidos en los componentes nuevos. */
    set innerHTML(_) { throw Error('HTML remoto prohibido'); }
}
const nodes = new Map();
/* IDs locales estables. */
function node(id) { if (!nodes.has(id)) nodes.set(id, new Element()); return nodes.get(id); }
const windowEvents = {};
const context = {console, URL, URLSearchParams, Set, Map, WeakMap, setTimeout, clearTimeout,
    window: {
        /* Eventos de navegación reales del componente, sin abandonar el fixture. */
        addEventListener(name, handler) { windowEvents[name] = handler; }
    }, document: {getElementById: node, createElement:
        /*
         * Fixture createElement: devuelve o registra el estado simulado para verificar fixture
         * de prueba; su resultado se contrasta con las aserciones, sin servicios reales.
         * Entradas: tag. Depende de Element.
         */
        tag => new Element(tag),
        /*
         * Fixture addEventListener: devuelve o registra el estado simulado para verificar
         * fixture de prueba; su resultado se contrasta con las aserciones, sin servicios reales.
         * Entradas: ninguna; usa su cierre léxico.
         */
        addEventListener() {}}};
vm.createContext(context);
for (const path of ['static/js/core/tags.js', 'static/js/core/torrent_filters.js', 'static/js/views/cache.js']) vm.runInContext(fs.readFileSync(path, 'utf8'), context);
const filters = context.window.TorrentFilters;
const rows = [
    {guid: 'UNF-1', tvdb_id: '10', original_title: 'Anime A', tags: '["1080p","Audio: Japonés AAC","Subs: Español","HEVC"]', parsed_season: 0},
    {guid: 'UNF-2', tvdb_id: '10', original_title: 'Anime A', tags: '["720p","Audio: Inglés","Subs: Inglés","H.264"]', parsed_season: -1},
    {guid: 'UNF-3', original_title: 'Anime B', tags: 'broken', is_freeleech: true},
];
context.window.currentUnlinkedData = [rows[2]];
context.window.currentSeriesData = [{tvdb_id: '10', aliases: '["Alias distinto"]'}];
context.window.currentCacheTorrents = rows;
let rendered;
/* Captura resultados, sin render HTML de tarjetas legacy. */
context.renderCacheGrid =
    /*
     * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
     * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
     * torrents, series.
     */
    (torrents, series) => { rendered = {torrents, series}; };
filters.mount(rows, context.filterCacheGrid);
/* Selecciona categoría/valor desde checkboxes reales del componente. */
function choose(category, value, checked = true) {
    const menu = node('filter_tags_container').children.find(
        /*
         * Localiza el primer elemento que cumple item.children[0].children[0].textContent ===
         * category en choose; el callback devuelve su coincidencia, sin cambiar el orden.
         */
        item => item.children[0].children[0].textContent === category);
    const line = menu.children[1].children.find(
        /*
         * Localiza el primer elemento que cumple item.children[1].textContent === value en
         * choose; el callback devuelve su coincidencia, sin cambiar el orden.
         */
        item => item.children[1].textContent === value);
    assert.ok(line, category + ': ' + value);
    line.children[0].checked = checked; line.children[0].events.change();
}
choose('Resolución', '1080p');
assert.equal(rendered.series.length, 1); assert.equal(rendered.torrents.length, 0);
choose('Audio', 'Inglés'); assert.equal(rendered.series.length, 0); // no fusionar dos torrents
choose('Audio', 'Japonés AAC'); assert.equal(rendered.series.length, 1); // OR dentro de Audio
choose('Subtítulos', 'Español'); assert.equal(filters.matches(rows[0]), true);
assert.equal(filters.values(rows[0]).audio.has('Español'), false);
node('torrent_filter_query').value = 'alias distinto'; node('torrent_filter_query').events.input(); assert.equal(rendered.series.length, 1);
node('torrent_filter_query').value = 'UNF-1'; node('torrent_filter_query').events.input(); assert.equal(rendered.series.length, 1);
node('torrent_filter_query').value = 'UNF-2'; node('torrent_filter_query').events.input(); assert.equal(rendered.series.length, 0);
node('torrent_filter_reset').events.click(); assert.equal(filters.active(), false); assert.equal(node('torrent_filter_query').focused, true);
choose('Temporada', 'Especiales · S00'); assert.equal(filters.matches(rows[0]), true); assert.equal(filters.matches(rows[1]), false);
const hostile = {tags: JSON.stringify(['Audio: <img onerror=alert(1)>']), tags_override: '[]', tracker_metadata_json: JSON.stringify({technical: {subtitles: 'Privado'}})};
filters.mount([hostile],
    /*
     * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
     * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
     * ninguna; usa su cierre léxico.
     */
    () => {});
assert.equal(filters.active(), false); assert.equal(filters.values(hostile).subtitles.size, 0);
choose('Audio', '<img onerror=alert(1)>'); assert.equal(filters.matches(hostile), true);
node('torrent_filter_reset').events.click();

/* La página comparte el cupo entre grupos y fichas. Filtrar por alias encuentra
   un grupo de otra página y no modifica la selección persistente por GUID. */
const groups = [], linked = [], loose = [];
for (let i = 1; i <= 27; i++) {
    groups.push({tvdb_id: String(i), series_name_original: `Serie ${i}`, aliases: `["Alias ${i}"]`});
    linked.push({guid: `UNF-linked-${i}`, tvdb_id: String(i), original_title: `Ficha ${i}`});
    loose.push({guid: `UNF-loose-${i}`, original_title: `Suelta ${i}`});
}
context.window.currentSeriesData = groups;
context.window.currentUnlinkedData = loose;
context.window.currentCacheTorrents = [...linked, ...loose];
context.extractAndRenderGlobalTags(context.window.currentCacheTorrents);
assert.equal(rendered.series.length, 25);
assert.equal(rendered.torrents.length, 0);
assert.equal(node('cache_page').textContent, '1–25 de 54');
assert.equal(node('cache_previous').disabled, true);
context.changeCachePage(1);
assert.equal(rendered.series.length, 2);
assert.equal(rendered.torrents.length, 23);
context.window.selectedCacheGuids.add(loose[0].guid);
context.changeCachePage(1);
assert.equal(rendered.series.length, 0);
assert.equal(rendered.torrents.length, 4);
assert.equal(node('cache_page').textContent, '51–54 de 54');
assert.equal(node('cache_next').disabled, true);
context.changeCachePage(-1);
assert.equal(node('cache_page').textContent, '26–50 de 54');
node('torrent_filter_query').value = 'alias 27';
node('torrent_filter_query').events.input();
assert.equal(rendered.series.length, 1);
assert.equal(rendered.series[0].tvdb_id, '27');
assert.equal(node('cache_page').textContent, '1–1 de 1');
assert.equal(context.window.selectedCacheGuids.has(loose[0].guid), true);
node('torrent_filter_reset').events.click();

vm.runInContext(fs.readFileSync('static/js/views/search.js', 'utf8'), context);
context.window.currentSearchData = rows;
let searchRendered;
/* Ejecuta handlers reales de tracker, aislando solo el render de tarjetas. */
context.renderSearchResults =
    /*
     * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
     * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
     * torrents.
     */
    torrents => { searchRendered = torrents; };
context.extractAndRenderSearchTags(rows); context.filterSearchGrid();
assert.equal(searchRendered.length, 3);
choose('Resolución', '1080p'); assert.equal(searchRendered.length, 1);
node('torrent_filter_query').value = 'UNF-2'; node('torrent_filter_query').events.input();
assert.equal(searchRendered.length, 0);
node('torrent_filter_reset').events.click(); assert.equal(searchRendered.length, 3);
assert.equal(filters.values({fansub_name: 'Group'}).fansub.has('Group'), true);

const calls = []; let fail = false, pending = null;
const series = {title: '<script>Serie</script>', origin: 'sonarr_library', status: 'continuing', aliases: ['<img onerror=1>'], linked_torrents_count: 12,
    seasons: [{season_number: 0}, {season_number: 2020}], episodes: [{season_number: 0, episode_number: 1, absolute_number: 0, title: 'Especial', overview: '<script>sinopsis</script>'}, ...Array.from({length: 105},
        /*
         * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
         * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
         * _, i.
         */
        (_, i) => ({season_number: 2020, episode_number: i+1, title: 'Episode'}))]};
context.window.KitsunarrUI = {
    date:
        /*
         * Fixture date: devuelve o registra el estado simulado para verificar fixture de prueba;
         * su resultado se contrasta con las aserciones, sin servicios reales. Entradas: value.
         */
        value => value || 'sin comprobar',
    /* Mock local registra llamadas; puede simular fallo o respuesta tardía. */
    async request(url, options) { calls.push({url, options}); if (pending) await pending; if (fail && options?.method === 'POST') throw Error('Sonarr no disponible.'); return {series}; }
};
node('catalog_detail_page').dataset.tvdbId = '10';
vm.runInContext(fs.readFileSync('static/js/views/catalog_detail.js', 'utf8'), context);
/* Drena solo microtareas sintéticas, sin esperar red ni temporizadores remotos. */
async function settle() { for (let i = 0; i < 6; i++) await new Promise(
    /*
     * Resuelve la operación local en settle a través de los callbacks recibidos; registra el
     * flujo setImmediate(resolve) y delega su cierre en los handlers internos. Entradas:
     * resolve. Depende de setImmediate.
     */
    resolve => setImmediate(resolve)); }
/* Galería real: lectura local/TTL, grupos desplegables, S00, paginado y liberación
   de tablas sin HTTP; conserva copia offline y descarta respuestas al navegar. */
async function run() {
    await settle();
    assert.equal(calls[0].url, '/api/ui/catalog/sonarr/series/10?episodes=true');
    assert.equal(calls[1].url, '/api/ui/catalog/sonarr/series/10/refresh?episodes=true&force=false');
    assert.equal(node('catalog_detail_title').textContent, '<script>Serie</script>');
    assert.equal(node('catalog_detail_linked_count').textContent, '12');
    assert.equal(node('catalog_detail_linked').textContent, 'Fichas torrent vinculadas');
    assert.equal(node('catalog_detail_torrents').href, '/cache/series/10');
    assert.equal(node('catalog_detail_metrics').children.length, 3);
    const special = node('catalog_detail_seasons').children[0];
    const yearly = node('catalog_detail_seasons').children[1];
    assert.equal(special.tag, 'details');
    assert.equal(special.children[0].tag, 'summary');
    assert.equal(special.children[1].children.length, 0);
    assert.equal(yearly.open, true);
    assert.equal(yearly.children[1].children[0].children[2].children.length, 25);
    let pages = yearly.children[1].children[1];
    assert.equal(pages.children[0].disabled, true);
    pages.children[2].events.click();
    assert.equal(yearly.children[1].children[0].children[2].children.length, 25);
    assert.equal(yearly.children[1].children[1].children[1].textContent, '26–50 de 105');
    yearly.children[1].children[1].children[0].events.click();
    assert.equal(yearly.children[1].children[0].children[2].children.length, 25);
    special.open = true; special.events.toggle();
    assert.equal(yearly.open, false); assert.equal(yearly.children[1].children.length, 0);
    assert.match(special.children[1].textContent, /S00E01.*Especial.*Absoluto 0/);
    assert.doesNotMatch(special.children[1].textContent, /sinopsis/);
    assert.equal(calls.length, 2);
    fail = true; node('catalog_detail_refresh').events.click(); await settle();
    assert.match(node('catalog_detail_status').textContent, /Se conserva la copia local/);
    assert.equal(node('catalog_detail_title').textContent, '<script>Serie</script>');
    /* El error del adaptador ya avisa de copia local: no duplicar ese aviso. */
    context.window.KitsunarrUI.request =
        /*
         * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
         * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
         * url. Depende de includes, Error. Los rechazos explícitos permanecen en el contrato del
         * handler.
         */
        async url => {
        if (url.includes('/refresh')) throw Error('Sin conexión. Se conserva la copia local.');
        return {series};
    };
    node('catalog_detail_refresh').events.click(); await settle();
    assert.equal(node('catalog_detail_status').textContent, 'Sin conexión. Se conserva la copia local.');
    /* Restaura transporte local registrable, sin llamadas a servicios reales. */
    context.window.KitsunarrUI.request =
        /*
         * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
         * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
         * url, options. Depende de push.
         */
        async (url, options) => { calls.push({url, options}); if (pending) await pending; return {series}; };
    fail = false;
    series.overview = 'Sinopsis de prueba. '.repeat(90);
    series.seasons.push({season_number: 3});
    await context.window.KitsunarrCatalogDetail.reload();
    assert.equal(node('catalog_detail_overview_toggle').hidden, false);
    assert.ok(node('catalog_detail_overview').textContent.length < series.overview.length);
    node('catalog_detail_overview_toggle').events.click();
    assert.equal(node('catalog_detail_overview').textContent, series.overview);
    const empty = node('catalog_detail_seasons').children[1];
    empty.open = true; empty.events.toggle();
    assert.match(empty.children[1].textContent, /No hay episodios locales/);
    const active = node('catalog_detail_seasons').children[2];
    active.open = true; active.events.toggle();
    /* Un toggle encolado de un nodo reemplazado no cierra la temporada actual. */
    special.open = true; special.events.toggle();
    assert.equal(active.open, true);
    let release; pending = new Promise(
        /*
         * Resuelve la operación local en run a través de los callbacks recibidos; registra el
         * flujo { release = resolve; } y delega su cierre en los handlers internos. Entradas:
         * resolve.
         */
        resolve => { release = resolve; });
    const beforeNavigation = calls.length;
    const opening = context.window.KitsunarrCatalogDetail.reload();
    windowEvents.pagehide(); series.title = 'Respuesta tardía';
    release(); await opening;
    assert.equal(node('catalog_detail_title').textContent, '<script>Serie</script>');
    assert.equal(calls.length, beforeNavigation + 1);
    pending = null;
    windowEvents.pageshow({persisted: true}); await settle();
    assert.equal(node('catalog_detail_title').textContent, 'Respuesta tardía');
    assert.equal(node('sonarr_add_open').hidden, true);
    assert.equal(calls.length, beforeNavigation + 3);
    const beforeInvalid = calls.length;
    node('catalog_detail_page').dataset.tvdbId = '0';
    vm.runInContext(fs.readFileSync('static/js/views/catalog_detail.js', 'utf8'), context); await settle();
    assert.equal(calls.length, beforeInvalid);
    assert.match(node('catalog_detail_status').textContent, /ID TVDB no es válido/);
    console.log('library-polish: OK');
}
run().catch(
    /*
     * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
     * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
     * error. Depende de error.
     */
    error => { console.error(error); process.exitCode = 1; });
