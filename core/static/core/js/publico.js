// Sitio público Grupo Kairos.
// 1) Menú de navegación en mobile (sin JS los links quedan visibles, apilados).
// 2) "Consultá tu cuenta": detecta en vivo qué dato se ingresó y muestra el
//    campo de verificación (últimos números del DNI) solo cuando hace falta.
//    Sin JS el campo se ve siempre; el servidor decide igual.
(function () {
    'use strict';
    document.documentElement.classList.add('js');

    // ── Menú ─────────────────────────────────────────────────
    var toggle = document.querySelector('.pu-nav__toggle');
    var links  = document.getElementById('pu-links');
    if (toggle && links) {
        var setOpen = function (open) {
            links.classList.toggle('is-open', open);
            toggle.setAttribute('aria-expanded', String(open));
        };
        toggle.addEventListener('click', function () {
            setOpen(!links.classList.contains('is-open'));
        });
        links.addEventListener('click', function (e) {
            if (e.target.closest('a')) setOpen(false);
        });
        document.addEventListener('click', function (e) {
            if (!e.target.closest('.pu-nav')) setOpen(false);
        });
        window.addEventListener('keydown', function (e) {
            if (e.key === 'Escape') setOpen(false);
        });
    }

    // ── Consulta ─────────────────────────────────────────────
    // Mismas reglas que core/consulta_publica.py → identificar().
    function detectar(valor) {
        var compacto = valor.replace(/[\s.]+/g, '').toUpperCase();
        if (!compacto) return null;
        if (/^\d{6,9}$/.test(compacto)) return { nombre: 'DNI', verifica: false };
        if (/^(CRKI|INT)-?\d{1,9}$/.test(compacto)) return { nombre: 'N.º de cliente de Internet', verifica: true };
        if (/^GK-?\d{1,6}-?[A-Z]{2}$/.test(compacto)) return { nombre: 'N.º de cliente Kairos', verifica: true };
        if (/^FAM(ILIA)?-?\d{1,9}$/.test(compacto)) return { nombre: 'N.º de familia', verifica: true };
        var letras = valor.replace(/[^A-Za-zÀ-ÿñÑ]/g, '');
        if (letras.length >= 3) return { nombre: 'Apellido y nombre o familia', verifica: true };
        return null;
    }

    Array.prototype.forEach.call(document.querySelectorAll('.pu-cform'), function (form) {
        var dato   = form.querySelector('.pu-cform__dato');
        var pin    = form.querySelector('.pu-cform__pin');
        var verif  = form.querySelector('.pu-cform__verif');
        var chip   = form.querySelector('.pu-cform__detecta');
        if (!dato || !pin || !verif) return;

        var forzado = form.classList.contains('is-verificar');

        function actualizar() {
            var d = detectar(dato.value);
            var mostrar = forzado || (d && d.verifica);
            verif.classList.toggle('is-visible', !!mostrar);
            pin.required = !!(d && d.verifica);
            if (!mostrar) pin.value = '';
            if (chip) {
                chip.textContent = d ? 'Detectamos: ' + d.nombre : '';
                chip.classList.toggle('is-on', !!d);
                chip.classList.remove('is-error');
            }
        }

        dato.addEventListener('input', function () {
            forzado = false;
            form.classList.remove('is-verificar');
            actualizar();
        });
        pin.addEventListener('input', function () {
            pin.value = pin.value.replace(/\D/g, '');
        });
        form.addEventListener('submit', function (e) {
            var d = detectar(dato.value);
            if (!d) {
                e.preventDefault();
                dato.focus();
                if (chip) { chip.textContent = 'Ingresá tu DNI, tu N.º de cliente, tu familia o tu apellido y nombre'; chip.classList.add('is-on', 'is-error'); }
                return;
            }
            if (d.verifica && pin.value.length !== pin.maxLength) {
                e.preventDefault();
                verif.classList.add('is-visible');
                pin.focus();
                return;
            }
            var btn = form.querySelector('button[type="submit"]');
            if (btn) { btn.disabled = true; btn.classList.add('is-loading'); }
        });

        // Al volver con "Atrás" el navegador restaura la página: rehabilitar el botón.
        window.addEventListener('pageshow', function () {
            var btn = form.querySelector('button[type="submit"]');
            if (btn && !btn.hasAttribute('data-bloqueado')) { btn.disabled = false; btn.classList.remove('is-loading'); }
        });

        verif.classList.add('pu-cform__verif--js');
        actualizar();
    });
})();
