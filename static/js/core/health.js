/* Utilidades de vistas neutrales y diagnóstico local. Sin storage ni proveedores remotos. */
(() => {
    'use strict';
    const notices = document.getElementById('health_notices');
    const summary = document.getElementById('health_summary');
    const toggle = document.getElementById('health_toggle');
    const panel = document.getElementById('health_panel');
    let controller = null;
    let lastRead = 0;
    const requests = new Set();
    const messages = {
        not_in_library: 'La serie ya no aparece en Sonarr. Consulta de nuevo para elegir dónde guardarla.',
        busy: 'Hay otra operación en curso. Espera y vuelve a intentarlo.',
        changed: 'Los datos o la configuración cambiaron. Recarga antes de reintentar.',
        not_found: 'No se encontró esa serie en Sonarr. Se conserva la copia local.',
        sonarr_url_missing: 'Configura la URL de Sonarr en Ajustes.',
        sonarr_key_missing: 'Configura la API key de Sonarr en Ajustes.',
        auth: 'Sonarr rechazó el acceso. Revisa API key y permisos.',
        timeout: 'Sonarr no respondió a tiempo. Se conserva la copia local.',
        unavailable: 'No se pudo contactar con Sonarr. Se conserva la copia local.',
        protocol: 'La respuesta no corresponde al formato esperado de Sonarr. Revisa su URL.',
        configuration: 'Revisa la configuración guardada de Sonarr.',
    };
    /* Fecha UTC SQLite/ISO mostrada localmente. No convierte ausencia en una fecha inventada. */
    function date(value) {
        if (!value) return 'sin comprobar';
        const raw = String(value);
        const parsed = new Date(/(?:Z|[+-]\d\d:\d\d)$/.test(raw) ? raw : raw + 'Z');
        return Number.isFinite(parsed.getTime()) ? parsed.toLocaleString('es-ES') : 'fecha desconocida';
    }
    /* Procedencia y antigüedad de metadatos, sin inferir conexión viva ni idioma. */
    function provenance(row) {
        const source = {sonarr_library: 'Biblioteca Sonarr', sonarr_lookup: 'Consulta Sonarr · fuera de su biblioteca', imported: 'Importado · pendiente de verificar'}[row.origin] || 'Sin verificar';
        const raw = row.metadata_synced_at;
        const parsed = raw ? new Date(/(?:Z|[+-]\d\d:\d\d)$/.test(raw) ? raw : raw + 'Z').getTime() : NaN;
        const stale = !Number.isFinite(parsed) || Date.now() - parsed >= 86400000 || parsed > Date.now();
        return `${source} · ${stale ? 'metadatos pendientes de refrescar' : 'copia local reciente'} · ${date(raw)}`;
    }
    /* Estados persistidos finitos. Nunca etiqueta la normalización como IA si fue determinista. */
    function state(value) {
        return {pending: 'Pendiente', ready: 'Listo', candidates: 'Revisar candidatos', not_found: 'No encontrado', blocked: 'Revisión necesaria', transient_error: 'Error temporal'}[value] || 'Sin estado';
    }
    /* Procedencia de la decisión, independiente del estado y del uso de IA.
       Una importación no se etiqueta como decisión automática recién verificada. */
    function source(value) {
        return {manual: 'Manual', automatic: 'Automática', imported: 'Importada'}[value] || 'Sin procedencia';
    }
    /* Fetch privado con plazo acotado y errores locales. 401 dirige únicamente a login fijo.
       No muestra cuerpos/errores arbitrarios. Un timeout de escritura exige recargar: puede haber commit. */
    async function request(url, options = {}) {
        if (requests.size >= 8) throw new Error(messages.busy);
        const abort = new AbortController();
        requests.add(abort);
        const timer = setTimeout(
            /*
             * Ejecuta abort.abort() al activarse setTimeout en request; usa el estado capturado y la
             * cancelación queda en el controlador dueño del temporizador. Entradas: ninguna; usa su
             * cierre léxico. Depende de abort.
             */
            () => abort.abort(), 200000);
        try {
            const response = await fetch(url, {...options, signal: abort.signal, cache: 'no-store'});
            if (response.status === 401) { window.location.assign('/login'); throw new Error('La sesión ha caducado.'); }
            const data = await response.json();
            if (!response.ok || data.success === false) throw new Error(messages[data.code] || 'No se pudo confirmar la operación. Recarga y revisa la configuración o los eventos.');
            return data;
        } catch (error) {
            if (error.name === 'AbortError') throw new Error('Se agotó la espera. Recarga el estado antes de repetir una operación.');
            if (Object.values(messages).includes(error.message) || error.message === 'La sesión ha caducado.' || error.message === 'No se pudo confirmar la operación. Recarga y revisa la configuración o los eventos.') throw error;
            throw new Error('No se pudo obtener una respuesta válida de KITSUNARR.');
        } finally { clearTimeout(timer); requests.delete(abort); }
    }
    /* Proyección compacta de avisos y última sonda. Solo texto y clases cerradas;
       sin enlaces remotos, pruebas nuevas ni inferir conectividad en este instante.
       Los contadores omiten ceros; conserva códigos/fechas completos en la API. */
    function render(data) {
        notices.replaceChildren();
        for (const item of data.notices || []) {
            const p = document.createElement('p');
            p.className = 'notification-notice';
            p.dataset.severity = item.severity === 'error' ? 'error' : 'warning';
            p.textContent = item.message;
            notices.appendChild(p);
        }
        if (!data.notices.length) notices.textContent = 'Todo configurado. Sin avisos.';
        const tests = document.getElementById('health_tests');
        tests.replaceChildren();
        for (const name of ['indexer', 'sonarr', 'qbittorrent', 'ai']) {
            const item = (data.connection_checks || {})[name];
            const p = document.createElement('article');
            p.className = 'notification-check';
            p.dataset.severity = item?.success ? 'ok' : !item || ['disabled', 'not_configured'].includes(item.code) ? 'idle' : 'warning';
            const labels = {indexer: 'Indexador', sonarr: 'Sonarr', qbittorrent: 'qBittorrent', ai: 'IA'};
            const codes = {disabled: 'Desactivada', not_configured: 'Sin configurar', busy: 'Ocupado; pendiente de prueba', changed: 'Configuración modificada', auth: 'Acceso rechazado', rate_limited: 'Límite de peticiones', protocol: 'Respuesta incompatible', timeout: 'Tiempo de espera agotado', configuration: 'Configuración incompleta', sonarr_url_missing: 'Falta la URL', sonarr_key_missing: 'Falta la API key', model: 'Modelo no disponible', sonarr_endpoint: 'Revisa la URL', tracker_failed: 'Prueba del indexador fallida', tracker_unavailable: 'El tracker no responde (caída o mantenimiento)'};
            const version = name === 'sonarr' && /^\d+(?:\.\d+){1,3}$/.test(item?.version || '') ? ` ${item.version}` : '';
            const title = document.createElement('strong'); title.textContent = labels[name];
            const detail = document.createElement('p');
            detail.textContent = !item ? 'Primera comprobación pendiente' : item.success ? `Conexión correcta con ${labels[name]}${version}` : codes[item.code] || 'No se pudo conectar';
            const time = document.createElement('time'); time.textContent = item ? date(item.checked_at) : '—';
            if (item?.checked_at) time.dateTime = item.checked_at;
            p.append(title, detail, time);
            tests.appendChild(p);
        }
        const work = document.getElementById('health_work');
        work.replaceChildren();
        for (const [domain, label] of Object.entries({identity: 'Identidad', normalization: 'Normalización'})) {
            const counts = Object.entries((data.work || {})[domain] || {}).filter(
                /*
                 * Selecciona los elementos que cumplen count > 0 en render; devuelve el predicado sin
                 * sustituir la colección de origen.
                 */
                ([, count]) => count > 0).map(
                /*
                 * Proyecta cada entrada como `${state(key)}: ${count}` en render; devuelve el valor que
                 * formará la nueva colección.
                 */
                ([key, count]) => `${state(key)}: ${count}`);
            if (!counts.length) continue;
            const row = document.createElement('p'); row.textContent = `${label} · ${counts.join(' · ')}`; work.appendChild(row);
        }
        if (!work.children.length) work.textContent = 'Sin tareas pendientes.';
        summary.textContent = data.notices.length ? `Notificaciones · ${data.notices.length}` : 'Sin avisos';
        indicator(data.notices.some(
            /*
             * Comprueba si al menos un elemento satisfacen item.severity === 'error' en render;
             * devuelve una condición lógica.
             */
            item => item.severity === 'error') ? 'error' : data.notices.length ? 'warning' : 'ok', summary.textContent);
    }
    /* Resumen de la consulta de últimas subidas de un indexador: intervalo, última y
       próxima consulta, y el fallo si lo hubo. Texto plano con fechas locales. Lo usan
       el indicador de la cabecera y la página de últimas subidas. */
    function feedText(feed) {
        const failure = {unavailable: 'El tracker no respondió', failed: 'La última consulta falló'}[feed.error];
        return [failure, `Consulta cada ${feed.interval_hours} h`,
            feed.checked_at ? `última: ${date(feed.checked_at)}` : 'primera consulta pendiente',
            feed.next_check_at ? `próxima: ${date(feed.next_check_at)}` : ''].filter(Boolean).join(' · ');
    }
    /* Indicador RSS de la cabecera: verde con la última consulta correcta, naranja si
       falló y gris sin indexador o sin primera consulta. Recibe los estados de read_health.
       Solo cambia atributos; la usa refresh. */
    function rss(feeds) {
        const item = document.getElementById('rss_indicator');
        if (!item) return;
        const failed = feeds.some(
            /* Comprueba si la última consulta del indexador falló. */
            feed => feed.error);
        const ready = feeds.length > 0 && feeds.every(
            /* Comprueba si el indexador ya tiene una consulta correcta. */
            feed => feed.checked_at);
        item.dataset.severity = failed ? 'warning' : ready ? 'ok' : 'idle';
        item.title = feeds.map(
            /* Convierte el estado de cada indexador en una línea. */
            feed => `RSS de ${feed.name} · ${feedText(feed)}`).join('\n') || 'RSS: no hay indexadores activos';
        item.setAttribute('aria-label', item.title);
    }
    /* Semáforo siempre visible: rojo esencial, naranja aviso/error de lectura,
       verde sin avisos. Texto accesible evita comunicar estado solo por color. */
    function indicator(severity, label) {
        if (!toggle) return;
        toggle.dataset.severity = severity;
        toggle.setAttribute('aria-label', `Notificaciones: ${label}`);
        toggle.title = label;
    }
    /* Diálogo grande nativo: foco confinado por navegador, Escape y cierre
       restauran disparador. No modifica los avisos independientes de versiones. */
    function openNotifications(open, restore = false) {
        if (!panel || !toggle) return;
        if (open && !panel.open) panel.showModal();
        else if (!open && panel.open) panel.close();
        toggle.setAttribute('aria-expanded', String(open));
        if (open) document.getElementById('health_close').focus();
        else if (restore) toggle.focus();
    }
    let checkTimer = null;
    /* Lectura local; mientras existe una ronda de pruebas consulta su avance.
       Sin solapamiento ni polling permanente; pagehide aborta y elimina timer. */
    async function refresh(force = false) {
        if (!notices || controller || (!force && Date.now() - lastRead < 5000)) return;
        controller = new AbortController();
        const timer = setTimeout(
            /*
             * Ejecuta controller?.abort() al activarse setTimeout en refresh; usa el estado
             * capturado y la cancelación queda en el controlador dueño del temporizador. Entradas:
             * ninguna; usa su cierre léxico. Depende de abort.
             */
            () => controller?.abort(), 15000);
        try {
            const response = await fetch('/api/ui/system/health' + (force ? '?refresh=true' : ''), {signal: controller.signal, cache: 'no-store'});
            if (response.status === 401) { summary.textContent = 'Estado no disponible · sesión caducada'; indicator('warning', summary.textContent); return; }
            if (!response.ok) throw new Error();
            const data = await response.json();
            render(data); rss(data.recent_feeds || []); lastRead = Date.now();
            const button = document.getElementById('health_refresh');
            button.disabled = Boolean(data.checks_running);
            button.textContent = data.checks_running ? 'Comprobando conexiones…' : 'Actualizar estado';
            clearTimeout(checkTimer);
            if (data.checks_running) checkTimer = setTimeout(
                /*
                 * Ejecuta refresh(true) al activarse setTimeout en refresh; usa el estado capturado y la
                 * cancelación queda en el controlador dueño del temporizador. Entradas: ninguna; usa su
                 * cierre léxico. Depende de refresh.
                 */
                () => refresh(true), 3000);
        } catch (_) {
            summary.textContent = 'Estado local no disponible · pulsa Actualizar'; indicator('warning', summary.textContent);
            document.getElementById('health_refresh').disabled = false;
        }
        finally { clearTimeout(timer); controller = null; }
    }
    window.KitsunarrUI = {request, date, provenance, state, source, feedText};
    window.KitsunarrHealth = {refresh};
    window.addEventListener('pagehide',
        /*
         * Navegar fuera cancela como máximo ocho requests UI; no cancela jobs compartidos,
         * cuyo supervisor conserva la propiedad del trabajo servidor. Entradas: ninguna; usa su
         * cierre léxico. Depende de abort.
         */
        () => { for (const abort of requests) abort.abort(); });
    if (notices) {
        if (toggle) {
            toggle.addEventListener('click',
                /*
                 * Disparador y cierre nominales; no handlers construidos con datos. Entradas: ninguna;
                 * usa su cierre léxico. Depende de openNotifications.
                 */
                () => openNotifications(!panel.open));
            document.getElementById('health_close').addEventListener('click',
                /*
                 * Atiende el evento click de notificaciones y diagnósticos; actualiza la operación local
                 * mediante los helpers indicados y el estado capturado. Entradas: ninguna; usa su cierre
                 * léxico. Depende de openNotifications.
                 */
                () => openNotifications(false, true));
            panel.addEventListener('cancel',
                /*
                 * Escape usa evento nativo y conserva coherencia ARIA/foco. Entradas: event. Depende de
                 * preventDefault, openNotifications.
                 */
                event => { event.preventDefault(); openNotifications(false, true); });
        }
        /* Lecturas locales explícitas o al volver a la ventana; no sondas de proveedores. */
        document.getElementById('health_refresh').addEventListener('click',
            /*
             * POST solo explícito: inicia sondas habilitadas; GET sigue siendo local. No cierra
             * diálogo ni cancela ronda compartida al navegar. Entradas: event. Depende de request,
             * refresh, clearTimeout, setTimeout. Puede enviar HTTP mediante el transporte local;
             */
            async event => {
            const button = event.currentTarget;
            button.disabled = true;
            try {
                await request('/api/ui/system/health/check', {method: 'POST'});
                await refresh(true);
                clearTimeout(checkTimer);
                checkTimer = setTimeout(
                    /*
                     * Ejecuta refresh(true) al activarse setTimeout de notificaciones y diagnósticos; usa el
                     * estado capturado y la cancelación queda en el controlador dueño del temporizador.
                     * Entradas: ninguna; usa su cierre léxico. Depende de refresh.
                     */
                    () => refresh(true), 1000);
            } catch (_) { summary.textContent = 'No se pudieron iniciar las pruebas.'; button.disabled = false; }
        });
        window.addEventListener('focus',
            /*
             * Atiende el evento focus de notificaciones y diagnósticos; actualiza la operación local
             * mediante los helpers indicados y el estado capturado. Entradas: ninguna; usa su cierre
             * léxico. Depende de refresh.
             */
            () => refresh());
        window.addEventListener('kitsunarr:configuration-changed',
            /*
             * Atiende el evento kitsunarr:configuration-changed de notificaciones y diagnósticos;
             * actualiza la operación local mediante los helpers indicados y el estado capturado.
             * Entradas: ninguna; usa su cierre léxico. Depende de refresh.
             */
            () => refresh(true));
        window.addEventListener('pagehide',
            /*
             * Atiende el evento pagehide de notificaciones y diagnósticos; actualiza la operación
             * local mediante los helpers indicados y el estado capturado. Entradas: ninguna; usa su
             * cierre léxico. Depende de abort, clearTimeout.
             */
            () => { controller?.abort(); clearTimeout(checkTimer); });
        refresh();
    }
})();
