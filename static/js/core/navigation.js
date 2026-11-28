/*
 * Objetivo: encapsular el estado y los listeners del menú principal sin añadir
 * símbolos al ámbito global compartido de KITSUNARR.
 * Entradas: ninguna; la función se ejecuta al evaluar este script clásico.
 * Salida: ninguna.
 * Efectos: registra la inicialización del sidebar cuando el DOM está disponible.
 * Errores: no captura errores de sintaxis o de registro de eventos del navegador.
 * Dependencias: DOM, matchMedia, localStorage y refreshPosterLayouts opcional.
 */
(function initializeNavigationModule() {
    'use strict';

    const SIDEBAR_STORAGE_KEY = 'kitsunarr_sidebar_collapsed';
    const MOBILE_MEDIA_QUERY = '(max-width: 1023px)';
    const mobileMedia = window.matchMedia(MOBILE_MEDIA_QUERY);

    let elements = null;
    let desktopCollapsed = false;
    let mobileOpen = false;
    let previouslyFocusedElement = null;

    /*
     * Objetivo: recuperar la preferencia de anchura usada exclusivamente en
     * escritorio.
     * Entradas: ninguna.
     * Salida: booleano verdadero solo cuando el valor persistido es "true".
     * Efectos: consulta localStorage sin modificarlo.
     * Errores: si el almacenamiento está bloqueado o no disponible, devuelve false.
     * Dependencias: window.localStorage y SIDEBAR_STORAGE_KEY.
     */
    function readDesktopCollapsedPreference() {
        try {
            return window.localStorage.getItem(SIDEBAR_STORAGE_KEY) === 'true';
        } catch (error) {
            return false;
        }
    }

    /*
     * Objetivo: guardar la preferencia estable del rail de escritorio.
     * Entradas: collapsed, booleano que indica si el rail queda contraído.
     * Salida: ninguna.
     * Efectos: escribe "true" o "false" en localStorage.
     * Errores: ignora fallos de cuota, privacidad o acceso al almacenamiento.
     * Dependencias: window.localStorage y SIDEBAR_STORAGE_KEY.
     */
    function persistDesktopCollapsedPreference(collapsed) {
        try {
            window.localStorage.setItem(SIDEBAR_STORAGE_KEY, String(Boolean(collapsed)));
        } catch (error) {
        }
    }

    /*
     * Objetivo: determinar si la navegación debe comportarse como drawer móvil.
     * Entradas: ninguna.
     * Salida: booleano con el resultado actual de la media query.
     * Efectos: ninguno.
     * Errores: no se esperan después de crear correctamente MediaQueryList.
     * Dependencias: mobileMedia.
     */
    function isMobileViewport() {
        return mobileMedia.matches;
    }

    /*
     * Objetivo: recalcular las cuadrículas de pósters cuando cambia el ancho útil
     * del contenido.
     * Entradas: ninguna.
     * Salida: ninguna.
     * Efectos: invoca el helper global de layout si está disponible.
     * Errores: no hace nada cuando utils.js no expone el helper esperado.
     * Dependencias: window.refreshPosterLayouts.
     */
    function refreshPosterLayoutAfterNavigationChange() {
        if (typeof window.refreshPosterLayouts === 'function') {
            window.refreshPosterLayouts();
        }
    }

    /*
     * Objetivo: mover el foco sin desplazar inesperadamente el contenido visible.
     * Entradas: target, elemento DOM que debe recibir foco.
     * Salida: ninguna.
     * Efectos: cambia document.activeElement cuando target admite focus.
     * Errores: reintenta sin opciones en navegadores que no aceptan preventScroll.
     * Dependencias: HTMLElement.focus.
     */
    function focusWithoutScroll(target) {
        if (!target || typeof target.focus !== 'function') return;

        try {
            target.focus({ preventScroll: true });
        } catch (error) {
            target.focus();
        }
    }

    /*
     * Objetivo: mantener sincronizados nombre accesible, tooltip y estado expandido
     * de los dos controles del drawer.
     * Entradas: mobile, booleano del breakpoint; expanded, estado visible efectivo.
     * Salida: ninguna.
     * Efectos: actualiza atributos ARIA y title de botones existentes.
     * Errores: no se esperan tras validar los elementos durante la inicialización.
     * Dependencias: elements.toggle y elements.mobileClose.
     */
    function updateNavigationControlLabels(mobile, expanded) {
        const toggleLabel = mobile
            ? (expanded ? 'Cerrar menú lateral' : 'Abrir menú lateral')
            : (expanded ? 'Contraer menú lateral' : 'Expandir menú lateral');

        elements.toggle.setAttribute('aria-expanded', String(expanded));
        elements.toggle.setAttribute('aria-label', toggleLabel);
        elements.toggle.setAttribute('title', toggleLabel);
        elements.mobileClose.setAttribute('aria-expanded', String(mobile && expanded));
    }

    /*
     * Objetivo: proyectar el estado lógico del menú sobre clases, accesibilidad e
     * interacción del documento.
     * Entradas: ninguna; usa desktopCollapsed, mobileOpen y la media query actuales.
     * Salida: ninguna.
     * Efectos: muta clases del body, ARIA e inert de sidebar/main y refresca pósters.
     * Errores: no se esperan tras completar initializeNavigation.
     * Dependencias: elements, isMobileViewport y updateNavigationControlLabels.
     */
    function renderNavigationState() {
        const mobile = isMobileViewport();
        const expanded = mobile ? mobileOpen : !desktopCollapsed;

        elements.body.classList.toggle('sidebar-collapsed', !mobile && desktopCollapsed);
        elements.body.classList.toggle('sidebar-mobile-open', mobile && mobileOpen);

        if (mobile) {
            elements.sidebar.setAttribute('aria-hidden', String(!mobileOpen));
            elements.sidebar.inert = !mobileOpen;
            elements.main.inert = mobileOpen;
        } else {
            elements.sidebar.removeAttribute('aria-hidden');
            elements.sidebar.inert = false;
            elements.main.inert = false;
        }

        updateNavigationControlLabels(mobile, expanded);
        refreshPosterLayoutAfterNavigationChange();
    }

    /*
     * Objetivo: habilitar transiciones solo después de aplicar el estado inicial y
     * evitar que la página anime desde el valor por defecto al valor persistido.
     * Entradas: ninguna.
     * Salida: ninguna.
     * Efectos: añade navigation-ready al body.
     * Errores: no se esperan tras completar initializeNavigation.
     * Dependencias: elements.body y requestAnimationFrame.
     */
    function markNavigationReady() {
        elements.body.classList.add('navigation-ready');
    }

    /*
     * Objetivo: abrir el drawer móvil y colocar el foco en su cierre explícito.
     * Entradas: ninguna.
     * Salida: ninguna.
     * Efectos: recuerda el foco, activa mobileOpen, vuelve inert el main y enfoca
     * el botón de cierre.
     * Errores: no se esperan; focusWithoutScroll tolera APIs de foco antiguas.
     * Dependencias: document.activeElement, renderNavigationState y elements.
     */
    function openMobileNavigation() {
        previouslyFocusedElement = document.activeElement;
        mobileOpen = true;
        renderNavigationState();
        focusWithoutScroll(elements.mobileClose);
    }

    /*
     * Objetivo: cerrar el drawer móvil sin dejar el foco dentro de contenido oculto.
     * Entradas: ninguna.
     * Salida: ninguna.
     * Efectos: reactiva el main, restaura foco, desactiva mobileOpen y actualiza DOM.
     * Errores: si el foco anterior ya no existe, usa el botón principal.
     * Dependencias: elements, previouslyFocusedElement y renderNavigationState.
     */
    function closeMobileNavigation() {
        const focusTarget = previouslyFocusedElement && previouslyFocusedElement.isConnected
            ? previouslyFocusedElement
            : elements.toggle;

        elements.main.inert = false;
        focusWithoutScroll(focusTarget);
        mobileOpen = false;
        previouslyFocusedElement = null;
        renderNavigationState();
    }

    /*
     * Objetivo: alternar el rail de escritorio y conservar la decisión del usuario.
     * Entradas: ninguna.
     * Salida: ninguna.
     * Efectos: invierte desktopCollapsed, persiste el valor y actualiza el shell.
     * Errores: los fallos de almacenamiento se absorben en el helper de persistencia.
     * Dependencias: persistDesktopCollapsedPreference y renderNavigationState.
     */
    function toggleDesktopNavigation() {
        desktopCollapsed = !desktopCollapsed;
        persistDesktopCollapsedPreference(desktopCollapsed);
        renderNavigationState();
    }

    /*
     * Objetivo: responder al botón de tres barras según el breakpoint efectivo.
     * Entradas: event, evento click del botón principal, no utilizado.
     * Salida: ninguna.
     * Efectos: abre/cierra el drawer o alterna el rail de escritorio.
     * Errores: no se esperan con un estado inicializado.
     * Dependencias: isMobileViewport, open/closeMobileNavigation y toggleDesktopNavigation.
     */
    function handlePrimaryToggle(event) {
        if (!isMobileViewport()) {
            toggleDesktopNavigation();
            return;
        }

        if (mobileOpen) {
            closeMobileNavigation();
        } else {
            openMobileNavigation();
        }
    }

    /*
     * Objetivo: cerrar el drawer desde su botón accesible interno.
     * Entradas: event, evento click, no utilizado.
     * Salida: ninguna.
     * Efectos: cierra el drawer y restaura el foco previo.
     * Errores: no se esperan con un estado inicializado.
     * Dependencias: closeMobileNavigation.
     */
    function handleMobileClose(event) {
        closeMobileNavigation();
    }

    /*
     * Objetivo: cerrar el drawer cuando se pulsa la zona oscurecida exterior.
     * Entradas: event, evento click del backdrop, no utilizado.
     * Salida: ninguna.
     * Efectos: cierra el drawer solo si está abierto en móvil.
     * Errores: no se esperan con un estado inicializado.
     * Dependencias: isMobileViewport, mobileOpen y closeMobileNavigation.
     */
    function handleBackdropClick(event) {
        if (isMobileViewport() && mobileOpen) {
            closeMobileNavigation();
        }
    }

    /*
     * Objetivo: ofrecer Escape como salida de teclado del drawer móvil.
     * Entradas: event, KeyboardEvent emitido por document.
     * Salida: ninguna.
     * Efectos: previene la acción por defecto y cierra/restaura foco cuando procede.
     * Errores: no se esperan con un estado inicializado.
     * Dependencias: KeyboardEvent.key, isMobileViewport y closeMobileNavigation.
     */
    function handleNavigationKeydown(event) {
        if (event.key !== 'Escape' || !isMobileViewport() || !mobileOpen) return;

        event.preventDefault();
        closeMobileNavigation();
    }

    /*
     * Objetivo: separar correctamente el drawer transitorio del estado persistido
     * cuando el viewport cruza el breakpoint.
     * Entradas: event, MediaQueryListEvent con el nuevo valor matches.
     * Salida: ninguna.
     * Efectos: cierra el drawer, reubica foco si iba a ocultarse y restaura el rail.
     * Errores: no se esperan con un estado inicializado.
     * Dependencias: elements, mobileOpen, closeMobileNavigation y renderNavigationState.
     */
    function handleViewportChange(event) {
        if (mobileOpen) {
            closeMobileNavigation();
            return;
        }

        if (event.matches && elements.sidebar.contains(document.activeElement)) {
            focusWithoutScroll(elements.toggle);
        }

        mobileOpen = false;
        previouslyFocusedElement = null;
        renderNavigationState();
    }

    /*
     * Objetivo: recalcular una última vez las fichas al finalizar la animación que
     * cambia el espacio disponible.
     * Entradas: event, TransitionEvent emitido por el sidebar.
     * Salida: ninguna.
     * Efectos: solicita layout para transiciones de width o transform.
     * Errores: ignora otras propiedades animadas.
     * Dependencias: TransitionEvent.propertyName y refreshPosterLayouts opcional.
     */
    function handleSidebarTransitionEnd(event) {
        if (event.propertyName !== 'width' && event.propertyName !== 'transform') return;
        refreshPosterLayoutAfterNavigationChange();
    }

    /*
     * Objetivo: localizar el shell, restaurar la preferencia y conectar todos los
     * controles de navegación una sola vez.
     * Entradas: ninguna.
     * Salida: ninguna.
     * Efectos: consulta DOM/localStorage, registra listeners y renderiza el estado.
     * Errores: termina sin mutar la página si falta cualquiera de los nodos exigidos.
     * Dependencias: IDs declarados en base.html, mobileMedia y requestAnimationFrame.
     */
    function initializeNavigation() {
        const body = document.body;
        const sidebar = document.getElementById('app_sidebar');
        const main = document.getElementById('app_main');
        const toggle = document.getElementById('sidebar_toggle');
        const mobileClose = document.getElementById('sidebar_mobile_close');
        const backdrop = document.getElementById('sidebar_backdrop');

        if (!body || !sidebar || !main || !toggle || !mobileClose || !backdrop) return;

        elements = { body, sidebar, main, toggle, mobileClose, backdrop };
        desktopCollapsed = readDesktopCollapsedPreference();

        toggle.addEventListener('click', handlePrimaryToggle);
        mobileClose.addEventListener('click', handleMobileClose);
        backdrop.addEventListener('click', handleBackdropClick);
        sidebar.addEventListener('transitionend', handleSidebarTransitionEnd);
        document.addEventListener('keydown', handleNavigationKeydown);
        mobileMedia.addEventListener('change', handleViewportChange);

        renderNavigationState();
        window.requestAnimationFrame(markNavigationReady);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initializeNavigation, { once: true });
    } else {
        initializeNavigation();
    }
}());
