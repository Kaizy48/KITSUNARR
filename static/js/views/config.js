
const AI_PROFILE_PRESETS = {
    ollama: [
        { id: 'ollama-local', label: 'Ollama Local', provider: 'ollama', model: 'llama3.1:8b', rpm: 0, tpm: 0, rpd: 0 }
    ],
    openai: [
        { id: 'openai-free', label: 'OpenAI · límites reducidos', provider: 'openai', model: 'gpt-4.1-mini', rpm: 10, tpm: 40000, rpd: 250 },
        { id: 'openai-premium', label: 'OpenAI · límites ampliados', provider: 'openai', model: 'gpt-4.1', rpm: 60, tpm: 300000, rpd: 5000 }
    ],
    gemini: [
        { id: 'gemini-free', label: 'Gemini · límites reducidos', provider: 'gemini', model: 'gemini-2.5-flash', rpm: 15, tpm: 250000, rpd: 500 },
        { id: 'gemini-premium', label: 'Gemini · límites ampliados', provider: 'gemini', model: 'gemini-2.5-pro', rpm: 60, tpm: 1000000, rpd: 5000 }
    ]
};

/*
 * BLOQUE PERFILES DE IA
 */

/*
 * detectar si el modelo configurado coincide con un perfil de IA conocido. Entradas:
 * ninguna; usa su cierre léxico. Depende de getElementById, trim, toLowerCase, find.
 */
function getCurrentAiProfilePreset() {
    const provider = document.getElementById('ai_provider')?.value || '';
    const model = (document.getElementById('ai_model')?.value || '').trim().toLowerCase();
    const list = AI_PROFILE_PRESETS[provider] || [];
    return list.find(
        /*
         * Localiza el primer elemento que cumple p.model.toLowerCase() === model en
         * getCurrentAiProfilePreset; el callback devuelve su coincidencia, sin cambiar el orden.
         */
        p => p.model.toLowerCase() === model) || null;
}
/*
 * Aplica modelo/límites solo al elegir perfil explícitamente. Al renderizar no
 * sustituye cuotas guardadas. Puro DOM, campos editables, sin red ni guardado.
 */
function applySelectedAiProfile(overrideModel = true) {
    const providerEl = document.getElementById('ai_provider');
    const profileEl = document.getElementById('ai_profile');
    const modelEl = document.getElementById('ai_model');
    const rpmEl = document.getElementById('ai_rpm');
    const tpmEl = document.getElementById('ai_tpm');
    const rpdEl = document.getElementById('ai_rpd');
    if (!providerEl || !profileEl || !modelEl || !rpmEl || !tpmEl || !rpdEl) return;

    const provider = providerEl.value;
    const selected = profileEl.value;
    const preset = (AI_PROFILE_PRESETS[provider] || []).find(
        /*
         * Localiza el primer elemento que cumple p.id === selected en applySelectedAiProfile; el
         * callback devuelve su coincidencia, sin cambiar el orden.
         */
        p => p.id === selected);

    if (preset && overrideModel) {
        modelEl.value = preset.model;
        rpmEl.value = preset.rpm;
        tpmEl.value = preset.tpm;
        rpdEl.value = preset.rpd;
        rpmEl.readOnly = false;
        tpmEl.readOnly = false;
        rpdEl.readOnly = false;
    } else {
        rpmEl.readOnly = false;
        tpmEl.readOnly = false;
        rpdEl.readOnly = false;
    }
}
/*
 * pintar los perfiles de IA disponibles segun el proveedor seleccionado. Entradas:
 * ninguna; usa su cierre léxico. Depende de getElementById, forEach, createElement,
 * appendChild, Custom, getCurrentAiProfilePreset.
 */
function renderAiProfiles() {
    const providerEl = document.getElementById('ai_provider');
    const profileEl = document.getElementById('ai_profile');
    if (!providerEl || !profileEl) return;

    const provider = providerEl.value;
    const options = AI_PROFILE_PRESETS[provider] || [];
    profileEl.innerHTML = '';

    options.forEach(
        /*
         * Recorre los elementos en renderAiProfiles para actualizar el estado capturado; no
         * construye otra colección ni consume el valor de retorno. Entradas: p. Depende de
         * createElement, appendChild.
         */
        p => {
        const opt = document.createElement('option');
        opt.value = p.id;
        opt.innerText = p.label;
        profileEl.appendChild(opt);
    });

    const customOpt = document.createElement('option');
    customOpt.value = 'custom';
    customOpt.innerText = 'Custom (manual)';
    profileEl.appendChild(customOpt);

    const matched = getCurrentAiProfilePreset();
    profileEl.value = matched ? matched.id : 'custom';
    applySelectedAiProfile(false);
}

