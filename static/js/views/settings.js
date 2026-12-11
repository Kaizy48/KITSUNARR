/* Guardado explícito por bloques. No almacena formularios ni secretos fuera del
   DOM: baseline contiene solo valores en RAM y se libera al abandonar la página. */
(() => {
    'use strict';
    const root = document.getElementById('settings_page');
    if (!root) return;
    const fields = {
        general: ['kitsunarr_internal_url'], sonarr: ['sonarr_url', 'sonarr_key'],
        radarr: ['radarr_url', 'radarr_key'],
        qbittorrent: ['qbittorrent_url', 'qbittorrent_user', 'qbittorrent_password'],
        ai: ['ai_provider', 'ai_model', 'ai_key', 'ai_url', 'ai_rpm', 'ai_tpm', 'ai_rpd'],
        advanced: ['ai_is_enabled', 'ai_is_automated'], images: ['artwork_mode']
    };
    const labels = { general: 'General', sonarr: 'Sonarr', radarr: 'Radarr', qbittorrent: 'qBittorrent', ai: 'IA', advanced: 'Comportamiento IA', images: 'Imágenes' };
    const baseline = new Map();
    let saving = false;

    /* Copia escalares actuales de un bloque, incluidos switches; sin red ni ORM.
       Los campos numéricos se validan al construir la petición, no se corrigen. */
    function read(section) {
        const result = {};
        for (const id of fields[section]) {
            const node = document.getElementById(id);
            result[id] = node.type === 'checkbox' ? node.checked : node.value;
        }
        return result;
    }
    /* Detecta diferencias reales frente al último acuse; revertir una edición
       limpia su marca. No se incluyen perfiles orientativos ni campos readonly. */
    function dirty(section) {
        return JSON.stringify(read(section)) !== JSON.stringify(baseline.get(section));
    }
    /* Refresca estado/ARIA y bloquea registro si General o esa conexión tienen
       cambios. Probar permanece disponible; no inicia pruebas ni guardados. */
    function refresh() {
        const changed = Object.keys(fields).filter(dirty);
        document.getElementById('settings_save_all').disabled = saving || !changed.length;
        document.getElementById('settings_save_status').textContent = saving ? 'Guardando…' : changed.length ? `Cambios pendientes: ${changed.map(
            /*
             * Proyecta cada entrada como labels[name] en refresh; devuelve el valor que formará la
             * nueva colección.
             */
            name => labels[name]).join(', ')}` : 'Sin cambios pendientes';
        for (const section of Object.keys(fields)) {
            const state = root.querySelector(`[data-settings-status="${section}"]`);
            if (state) state.textContent = dirty(section) ? 'Sin guardar' : '';
        }
        for (const section of ['sonarr', 'radarr']) {
            const button = document.getElementById(`settings_register_${section}`);
            button.disabled = saving || dirty('general') || dirty(section);
            button.title = button.disabled ? 'Guarda la conexión y la URL interna antes de registrar.' : 'Utiliza la configuración guardada';
        }
        document.getElementById('settings_regenerate').disabled = saving || changed.length > 0;
    }
    /* Construye contrato cerrado para cada endpoint local. No prueba conexiones
       ni registra indexadores. Enteros0 son válidos; negativos/decimales fallan. */
    function requestFor(section, values) {
        /* Entero dentro del contrato StrictInt del servidor, sin sustituir cero
           por defaults. Un valor fuera de rango impide enviar este bloque. */
        function quota(id) {
            const text = values[id].trim();
            if (!/^\d+$/.test(text) || !Number.isSafeInteger(Number(text)) || Number(text) > 2147483647) throw new Error('Introduce límites enteros entre 0 y 2147483647.');
            return Number(text);
        }
        const routes = {
            general:
                /*
                 * Construye el contrato local ['/api/ui/system/internal-url', { internal_url:
                 * values.kitsunarr_internal_url.trim() }] en requestFor; devuelve ruta y payload para el
                 * guardado, sin enviar HTTP desde esta función. Entradas: ninguna; usa su cierre léxico.
                 * Depende de trim.
                 */
                () => ['/api/ui/system/internal-url', { internal_url: values.kitsunarr_internal_url.trim() }],
            sonarr:
                /*
                 * Construye el contrato local ['/api/ui/system/sonarr', { url:
                 * values.sonarr_url?.trim(), api_key: values.sonarr_key?.trim() }] en requestFor;
                 * devuelve ruta y payload para el guardado, sin enviar HTTP desde esta función.
                 * Entradas: ninguna; usa su cierre léxico. Depende de trim.
                 */
                () => ['/api/ui/system/sonarr', { url: values.sonarr_url?.trim(), api_key: values.sonarr_key?.trim() }],
            radarr:
                /*
                 * Construye el contrato local ['/api/ui/system/radarr', { url:
                 * values.radarr_url?.trim(), api_key: values.radarr_key?.trim() }] en requestFor;
                 * devuelve ruta y payload para el guardado, sin enviar HTTP desde esta función.
                 * Entradas: ninguna; usa su cierre léxico. Depende de trim.
                 */
                () => ['/api/ui/system/radarr', { url: values.radarr_url?.trim(), api_key: values.radarr_key?.trim() }],
            qbittorrent:
                /*
                 * Construye el contrato local ['/api/ui/system/qbittorrent', { qbittorrent_url:
                 * values.qbittorrent_url?.trim(), qbittorrent_user: values.qbittorrent_user?.trim(),
                 * qbittorrent… en requestFor; devuelve ruta y payload para el guardado, sin enviar HTTP
                 * desde esta función. Entradas: ninguna; usa su cierre léxico. Depende de trim.
                 */
                () => ['/api/ui/system/qbittorrent', { qbittorrent_url: values.qbittorrent_url?.trim(), qbittorrent_user: values.qbittorrent_user?.trim(), qbittorrent_password: values.qbittorrent_password?.trim() }],
            advanced:
                /*
                 * Construye el contrato local ['/api/ui/system/advanced', { is_enabled:
                 * values.ai_is_enabled, is_automated: values.ai_is_automated }] en requestFor; devuelve
                 * ruta y payload para el guardado, sin enviar HTTP desde esta función. Entradas:
                 * ninguna; usa su cierre léxico.
                 */
                () => ['/api/ui/system/advanced', { is_enabled: values.ai_is_enabled, is_automated: values.ai_is_automated }],
            images:
                /*
                 * Construye el contrato local ['/api/ui/artwork/settings', { mode: values.artwork_mode
                 * }] en requestFor; devuelve ruta y payload para el guardado, sin enviar HTTP desde esta
                 * función. Entradas: ninguna; usa su cierre léxico.
                 */
                () => ['/api/ui/artwork/settings', { mode: values.artwork_mode }]
        };
        if (section === 'ai') return ['/api/ui/ai/config', { provider: values.ai_provider, model_name: values.ai_model.trim(), api_key: values.ai_key.trim(), base_url: values.ai_url.trim(), rpm_limit: quota('ai_rpm'), tpm_limit: quota('ai_tpm'), rpd_limit: quota('ai_rpd') }];
        return routes[section]();
    }
    /* Guarda solo bloques modificados secuencialmente. Cada acuse avanza SU
       baseline; errores conservan ediciones y se resumen sin HTML remoto. No
       promete atomicidad entre endpoints. Bloquea controles durante el envío;
       también contrasta valores antes de aplicar máscaras/normalización tardías. */
    async function save() {
        if (saving) return;
        const changed = Object.keys(fields).filter(dirty);
        if (!changed.length) return;
        const failures = [], successes = [];
        let aiFailed = false;
        saving = true;
        root.setAttribute('aria-busy', 'true');
        const controls = root.querySelectorAll('input:not([readonly]), select');
        for (const control of controls) control.disabled = true;
        refresh();
        try {
            for (const section of changed) {
                const submitted = read(section);
                try {
                    if (section === 'advanced' && aiFailed && submitted.ai_is_enabled) throw new Error('Guarda la conexión IA antes de activarla.');
                    const [path, payload] = requestFor(section, submitted);
                    const response = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
                    const data = await response.json();
                    if (!response.ok || !data.success) throw new Error(data.error || data.detail || 'No se pudo guardar.');
                    const confirmed = { ...submitted };
                    if (section === 'sonarr') { confirmed.sonarr_url = data.url; confirmed.sonarr_key = submitted.sonarr_url.trim() ? '********' : ''; }
                    if (section === 'radarr') { confirmed.radarr_url = data.url; confirmed.radarr_key = submitted.radarr_url.trim() ? '********' : ''; }
                    if (section === 'qbittorrent') confirmed.qbittorrent_password = submitted.qbittorrent_password ? '********' : '';
                    if (section === 'ai' && submitted.ai_key && submitted.ai_key !== '********') confirmed.ai_key = '********';
                    for (const id of fields[section]) {
                        const node = document.getElementById(id);
                        const current = node.type === 'checkbox' ? node.checked : node.value;
                        if (current === submitted[id]) {
                            if (node.type === 'checkbox') node.checked = confirmed[id];
                            else node.value = confirmed[id];
                        }
                    }
                    baseline.set(section, confirmed);
                    successes.push(labels[section]);
                } catch (error) {
                    if (section === 'ai') aiFailed = true;
                    failures.push(`${labels[section]}: ${typeof error.message === 'string' ? error.message : 'Error de conexión.'}`);
                }
            }
        } finally {
            saving = false;
            root.removeAttribute('aria-busy');
            for (const control of controls) control.disabled = false;
            refresh();
            window.KitsunarrHealth?.refresh(true);
        }
        const message = [successes.length ? `Guardado: ${successes.join(', ')}.` : '', ...failures].filter(Boolean).join(' ');
        document.getElementById('settings_save_status').textContent = message;
        showToast(message, !failures.length);
    }
    /* Alterna ajustes existentes avanzados, sin modificar valores ni guardarlos. */
    function toggleAdvanced() {
        const button = document.getElementById('settings_advanced_toggle');
        const expanded = button.getAttribute('aria-pressed') !== 'true';
        button.setAttribute('aria-pressed', String(expanded));
        for (const node of root.querySelectorAll('[data-settings-advanced]')) node.hidden = !expanded;
    }
    /* Advierte al cerrar con cambios, sin registrar texto ni enviar formularios. */
    function beforeLeave(event) {
        if (Object.keys(fields).some(dirty)) { event.preventDefault(); event.returnValue = ''; }
    }
    for (const section of Object.keys(fields)) baseline.set(section, read(section));
    root.addEventListener('input', refresh);
    root.addEventListener('change', refresh);
    document.getElementById('settings_save_all').addEventListener('click', save);
    document.getElementById('settings_advanced_toggle').addEventListener('click', toggleAdvanced);
    window.addEventListener('beforeunload', beforeLeave);
    window.KitsunarrSettings = { refresh, dirty, save };
    refresh();
})();
