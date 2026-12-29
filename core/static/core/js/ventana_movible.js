/*
 * Ventanas movibles: un modal de Bootstrap con [data-ventana-movible] se puede
 * arrastrar desde su encabezado y deja ver y usar la página de atrás (sin velo
 * oscuro ni bloqueo de scroll). Doble clic en el encabezado → vuelve al centro.
 * El botón "minimizar" deja solo el encabezado para ver lo que hay detrás.
 *
 * En el marcado: <div class="modal" data-ventana-movible data-bs-backdrop="false" data-bs-focus="false">
 */
(function () {
    'use strict';

    var MARGEN = 8;   // lo mínimo que el encabezado queda dentro de la pantalla

    function preparar(modalEl) {
        if (modalEl.dataset.ventanaLista) return;
        modalEl.dataset.ventanaLista = '1';
        modalEl.classList.add('ventana-movible');

        var dialogo = modalEl.querySelector('.modal-dialog');
        var cabeza = modalEl.querySelector('.modal-header');
        if (!dialogo || !cabeza) return;

        var x = 0, y = 0;

        function aplicar() {
            dialogo.style.transform = (x || y) ? 'translate(' + x + 'px, ' + y + 'px)' : '';
        }

        // Que el encabezado nunca quede fuera de la pantalla.
        function encuadrar() {
            var r = cabeza.getBoundingClientRect();
            var ancho = window.innerWidth, alto = window.innerHeight;
            if (r.right < MARGEN + 80) x += (MARGEN + 80) - r.right;
            if (r.left > ancho - MARGEN - 80) x -= r.left - (ancho - MARGEN - 80);
            if (r.top < MARGEN) y += MARGEN - r.top;
            if (r.top > alto - r.height - MARGEN) y -= r.top - (alto - r.height - MARGEN);
            aplicar();
        }

        function centrar() {
            x = 0; y = 0;
            aplicar();
        }

        // Manija visible + botón minimizar, sin tocar el contenido del encabezado.
        cabeza.classList.add('ventana-manija');
        cabeza.title = 'Arrastrá para mover la ventana · doble clic para centrarla';
        var cerrar = cabeza.querySelector('.btn-close');
        var botonMin = document.createElement('button');
        botonMin.type = 'button';
        botonMin.className = 'ventana-btn-min';
        botonMin.setAttribute('aria-label', 'Minimizar la ventana');
        botonMin.setAttribute('aria-pressed', 'false');
        botonMin.innerHTML = '<i class="bi bi-dash-lg" aria-hidden="true"></i>';
        if (cerrar) cerrar.parentNode.insertBefore(botonMin, cerrar);
        else cabeza.appendChild(botonMin);

        function minimizar(si) {
            modalEl.classList.toggle('ventana-min', si);
            botonMin.setAttribute('aria-pressed', si ? 'true' : 'false');
            botonMin.setAttribute('aria-label', si ? 'Restaurar la ventana' : 'Minimizar la ventana');
            botonMin.innerHTML = '<i class="bi ' + (si ? 'bi-window' : 'bi-dash-lg') + '" aria-hidden="true"></i>';
            encuadrar();
        }
        botonMin.addEventListener('click', function () {
            minimizar(!modalEl.classList.contains('ventana-min'));
        });

        var arrastre = null;
        cabeza.addEventListener('pointerdown', function (ev) {
            if (ev.button !== 0 || ev.target.closest('button, a, input, select, textarea, label')) return;
            arrastre = { id: ev.pointerId, px: ev.clientX, py: ev.clientY, x: x, y: y };
            cabeza.setPointerCapture(ev.pointerId);
            modalEl.classList.add('ventana-arrastrando');
            ev.preventDefault();
        });
        cabeza.addEventListener('pointermove', function (ev) {
            if (!arrastre || ev.pointerId !== arrastre.id) return;
            x = arrastre.x + (ev.clientX - arrastre.px);
            y = arrastre.y + (ev.clientY - arrastre.py);
            aplicar();
        });
        function soltar(ev) {
            if (!arrastre || ev.pointerId !== arrastre.id) return;
            arrastre = null;
            modalEl.classList.remove('ventana-arrastrando');
            encuadrar();
        }
        cabeza.addEventListener('pointerup', soltar);
        cabeza.addEventListener('pointercancel', soltar);
        cabeza.addEventListener('dblclick', function (ev) {
            if (ev.target.closest('button')) return;
            centrar();
        });

        window.addEventListener('resize', function () {
            if (modalEl.classList.contains('show')) encuadrar();
        });

        // Bootstrap bloquea el scroll de la página al abrir: acá se libera para
        // poder recorrer la lista de atrás mientras la ventana sigue abierta.
        modalEl.addEventListener('shown.bs.modal', function () {
            document.body.style.overflow = '';
            document.body.style.paddingRight = '';
            encuadrar();
        });
        modalEl.addEventListener('hidden.bs.modal', function () {
            minimizar(false);
        });
    }

    function iniciar() {
        document.querySelectorAll('.modal[data-ventana-movible]').forEach(preparar);
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', iniciar);
    else iniciar();
    window.kairosVentanaMovible = preparar;
})();