/*
 * BLOQUE CLAVE API Y REINICIO
 */

/*
 * copiar la clave Torznab de KITSUNARR al portapapeles. Entradas: ninguna; usa su cierre
 * léxico. Depende de getElementById, select, execCommand, showToast.
 */
function copyApiKey() {
    const input = document.getElementById('api_key_display');
    if (!input) return;
    input.select();
    document.execCommand('copy');
    showToast("Clave API copiada al portapapeles");
}
/*
 * mostrar el aviso de reinicio del servidor. Entradas: ninguna; usa su cierre léxico.
 * Depende de getElementById, remove.
 */
function openRestartModal() {
    const m = document.getElementById('restartModal');
    if (m) m.classList.remove('hidden');
}
/*
 * regenerar la clave API de KITSUNARR y sincronizarla con aplicaciones externas.
 * Entradas: restart. Depende de fetch, json, showToast, setTimeout, reload. Puede enviar
 * HTTP mediante el transporte local;
 */
async function executeRegenerate(restart) {
    try {
        const res = await fetch('/api/ui/system/apikey/regenerate', { method: 'POST' });
        const data = await res.json();

        if (data.success) {
            let msg = "Clave generada correctamente.";
            if (data.sonarr_synced) msg += " Sonarr auto-actualizado.";
            if (data.radarr_synced) msg += " Radarr auto-actualizado.";

            showToast(msg);

            if (restart) {
                setTimeout(
                    /*
                     * Ejecuta showToast("Reiniciando el servidor...") al activarse setTimeout en
                     * executeRegenerate; usa el estado capturado y la cancelación queda en el controlador
                     * dueño del temporizador. Entradas: ninguna; usa su cierre léxico. Depende de showToast.
                     */
                    () => showToast("Reiniciando el servidor..."), 1000);
                await fetch('/api/ui/system/restart', { method: 'POST' });
                setTimeout(
                    /*
                     * Ejecuta window.location.reload() al activarse setTimeout en executeRegenerate; usa el
                     * estado capturado y la cancelación queda en el controlador dueño del temporizador.
                     * Entradas: ninguna; usa su cierre léxico. Depende de reload.
                     */
                    () => window.location.reload(), 3000);
            } else {
                setTimeout(
                    /*
                     * Ejecuta window.location.reload() al activarse setTimeout en executeRegenerate; usa el
                     * estado capturado y la cancelación queda en el controlador dueño del temporizador.
                     * Entradas: ninguna; usa su cierre léxico. Depende de reload.
                     */
                    () => window.location.reload(), 2000);
            }
        }
    } catch (e) {
        showToast("Error de red al intentar regenerar la clave.", false);
    }
}

/*
 * Abre aviso local antes de activar IA, sin consultar TVDB ni otro proveedor.
 * Recibe evento de checkbox, revierte provisionalmente su marca y explica el
 * contrato de Sonarr y del worker; confirmar marca cambios pendientes; solo Guardar los persiste.
 */
async function handleAIToggleClick(event) {
    const checkbox = event.target;
    if (checkbox.checked) {
        checkbox.checked = false;
        const m = document.getElementById('aiWarningModal');
        const warningBox = document.getElementById('ai_tvdb_warning');

        if (warningBox) {
            warningBox.classList.remove('hidden');
            warningBox.className = 'text-sm text-yellow-500 border border-purple-800 p-3 rounded mb-6';
            warningBox.textContent = 'La IA es opcional: solo puede elegir entre candidatos acreditados por Sonarr. No añade series ni decide temporadas sin evidencia. Revisa el estado y requisitos de Sonarr antes de activarla.';
        }

        if (m) m.classList.remove('hidden');
    } else {
        window.KitsunarrSettings?.refresh();
    }
}
/*
 * Confirma la selección de IA en el formulario y marca cambios pendientes;
 * no hace red, no guarda ni consume cuota. Depende del controlador de Ajustes.
 */
