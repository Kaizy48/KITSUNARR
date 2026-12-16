/*
 * BLOQUE MODALES DE INDEXADORES
 */

/*
 * Abre el selector para añadir un nuevo indexador a Kitsunarr.
 */
function openSelectorModal() {
    const m = document.getElementById('selectorModal');
    if (m) m.classList.remove('hidden');
}

/*
 * Cierra los modales de selección y configuración de indexadores.
 */
function closeModals() {
    const selector = document.getElementById('selectorModal');
    const config = document.getElementById('configModal');
    if (selector) selector.classList.add('hidden');
    if (config) config.classList.add('hidden');
}

/*
 * Abre el formulario del indexador que indica el botón pulsado mediante sus data-*:
 * identifier y name siempre; auth y hours solo si ya está configurado, y entonces las
 * credenciales vacías conservan las guardadas. Depende de switchTab y showInterval.
 */
function openConfigModal(button) {
    closeModals();
    const { identifier, name, auth, hours } = button.dataset;
    window.currentConfiguringIndexer = identifier;
    window.currentConfiguringIndexerName = name;

    document.getElementById('configModal').classList.remove('hidden');
    document.getElementById('configModalTitle').innerText = `${auth ? 'Configurar' : 'Añadir'}: ${name}`;
    const logo = document.getElementById('configModalLogo');
    logo.classList.toggle('hidden', logo.dataset.identifier !== identifier);

    document.getElementById('indexerForm').reset();
    document.getElementById('saveBtn').innerText = auth ? 'Guardar' : 'Guardar y Probar';
    document.getElementById('keep-credentials').classList.toggle('hidden', !auth);
    switchTab(auth || 'cookie');
    const interval = document.getElementById('interval_hours');
    interval.value = hours || interval.dataset.default;
    showInterval();
}

/*
 * Muestra en horas el intervalo elegido en el control deslizante. La usan el propio
 * control y openConfigModal.
 */
function showInterval() {
    const hours = document.getElementById('interval_hours').value;
    document.getElementById('interval_text').value = `Cada ${hours} h`;
}

/*
 * Cambia entre autenticación por cookie y autenticación por usuario y contraseña.
 */
function switchTab(tabId) {
    document.getElementById('auth_type_input').value = tabId;

    const tabCookie = document.getElementById('tab-cookie');
    const tabLogin = document.getElementById('tab-login');
    const formCookie = document.getElementById('form-cookie');
    const formLogin = document.getElementById('form-login');

    if (tabId === 'cookie') {
        tabCookie.className = "flex-1 py-2 text-sm font-bold text-black transition-all duration-300";
        tabCookie.style.backgroundColor = "var(--accent-yellow)";
        tabLogin.className = "flex-1 py-2 text-sm font-medium text-gray-400 hover:text-white transition-all duration-300";
        tabLogin.style.backgroundColor = "transparent";
        formCookie.classList.remove('hidden');
        formLogin.classList.add('hidden');
    } else if (tabId === 'login') {
        tabLogin.className = "flex-1 py-2 text-sm font-bold text-black transition-all duration-300";
        tabLogin.style.backgroundColor = "var(--accent-yellow)";
        tabCookie.className = "flex-1 py-2 text-sm font-medium text-gray-400 hover:text-white transition-all duration-300";
        tabCookie.style.backgroundColor = "transparent";
        formLogin.classList.remove('hidden');
        formCookie.classList.add('hidden');
    }
}

/*
 * Guarda el acceso y el intervalo del indexador. El servidor prueba la conexión solo si
 * hay credenciales nuevas. La usa el formulario de modal_indexer.html.
 */
