/* Formulario de ajustes real sobre DOM mínimo y transporte local sin red. */
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const ids = ['kitsunarr_internal_url','sonarr_url','sonarr_key','radarr_url','radarr_key','qbittorrent_url','qbittorrent_user','qbittorrent_password','ai_provider','ai_model','ai_key','ai_url','ai_rpm','ai_tpm','ai_rpd','ai_is_enabled','ai_is_automated','artwork_mode','settings_save_all','settings_save_status','settings_advanced_toggle','settings_register_sonarr','settings_register_radarr','settings_regenerate'];
const nodes = {};
/* Elemento sintético conserva campos/atributos y handlers; no renderiza HTML. */
function node(value = '') {
    return { value, type: 'text', checked: false, disabled: false, textContent: '', attrs: {}, handlers: {},
        /* Almacena atributos accesibles sin ejecutar callbacks ni I/O. */
        setAttribute(name, value) { this.attrs[name] = value; },
        /* Lee atributo usado por el selector avanzado; no modifica estado. */
        getAttribute(name) { return this.attrs[name]; },
        /* Elimina atributo de estado tras finalizar el guardado. */
        removeAttribute(name) { delete this.attrs[name]; },
        /* Registra handlers para que el test los dispare expresamente. */
        addEventListener(name, callback) { this.handlers[name] = callback; }
    };
}
for (const id of ids) nodes[id] = node();
for (const id of ['ai_is_enabled','ai_is_automated']) nodes[id].type = 'checkbox';
nodes.artwork_mode.value = 'cache';
nodes.ai_provider.value = 'ollama'; nodes.ai_model.value = 'test-model'; nodes.ai_url.value = 'http://ollama.test';
for (const id of ['ai_rpm','ai_tpm','ai_rpd']) nodes[id].value = '0';
const root = node();
/* Devuelve solo controles editables o campos avanzados; no duplica elementos. */
root.querySelectorAll =
    /*
     * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
     * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
     * selector. Depende de startsWith, filter, map.
     */
    selector => selector.startsWith('input') ? ids.filter(
    /*
     * Selecciona los elementos que cumplen !id.startsWith('settings') de fixture de prueba;
     * devuelve el predicado sin sustituir la colección de origen.
     */
    id => !id.startsWith('settings')).map(
    /*
     * Proyecta cada entrada como nodes[id] de fixture de prueba; devuelve el valor que
     * formará la nueva colección.
     */
    id => nodes[id]) : [];
/* Estado por bloque opcional, no necesario en este DOM sin maquetación. */
root.querySelector =
    /*
     * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
     * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
     * ninguna; usa su cierre léxico.
     */
    () => null;
nodes.settings_page = root;
const requests = [], toasts = [];
let rejectSonarr = true, delayed = null;
const sandbox = {
    document: {
        /* IDs constantes del formulario, sin consultas remotas. */
        getElementById(id) { return nodes[id]; }
    },
    window: {
        /* beforeunload solo se registra; el test no abandona la página. */
        addEventListener() {}, KitsunarrHealth: {
            /*
             * Fixture refresh: devuelve o registra el estado simulado para verificar fixture de
             * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
             * ninguna; usa su cierre léxico.
             */
            refresh() {} }
    },
    /* Captura contratos de escritura y devuelve acuses/errors de aplicación. */
    async fetch(path, options) {
        const body = JSON.parse(options.body); requests.push({ path, body });
        if (delayed) await delayed;
        const success = !(rejectSonarr && path.endsWith('/sonarr'));
        return { ok: true,
            /* Respuesta inventada con URL normalizada, nunca red ni credenciales. */
            async json() { return { success, error: success ? undefined : 'Conexión inválida.', url: (body.url || '').replace(/\/$/, '') }; }
        };
    },
    /* Captura estado final del guardado para comprobar fallos parciales. */
    showToast(message, success) { toasts.push({message, success}); }
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync('static/js/views/settings.js','utf8'), sandbox);
const settings = sandbox.window.KitsunarrSettings;
/* Prueba edición sin autosave, acuses parciales, cero y rechazo local de cuotas
   inválidas, máscaras y edición concurrente. Fallos por assert; sin sockets. */
async function run() {
    assert.equal(nodes.settings_save_all.disabled, true);
    nodes.kitsunarr_internal_url.value = 'http://kitsunarr.test';
    nodes.sonarr_url.value = 'http://sonarr.test/'; nodes.sonarr_key.value = 'test-key';
    settings.refresh();
    assert.equal(requests.length, 0);
    assert.equal(nodes.settings_register_sonarr.disabled, true);
    await settings.save();
    assert.deepEqual(requests.map(
        /*
         * Proyecta cada entrada como r.path en run; devuelve el valor que formará la nueva
         * colección.
         */
        r => r.path), ['/api/ui/system/internal-url','/api/ui/system/sonarr']);
    assert.equal(settings.dirty('general'), false);
    assert.equal(settings.dirty('sonarr'), true);
    assert.equal(nodes.sonarr_key.value, 'test-key');
    rejectSonarr = false;
    requests.length = 0;
    await settings.save();
    assert.deepEqual(requests.map(
        /*
         * Proyecta cada entrada como r.path en run; devuelve el valor que formará la nueva
         * colección.
         */
        r => r.path), ['/api/ui/system/sonarr']);
    assert.equal(settings.dirty('sonarr'), false);
    assert.equal(nodes.sonarr_key.value, '********');
    assert.equal(nodes.sonarr_url.value, 'http://sonarr.test');
    assert.equal(nodes.settings_register_sonarr.disabled, false);
    nodes.ai_model.value = 'other-model';
    await settings.save();
    assert.equal(requests.at(-1).body.rpm_limit, 0);
    assert.equal(requests.at(-1).body.tpm_limit, 0);
    assert.equal(requests.at(-1).body.rpd_limit, 0);
    const validRequests = requests.length;
    for (const invalid of ['-1', '1.5', '2147483648', '']) {
        nodes.ai_rpm.value = invalid;
        await settings.save();
        assert.equal(requests.length, validRequests);
        assert.equal(settings.dirty('ai'), true);
        assert.equal(toasts.at(-1).success, false);
    }
    nodes.ai_rpm.value = '0';
    assert.equal(settings.dirty('ai'), false);
    nodes.ai_is_enabled.checked = true; settings.refresh();
    assert.equal(settings.dirty('advanced'), true);
    const before = requests.length;
    assert.equal(requests.length, before);
    await settings.save();
    assert.equal(requests.at(-1).path, '/api/ui/system/advanced');
    nodes.kitsunarr_internal_url.value = 'http://first.test';
    let release;
    delayed = new Promise(
        /*
         * Resuelve la operación local en run a través de los callbacks recibidos; registra el
         * flujo { release = resolve; } y delega su cierre en los handlers internos. Entradas:
         * resolve.
         */
        resolve => { release = resolve; });
    const saving = settings.save();
    nodes.kitsunarr_internal_url.value = 'http://second.test';
    release(); await saving; delayed = null;
    assert.equal(nodes.kitsunarr_internal_url.value, 'http://second.test');
    assert.equal(settings.dirty('general'), true);
    assert.equal(nodes.settings_register_sonarr.disabled, true);
}
/* Un fallo produce código no cero para unittest, sin ocultar aserciones. */
run().catch(
    /*
     * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
     * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
     * error. Depende de error.
     */
    error => { console.error(error); process.exitCode = 1; });