function confirmAIEnable() {
    const m = document.getElementById('aiWarningModal');
    if (m) m.classList.add('hidden');
    document.getElementById('ai_is_enabled').checked = true;
    window.KitsunarrSettings?.refresh();
}
/*
 * cancelar la activacion de IA desde el aviso de configuracion. Entradas: ninguna; usa
 * su cierre léxico. Depende de getElementById, add.
 */
function cancelAIEnable() {
    const m = document.getElementById('aiWarningModal');
    if (m) m.classList.add('hidden');
    document.getElementById('ai_is_enabled').checked = false;
}

/*
 * BLOQUE CONFIGURACION DEL PROVEEDOR IA
 */

/*
 * Muestra solo credencial cloud o URL local según proveedor. Los límites
 * permanecen editables para todos, sin autoguardado ni consumo de cuota.
 */
function toggleAIFields() {
    const provider = document.getElementById('ai_provider');
    if (!provider) return;

    const keyContainer = document.getElementById('ai_key_container');
    const urlContainer = document.getElementById('ai_url_container');
    const limitsContainer = document.getElementById('ai_limits_container');

    if (provider.value === 'ollama') {
        keyContainer.classList.add('hidden');
        urlContainer.classList.remove('hidden');
        if (limitsContainer) limitsContainer.classList.remove('hidden');
    } else {
        keyContainer.classList.remove('hidden');
        urlContainer.classList.add('hidden');
        if (limitsContainer) limitsContainer.classList.remove('hidden');
    }
    renderAiProfiles();
}
/* Lee consumo y pausa local del modelo seleccionado. Consultar no consume
   inferencia ni modifica cuotas, tampoco al recibir un evento change/blur.
   Descarta respuestas de otro modelo/proveedor y conserva el formulario ante
   error de red. Depende del DTO model_limits del backend. */
