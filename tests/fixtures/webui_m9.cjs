/* M9: comportamiento DOM de biblioteca/salud/borrado, sin red ni dependencias. */
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');

class Node {
    /* DOM mínimo con texto seguro, eventos y atributos de controles locales. */
    constructor() { this.children = []; this.events = {}; this.dataset = {}; this.disabled = false; this.value = ''; this.checked = false; }
    /* Texto reemplaza hijos; no interpreta contenido remoto. */
    set textContent(value) { this.text = String(value); this.children = []; }
    /* Lee texto visible registrado por handlers. */
    get textContent() { return this.text || ''; }
    /* Captura listener para dispararlo en pruebas. */
    addEventListener(name, handler) { this.events[name] = handler; }
    /* Construye jerarquía sin HTML. */
    append(...items) { this.children.push(...items); }
    /* Variante singular de append utilizada por salud. */
    appendChild(item) { this.append(item); }
    /* Reemplazo DOM nominal. */
    replaceChildren(...items) { this.children = items; }
    /* Los botones de cada panel son fixtures sin efecto sobre otros paneles. */
    querySelectorAll() { return []; }
    /* Scope de checkbox, no datos externos. */
    getAttribute(key) { return key === 'data-type' ? this.type : null; }
    /* Atributos y foco nominales del popover nuevo, sin interpretar HTML. */
    setAttribute(key, value) { this[key] = value; }
    /* Registra foco sintético para probar apertura/cierre accesible. */
    focus() { this.focused = true; }
    /* Pertenencia DOM mínima para listeners de cierre exterior. */
    contains(node) { return node === this || this.children.includes(node); }
    /* Diálogo nativo simulado, sin efectos fuera del fixture. */
    showModal() { this.open = true; }
    /* Cierre observable del diálogo. */
    close() { this.open = false; }
    /* Prohíbe explícitamente sinks HTML. */
    set innerHTML(_) { throw Error('No interpretar HTML'); }
}
const nodes = {};
/* Acceso nominal a un nodo sintético compartido. */
function node(id) { return nodes[id] ||= new Node(); }
node('catalog_browser').dataset.mode = 'local';
const calls = [], toast = [], confirmations = [];
let fail = false, accepted = false, selection = [], posterStatus = 'continuing';
const data = {notices: [{severity: 'warning', message: '<script>hostil</script>', action: 'Configurar', href: 'javascript:alert(1)'}],
    tests: {}, work: {}, capabilities: {local_catalog: true}, catalog_tasks: {active: 0, pending: 0}};
const sandbox = {
    setTimeout, clearTimeout, AbortController,
    window: {location: {
        /*
         * Fixture assign: devuelve o registra el estado simulado para verificar fixture de
         * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
         * path. Depende de push.
         */
        assign(path) { calls.push({redirect: path}); }},
        /*
         * Fixture addEventListener: devuelve o registra el estado simulado para verificar
         * fixture de prueba; su resultado se contrasta con las aserciones, sin servicios reales.
         * Entradas: ninguna; usa su cierre léxico.
         */
        addEventListener() {}},
    document: {
        /* IDs de plantilla y creación segura de elementos. */
        getElementById: node,

            /*
             * Fixture createElement: devuelve o registra el estado simulado para verificar fixture
             * de prueba; su resultado se contrasta con las aserciones, sin servicios reales.
             * Entradas: ninguna; usa su cierre léxico. Depende de Node.
             */
            createElement() { return new Node(); },

            /*
             * Fixture addEventListener: devuelve o registra el estado simulado para verificar
             * fixture de prueba; su resultado se contrasta con las aserciones, sin servicios reales.
             * Entradas: ninguna; usa su cierre léxico.
             */
            addEventListener() {},

            /*
             * Fixture querySelectorAll: devuelve o registra el estado simulado para verificar
             * fixture de prueba; su resultado se contrasta con las aserciones, sin servicios reales.
             * Entradas: ninguna; usa su cierre léxico.
             */
            querySelectorAll() { return selection; }
    },
    /* Solo respuestas locales deterministas; ninguna conexión HTTP real. */
    async fetch(url, options = {}) {
        calls.push({url, options});
        let body = data;
        if (url.includes('/browse')) {
            const params = new URL(url, 'http://test').searchParams;
            const offset = Number(params.get('offset'));
            const limit = Number(params.get('limit'));
            const series = [];
            for (let i = offset; i < Math.min(offset + limit, 51); i++) {
                series.push({tvdb_id: 101 + i, title: i === 0 ? '<img onerror=alert(1)>' : `Serie ${i}`,
                    origin: 'imported', status: posterStatus, season_count: 2, linked_torrents_count: 3});
            }
            body = {success: true, total: 51, series};
        }
        if (url.includes('/series/101')) body = {success: true, series: {tvdb_id: 101, origin: 'imported', episodes: [
            {season_number: 0, episode_number: 1, title: '<script>especial</script>'},
            {season_number: 2020, episode_number: 1, title: 'Por año'}]}};
        if (url.endsWith('/series/delete-preview')) return {
            ok: true, status: 200,
            // Impacto autorizado únicamente en la futura segunda petición.
            async json() { return {success: true, series: [{title: 'Anime', torrents: 3}], revision: 'revision-fixture'}; }
        };
        if (url.endsWith('/series/delete')) body = fail ? {success: false, code: 'changed', error: 'private-remote-detail'} : {success: true};
        return {ok: !fail, status: fail ? 409 : 200,
            /*
             * Fixture json: devuelve o registra el estado simulado para verificar fixture de prueba;
             * su resultado se contrasta con las aserciones, sin servicios reales. Entradas: ninguna;
             * usa su cierre léxico.
             */
            async json() { return body; }};
    },
    /* Confirmación deliberada y cancelable, sin mutaciones externas. */
    async appConfirm(message) { confirmations.push(message); return accepted; },

        /*
         * Fixture showToast: devuelve o registra el estado simulado para verificar fixture de
         * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
         * message. Depende de push.
         */
        showToast(message) { toast.push(message); }
};
vm.createContext(sandbox);
/* Espera exclusivamente microtareas del mock; nunca duerme ni abre red. */
async function settle() { for (let i = 0; i < 12; i++) await new Promise(
    /*
     * Resuelve la operación local en settle a través de los callbacks recibidos; registra el
     * flujo setImmediate(resolve) y delega su cierre en los handlers internos. Entradas:
     * resolve. Depende de setImmediate.
     */
    resolve => setImmediate(resolve)); }

