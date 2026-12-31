document.addEventListener('DOMContentLoaded', function () {

    // En pantallas angostas las tablas pasan a tarjetas. Cada celda recibe
    // el nombre de su columna para que los datos sigan siendo comprensibles.
    function prepararTablasResponsive(root = document) {
        root.querySelectorAll('table.table, table.tabla-base').forEach(table => {
            if (table.dataset.responsive === 'scroll') return;

            const headers = Array.from(table.querySelectorAll('thead tr:first-child th'));
            if (!headers.length) return;

            const labels = headers.map((header, index) => {
                const text = header.textContent.replace(/\s+/g, ' ').trim();
                if (text) return text;
                if (header.querySelector('input[type="checkbox"]')) return 'Seleccionar';
                return index === headers.length - 1 ? 'Acciones' : '';
            });

            table.classList.add('responsive-card-table');
            table.querySelectorAll('tbody tr').forEach(row => {
                Array.from(row.children).forEach((cell, index) => {
                    if (cell.tagName !== 'TD' || cell.hasAttribute('data-label')) return;
                    cell.setAttribute('data-label', cell.hasAttribute('colspan') ? '' : (labels[index] || ''));
                });
            });
        });
    }

    // Vista de las tablas: depende SOLO del ancho de la pantalla, nunca de
    // mediciones. En celulares (720 px o menos) pasan a tarjetas; en cualquier
    // pantalla más ancha se ven siempre como tabla horizontal y, si no entran,
    // se desplazan de costado dentro de su caja. Antes se medía si la tabla
    // "entraba" y se volvía a medir al cargar las fuentes, al seleccionar filas
    // o al cambiar el ancho de un panel: la vista cambiaba sola un segundo
    // después de entrar y eso confundía.
    const CELULAR = window.matchMedia('(max-width: 720px)');

    function asegurarDesplazamiento(table) {
        const padre = table.parentElement;
        if (!padre || padre.classList.contains('tabla-desplazable')) return;
        const ox = getComputedStyle(padre).overflowX;
        if (ox === 'auto' || ox === 'scroll') return;          // ya tiene su propio scroll
        const caja = document.createElement('div');
        caja.className = 'tabla-desplazable';
        padre.insertBefore(caja, table);
        caja.appendChild(table);
    }

    // Aviso "deslizá para ver más columnas": solo aparece o desaparece un
    // renglón arriba de la tabla; la vista de la tabla no cambia nunca.
    function avisoDeslizar(table) {
        const caja = table.parentElement;
        if (!caja) return;
        let aviso = caja.previousElementSibling;
        if (!aviso || !aviso.classList.contains('tabla-aviso-deslizar')) {
            aviso = document.createElement('p');
            aviso.className = 'tabla-aviso-deslizar';
            aviso.hidden = true;
            aviso.textContent = 'Deslizá la tabla hacia los costados para ver todas las columnas →';
            caja.parentElement.insertBefore(aviso, caja);
        }
        const hayMas = !CELULAR.matches && table.offsetParent !== null && caja.scrollWidth > caja.clientWidth + 4;
        aviso.hidden = !hayMas;
        if (hayMas && !caja.hasAttribute('tabindex')) {
            caja.setAttribute('tabindex', '0');          // con el teclado: flechas para desplazar
            caja.setAttribute('aria-label', 'Tabla desplazable');
        }
    }

    function ajustarModoTarjetas() {
        document.querySelectorAll('table.responsive-card-table').forEach(table => {
            table.classList.toggle('modo-tarjetas', CELULAR.matches);
            asegurarDesplazamiento(table);
            avisoDeslizar(table);
        });
    }

    prepararTablasResponsive();
    ajustarModoTarjetas();

    function programarAjuste() {
        ajustarModoTarjetas();
    }
    if (CELULAR.addEventListener) CELULAR.addEventListener('change', ajustarModoTarjetas);
    else if (CELULAR.addListener) CELULAR.addListener(ajustarModoTarjetas);
    // El aviso se recalcula al cambiar el tamaño de la ventana o al terminar de cargar.
    let avisoPendiente = null;
    const recalcularAvisos = () => {
        cancelAnimationFrame(avisoPendiente);
        avisoPendiente = requestAnimationFrame(() =>
            document.querySelectorAll('table.responsive-card-table').forEach(avisoDeslizar));
    };
    window.addEventListener('resize', recalcularAvisos);
    window.addEventListener('load', recalcularAvisos);
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(recalcularAvisos);
    // ── Barra de desplazamiento horizontal flotante ──────────────────
    // Cuando una tabla tiene más columnas de las que entran, su barra de
    // desplazamiento queda abajo de todo (después de todas las filas) y no se
    // ve. Mientras la tabla está en pantalla y su barra queda fuera de la
    // vista, se muestra una barra fija al pie de la ventana, del mismo ancho
    // que la tabla, que la mueve de costado (con flechas ◀ ▶ para el mouse).
    const flotante = document.createElement('div');
    flotante.className = 'barra-desliza';
    flotante.hidden = true;
    flotante.setAttribute('aria-hidden', 'true');
    flotante.innerHTML = '<button type="button" class="barra-desliza__btn" data-paso="-1" tabindex="-1">◀</button>' +
        '<div class="barra-desliza__pista"><div class="barra-desliza__largo"></div></div>' +
        '<button type="button" class="barra-desliza__btn" data-paso="1" tabindex="-1">▶</button>';
    document.body.appendChild(flotante);
    const pista = flotante.querySelector('.barra-desliza__pista');
    const largo = flotante.querySelector('.barra-desliza__largo');
    let cajaActiva = null;
    let moviendo = false;

    function cajaDeTabla(table) {
        for (let el = table.parentElement; el && el !== document.body; el = el.parentElement) {
            const ox = getComputedStyle(el).overflowX;
            if (ox === 'auto' || ox === 'scroll') return el;
        }
        return null;
    }

    function elegirCaja() {
        const alto = window.innerHeight;
        let elegida = null;
        if (!CELULAR.matches) {
            document.querySelectorAll('table').forEach(table => {
                if (elegida || !table.offsetParent) return;
                const caja = cajaDeTabla(table);
                if (!caja || caja.scrollWidth <= caja.clientWidth + 8) return;
                if (caja.closest('.modal')) return;                 // los modales tienen su propio scroll
                const r = caja.getBoundingClientRect();
                // En pantalla, con su barra (el borde de abajo) fuera de la vista.
                if (r.top < alto - 80 && r.bottom > alto && r.bottom > 0) elegida = caja;
            });
        }
        if (elegida !== cajaActiva) {
            if (cajaActiva) cajaActiva.removeEventListener('scroll', copiarDesdeCaja);
            cajaActiva = elegida;
            if (cajaActiva) cajaActiva.addEventListener('scroll', copiarDesdeCaja, { passive: true });
        }
        if (!cajaActiva) { flotante.hidden = true; return; }
        const r = cajaActiva.getBoundingClientRect();
        flotante.style.left = Math.max(r.left, 0) + 'px';
        flotante.style.width = Math.min(r.width, window.innerWidth - Math.max(r.left, 0)) + 'px';
        flotante.hidden = false;
        largo.style.width = (cajaActiva.scrollWidth * (pista.clientWidth / cajaActiva.clientWidth)) + 'px';
        copiarDesdeCaja();
    }
    function copiarDesdeCaja() {
        if (!cajaActiva || moviendo) return;
        const max = cajaActiva.scrollWidth - cajaActiva.clientWidth;
        const maxPista = pista.scrollWidth - pista.clientWidth;
        moviendo = true;
        pista.scrollLeft = max > 0 ? cajaActiva.scrollLeft / max * maxPista : 0;
        requestAnimationFrame(() => { moviendo = false; });
    }
    pista.addEventListener('scroll', () => {
        if (!cajaActiva || moviendo) return;
        const max = cajaActiva.scrollWidth - cajaActiva.clientWidth;
        const maxPista = pista.scrollWidth - pista.clientWidth;
        moviendo = true;
        cajaActiva.scrollLeft = maxPista > 0 ? pista.scrollLeft / maxPista * max : 0;
        requestAnimationFrame(() => { moviendo = false; });
    }, { passive: true });
    flotante.addEventListener('click', e => {
        const btn = e.target.closest('[data-paso]');
        if (!btn || !cajaActiva) return;
        cajaActiva.scrollBy({ left: Number(btn.dataset.paso) * cajaActiva.clientWidth * 0.6, behavior: 'smooth' });
    });
    let flotantePendiente = null;
    const programarFlotante = () => {
        cancelAnimationFrame(flotantePendiente);
        flotantePendiente = requestAnimationFrame(elegirCaja);
    };
    window.addEventListener('scroll', programarFlotante, { passive: true });
    window.addEventListener('resize', programarFlotante);
    window.addEventListener('load', programarFlotante);
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(programarFlotante);
    document.addEventListener('click', () => setTimeout(programarFlotante, 60));   // filas de detalle que se abren
    window.kairosBarraDesliza = programarFlotante;
    // Si una tabla cambia de tamaño (estilos o fuentes que terminan de cargar,
    // filas que se agregan) la barra se vuelve a calcular. Solo la barra: la
    // vista de la tabla no cambia.
    if ('ResizeObserver' in window) {
        const observadorBarra = new ResizeObserver(programarFlotante);
        document.querySelectorAll('table').forEach(t => observadorBarra.observe(t));
    }
    programarFlotante();

    // Tablas que recién se ven: pestañas, modales, paneles colapsables.
    ['shown.bs.tab', 'shown.bs.modal', 'shown.bs.collapse'].forEach(ev => document.addEventListener(ev, programarAjuste));
    window.kairosAjustarTablas = programarAjuste;

    // Algunas pantallas agregan filas luego de guardar por AJAX.
    let actualizarTablasPendiente = false;
    const observadorTablas = new MutationObserver(mutations => {
        if (actualizarTablasPendiente || !mutations.some(m => m.addedNodes.length)) return;
        actualizarTablasPendiente = true;
        requestAnimationFrame(() => {
            prepararTablasResponsive();
            ajustarModoTarjetas();
            actualizarTablasPendiente = false;
        });
    });
    observadorTablas.observe(document.body, { childList: true, subtree: true });

    // ─── Sidebar de área (Cobranzas / Software): abrir/cerrar en mobile ───
    // Genérico: no hace nada en páginas sin sidebar de área (home, login,
    // gestión de usuarios/clientes, etc).
    const toggle   = document.querySelector('[data-sidebar-toggle]');
    const sidebar  = document.querySelector('[data-sidebar]');
    const backdrop = document.querySelector('[data-sidebar-backdrop]');

    // Barra del área en mobile: muestra el área y la sección actual, y abre las secciones.
    if (toggle && sidebar) {
        const titulo = sidebar.querySelector('.sidebar-header h5');
        const area = toggle.dataset.area || (titulo ? titulo.textContent.trim() : '');
        let seccion = '';
        const activo = sidebar.querySelector('.sidebar-nav a.active');
        if (activo) {
            const etiqueta = Array.from(activo.querySelectorAll(':scope > span'))
                .find(sp => !sp.classList.contains('nav-icon') && sp.textContent.trim() && !/^\d+$/.test(sp.textContent.trim()));
            seccion = (etiqueta || activo).textContent.replace(/\s+/g, ' ').trim();
        }
        toggle.textContent = '';
        toggle.insertAdjacentHTML('beforeend',
            '<span class="area-bar__icono" aria-hidden="true"><svg viewBox="0 0 20 20" fill="none" width="17" height="17">' +
            '<path d="M3 5h14M3 10h14M3 15h9" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg></span>' +
            '<span class="area-bar__texto"><small></small><strong></strong></span>' +
            '<span class="area-bar__accion">Secciones <svg viewBox="0 0 12 12" width="10" height="10" fill="none" aria-hidden="true">' +
            '<path d="M3 4.5l3 3 3-3" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg></span>');
        toggle.querySelector('small').textContent = area;
        toggle.querySelector('strong').textContent = seccion || 'Ver secciones';
        toggle.setAttribute('aria-label', 'Secciones de ' + area + (seccion ? ' (estás en ' + seccion + ')' : ''));
    }

    if (toggle && sidebar && backdrop) {
        function abrirSidebar() {
            sidebar.classList.add('sidebar-open');
            backdrop.classList.add('show');
            toggle.setAttribute('aria-expanded', 'true');
            sidebar.setAttribute('aria-hidden', 'false');
            document.body.classList.add('sidebar-lock-scroll');
        }
        function cerrarSidebar() {
            sidebar.classList.remove('sidebar-open');
            backdrop.classList.remove('show');
            toggle.setAttribute('aria-expanded', 'false');
            sidebar.setAttribute('aria-hidden', window.innerWidth <= 991 ? 'true' : 'false');
            document.body.classList.remove('sidebar-lock-scroll');
        }
        cerrarSidebar();
        toggle.addEventListener('click', () => {
            sidebar.classList.contains('sidebar-open') ? cerrarSidebar() : abrirSidebar();
        });
        backdrop.addEventListener('click', cerrarSidebar);
        sidebar.querySelectorAll('a').forEach(a => a.addEventListener('click', cerrarSidebar));
        document.addEventListener('keydown', event => {
            if (event.key === 'Escape' && sidebar.classList.contains('sidebar-open')) cerrarSidebar();
        });
        window.addEventListener('resize', () => {
            cerrarSidebar();
        });
    }

});