async function loadLimitsForSelectedModel() {
    const providerEl = document.getElementById('ai_provider');
    const modelEl = document.getElementById('ai_model');
    if (!providerEl || !modelEl) return;

    const provider = providerEl.value.trim();
    const model = modelEl.value.trim();
    if (!provider || !model) return;

    try {
        const res = await fetch(`/api/ui/ai/model_limits?provider=${encodeURIComponent(provider)}&model_name=${encodeURIComponent(model)}`);
        const data = await res.json();
        if (!data.success || !data.limits
                || providerEl.value.trim() !== provider || modelEl.value.trim() !== model) return;

        const s = data.stats || {};
        const rpmUsed = document.getElementById('ai_stats_rpm_used');
        const tpmUsed = document.getElementById('ai_stats_tpm_used');
        const rpdUsed = document.getElementById('ai_stats_rpd_used');
        const windowEl = document.getElementById('ai_stats_window');
        const dayEl = document.getElementById('ai_stats_day');
        const runtimeStateEl = document.getElementById('ai_model_runtime_state');
        const runtimeUntilEl = document.getElementById('ai_model_runtime_until');
        if (rpmUsed) rpmUsed.innerText = `${s.minute_requests ?? 0} / ${data.limits.rpm_limit || 'sin límite'}`;
        if (tpmUsed) tpmUsed.innerText = `${s.minute_tokens ?? 0} / ${data.limits.tpm_limit || 'sin límite'}`;
        if (rpdUsed) rpdUsed.innerText = `${s.daily_count ?? 0} / ${data.limits.rpd_limit || 'sin límite'}`;
        if (windowEl) windowEl.innerText = s.minute_window_start || 'Sin actividad reciente';
        if (dayEl) dayEl.innerText = s.daily_date || 'Sin actividad';

        const b = data.backoff || { status: 'active' };
        if (runtimeStateEl) {
            if (b.status === 'paused') {
                runtimeStateEl.innerText = 'En pausa';
                runtimeStateEl.className = 'text-yellow-400 font-bold';
            } else {
                runtimeStateEl.innerText = 'Activo';
                runtimeStateEl.className = 'text-green-400 font-bold';
            }
        }
        if (runtimeUntilEl) {
            if (b.status === 'paused' && b.until_iso) {
                const dt = new Date(b.until_iso);
                const hhmm = dt.toLocaleString('es-ES', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' });
                runtimeUntilEl.innerText = `hasta ${hhmm}`;
            } else {
                runtimeUntilEl.innerText = '';
            }
        }
    } catch (e) {
    }
}
/* Confirma reinicio explícito de contadores del backend y refresca solo consumo,
   sin tocar límites editados ni inferir. Error conserva formulario/contadores
   visibles; el endpoint controla la transacción y no borra configuración. */
async function resetAIQuota() {
    const accepted = await appConfirm(
        '¿Seguro que quieres reiniciar a 0 los contadores diarios y ventanas por modelo de IA?',
        'Confirmar reinicio de cuota IA'
    );
    if (!accepted) return;

    try {
        const res = await fetch('/api/ui/ai/reset_quota', { method: 'POST' });
        const data = await res.json();
        if (res.ok && data.success) {
            showToast("Contadores de IA reiniciados correctamente.");
            await loadLimitsForSelectedModel();
        } else {
            showToast("Error al reiniciar la cuota.", false);
        }
    } catch (e) {
        showToast("Error de red al conectar con el servidor interno.", false);
    }
}

/*
 * BLOQUE INICIALIZACION
 */

document.addEventListener('DOMContentLoaded',
    /*
     * Al montar Ajustes, enlaza cambios de proveedor, perfil y modelo y carga
     * perfiles/límites mediante renderAiProfiles y loadLimitsForSelectedModel. No
     * guarda configuración; los handlers delegan diagnóstico y control de errores a
     * sus helpers.
     */
    () => {
    const providerEl = document.getElementById('ai_provider');
    const modelEl = document.getElementById('ai_model');
    const profileEl = document.getElementById('ai_profile');
    if (providerEl) {
        providerEl.addEventListener('change',
            /*
             * Atiende el evento change de configuración de integraciones; actualiza la operación
             * local mediante los helpers indicados y el estado capturado. Entradas: ninguna; usa su
             * cierre léxico. Depende de toggleAIFields, loadLimitsForSelectedModel.
             */
            async () => {
            toggleAIFields();
            await loadLimitsForSelectedModel();
        });
    }
    if (profileEl) {
        profileEl.addEventListener('change',
            /*
             * Atiende el evento change de configuración de integraciones; actualiza la operación
             * local mediante los helpers indicados y el estado capturado. Entradas: ninguna; usa su
             * cierre léxico. Depende de applySelectedAiProfile, refresh, loadLimitsForSelectedModel.
             */
            () => {
            applySelectedAiProfile(true);
            window.KitsunarrSettings?.refresh();
            loadLimitsForSelectedModel();
        });
    }
    if (modelEl) {
        modelEl.addEventListener('change', loadLimitsForSelectedModel);
        modelEl.addEventListener('blur', loadLimitsForSelectedModel);
    }
    renderAiProfiles();
    loadLimitsForSelectedModel();
});

/*
 * BLOQUE INTEGRACIONES ARR
 */

/*
 * Sincroniza Radarr mediante ruta legacy; Sonarr delega en registro separado.
 * Lee formulario, hace HTTP y muestra toast; captura errores de red sin exponer
 * credenciales. Depende de sonarrAction/fetch/showToast, no persiste en storage.
 */
async function syncApp(type) {
    if (type === 'sonarr') return sonarrAction('register');
    if (window.KitsunarrSettings && (window.KitsunarrSettings.dirty('general') || window.KitsunarrSettings.dirty('radarr'))) {
        showToast('Guarda la URL interna y la conexión Radarr antes de registrar.', false);
        return;
    }
    const url = document.getElementById(`${type}_url`).value.trim();
    const key = document.getElementById(`${type}_key`).value.trim();
    const internalUrl = document.getElementById('kitsunarr_internal_url').value.trim();

    if (!url || !key) {
        showToast(`Introduce la URL y API Key de ${type}`, false);
        return;
    }

    showToast(`Sincronizando con ${type}...`);
    try {
        const res = await fetch(`/api/ui/system/sync/${type}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url: url, api_key: key, internal_url: internalUrl })
        });
        const data = await res.json();
        if (data.success) {
            const appName = type.charAt(0).toUpperCase() + type.slice(1);
            showToast(data.warning ? `${appName} sincronizado con advertencia: ${data.warning}` : `${appName} sincronizado correctamente.`);
        } else {
            showToast(`Error: ${data.error}`, false);
        }
    } catch (e) {
        showToast("Error de red", false);
    }
}

/* ------------------------------------------------------------
 * Ejecuta una acción Sonarr cerrada: test solo consulta status,
 * register usa configuración guardada y requiere confirmación. Bloquea botones
 * durante la operación; errores visibles por textContent/toast, nunca innerHTML.
 * fetch JSON autenticado por sesión; no guarda secretos en storage ni logs.
 * El bloqueo de Registrar por cambios pendientes no bloquea Probar: se permite
 * diagnosticar el formulario antes de guardarlo, sin solapar pruebas activas.
 * ------------------------------------------------------------ */
async function sonarrAction(action) {
    const paths = { test: '/sonarr/test', register: '/sonarr/register' };
    if (!Object.prototype.hasOwnProperty.call(paths, action)) return;
    if (action === 'register' && typeof window !== 'undefined' && window.KitsunarrSettings
            && (window.KitsunarrSettings.dirty('general') || window.KitsunarrSettings.dirty('sonarr'))) {
        showToast('Guarda la URL interna y la conexión Sonarr antes de registrar.', false);
        return;
    }
    const buttons = document.querySelectorAll('[data-sonarr-action]');
    for (const button of buttons) {
        if (button.disabled && (action === 'register' || button.id !== 'settings_register_sonarr')) return;
    }
    const status = document.getElementById('sonarr_connection_status');
    for (const button of buttons) button.disabled = true;
    try {
        if (action === 'register' && !await appConfirm(
            'Se usará la conexión y URL interna GUARDADAS, no los cambios pendientes del formulario. Se creará o actualizará el indexador KITSUNARR. Revisa RSS y búsqueda automática en Sonarr para evitar descargas no deseadas durante la beta.',
            'Registrar indexador en Sonarr')) return;
        const options = { method: 'POST', headers: { 'Content-Type': 'application/json' } };
        if (action !== 'register') options.body = JSON.stringify({
            url: document.getElementById('sonarr_url').value.trim(),
            api_key: document.getElementById('sonarr_key').value.trim()
        });
        status.textContent = 'Procesando…';
        const response = await fetch('/api/ui/system' + paths[action], options);
        if (!response.ok) throw new Error('request');
        const data = await response.json();
        if (typeof window !== 'undefined') window.KitsunarrHealth?.refresh(true);
        if (!data.success) {
            status.textContent = data.error || 'No se pudo completar la acción.';
            showToast(status.textContent, false);
            return;
        }
        if (action === 'test') {
            status.textContent = `Conexión correcta con Sonarr ${data.version}. Esta prueba no guarda cambios.`;
        } else {
            status.textContent = data.warning || 'Indexador registrado. Revisa su configuración en Sonarr.';
        }
        showToast(status.textContent, true);
    } catch (_) {
        status.textContent = 'No se pudo completar la acción. Revisa la sesión y la conexión con Kitsunarr.';
        showToast(status.textContent, false);
    } finally {
        for (const button of buttons) button.disabled = false;
        if (typeof window !== 'undefined') window.KitsunarrSettings?.refresh();
    }
}


/*
 * BLOQUE CONFIGURACION QBITTORRENT
 */

/*
 * Prueba formulario qB sin guardarlo. Refresca diagnóstico, muestra resultado
 * seguro de backend y libera botón en finally; no envía torrents al cliente.
 */
async function testQbittorrent() {
    const url = document.getElementById('qbittorrent_url').value.trim();
    const user = document.getElementById('qbittorrent_user').value.trim();
    const pass = document.getElementById('qbittorrent_password').value.trim();

    if (!url || !user || !pass) {
        showToast("Rellena todos los campos para probar la conexión.", false);
        return;
    }

    const btn = document.getElementById('btn_test_qb');
    const originalText = btn.innerHTML;
    btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin text-blue-400"></i>';
    btn.disabled = true;

    try {
        const res = await fetch('/api/ui/system/qbittorrent/test', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ qbittorrent_url: url, qbittorrent_user: user, qbittorrent_password: pass })
        });
        const data = await res.json();
        if (typeof window !== 'undefined') window.KitsunarrHealth?.refresh(true);

        if (data.success) {
            showToast("¡Conexión exitosa con qBittorrent!");
        } else {
            showToast(`Error: ${data.error}`, false);
        }
    } catch (e) {
        showToast("Error interno de red", false);
    } finally {
        btn.innerHTML = originalText;
        btn.disabled = false;
    }
}