/* Carga handlers reales y valida seguridad, estado, confirmación y borrado fallido.
   Errors son assertions; proceso devuelve código no cero para la suite Python. */
async function run() {
    vm.runInContext(fs.readFileSync('static/js/core/health.js', 'utf8'), sandbox);
    await settle();
    assert.equal(sandbox.window.KitsunarrUI.source('imported'), 'Importada');
    assert.equal(sandbox.window.KitsunarrUI.source('automatic'), 'Automática');
    assert.match(node('health_notices').children[0].textContent, /<script>/);
    assert.equal(node('health_notices').children[0].children.length, 0);
    assert.match(node('health_tests').children[0].children[1].textContent, /Primera comprobación pendiente/);
    data.connection_checks = {sonarr: {success: true, version: '4.0.20.3014', checked_at: '2026-09-28T11:00:00Z'}};
    await sandbox.window.KitsunarrHealth.refresh(true);
    assert.equal(node('health_tests').children[1].children[1].textContent, 'Conexión correcta con Sonarr 4.0.20.3014');
    data.connection_checks.sonarr.version = '<script>hostil</script>';
    await sandbox.window.KitsunarrHealth.refresh(true);
    assert.equal(node('health_tests').children[1].children[1].textContent, 'Conexión correcta con Sonarr');
    assert.equal(node('health_tests').children.length, 4);
    data.checks_running = true;
    await node('health_refresh').events.click({currentTarget: node('health_refresh')});
    assert(calls.some(
        /*
         * Comprueba si al menos un elemento satisfacen call.url ===
         * '/api/ui/system/health/check' && call.options.method === 'POST' en run; devuelve una
         * condición lógica.
         */
        call => call.url === '/api/ui/system/health/check' && call.options.method === 'POST'));
    assert.equal(node('health_refresh').disabled, true);
    assert.match(node('health_refresh').textContent, /Comprobando/);
    data.checks_running = false;
    await sandbox.window.KitsunarrHealth.refresh(true);
    assert.equal(node('health_refresh').disabled, false);
    vm.runInContext(fs.readFileSync('static/js/views/catalog_posters.js', 'utf8'), sandbox);
    vm.runInContext(fs.readFileSync('static/js/views/library.js', 'utf8'), sandbox);
    await settle();
    assert.match(node('catalog_status').textContent, /51 series vinculadas/);
    const card = node('catalog_cards').children[0];
    assert.equal(card.children[0].children[0].src, '/api/ui/artwork/series/101/poster');
    assert.equal(card.children[1].children[0].textContent, '<img onerror=alert(1)>');
    assert.equal(card.children[1].children[1].children[1].dataset.status, 'continuing');
    assert.equal(card.children[1].children[1].children[2].children[1].textContent, '3');
    assert.equal(node('catalog_cards').children.length, 25);
    assert.equal(node('catalog_page').textContent, '1–25 de 51');
    await node('catalog_next').events.click();
    assert.equal(node('catalog_cards').children.length, 25);
    assert.equal(node('catalog_cards').children[0].children[0].href, '/library/126');
    await node('catalog_next').events.click();
    assert.equal(node('catalog_cards').children.length, 1);
    assert.equal(node('catalog_page').textContent, '51–51 de 51');
    assert.equal(node('catalog_next').disabled, true);
    await node('catalog_previous').events.click();
    await node('catalog_previous').events.click();
    assert.equal(node('catalog_cards').children.length, 25);
    assert.equal(node('health_toggle').dataset.severity, 'warning');
    node('health_panel').open = false;
    node('health_toggle').events.click();
    assert.equal(node('health_panel').open, true);
    assert.equal(node('health_close').focused, true);
    assert.equal(node('health_toggle')['aria-expanded'], 'true');
    node('health_panel').events.cancel({
        /*
         * Fixture preventDefault: devuelve o registra el estado simulado para verificar fixture
         * de prueba; su resultado se contrasta con las aserciones, sin servicios reales.
         * Entradas: ninguna; usa su cierre léxico.
         */
        preventDefault() {}});
    assert.equal(node('health_panel').open, false);
    assert.equal(node('health_toggle').focused, true);
    node('health_toggle').events.click();
    node('health_close').events.click();
    assert.equal(node('health_panel').open, false);
    data.notices = [{severity: 'error', message: 'Sin tracker'}];
    await sandbox.window.KitsunarrHealth.refresh(true);
    assert.equal(node('health_toggle').dataset.severity, 'error');
    data.notices = [];
    await sandbox.window.KitsunarrHealth.refresh(true);
    assert.equal(node('health_toggle').dataset.severity, 'ok');
    assert.equal(node('catalog_previous').disabled, true);
    assert.equal(node('catalog_next').disabled, false);
    await node('catalog_sync').events.click(); await settle();
    assert.equal(calls.filter(
        /*
         * Selecciona los elementos que cumplen c.options?.method === 'POST' && c.url !==
         * '/api/ui/system/health/check' en run; devuelve el predicado sin sustituir la colección
         * de origen.
         */
        c => c.options?.method === 'POST' && c.url !== '/api/ui/system/health/check').length, 0);
    fail = true;
    node('catalog_search_form').events.submit({
        /*
         * Fixture preventDefault: devuelve o registra el estado simulado para verificar fixture
         * de prueba; su resultado se contrasta con las aserciones, sin servicios reales.
         * Entradas: ninguna; usa su cierre léxico.
         */
        preventDefault() {}}); await settle();
    assert.match(node('catalog_status').textContent, /No se pudo confirmar/);
    assert.doesNotMatch(node('catalog_status').textContent, /private/);
    fail = false;
    /* El póster conserva navegación nativa incluso si otro componente existe;
       no listeners de modal ni fetch de detalle al listar o seleccionar tarjeta. */
    sandbox.window.KitsunarrCatalogDetail = {
        /*
         * Fixture open: devuelve o registra el estado simulado para verificar fixture de prueba;
         * su resultado se contrasta con las aserciones, sin servicios reales. Entradas: ninguna;
         * usa su cierre léxico. Depende de Error. Los rechazos explícitos permanecen en el
         * contrato del handler.
         */
        open() { throw Error('Modal retirado'); }};
    posterStatus = 'ended';
    node('catalog_search_form').events.submit({
        /*
         * Fixture preventDefault: devuelve o registra el estado simulado para verificar fixture
         * de prueba; su resultado se contrasta con las aserciones, sin servicios reales.
         * Entradas: ninguna; usa su cierre léxico.
         */
        preventDefault() {}}); await settle();
    const updated = node('catalog_cards').children[0];
    assert.equal(updated.children[1].children[1].children[1].dataset.status, 'ended');
    assert.equal(updated.children[0].href, '/library/101');
    assert.equal(updated.children[1].children[0].href, '/library/101');
    assert.equal(updated.children[0].events.click, undefined);
    assert.equal(updated.children[0]['aria-haspopup'], undefined);
    assert.equal(calls.some(
        /*
         * Comprueba si al menos un elemento satisfacen c.url?.includes('/series/101') en run;
         * devuelve una condición lógica.
         */
        c => c.url?.includes('/series/101')), false);
    vm.runInContext(fs.readFileSync('static/js/core/series_delete.js', 'utf8'), sandbox);
    vm.runInContext(fs.readFileSync('static/js/views/series.js', 'utf8'), sandbox);
    sandbox.toggleSeriesBatchSelection =
        /*
         * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
         * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
         * ninguna; usa su cierre léxico.
         */
        () => {};
    const master = node('hero_tvdb_checkbox'); master.type = 'tvdb'; master.value = '101'; master.checked = true;
    selection = [master];
    await sandbox.deleteSelectedItems();
    assert.equal(master.checked, true);
    assert.equal(calls.at(-1).url.endsWith('/series/delete-preview'), true);
    assert.match(confirmations.at(-1), /Anime · 3 fichas torrent/);
    fail = true; accepted = true;
    await sandbox.deleteSelectedItems();
    assert.equal(master.checked, true);
    assert.equal(sandbox.window.location.href, undefined);
    assert.match(toast.at(-1), /cambiaron/);
    fail = false;
    await sandbox.deleteSelectedItems();
    assert.equal(master.checked, false);
    assert.equal(sandbox.window.location.href, '/library');
    assert.equal(JSON.parse(calls.at(-1).options.body).revision, 'revision-fixture');
    assert.equal(calls.some(
        /*
         * Comprueba si al menos un elemento satisfacen c.url?.includes('/api/ui/tvdb_cache') en
         * run; devuelve una condición lógica.
         */
        c => c.url?.includes('/api/ui/tvdb_cache')), false);
}
run().catch(
    /*
     * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
     * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
     * error. Depende de error.
     */
    error => { console.error(error); process.exitCode = 1; });
