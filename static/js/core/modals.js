/*
 * BLOQUE PROMPT MAESTRO DE IA
 */

// El prompt maestro se solicita al backend para evitar una copia divergente.

/*
 * BLOQUE MODALES DEL PROMPT DE IA
 */

/*
 * Abre la advertencia previa antes de permitir editar el prompt maestro de IA.
 * Entradas: ninguna; usa su cierre léxico. Dependencias: getElementById, remove.
 * actualiza DOM/controles del ámbito; los fallos no tratados se propagan al caller.
 */
function openPromptWarning() {
    const m = document.getElementById('aiPromptWarningModal');
    if (m) m.classList.remove('hidden');
}

/*
 * Cierra la advertencia previa del editor de prompt. Entradas: ninguna; usa su
 * cierre léxico. Dependencias: getElementById, add. actualiza DOM/controles del
 * ámbito; los fallos no tratados se propagan al caller.
 */
function closePromptWarning() {
    const m = document.getElementById('aiPromptWarningModal');
    if (m) m.classList.add('hidden');
}

/*
 * Abre el editor del prompt personalizado y cierra la advertencia de seguridad.
 * Entradas: ninguna; usa su cierre léxico. Dependencias: closePromptWarning,
 * getElementById, remove. actualiza DOM/controles del ámbito; los fallos no tratados
 * se propagan al caller.
 */
function openPromptEditor() {
    closePromptWarning();
    const m = document.getElementById('aiPromptEditorModal');
    if (m) m.classList.remove('hidden');
}

/*
 * Cierra el editor del prompt personalizado. Entradas: ninguna; usa su cierre
 * léxico. Dependencias: getElementById, add. actualiza DOM/controles del ámbito; los
 * fallos no tratados se propagan al caller.
 */
function closePromptEditor() {
    const m = document.getElementById('aiPromptEditorModal');
    if (m) m.classList.add('hidden');
}

/*
 * Carga el prompt M5 del backend sin guardar; comparte fuente con runtime/lab.
 * Confirmación protege el borrador; error HTTP/JSON conserva texto y muestra
 * aviso fijo. No inserta HTML ni devuelve secretos.
 */
async function loadDefaultPromptExample() {
    const textarea = document.getElementById('custom_prompt_textarea');
    if (!textarea) return;

    if (textarea.value.trim()) {
        const confirmMessage = 'Esto reemplazara el texto actual del editor por el prompt maestro de ejemplo. No se guardara hasta pulsar Aplicar Prompt.';
        const accepted = typeof appConfirm === 'function'
            ? await appConfirm(confirmMessage, 'Cargar ejemplo')
            : window.confirm(confirmMessage);
        if (!accepted) return;
    }

    try {
        const response = await fetch('/api/ui/ai/config');
        const data = await response.json();
        if (!response.ok || !data.success || typeof data.default_prompt !== 'string') throw new Error('prompt');
        textarea.value = data.default_prompt;
    } catch {
        showToast('No se pudo cargar el prompt maestro; se conserva el borrador.', false);
        return;
    }
    textarea.focus();
    if (typeof showToast === 'function') {
        showToast("Prompt maestro cargado como ejemplo editable.");
    }
}

window.loadDefaultPromptExample = loadDefaultPromptExample;

/*
 * Guarda el prompt personalizado que Kitsunarr enviará a la IA para normalizar
 * fichas. Entradas: ninguna; usa su cierre léxico. Dependencias: getElementById,
 * fetch, stringify, json, showToast, closePromptEditor. Puede enviar HTTP mediante
 * el transporte local; captura fallos según el bloque local.
 */
async function saveCustomPrompt() {
    const promptText = document.getElementById('custom_prompt_textarea').value;
    try {
        const res = await fetch('/api/ui/ai/prompt', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ custom_prompt: promptText })
        });
        const data = await res.json();
        if (data.success) {
            showToast("Prompt personalizado guardado correctamente.");
            closePromptEditor();
        } else {
            showToast("Error al guardar el prompt.", false);
        }
    } catch (e) {
        showToast("Error de red.", false);
    }
}

/*
 * Borra el prompt personalizado y restaura el uso del prompt maestro interno.
 * Entradas: ninguna; usa su cierre léxico. Dependencias: appConfirm, getElementById,
 * saveCustomPrompt. actualiza DOM/controles del ámbito; los fallos no tratados se
 * propagan al caller.
 */
async function resetPrompt() {
    const accepted = await appConfirm(
        '¿Borrar tu prompt personalizado y volver al prompt de fábrica?',
        'Confirmar restauración'
    );
    if (!accepted) return;
    document.getElementById('custom_prompt_textarea').value = "";
    await saveCustomPrompt();
}
