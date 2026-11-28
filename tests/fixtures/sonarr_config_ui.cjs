/* Comportamiento config.js con DOM/fetch mínimos, sin navegador ni red. */
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');

const nodes = {
    sonarr_url: { value: 'http://sonarr.test' },
    sonarr_key: { value: 'test-key' },
    kitsunarr_internal_url: { value: 'http://kitsunarr.test' },
    sonarr_connection_status: { textContent: '' },
    artwork_mode: { value: 'download' },
    artwork_settings_status: { textContent: '' }
};
const buttons = [{ disabled: false }, { disabled: false }, { disabled: false, id: 'settings_register_sonarr' }];
const requests = [], toasts = [];
let confirm = true, response = { success: true, url: 'http://sonarr.test' }, fail = false;
const sandbox = {
    document: {
        /* No dispara inicialización de otros formularios; sin efectos ni errores. */
        addEventListener() {},
        /* Entrega nodos de fixture; fallo en selector se detecta por script bajo test. */
        getElementById(id) { return nodes[id]; },
        /* Devuelve botones Sonarr usados por exclusión de doble envío, sin I/O. */
        querySelectorAll() { return buttons; }
    },
    /* Captura solicitud local sin ejecutar HTTP, devuelve JSON o error simulado. */
    async fetch(url, options) {
        requests.push({ url, options });
        if (fail) throw new Error('network');
        return {
            ok: true,
            /* Entrega respuesta simulada sin deserializar ni hacer red. */
            async json() { return response; }
        };
    },
    /* Captura texto/estado para verificar errores y éxito sin HTML ni DOM real. */
    showToast(text, success) { toasts.push({ text, success }); },
    /* Responde confirmación simulada, sin modal ni mutaciones externas. */
    async appConfirm() { return confirm; }
};
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync('static/js/views/config.js', 'utf8'), sandbox);

/* ------------------------------------------------------------
 * Ejecuta acciones reales de config.js contra mocks: separación, máscara,
 * cancelación, error, liberación de botones, URL interna y política M7.
 * Verifica doble envío/HTTP/red y no mostrar cuerpos ajenos. Falla por assert;
 * no hace I/O salvo lectura inicial del script ni utiliza claves reales.
 * ------------------------------------------------------------ */
async function run() {
    response = { success: true, version: '4.0.16.2944' };
    await sandbox.sonarrAction('test');
    assert.equal(requests.at(-1).url, '/api/ui/system/sonarr/test');
    assert.match(nodes.sonarr_connection_status.textContent, /no guarda cambios/);
    buttons[2].disabled = true;
    const beforeUnsavedTest = requests.length;
    await sandbox.sonarrAction('test');
    assert.equal(requests.length, beforeUnsavedTest + 1);
    assert.equal(requests.at(-1).url, '/api/ui/system/sonarr/test');
    confirm = false;
    const before = requests.length;
    await sandbox.sonarrAction('register');
    assert.equal(requests.length, before);
    for (const button of buttons) assert.equal(button.disabled, false);
    confirm = true;
    await sandbox.sonarrAction('register');
    assert.equal(requests.at(-1).url, '/api/ui/system/sonarr/register');
    assert.equal(requests.at(-1).options.body, undefined);
    response = { success: false, error: '<img src=x onerror=alert(1)>' };
    await sandbox.sonarrAction('test');
    assert.equal(nodes.sonarr_connection_status.textContent, response.error);
    assert.equal(toasts.at(-1).success, false);
    fail = true;
    await sandbox.sonarrAction('test');
    assert.equal(toasts.at(-1).success, false);
    for (const button of buttons) assert.equal(button.disabled, false);
    fail = false;
    response = { success: true };
    buttons[0].disabled = true;
    const count = requests.length;
    await sandbox.sonarrAction('register');
    await sandbox.sonarrAction('unknown');
    assert.equal(requests.length, count);

    /* Consumo no pisa cuotas con eventos change/blur ni al actualizar/reiniciar.
       Solo GET local y POST de reset; ningún acceso al proveedor IA. */
    nodes.ai_provider = {value: 'ollama'}; nodes.ai_model = {value: 'test'};
    for (const id of ['ai_rpm', 'ai_tpm', 'ai_rpd']) nodes[id] = {value: '7'};
    for (const id of ['ai_stats_rpm_used', 'ai_stats_tpm_used', 'ai_stats_rpd_used', 'ai_stats_window', 'ai_stats_day', 'ai_model_runtime_state', 'ai_model_runtime_until']) nodes[id] = {};
    response = {success: true, limits: {rpm_limit: 1, tpm_limit: 0, rpd_limit: 20},
        stats: {minute_requests: 1, minute_tokens: 500, daily_count: 4},
        backoff: {status: 'paused', until_iso: '2026-11-18T15:00:00Z'}};
    await sandbox.loadLimitsForSelectedModel({type: 'blur'});
    assert.equal(nodes.ai_rpm.value, '7');
    assert.equal(nodes.ai_tpm.value, '7');
    assert.equal(nodes.ai_rpd.value, '7');
    assert.equal(nodes.ai_model_runtime_state.innerText, 'En pausa');
    assert.equal(nodes.ai_stats_tpm_used.innerText, '500 / sin límite');
    await sandbox.resetAIQuota();
    assert.equal(requests.at(-2).url, '/api/ui/ai/reset_quota');
    assert.match(requests.at(-1).url, /model_limits/);
    assert.equal(nodes.ai_rpm.value, '7');

}

/* Reporta únicamente fallo sintético y exit code; no datos de usuarios. */
run().catch(
    /*
     * Fixture callback: devuelve o registra el estado simulado para verificar fixture de
     * prueba; su resultado se contrasta con las aserciones, sin servicios reales. Entradas:
     * error. Depende de error.
     */
    error => { console.error(error); process.exitCode = 1; });