async function saveIndexer() {
    if (!window.currentConfiguringIndexer) return;

    const authType = document.getElementById('auth_type_input').value;
    const cookieVal = document.getElementById('cookie_val').value.trim() || null;
    const userVal = document.getElementById('user_val').value.trim() || null;
    const passVal = document.getElementById('pass_val').value || null;

    const interval = Number(document.getElementById('interval_hours').value);

    const identifier = window.currentConfiguringIndexer;
    const name = window.currentConfiguringIndexerName;

    const btn = document.getElementById('saveBtn');
    const originalText = btn.innerHTML;
    btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin mr-2"></i> Guardando...';
    btn.disabled = true;

    try {
        const res = await fetch('/api/ui/indexer', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                identifier: identifier,
                name: name,
                auth_type: authType,
                cookie_string: cookieVal,
                username: userVal,
                password: passVal,
                interval_hours: interval
            })
        });
        const data = await res.json();

        if (data.success) {
            showToast(cookieVal || userVal || passVal
                ? "Indexador guardado y conectado con éxito." : "Cambios guardados.");
            closeModals();
            setTimeout(
                /*
                 * Ejecuta window.location.reload() al activarse setTimeout en saveIndexer; usa el estado
                 * capturado y la cancelación queda en el controlador dueño del temporizador. Entradas:
                 * ninguna; usa su cierre léxico. Depende de reload.
                 */
                () => window.location.reload(), 1000);
        } else {
            const errorMsg = data.error || "No se pudo guardar el indexador.";
            showToast(errorMsg, false);
            btn.innerHTML = originalText;
            btn.disabled = false;
        }
    } catch (e) {
        showToast("Error de red al conectar con el servidor.", false);
        btn.innerHTML = originalText;
        btn.disabled = false;
    }
}

/*
 * Ejecuta un test manual de conexión para el indexador elegido. Distingue el
 * tracker caído (error tracker_unavailable de /api/ui/indexer/test) de una
 * cookie caducada. Solo cambia el icono de estado. Depende de showToast.
 */
async function testIndexer(identifier) {
    const icon = document.getElementById(`status-icon-${identifier}`);
    /*
     * Pinta el icono con las clases y el título recibidos. La usa solo testIndexer.
     */
    const paint = (classes, title) => {
        icon.className = `fa-solid ${classes} text-lg`;
        icon.title = title;
    };

    paint('fa-arrows-rotate fa-spin text-yellow-500', 'Probando conexión');
    showToast("Probando conexión con el tracker...");

    try {
        const res = await fetch(`/api/ui/indexer/test/${identifier}`, { method: 'POST' });
        const data = await res.json();

        if (data.success && data.status === 'ok') {
            paint('fa-earth-americas text-green-500', 'Estado: Online');
            showToast("Conexión exitosa. El indexador funciona.");
        } else {
            paint('fa-earth-americas text-red-500', 'Estado: Error / No Conecta');
            showToast(data.error === 'tracker_unavailable'
                ? "El tracker no responde (caída o mantenimiento). La sesión se conserva."
                : "La conexión falló o la cookie ha expirado.", false);
        }
    } catch (e) {
        paint('fa-earth-americas text-red-500', 'Estado: Error Local');
        showToast("Error de red.", false);
    }
}

/*
 * Elimina un indexador configurado en Kitsunarr tras confirmación del usuario.
 */
async function deleteIndexer(identifier) {
    const accepted = await appConfirm(
        '¿Seguro que quieres eliminar este indexador de Kitsunarr?',
        'Confirmar eliminación'
    );
    if (!accepted) return;
    try {
        const res = await fetch(`/api/ui/indexer/${identifier}`, { method: 'DELETE' });
        const data = await res.json();
        if (data.success) {
            showToast("Indexador eliminado correctamente.");
            setTimeout(
                /*
                 * Ejecuta window.location.reload() al activarse setTimeout en deleteIndexer; usa el
                 * estado capturado y la cancelación queda en el controlador dueño del temporizador.
                 * Entradas: ninguna; usa su cierre léxico. Depende de reload.
                 */
                () => window.location.reload(), 1000);
        } else {
            showToast("Error al eliminar el indexador.", false);
        }
    } catch (e) {
        showToast("Error de red.", false);
    }
}

/*
 * Activa o desactiva un indexador y refresca su estado en la vista.
 */
async function toggleIndexer(identifier) {
    try {
        const res = await fetch(`/api/ui/indexer/${identifier}/toggle`, { method: 'PATCH' });
        const data = await res.json();

        if (data.success) {
            const estado = data.is_enabled ? 'activado' : 'desactivado';
            if (data.is_enabled && data.status === 'error') {
                showToast(`Indexador ${estado}, pero la prueba de conexión falló.`, false);
            } else {
                showToast(`Indexador ${estado} correctamente.`);
            }
            setTimeout(
                /*
                 * Ejecuta window.location.reload() al activarse setTimeout en toggleIndexer; usa el
                 * estado capturado y la cancelación queda en el controlador dueño del temporizador.
                 * Entradas: ninguna; usa su cierre léxico. Depende de reload.
                 */
                () => window.location.reload(), 1000);
        } else {
            showToast("No se pudo cambiar el estado del indexador.", false);
        }
    } catch (e) {
        showToast("Error de red al intentar actualizar el estado.", false);
    }
}
