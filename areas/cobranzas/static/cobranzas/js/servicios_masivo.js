// Edición masiva de servicios: elegir un prefijo (o todos), marcar uno, varios
// o todos y aplicar de una sola vez un cambio de precio, activar, desactivar
// o eliminar. Siempre pasa por una vista previa calculada por el servidor.
document.addEventListener('DOMContentLoaded', function () {
    const modalEl = document.getElementById('masivoModal');
    const btnAbrir = document.getElementById('btnMasivo');
    if (!modalEl || !btnAbrir || !window.servicioMasivoUrl) return;

    const $ = id => document.getElementById(id);
    const esc = s => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;')
        .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    const pesos = v => '$' + Number(v).toLocaleString('es-AR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

    const selPrefijo = $('masivoPrefijo');
    const inpBuscar = $('masivoBuscar');
    const chkTodos = $('masivoTodos');
    const lista = $('masivoLista');
    const contador = $('masivoContador');
    const panelPrecio = $('masivoPrecio');
    const selCampo = $('masivoCampo');
    const selOperacion = $('masivoOperacion');
    const inpValor = $('masivoValor');
    const btnPrevia = $('masivoBtnPrevia');
    const btnAplicar = $('masivoBtnAplicar');
    const boxError = $('masivoError');
    const boxOk = $('masivoOk');
    const previa = $('masivoPrevia');

    const chkSoloMarcados = $('masivoSoloMarcados');

    const estado = {
        servicios: [],          // los del prefijo elegido
        marcados: new Set(),    // ids
        preseleccion: null,     // ids que vienen marcados desde la tabla
        previaVigente: false,   // la vista previa corresponde a lo que está cargado
        aplicado: false,
    };
    const modal = new bootstrap.Modal(modalEl);

    // ══ Selección en la tabla de la página ══════════════════════════════════
    // Los servicios marcados se recuerdan al cambiar de página o filtrar
    // (sessionStorage), así se pueden juntar códigos de páginas distintas.
    const CLAVE_SEL = 'kairos.servicios.seleccion';
    const tabla = $('tbodyServicios');
    const chkPagina = $('selTodosPagina');
    const barra = $('selBarra');
    const seleccion = new Map();      // id → código
    try {
        JSON.parse(sessionStorage.getItem(CLAVE_SEL) || '[]').forEach(([id, cod]) => seleccion.set(Number(id), cod));
    } catch (_) { /* sin almacenamiento: la selección vive solo en esta página */ }

    function guardarSeleccion() {
        try { sessionStorage.setItem(CLAVE_SEL, JSON.stringify([...seleccion])); } catch (_) { /* nada */ }
    }

    function filasVisibles() {
        return tabla ? [...tabla.querySelectorAll('tr[data-id]')].filter(tr => tr.style.display !== 'none') : [];
    }

    function sincronizarTabla() {
        if (!tabla) return;
        tabla.querySelectorAll('input.sel-servicio').forEach(cb => {
            cb.checked = seleccion.has(Number(cb.value));
            cb.closest('tr')?.classList.toggle('is-seleccionada', cb.checked);
        });
        const vs = filasVisibles().map(tr => tr.querySelector('input.sel-servicio')).filter(Boolean);
        const marcadas = vs.filter(cb => cb.checked).length;
        if (chkPagina) {
            chkPagina.checked = vs.length > 0 && marcadas === vs.length;
            chkPagina.indeterminate = marcadas > 0 && marcadas < vs.length;
        }
        if (barra) {
            const n = seleccion.size;
            barra.hidden = n === 0;
            document.body.classList.toggle('con-sel-barra', n > 0);
            $('selCantidad').textContent = n;
            $('selTexto').textContent = n === 1 ? 'servicio seleccionado' : 'servicios seleccionados';
            const cods = [...seleccion.values()];
            $('selCodigos').textContent = cods.slice(0, 12).join(', ') + (cods.length > 12 ? ` y ${cods.length - 12} más` : '');
        }
    }

    tabla?.addEventListener('change', e => {
        const cb = e.target.closest('input.sel-servicio');
        if (!cb) return;
        cb.checked ? seleccion.set(Number(cb.value), cb.dataset.codigo) : seleccion.delete(Number(cb.value));
        guardarSeleccion();
        sincronizarTabla();
    });
    chkPagina?.addEventListener('change', () => {
        filasVisibles().forEach(tr => {
            const cb = tr.querySelector('input.sel-servicio');
            if (!cb) return;
            chkPagina.checked ? seleccion.set(Number(cb.value), cb.dataset.codigo) : seleccion.delete(Number(cb.value));
        });
        guardarSeleccion();
        sincronizarTabla();
    });
    $('selQuitar')?.addEventListener('click', () => { seleccion.clear(); guardarSeleccion(); sincronizarTabla(); });
    barra?.querySelectorAll('[data-sel-accion]').forEach(b => b.addEventListener('click', () =>
        abrir({ ids: [...seleccion.keys()], accion: b.dataset.selAccion })));
    // Filas agregadas sin recargar, filtro en vivo u orden: se re-sincroniza.
    if (tabla) new MutationObserver(sincronizarTabla).observe(tabla, { childList: true, subtree: true, attributes: true, attributeFilter: ['style'] });
    sincronizarTabla();

    function getCookie(name) {
        const c = document.cookie.split(';').map(x => x.trim()).find(x => x.startsWith(name + '='));
        return c ? decodeURIComponent(c.slice(name.length + 1)) : null;
    }

    function accion() {
        const r = modalEl.querySelector('input[name="masivoAccion"]:checked');
        return r ? r.value : 'precio';
    }

    function mostrar(box, msg) { box.textContent = msg; box.hidden = !msg; }
    function limpiarMensajes() { mostrar(boxError, ''); mostrar(boxOk, ''); }

    // Cualquier cambio invalida la vista previa: hay que volver a calcularla.
    function invalidarPrevia() {
        estado.previaVigente = false;
        btnAplicar.disabled = true;
        previa.hidden = true;
    }

    // ── Carga y lista ──────────────────────────────────────────────────────
    async function cargar() {
        lista.innerHTML = '<p class="masivo-vacio">Cargando…</p>';
        estado.marcados.clear();
        invalidarPrevia();
        try {
            const r = await fetch(`${window.servicioMasivoUrl}?prefijo=${encodeURIComponent(selPrefijo.value)}`);
            const data = await r.json();
            if (!r.ok) throw new Error(data.error || 'No se pudo cargar la lista.');
            estado.servicios = data.servicios;
        } catch (e) {
            estado.servicios = [];
            lista.innerHTML = `<p class="masivo-vacio">${esc(e.message)}</p>`;
            actualizarContador();
            return;
        }
        if (estado.preseleccion) {
            // Viene de la tabla: quedan marcados exactamente los que eligió.
            const existen = new Set(estado.servicios.map(s => s.id));
            estado.preseleccion.forEach(id => existen.has(id) && estado.marcados.add(id));
            // Los que ya no existen (borrados en otra pestaña) salen de la selección.
            [...seleccion.keys()].forEach(id => existen.has(id) || seleccion.delete(id));
            guardarSeleccion();
            sincronizarTabla();
            estado.preseleccion = null;
        } else if (selPrefijo.value) {
            // Con un prefijo elegido, arranca todo marcado (el caso típico: "todo S").
            estado.servicios.forEach(s => estado.marcados.add(s.id));
        }
        dibujarLista();
    }

    function visibles() {
        const t = inpBuscar.value.trim().toLowerCase();
        let vs = estado.servicios;
        if (chkSoloMarcados?.checked) vs = vs.filter(s => estado.marcados.has(s.id));
        if (!t) return vs;
        return vs.filter(s =>
            s.codigo.toLowerCase().includes(t) || s.descripcion.toLowerCase().includes(t));
    }

    function detallePrecio(s) {
        if (s.tipo_precio === 'rango') {
            return `Tramo ${pesos(s.rango_desde)} – ${pesos(s.rango_hasta)} · adicional <b>${pesos(s.monto)}</b>`;
        }
        return `Monto <b>${pesos(s.monto)}</b> · adicional <b>${pesos(s.adicional_fijo)}</b>`;
    }

    function dibujarLista() {
        const vs = visibles();
        if (!vs.length) {
            lista.innerHTML = `<p class="masivo-vacio">${estado.servicios.length ? 'Ningún servicio coincide con la búsqueda.' : 'No hay servicios con ese prefijo.'}</p>`;
        } else {
            lista.innerHTML = vs.map(s => `
                <label class="masivo-item ${s.activo ? '' : 'is-inactivo'}" role="listitem">
                    <input type="checkbox" class="form-check-input" data-id="${s.id}" ${estado.marcados.has(s.id) ? 'checked' : ''}>
                    <span class="masivo-item-cod">${esc(s.codigo)}</span>
                    <span class="masivo-item-txt">
                        <span class="masivo-item-desc">${esc(s.descripcion)}</span>
                        <span class="masivo-item-precio">${detallePrecio(s)}${s.activo ? '' : ' · <em>inactivo</em>'}</span>
                    </span>
                </label>`).join('');
        }
        actualizarContador();
    }

    function actualizarContador() {
        const n = estado.marcados.size;
        contador.textContent = `${n} seleccionado${n === 1 ? '' : 's'} de ${estado.servicios.length}`;
        const vs = visibles();
        const marcadosVisibles = vs.filter(s => estado.marcados.has(s.id)).length;
        chkTodos.checked = vs.length > 0 && marcadosVisibles === vs.length;
        chkTodos.indeterminate = marcadosVisibles > 0 && marcadosVisibles < vs.length;
        btnPrevia.disabled = n === 0;
    }

    lista.addEventListener('change', e => {
        const cb = e.target.closest('input[data-id]');
        if (!cb) return;
        const id = Number(cb.dataset.id);
        cb.checked ? estado.marcados.add(id) : estado.marcados.delete(id);
        invalidarPrevia();
        actualizarContador();
    });

    chkTodos.addEventListener('change', () => {
        visibles().forEach(s => chkTodos.checked ? estado.marcados.add(s.id) : estado.marcados.delete(s.id));
        invalidarPrevia();
        dibujarLista();
    });

    selPrefijo.addEventListener('change', () => {
        inpBuscar.value = '';
        if (chkSoloMarcados) chkSoloMarcados.checked = false;
        limpiarMensajes();
        cargar();
    });
    inpBuscar.addEventListener('input', dibujarLista);
    chkSoloMarcados?.addEventListener('change', dibujarLista);

    // ── Acción ─────────────────────────────────────────────────────────────
    const TEXTOS_VALOR = {
        sumar:      ['Importe a sumar ($)', 'Ej: 500 → si estaba en $500 pasa a $1.000.'],
        restar:     ['Importe a restar ($)', 'Ej: 100 → si estaba en $500 pasa a $400.'],
        porcentaje: ['Porcentaje (%)', 'Ej: 10 sube un 10 %; -10 baja un 10 %.'],
        fijar:      ['Nuevo valor ($)', 'Todos los seleccionados quedan con este valor.'],
    };

    function actualizarFormulario() {
        const a = accion();
        if (panelPrecio) panelPrecio.hidden = a !== 'precio';
        $('masivoAvisoEliminar').hidden = a !== 'eliminar';
        modalEl.querySelectorAll('.masivo-accion').forEach(l =>
            l.classList.toggle('is-activa', l.querySelector('input').checked));
        if (selOperacion) {
            const [label, ayuda] = TEXTOS_VALOR[selOperacion.value];
            $('masivoValorLabel').textContent = label;
            $('masivoValorAyuda').textContent = ayuda;
            $('masivoCampoAyuda').textContent = selCampo.value === 'adicional'
                ? 'En los tramos por rango es su monto; en los fijos, el adicional.'
                : 'El campo Monto de cada servicio (en los tramos es el mismo adicional).';
        }
        btnAplicar.classList.toggle('btn-danger', a === 'eliminar');
        btnAplicar.classList.toggle('btn-primary', a !== 'eliminar');
        btnAplicar.innerHTML = a === 'eliminar'
            ? '<i class="bi bi-trash3"></i> Eliminar seleccionados'
            : '<i class="bi bi-check2-circle"></i> Aplicar cambios';
    }

    modalEl.querySelectorAll('input[name="masivoAccion"]').forEach(r =>
        r.addEventListener('change', () => { invalidarPrevia(); limpiarMensajes(); actualizarFormulario(); }));
    [selCampo, selOperacion, inpValor].forEach(el => el && el.addEventListener('input', () => {
        invalidarPrevia(); actualizarFormulario();
    }));
    inpValor && inpValor.addEventListener('keydown', e => {
        if (e.key === 'Enter') { e.preventDefault(); btnPrevia.click(); }
    });

    // ── Envío ──────────────────────────────────────────────────────────────
    async function enviar(previsualizar) {
        const body = { ids: [...estado.marcados], accion: accion(), previsualizar };
        if (body.accion === 'precio') {
            body.campo = selCampo.value;
            body.operacion = selOperacion.value;
            body.valor = inpValor.value;
        }
        const r = await fetch(window.servicioMasivoUrl, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCookie('csrftoken') },
            body: JSON.stringify(body),
        });
        let data = {};
        try { data = await r.json(); } catch (_) { /* respuesta no JSON */ }
        if (!r.ok) throw new Error(data.error || `Error ${r.status} del servidor.`);
        return data;
    }

    function textoCelda(c, valor) {
        return /^-?\d+(\.\d+)?$/.test(valor) ? pesos(valor) : esc(valor);
    }

    function dibujarPrevia(data) {
        const filas = data.cambios.map(c => {
            const igual = c.antes === c.despues;
            const sube = !igual && Number(c.despues) > Number(c.antes);
            return `<tr class="${igual ? 'is-igual' : ''}">
                <td data-label="Código"><span class="codigo-badge">${esc(c.codigo)}</span></td>
                <td data-label="Descripción">${esc(c.descripcion)}</td>
                <td data-label="Campo">${esc(c.campo || '—')}</td>
                <td data-label="Antes">${textoCelda(c, c.antes)}</td>
                <td data-label="Después" class="${data.accion === 'precio' && !igual ? (sube ? 'is-sube' : 'is-baja') : ''}">
                    ${textoCelda(c, c.despues)}${igual ? ' <small>(sin cambio)</small>' : ''}</td>
            </tr>`;
        });
        (data.protegidos || []).forEach(cod => filas.push(`<tr class="is-protegido">
            <td data-label="Código"><span class="codigo-badge">${esc(cod)}</span></td>
            <td data-label="Descripción" colspan="4">Tiene cobros: no se elimina (podés desactivarlo).</td></tr>`));
        $('masivoPreviaBody').innerHTML = filas.join('') ||
            '<tr><td colspan="5" class="masivo-vacio">No hay nada para cambiar: ya están así.</td></tr>';
        const n = data.modificados;
        $('masivoPreviaResumen').textContent =
            `· ${n} servicio${n === 1 ? '' : 's'} a ${data.accion === 'eliminar' ? 'eliminar' : 'modificar'}` +
            (data.sin_cambio ? ` · ${data.sin_cambio} sin cambio` : '');
        previa.hidden = false;
        return n;
    }

    btnPrevia.addEventListener('click', async () => {
        limpiarMensajes();
        btnPrevia.disabled = true;
        try {
            const data = await enviar(true);
            const n = dibujarPrevia(data);
            estado.previaVigente = n > 0;
            btnAplicar.disabled = n === 0;
            previa.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        } catch (e) {
            invalidarPrevia();
            mostrar(boxError, e.message);
        } finally {
            btnPrevia.disabled = estado.marcados.size === 0;
        }
    });

    btnAplicar.addEventListener('click', async () => {
        if (!estado.previaVigente) return;
        limpiarMensajes();
        btnAplicar.disabled = true;
        try {
            const data = await enviar(false);
            dibujarPrevia(data);
            let msg = data.accion === 'eliminar'
                ? `Se eliminaron ${data.modificados} servicio(s).`
                : `Listo: ${data.modificados} servicio(s) actualizado(s).`;
            if (data.protegidos && data.protegidos.length) {
                msg += ` No se eliminaron (tienen cobros): ${data.protegidos.join(', ')}.`;
            }
            mostrar(boxOk, msg);
            estado.aplicado = true;
            estado.previaVigente = false;
            const marcadosAntes = [...estado.marcados];
            if (data.accion === 'eliminar') {
                // Los eliminados salen de la selección de la tabla.
                data.cambios.forEach(c => seleccion.delete(c.id));
                guardarSeleccion();
            } else {
                estado.preseleccion = marcadosAntes;   // siguen marcados para otro cambio
            }
            await cargar();               // la lista muestra los valores nuevos
            previa.hidden = false;        // y queda a la vista lo que se hizo
        } catch (e) {
            mostrar(boxError, e.message);
            btnAplicar.disabled = false;
        }
    });

    // Al cerrar después de aplicar, se recarga la tabla de la página.
    modalEl.addEventListener('hidden.bs.modal', () => {
        if (estado.aplicado) window.location.reload();
    });

    // ids: servicios ya marcados (desde la tabla); accion: la que se eligió en la barra.
    function abrir({ ids = null, accion: accionInicial = null } = {}) {
        limpiarMensajes();
        inpBuscar.value = '';
        if (ids && ids.length) {
            estado.preseleccion = ids;
            selPrefijo.value = '';                 // todos: pueden venir de prefijos distintos
            if (chkSoloMarcados) chkSoloMarcados.checked = true;
        } else if (chkSoloMarcados) {
            chkSoloMarcados.checked = false;
        }
        if (accionInicial) {
            const r = modalEl.querySelector(`input[name="masivoAccion"][value="${accionInicial}"]`);
            if (r) r.checked = true;
        }
        actualizarFormulario();
        modal.show();
        cargar();
        if (accionInicial === 'precio') modalEl.addEventListener('shown.bs.modal', () => inpValor?.focus(), { once: true });
    }

    btnAbrir.addEventListener('click', () => abrir());
});
