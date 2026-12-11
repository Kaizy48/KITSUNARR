/* DOM mínimo: ejecuta handlers reales sin navegador, disco escrito ni red. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const nodes = new Map();
/* Elemento nominal para comprobar texto, progreso y apertura nativa simulada. */
function node(id) {
    if (!nodes.has(id)) nodes.set(id, {textContent: '', value: '', dataset: {}, open: false,
        /* Solo simula apertura; no interpreta HTML ni inicia trabajo. */
        showModal() { this.open = true; }});
    return nodes.get(id);
}
const context = {Set, URL, URLSearchParams, console, setTimeout, clearTimeout,
    window: {activeTagFilters: new Set(),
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
        addEventListener() {}, getElementById: node}};
vm.createContext(context);
for (const file of ['static/js/core/utils.js', 'static/js/views/cache.js', 'static/js/views/tracker_torrent.js']) {
    vm.runInContext(fs.readFileSync(file, 'utf8'), context);
}
assert.equal(context.getBestDetailTitle({ai_status: 'Pendiente', original_title: 'Anime', enriched_title: 'Anime [1080p][AAC][Japonés]'}), 'Anime');
assert.equal(context.getBestDetailTitle({ai_status: 'Listo', ai_translated_title: 'Wistoria: Wand and Sword S02', original_title: 'Original'}), 'Wistoria: Wand and Sword S02');
assert.equal(context.translateTvdbStatus('continuing'), 'Continua');
assert.equal(context.translateTvdbStatus('ended'), 'Finalizado');
/* Los filtros por categorías se ejecutan en library_polish.cjs con el formulario real. */
context.renderCatalogImport({job_id: 'test', status: 'running', phase: 'restore', total: 1, processed: 0,
    failed: 0, manual_reviewed: 0, message: 'Restaurando <img onerror=alert(1)>', restored: false}, true);
assert.equal(node('catalog_import_dialog').open, true);
assert.match(node('catalog_import_message').textContent, /<img/);
assert.equal(node('catalog_import_progress').value, 0);
context.renderCatalogImport({job_id: 'test', status: 'incomplete', phase: 'finished', total: 1, processed: 1,
    failed: 1, manual_reviewed: 0, message: 'Importación incompleta', restored: true});
assert.equal(node('catalog_import_message').textContent, 'Importación incompleta');
assert.match(node('catalog_import_counts').textContent, /sin completar: 1/);
console.log('library-import-feedback: OK');
