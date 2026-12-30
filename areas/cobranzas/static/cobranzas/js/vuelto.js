// ═══════════════════════════════════════════════════════════
// CALCULADORA DE VUELTO — vuelto.js
// Panel flotante. Atajo: Alt+V
// Solo se activa dentro del módulo Cobranzas (.cobranzas-layout)
// ═══════════════════════════════════════════════════════════

(function () {
    'use strict';

    const STORAGE_KEY  = 'vp_estado';   // { abierto, minimizado } — preferencia de UI (localStorage)
    const VALORES_KEY  = 'vp_valores';  // { total, entrega } — se mantiene mientras dure la pestaña (sessionStorage)

    // ── Persistencia ──────────────────────────────────────────
    function leerEstado() {
        try {
            return JSON.parse(localStorage.getItem(STORAGE_KEY)) || {};
        } catch { return {}; }
    }

    function guardarEstado(cambios) {
        try {
            const actual = leerEstado();
            localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...actual, ...cambios }));
        } catch { /* localStorage no disponible */ }
    }

    // Los importes tipeados se guardan en sessionStorage: sobreviven a la
    // navegación entre secciones (mismo tab) pero se limpian al cerrar la
    // pestaña, así el próximo turno no arranca con números viejos.
    function leerValores() {
        try {
            return JSON.parse(sessionStorage.getItem(VALORES_KEY)) || {};
        } catch { return {}; }
    }

    function guardarValores() {
        try {
            sessionStorage.setItem(VALORES_KEY, JSON.stringify({
                total:   document.getElementById('vpTotal').value,
                entrega: document.getElementById('vpEntrega').value,
            }));
        } catch { /* sessionStorage no disponible */ }
    }

    function borrarValores() {
        try { sessionStorage.removeItem(VALORES_KEY); } catch { /* no-op */ }
    }

    // ── Formato ───────────────────────────────────────────────
    function fmt(n) {
        return '$ ' + Math.abs(n).toLocaleString('es-AR', {
            minimumFractionDigits: 2,
            maximumFractionDigits: 2,
        });
    }

    // ── Construcción del panel ────────────────────────────────
    function construirPanel() {
        const panel = document.createElement('div');
        panel.id = 'vueltoPanel';
        panel.setAttribute('role', 'dialog');
        panel.setAttribute('aria-label', 'Calculadora de vuelto');

        panel.innerHTML = `
            <div class="vp-header" id="vpHeader">
                <span class="vp-icon">↩️</span>
                <h6>Calculadora de Vuelto</h6>
                <div class="vp-header-acciones">
                    <button class="vp-btn-minimizar" id="vpMinimizar" title="Minimizar">
                        <svg viewBox="0 0 12 12" fill="none" width="12" height="12">
                            <path d="M2 6h8" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>
                        </svg>
                    </button>
                    <button class="vp-close" id="vpClose" title="Cerrar (Esc)">
                        <svg viewBox="0 0 12 12" fill="none" width="11" height="11">
                            <path d="M2 2l8 8M10 2l-8 8" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>
                        </svg>
                    </button>
                </div>
            </div>

            <div class="vp-minimizado-bar" id="vpMinimizadoBar">
                <span class="vp-mini-label">Vuelto:</span>
                <span class="vp-mini-total" id="vpMiniTotal">$ 0,00</span>
                <button class="vp-btn-expandir" id="vpExpandir">
                    <svg viewBox="0 0 12 12" fill="none" width="10" height="10">
                        <path d="M6 2v8M2 6h8" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>
                    </svg>
                    Expandir
                </button>
            </div>

            <div class="vp-body">
                <div class="vp-campo">
                    <label class="vp-label">Total a cobrar</label>
                    <div class="vp-input-wrap">
                        <span class="vp-signo">$</span>
                        <input type="number" id="vpTotal" class="vp-input"
                               min="0" step="0.01" placeholder="0,00" inputmode="decimal">
                    </div>
                </div>
                <div class="vp-campo">
                    <label class="vp-label">Entrega el cliente</label>
                    <div class="vp-input-wrap">
                        <span class="vp-signo">$</span>
                        <input type="number" id="vpEntrega" class="vp-input"
                               min="0" step="0.01" placeholder="0,00" inputmode="decimal">
                    </div>
                </div>

                <div class="vp-resultado" id="vpResultado">
                    <div class="vp-resultado-label" id="vpResultadoLabel">Vuelto</div>
                    <div class="vp-resultado-monto" id="vpResultadoMonto">$ 0,00</div>
                </div>
            </div>

            <div class="vp-footer">
                <button class="vp-btn-limpiar" id="vpLimpiar">Limpiar</button>
            </div>
        `;

        document.body.appendChild(panel);
        return panel;
    }

    // ── Estado local ──────────────────────────────────────────
    let minimizado = false;

    // ── Cálculo ───────────────────────────────────────────────
    function calcular() {
        const total   = parseFloat(document.getElementById('vpTotal').value)   || 0;
        const entrega = parseFloat(document.getElementById('vpEntrega').value) || 0;
        const diff    = entrega - total;

        const monto = document.getElementById('vpResultadoMonto');
        const label = document.getElementById('vpResultadoLabel');
        const mini  = document.getElementById('vpMiniTotal');
        const res   = document.getElementById('vpResultado');

        if (total <= 0 && entrega <= 0) {
            monto.textContent = '$ 0,00';
            label.textContent = 'Vuelto';
            res.className = 'vp-resultado';
            mini.textContent = '$ 0,00';
            mini.className = 'vp-mini-total';
            return;
        }

        if (diff > 0) {
            monto.textContent = fmt(diff);
            label.textContent = 'Vuelto a dar';
            res.className = 'vp-resultado vp-resultado-ok';
            mini.textContent = fmt(diff);
            mini.className = 'vp-mini-total vp-mini-ok';
        } else if (diff < 0) {
            monto.textContent = fmt(diff);
            label.textContent = 'Falta recibir';
            res.className = 'vp-resultado vp-resultado-falta';
            mini.textContent = '−' + fmt(diff);
            mini.className = 'vp-mini-total vp-mini-falta';
        } else {
            monto.textContent = '$ 0,00 — Justo';
            label.textContent = 'Sin vuelto';
            res.className = 'vp-resultado vp-resultado-justo';
            mini.textContent = 'Importe justo';
            mini.className = 'vp-mini-total vp-mini-ok';
        }
    }

    function limpiar() {
        document.getElementById('vpTotal').value   = '';
        document.getElementById('vpEntrega').value = '';
        borrarValores();
        calcular();
        document.getElementById('vpTotal').focus();
    }

    // ── Abrir / Cerrar ────────────────────────────────────────
    function abrir() {
        const panel = document.getElementById('vueltoPanel');
        if (!panel) return;
        panel.classList.add('abierto');
        if (!minimizado) {
            setTimeout(() => document.getElementById('vpTotal').focus(), 60);
        }
        guardarEstado({ abierto: true });
    }

    function cerrar() {
        const panel = document.getElementById('vueltoPanel');
        if (panel) panel.classList.remove('abierto');
        guardarEstado({ abierto: false });
    }

    function toggle() {
        const panel = document.getElementById('vueltoPanel');
        if (!panel) return;
        panel.classList.contains('abierto') ? cerrar() : abrir();
    }

    // ── Minimizar / Expandir ──────────────────────────────────
    function minimizar() {
        minimizado = true;
        document.getElementById('vueltoPanel').classList.add('minimizado');
        guardarEstado({ minimizado: true });
    }

    function expandir() {
        minimizado = false;
        document.getElementById('vueltoPanel').classList.remove('minimizado');
        setTimeout(() => document.getElementById('vpTotal').focus(), 60);
        guardarEstado({ minimizado: false });
    }

    // ── Restaurar estado al cargar la página ──────────────────
    function restaurarEstado() {
        const estado = leerEstado();

        // Importes tipeados antes de navegar
        const valores = leerValores();
        if (valores.total   != null) document.getElementById('vpTotal').value   = valores.total;
        if (valores.entrega != null) document.getElementById('vpEntrega').value = valores.entrega;
        calcular();

        if (estado.minimizado) {
            minimizado = true;
            document.getElementById('vueltoPanel').classList.add('minimizado');
        }
        if (estado.abierto) {
            requestAnimationFrame(() => {
                document.getElementById('vueltoPanel').classList.add('abierto');
                calcular(); // recalcular por si los inputs cambiaron
            });
        }
    }

    // ── Drag ─────────────────────────────────────────────────
    function habilitarDrag(panel) {
        const header  = panel.querySelector('#vpHeader');
        const miniBar = panel.querySelector('#vpMinimizadoBar');
        let dragging = false, startX, startY, initLeft, initTop;

        function onMouseDown(e) {
            if (e.target.closest('#vpClose, #vpMinimizar, #vpExpandir')) return;
            dragging = true;
            startX = e.clientX; startY = e.clientY;
            const rect = panel.getBoundingClientRect();
            initLeft = rect.left; initTop = rect.top;
            document.body.style.userSelect = 'none';
        }

        header.addEventListener('mousedown', onMouseDown);
        miniBar.addEventListener('mousedown', onMouseDown);

        document.addEventListener('mousemove', e => {
            if (!dragging) return;
            panel.style.left  = Math.max(0, initLeft + (e.clientX - startX)) + 'px';
            panel.style.top   = Math.max(0, initTop  + (e.clientY - startY)) + 'px';
            panel.style.right = 'auto';
        });

        document.addEventListener('mouseup', () => {
            dragging = false;
            document.body.style.userSelect = '';
        });
    }

    // ── Init ─────────────────────────────────────────────────
    document.addEventListener('DOMContentLoaded', () => {
        if (!document.querySelector('.cobranzas-layout')) return;

        const panel = construirPanel();

        const onInput = () => { calcular(); guardarValores(); };
        panel.querySelector('#vpTotal').addEventListener('input', onInput);
        panel.querySelector('#vpEntrega').addEventListener('input', onInput);

        panel.querySelector('#vpTotal').addEventListener('keydown', e => {
            if (e.key === 'Tab') {
                e.preventDefault();
                document.getElementById('vpEntrega').focus();
            }
        });

        panel.querySelector('#vpClose').addEventListener('click', cerrar);
        panel.querySelector('#vpLimpiar').addEventListener('click', limpiar);
        panel.querySelector('#vpMinimizar').addEventListener('click', minimizar);
        panel.querySelector('#vpExpandir').addEventListener('click', expandir);

        panel.addEventListener('keydown', e => {
            if (e.key === 'Escape') cerrar();
        });

        habilitarDrag(panel);
        window.kairosPanelRedimensionable?.(panel, { clave: 'vp_tamano', anchoBase: 280, minAlto: 200 });

        const btnSidebar = document.getElementById('btnVuelto');
        if (btnSidebar) btnSidebar.addEventListener('click', toggle);

        document.addEventListener('keydown', e => {
            if (!e.altKey || !(e.key === 'v' || e.key === 'V')) return;
            const tag = document.activeElement.tagName;
            const esInputAjeno = (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT')
                && !document.activeElement.classList.contains('vp-input');
            if (esInputAjeno) return;
            e.preventDefault();
            toggle();
        });

        // Restaurar estado guardado de la navegación anterior
        restaurarEstado();
    });

})();
