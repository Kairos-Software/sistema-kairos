(() => {
    const pagina = document.querySelector('.gn-pagina');
    const mes = pagina.querySelector('#gn-mes');
    const filtro = pagina.querySelector('#gn-filtro');
    const form = pagina.querySelector('#gn-form');
    const cancelar = pagina.querySelector('#gn-cancelar');
    let original = null;
    let fechaLibre;

    mes.addEventListener('change', () => {
        if (mes.value && mes.checkValidity()) location.search = '?mes=' + mes.value;
    });
    filtro.addEventListener('change', () => {
        const params = new URLSearchParams({ mes: mes.defaultValue });
        if (filtro.value) params.set('categoria', filtro.value);
        location.search = params.toString();
    });

    async function enviar(url, datos, panel) {
        const botones = panel.querySelectorAll('button');
        const error = panel.querySelector('[role="alert"]');
        const csrf = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/)?.[1]
            || pagina.querySelector('[name="csrfmiddlewaretoken"]').value;
        botones.forEach(b => b.disabled = true);
        error.textContent = '';
        try {
            const respuesta = await fetch(url, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
                body: JSON.stringify(datos)
            });
            const data = await respuesta.json();
            if (respuesta.ok && data.success) {
                location.reload();
                return;
            }
            error.textContent = data.error || 'No se pudo completar la operación.';
        } catch {
            error.textContent = 'No se pudo confirmar la operación. Recargá la página para verificar el resultado.';
        }
        botones.forEach(b => b.disabled = false);
    }

    function actualizarCaja() {
        const { fecha, medio_pago } = form.elements;
        const caja = medio_pago.value === 'caja';
        const conserva = original?.medio_pago === 'caja';
        form.querySelector('#gn-caja').hidden = !caja || conserva;
        form.querySelector('#gn-retiro').hidden = !caja || !conserva;
        if (caja) {
            if (!fecha.disabled) fechaLibre = fecha.value;
            fecha.value = conserva ? original.fecha : fecha.max;
        } else if (fecha.disabled) {
            fecha.value = fechaLibre;
        }
        fecha.disabled = caja;
    }

    function preparar(datos) {
        original = datos;
        form.reset();
        form.elements.fecha.disabled = false;
        for (const [campo, valor] of Object.entries(datos || { id: '' })) {
            form.elements.namedItem(campo).value = valor;
        }
        form.querySelector('h2').textContent = datos ? 'Modificar gasto #' + datos.id : 'Cargar gasto';
        cancelar.hidden = !datos;
        form.querySelector('[role="alert"]').textContent = '';
        actualizarCaja();
        form.scrollIntoView({ block: 'start' });
        form.elements.descripcion.focus({ preventScroll: true });
    }

    if (form) {
        actualizarCaja();
        form.elements.medio_pago.addEventListener('change', actualizarCaja);
        cancelar.addEventListener('click', () => preparar(null));
        form.addEventListener('submit', event => {
            event.preventDefault();
            const datos = Object.fromEntries(new FormData(form));
            // La fecha deshabilitada no se incluye en FormData.
            datos.fecha = form.elements.fecha.value;
            enviar(form.action, datos, form);
        });
    }

    pagina.querySelector('tbody').addEventListener('click', event => {
        const boton = event.target.closest('[data-accion]');
        if (!boton) return;
        const fila = boton.closest('tr');
        const accion = boton.dataset.accion;
        const confirmacion = fila.querySelector('.gn-confirmar');
        if (accion === 'editar') {
            if (!cancelar.disabled) preparar(JSON.parse(fila.querySelector('script[type="application/json"]').textContent));
        } else if (accion === 'eliminar') {
            enviar(pagina.dataset.eliminar, { id: fila.dataset.id }, confirmacion);
        } else {
            const preguntar = accion === 'preguntar';
            fila.querySelector('.gn-acciones').hidden = preguntar;
            confirmacion.hidden = !preguntar;
            confirmacion.querySelector('[role="alert"]').textContent = '';
            fila.querySelector(preguntar ? '[data-accion="no"]' : '[data-accion="preguntar"]').focus();
        }
    });
})();
