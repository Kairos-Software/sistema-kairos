// ═══════════════════════════════════════════════════════════
// PANELES REDIMENSIONABLES — Contador de billetes y Calculadora de vuelto
// Se agrandan o achican arrastrando con el mouse el borde derecho, el de
// abajo o la esquina inferior derecha (◢). Al agrandarlos también crecen
// las letras y los números, para leerlos de lejos. Doble clic en la
// esquina = tamaño original. El tamaño se recuerda en este navegador.
// ═══════════════════════════════════════════════════════════
(function () {
    'use strict';

    function leer(clave) {
        try { return JSON.parse(localStorage.getItem(clave)) || null; } catch { return null; }
    }
    function guardar(clave, valor) {
        try {
            if (valor) localStorage.setItem(clave, JSON.stringify(valor));
            else localStorage.removeItem(clave);
        } catch { /* sin localStorage */ }
    }

    /**
     * @param {HTMLElement} panel  panel position:fixed
     * @param {object} op  clave (localStorage), anchoBase (px del diseño original),
     *                     minAncho, minAlto
     */
    function hacerRedimensionable(panel, op) {
        const anchoBase = op.anchoBase || panel.getBoundingClientRect().width || 300;
        const minAncho = op.minAncho || Math.round(anchoBase * 0.85);
        const minAlto = op.minAlto || 160;

        // Agarraderas: borde derecho, borde inferior y esquina.
        [['e', 'Arrastrá para cambiar el ancho'], ['s', 'Arrastrá para cambiar el alto'],
         ['se', 'Arrastrá para cambiar el tamaño · doble clic: tamaño original']].forEach(([lado, titulo]) => {
            const h = document.createElement('div');
            h.className = `pr-agarre pr-agarre-${lado}`;
            h.dataset.lado = lado;
            h.title = titulo;
            h.setAttribute('aria-hidden', 'true');
            panel.appendChild(h);
        });
        panel.classList.add('pr-panel');

        function aplicar(ancho, alto) {
            const maxAncho = window.innerWidth - 16;
            const maxAlto = window.innerHeight - 16;
            if (ancho) {
                ancho = Math.max(minAncho, Math.min(ancho, maxAncho));
                panel.style.width = ancho + 'px';
                // Letras proporcionales al ancho (entre 0,9× y 2×).
                const k = Math.max(0.9, Math.min(2, ancho / anchoBase));
                panel.style.setProperty('--k', k.toFixed(3));
            }
            if (alto) {
                alto = Math.max(minAlto, Math.min(alto, maxAlto));
                panel.style.height = alto + 'px';
                panel.classList.add('pr-con-alto');
            }
            return { ancho, alto };
        }

        function original() {
            panel.style.width = '';
            panel.style.height = '';
            panel.style.removeProperty('--k');
            panel.classList.remove('pr-con-alto');
            guardar(op.clave, null);
        }

        const previo = leer(op.clave);
        if (previo) aplicar(previo.ancho, previo.alto);

        let arrastre = null;
        panel.addEventListener('pointerdown', e => {
            const h = e.target.closest('.pr-agarre');
            if (!h || e.button !== 0) return;
            e.preventDefault();
            e.stopPropagation();
            const r = panel.getBoundingClientRect();
            // Desde la izquierda: el panel queda fijo arriba a la izquierda mientras crece.
            panel.style.left = r.left + 'px';
            panel.style.top = r.top + 'px';
            panel.style.right = 'auto';
            arrastre = { lado: h.dataset.lado, x: e.clientX, y: e.clientY, ancho: r.width, alto: r.height };
            try { h.setPointerCapture(e.pointerId); } catch { /* puntero ya liberado */ }
            panel.classList.add('pr-redimensionando');
            document.body.style.userSelect = 'none';
        });
        panel.addEventListener('pointermove', e => {
            if (!arrastre) return;
            const dx = e.clientX - arrastre.x, dy = e.clientY - arrastre.y;
            aplicar(arrastre.lado.includes('e') ? arrastre.ancho + dx : null,
                    arrastre.lado.includes('s') ? arrastre.alto + dy : null);
        });
        function terminar() {
            if (!arrastre) return;
            arrastre = null;
            panel.classList.remove('pr-redimensionando');
            document.body.style.userSelect = '';
            const r = panel.getBoundingClientRect();
            guardar(op.clave, {
                ancho: Math.round(r.width),
                alto: panel.classList.contains('pr-con-alto') ? Math.round(r.height) : null,
            });
        }
        panel.addEventListener('pointerup', terminar);
        panel.addEventListener('pointercancel', terminar);
        panel.addEventListener('dblclick', e => {
            if (e.target.closest('.pr-agarre-se')) original();
        });
        // Si la ventana del navegador se achica, el panel no queda más grande que la pantalla.
        window.addEventListener('resize', () => {
            const r = panel.getBoundingClientRect();
            if (r.width > window.innerWidth - 16 || r.height > window.innerHeight - 16) {
                aplicar(r.width, panel.classList.contains('pr-con-alto') ? r.height : null);
            }
        });
    }

    window.kairosPanelRedimensionable = hacerRedimensionable;
})();
