const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const script = fs.readFileSync('static/js/core/updates.js', 'utf8');

/* Ejecuta el flujo real con un indicador simulado y captura el aviso mostrado. */
async function simulateNotices(mainAvailable, developAvailable) {
    const shown = [];
    const indicator = {
        hidden: true,
        /* Conserva el atributo accesible más reciente para comprobar el estado. */
        setAttribute(name, value) { this[name] = value; },
    };
    const version = '1.2.0';
    const snapshot = {
        current: { version, short_sha: 'aaaaaaaa', channel: developAvailable ? 'develop' : 'main' },
        main: { available: mainAvailable, identity: 'v1.3.0', version: '1.3.0', display_url: 'https://github.com/Kaizy48/KITSUNARR/releases/tag/v1.3.0' },
        develop: { available: developAvailable, identity: 'b'.repeat(40), short_sha: 'bbbbbbbb', display_message: '# Develop' },
    };
    const context = vm.createContext({
        URL,
        document: {
            /* El navegador simulado entrega el triángulo y omite nodos ajenos. */
            getElementById(id) { return id === 'develop_update_indicator' ? indicator : null; },
            /* Desactiva la inicialización del navegador; se invoca la carga explícita. */
            addEventListener() {},
        },
        window: {
            localStorage: {
                /* Simula que el navegador ya mostró la bienvenida de esta instalación. */
                getItem(key) { return key === 'kitsunarr_seen_version' ? version : ''; },
            },
        },
        /* Entrega un snapshot inventado y exige que el fetch sea a la API local. */
        async fetch(url) {
            assert.equal(url, '/api/ui/updates');
            return {
                ok: true,
                status: 200,
                /* Devuelve el contrato JSON sin sockets ni respuesta remota. */
                async json() { return snapshot; },
            };
        },
    });
    vm.runInContext(script, context);
    /* Captura el DTO que se entregaría al modal sin necesitar un DOM de navegador. */
    context.renderUpdateNoticeModal = function record(notice) { shown.push(notice); };
    await context.loadUpdateNotices();
    return { context, shown, indicator };
}

/* Contrasta aviso automático main, apertura manual develop y estado al día. */
async function verify() {
    const stable = await simulateNotices(true, false);
    assert.equal(stable.indicator.hidden, true);
    assert.equal(stable.shown.length, 1);
    assert.equal(stable.shown[0].kind, 'main');
    assert.equal(stable.shown[0].remoteLabel, '1.3.0');
    assert.equal(stable.shown[0].messageFormat, 'plain');

    assert.equal(stable.shown[0].url, 'https://github.com/Kaizy48/KITSUNARR/releases/tag/v1.3.0');

    const development = await simulateNotices(false, true);
    assert.equal(development.indicator.hidden, false);
    assert.equal(development.indicator['aria-hidden'], 'false');
    assert.equal(development.shown.length, 0);
    development.context.openDevelopUpdateNotice();
    assert.equal(development.shown[0].kind, 'develop');
    assert.equal(development.shown[0].currentLabel, 'aaaaaaaa');
    assert.equal(development.shown[0].remoteLabel, 'bbbbbbbb');
    assert.equal(development.shown[0].message, '# Develop');

    const current = await simulateNotices(false, false);
    assert.equal(current.indicator.hidden, true);
    current.context.openDevelopUpdateNotice();
    assert.equal(current.shown.length, 0);
}

/* Convierte errores de aserción asíncronos en el código de salida de la prueba. */
verify().catch(function report(error) {
    console.error(error);
    process.exitCode = 1;
});
