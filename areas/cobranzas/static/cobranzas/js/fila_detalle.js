/* Botón "Detalle" de las tablas compactas: muestra / oculta la fila de detalle
   (<tr id="..." hidden>) que está debajo de cada registro. */
(function () {
    'use strict';
    document.addEventListener('click', function (e) {
        const btn = e.target.closest('.btn-ver-detalle');
        if (!btn) return;
        const fila = document.getElementById(btn.dataset.detalle);
        if (!fila) return;
        const abrir = fila.hidden;
        fila.hidden = !abrir;
        btn.setAttribute('aria-expanded', abrir ? 'true' : 'false');
        btn.textContent = abrir ? 'Ocultar' : 'Detalle';
        btn.closest('tr')?.classList.toggle('is-abierta', abrir);
    });
})();
