// Escapa texto antes de meterlo en innerHTML (código/descripción los carga un usuario).
function escHtml(str) {
    return String(str ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;')
        .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

document.addEventListener('DOMContentLoaded', function () {

    // ─── Helpers ────────────────────────────────────────────────────────────

    function getCookie(name) {
        let v = null;
        document.cookie.split(';').forEach(c => {
            const [k, val] = c.trim().split('=');
            if (k === name) v = decodeURIComponent(val);
        });
        return v;
    }

    async function postForm(url, fd) {
        return fetch(url, {
            method: 'POST',
            headers: { 'X-CSRFToken': getCookie('csrftoken') },
            body: fd
        });
    }

    // Texto seguro para armar HTML (descripciones con <, &, comillas…)
    function esc(valor) {
        return String(valor == null ? '' : valor)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    }

    function parseMonto(valor) {
        if (!valor && valor !== 0) return '';
        if (typeof valor === 'number') return valor.toFixed(2);
        let str = String(valor).trim().replace(',', '.');
        let num = parseFloat(str);
        return isNaN(num) ? '' : num.toFixed(2);
    }

    // ─── Refs ────────────────────────────────────────────────────────────────

    const modalEl       = document.getElementById('servicioModal');
    const modal         = modalEl ? new bootstrap.Modal(modalEl) : null;
    const elimModalEl   = document.getElementById('eliminarModal');
    const elimModal     = elimModalEl ? new bootstrap.Modal(elimModalEl) : null;
    const form          = document.getElementById('formServicio');
    const btnNuevo      = document.getElementById('btnNuevoServicio');
    const btnGuardar    = document.getElementById('btnGuardarServicio');
    const formError     = document.getElementById('formError');

    // Código selector
    const selectPrefijo           = document.getElementById('selectPrefijo');
    const codigoPreview           = document.getElementById('codigoPreview');
    const codigoHint              = document.getElementById('codigoHint');
    const codigoSelectorRow       = document.getElementById('codigoSelectorRow');
    const codigoEditDisplay       = document.getElementById('codigoEditDisplay');
    const codigoEditBadge         = document.getElementById('codigoEditBadge');
    const nuevoPrefijoPannel      = document.getElementById('nuevoPrefijoPannel');
    const eliminarPrefijoPannel   = document.getElementById('eliminarPrefijoPannel');
    const inputNuevoPrefijo       = document.getElementById('inputNuevoPrefijo');
    const btnConfirmarPrefijo     = document.getElementById('btnConfirmarPrefijo');
    const btnCancelarPrefijo      = document.getElementById('btnCancelarPrefijo');
    const btnAgregarPrefijo       = document.getElementById('btnAgregarPrefijo');
    const btnEliminarPrefijo      = document.getElementById('btnEliminarPrefijo');
    const btnConfirmarElimPrefijo = document.getElementById('btnConfirmarEliminarPrefijo');
    const btnCancelarElimPrefijo  = document.getElementById('btnCancelarEliminarPrefijo');
    const eliminarPrefijoNombre   = document.getElementById('eliminarPrefijoNombre');
    const errorNuevoPrefijo       = document.getElementById('errorNuevoPrefijo');
    const errorEliminarPrefijo    = document.getElementById('errorEliminarPrefijo');
    const idCodigo                = document.getElementById('id_codigo');

    // Tipo de precio / rango
    const selectTipoPrecio  = document.getElementById('id_tipo_precio');
    const wrapRangoDesde    = document.getElementById('wrapRangoDesde');
    const wrapRangoHasta    = document.getElementById('wrapRangoHasta');
    const inputRangoDesde   = document.getElementById('id_rango_desde');
    const inputRangoHasta   = document.getElementById('id_rango_hasta');
    const wrapAdicionalFijo = document.getElementById('wrapAdicionalFijo');
    const inputAdicionalFijo= document.getElementById('id_adicional_fijo');
    const hintMonto         = document.getElementById('hintMonto');

    function actualizarVisibilidadRango() {
        const esRango = selectTipoPrecio?.value === 'rango';
        if (wrapRangoDesde) wrapRangoDesde.style.display = esRango ? '' : 'none';
        if (wrapRangoHasta) wrapRangoHasta.style.display = esRango ? '' : 'none';
        // El adicional propio solo aplica a los servicios "Fijo".
        if (wrapAdicionalFijo) wrapAdicionalFijo.style.display = esRango ? 'none' : '';
        if (hintMonto) {
            hintMonto.textContent = esRango
                ? 'Adicional a cobrar en este tramo (nuestra ganancia).'
                : 'Precio base del servicio (lo que cuesta). La ganancia va en "Adicional".';
        }
    }

    if (selectTipoPrecio) {
        selectTipoPrecio.addEventListener('change', actualizarVisibilidadRango);
        actualizarVisibilidadRango();
    }

    let pkEliminar = null;

    // ─── Descripción repetida ───────────────────────────────────────────────
    // El servidor avisa (409) si otro servicio ya tiene la misma descripción;
    // el segundo clic en "Guardar igual" lo confirma.
    let confirmarDuplicado = false;
    const TEXTO_GUARDAR = 'Guardar servicio';

    function limpiarAvisoDuplicado() {
        if (!confirmarDuplicado) return;
        confirmarDuplicado = false;
        if (btnGuardar) btnGuardar.textContent = TEXTO_GUARDAR;
        if (formError) {
            formError.style.display = 'none';
            formError.classList.remove('alerta-aviso');
        }
    }

    function mostrarAvisoDuplicado(duplicados) {
        confirmarDuplicado = true;
        const lista = (duplicados || [])
            .map(d => `${d.codigo} (${d.activo ? 'activo' : 'inactivo'})`).join(', ');
        if (formError) {
            formError.classList.add('alerta-aviso');
            formError.textContent = `Ya existe un servicio con esa descripción: ${lista}. `
                + 'Cambiá la descripción o tocá "Guardar igual" para crearlo de todos modos.';
            formError.style.display = 'block';
        }
        if (btnGuardar) btnGuardar.textContent = 'Guardar igual';
    }

    document.getElementById('id_descripcion')?.addEventListener('input', limpiarAvisoDuplicado);

    // ─── Último prefijo recordado ────────────────────────────────────────────
    const STORAGE_KEY_PREFIJO = 'cobranzas_ultimo_prefijo';

    function guardarUltimoPrefijo(prefijo) {
        try { localStorage.setItem(STORAGE_KEY_PREFIJO, prefijo); } catch {}
    }

    function leerUltimoPrefijo() {
        try { return localStorage.getItem(STORAGE_KEY_PREFIJO) || ''; } catch { return ''; }
    }

    // ═══════════════════════════════════════════════════════════════════════
    // ─── MÓDULO DE ORDENAMIENTO CLIENT-SIDE ─────────────────────────────
    //
    // Motivación: el ordenamiento en DB varía entre SQLite (dev) y
    // PostgreSQL/MySQL (prod) por diferencias de collation y soporte de
    // orden alfanumérico. Moverlo al cliente garantiza comportamiento
    // idéntico en todos los entornos y le da al usuario control total.
    //
    // Preferencia persistida en localStorage → sobrevive navegación y
    // recargas, sin necesidad de parámetros en la URL.
    // ═══════════════════════════════════════════════════════════════════════

    const STORAGE_KEY_ORDEN = 'cobranzas_orden_servicios';
    const tbody             = document.getElementById('tbodyServicios');
    const selectOrden       = document.getElementById('selectOrden');

    /**
     * Comparador alfanumérico natural.
     * "EX2" < "EX10" < "TR1"  (en lugar del léxico "EX10" < "EX2")
     */
    function cmpAlfaNum(a, b) {
        return a.localeCompare(b, 'es', { numeric: true, sensitivity: 'base' });
    }

    /**
     * Ordena las filas visibles del tbody según la clave indicada.
     * No toca filas sin data-id (ej: fila vacía).
     *
     * @param {string} clave  – formato "campo_direccion", ej: "codigo_asc"
     */
    function ordenarTabla(clave) {
        if (!tbody) return;

        const filas = [...tbody.querySelectorAll('tr[data-id]')];
        if (!filas.length) return;

        const [campo, dir] = clave.split('_');
        const asc = (dir !== 'desc');

        filas.sort((a, b) => {
            let va, vb;

            switch (campo) {
                case 'monto':
                    va = parseFloat(a.dataset.monto) || 0;
                    vb = parseFloat(b.dataset.monto) || 0;
                    return asc ? va - vb : vb - va;

                case 'activo':
                    // true=1, false=0
                    va = a.dataset.activo === 'true' ? 1 : 0;
                    vb = b.dataset.activo === 'true' ? 1 : 0;
                    // desc → activos (1) primero; asc → inactivos (0) primero
                    return asc ? va - vb : vb - va;

                case 'descripcion':
                    va = (a.dataset.descripcion || '').toLowerCase();
                    vb = (b.dataset.descripcion || '').toLowerCase();
                    return asc ? va.localeCompare(vb, 'es') : vb.localeCompare(va, 'es');

                case 'codigo':
                default:
                    va = a.dataset.codigo || '';
                    vb = b.dataset.codigo || '';
                    return asc ? cmpAlfaNum(va, vb) : cmpAlfaNum(vb, va);
            }
        });

        // Re-insertar en el nuevo orden (mantiene filas especiales al final)
        filas.forEach(tr => tbody.appendChild(tr));

        // Actualizar flechas en los headers
        actualizarFlechasHeader(campo, asc);
    }

    /** Dibuja ↑ / ↓ en el th activo y limpia los demás. */
    function actualizarFlechasHeader(campoActivo, asc) {
        document.querySelectorAll('.th-sort-arrow').forEach(el => {
            const col = el.dataset.col;
            if (col === campoActivo) {
                el.textContent = asc ? ' ↑' : ' ↓';
                el.closest('th')?.classList.add('th-sorted');
            } else {
                el.textContent = '';
                el.closest('th')?.classList.remove('th-sorted');
            }
        });
    }

    /**
     * Guarda la preferencia y pide al servidor la lista en ese orden.
     * El orden es de TODOS los servicios (no solo de los que se ven en la
     * página): por eso se recarga desde la primera página.
     */
    function aplicarOrden(clave) {
        try { localStorage.setItem(STORAGE_KEY_ORDEN, clave); } catch {}
        if (selectOrden) selectOrden.value = clave;
        document.getElementById('formFiltros')?.submit();
    }

    // Inicialización: el servidor ya ordenó (?orden=). Si no vino en la URL y
    // hay una preferencia guardada distinta, se pide una vez con ese orden.
    const ordenGuardado = (() => {
        try { return localStorage.getItem(STORAGE_KEY_ORDEN) || 'codigo_asc'; } catch { return 'codigo_asc'; }
    })();
    const ordenUrl = new URLSearchParams(location.search).get('orden');
    if (!ordenUrl && selectOrden && ordenGuardado !== selectOrden.value
            && [...selectOrden.options].some(o => o.value === ordenGuardado)) {
        selectOrden.value = ordenGuardado;
        document.getElementById('formFiltros')?.submit();
    }
    if (selectOrden) {
        const [campoIni, dirIni] = selectOrden.value.split('_');
        actualizarFlechasHeader(campoIni, dirIni !== 'desc');
    }

    // Cambio desde el select desplegable
    if (selectOrden) {
        selectOrden.addEventListener('change', () => aplicarOrden(selectOrden.value));
    }

    // Clic en cabecera de columna → alterna asc/desc
    document.querySelectorAll('.th-sortable').forEach(th => {
        th.style.cursor = 'pointer';
        th.addEventListener('click', () => {
            const col = th.dataset.col;
            const [actualCampo, actualDir] = (selectOrden?.value || ordenGuardado).split('_');
            // Si ya estamos ordenados por esta columna, invertir; sino asc
            const nuevaDir = (col === actualCampo && actualDir === 'asc') ? 'desc' : 'asc';
            aplicarOrden(`${col}_${nuevaDir}`);
        });
    });

    // ─── 1. BUSCADOR EN VIVO ────────────────────────────────────────────────
    // Mientras se escribe se filtran al instante las filas que se ven y, al
    // dejar de escribir, se busca en el servidor en TODOS los servicios (la
    // paginación se mantiene a la vista y respeta la búsqueda).

    const inputBusqueda     = document.getElementById('inputBusqueda');
    const btnLimpiarBusq    = document.getElementById('btnLimpiarBusqueda');
    const formFiltros       = document.getElementById('formFiltros');
    const CLAVE_FOCO        = 'kairos.servicios.buscando';

    function filtrarVisibles(termino) {
        const t = termino.toLowerCase().trim();
        if (btnLimpiarBusq) btnLimpiarBusq.style.display = t ? 'flex' : 'none';
        (tbody ? [...tbody.querySelectorAll('tr[data-id]')] : []).forEach(tr => {
            tr.style.display = (!t || (tr.dataset.search || '').includes(t)) ? '' : 'none';
        });
    }

    function buscarEnServidor() {
        try { sessionStorage.setItem(CLAVE_FOCO, '1'); } catch {}
        formFiltros?.submit();
    }

    if (inputBusqueda) {
        let debounce;
        const valorInicial = inputBusqueda.value;
        inputBusqueda.addEventListener('input', () => {
            filtrarVisibles(inputBusqueda.value);
            clearTimeout(debounce);
            if (inputBusqueda.value.trim() === valorInicial.trim()) return;
            debounce = setTimeout(buscarEnServidor, 550);
        });
        inputBusqueda.addEventListener('keydown', e => {
            if (e.key === 'Enter') { e.preventDefault(); clearTimeout(debounce); buscarEnServidor(); }
        });
        // Después de buscar, el cursor vuelve al buscador para seguir escribiendo.
        let volverAlBuscador = false;
        try { volverAlBuscador = sessionStorage.getItem(CLAVE_FOCO) === '1'; sessionStorage.removeItem(CLAVE_FOCO); } catch {}
        if (volverAlBuscador) {
            inputBusqueda.focus();
            const fin = inputBusqueda.value.length;
            inputBusqueda.setSelectionRange(fin, fin);
        }
    }

    if (btnLimpiarBusq) {
        btnLimpiarBusq.addEventListener('click', () => {
            if (inputBusqueda) inputBusqueda.value = '';
            buscarEnServidor();
        });
    }

    // ─── 2. SELECTOR DE CÓDIGO / AUTOINCREMENTO ─────────────────────────────

    async function cargarSiguienteCodigo(prefijo) {
        codigoPreview.textContent = '…';
        codigoHint.textContent    = '';
        try {
            const r = await fetch(`${window.servicioSiguienteUrl}?prefijo=${encodeURIComponent(prefijo)}`);
            const d = await r.json();
            if (d.codigo) {
                idCodigo.value            = d.codigo;
                codigoPreview.textContent = d.codigo;
                codigoHint.textContent    = '← código que se asignará';
            }
        } catch {
            codigoPreview.textContent = '—';
            codigoHint.textContent    = 'Error al obtener código';
        }
    }

    /** Muestra/oculta el botón "Eliminar prefijo" según si hay uno seleccionado */
    function actualizarBtnEliminar() {
        if (!btnEliminarPrefijo || !selectPrefijo) return;
        btnEliminarPrefijo.style.display = selectPrefijo.value ? 'inline-flex' : 'none';
    }

    /** Cierra ambos sub-paneles sin tocar el select */
    function cerrarPanelesPrefijo() {
        if (nuevoPrefijoPannel)    nuevoPrefijoPannel.style.display    = 'none';
        if (eliminarPrefijoPannel) eliminarPrefijoPannel.style.display = 'none';
        if (errorNuevoPrefijo)     errorNuevoPrefijo.style.display     = 'none';
        if (errorEliminarPrefijo)  errorEliminarPrefijo.style.display  = 'none';
        if (inputNuevoPrefijo)     inputNuevoPrefijo.value             = '';
    }

    if (selectPrefijo) {
        selectPrefijo.addEventListener('change', () => {
            cerrarPanelesPrefijo();
            actualizarBtnEliminar();
            const val = selectPrefijo.value;
            if (!val) {
                idCodigo.value            = '';
                codigoPreview.textContent = '—';
                codigoHint.textContent    = '';
                return;
            }
            guardarUltimoPrefijo(val);
            cargarSiguienteCodigo(val);
        });
    }

    // Botón externo: Agregar prefijo
    if (btnAgregarPrefijo) {
        btnAgregarPrefijo.addEventListener('click', () => {
            const yaAbierto = nuevoPrefijoPannel?.style.display === 'block';
            cerrarPanelesPrefijo();
            if (!yaAbierto) {
                nuevoPrefijoPannel.style.display = 'block';
                setTimeout(() => inputNuevoPrefijo?.focus(), 50);
            }
        });
    }

    // Botón externo: Eliminar prefijo seleccionado
    if (btnEliminarPrefijo) {
        btnEliminarPrefijo.addEventListener('click', () => {
            const prefijo = selectPrefijo?.value;
            if (!prefijo) return;
            const yaAbierto = eliminarPrefijoPannel?.style.display === 'block';
            cerrarPanelesPrefijo();
            if (!yaAbierto) {
                if (eliminarPrefijoNombre) eliminarPrefijoNombre.textContent = prefijo;
                eliminarPrefijoPannel.style.display = 'block';
            }
        });
    }

    // Confirmar agregar prefijo
    if (btnConfirmarPrefijo) {
        btnConfirmarPrefijo.addEventListener('click', async () => {
            const nuevo = (inputNuevoPrefijo?.value || '').trim().toUpperCase();
            if (!nuevo) { mostrarErrorPrefijo('Ingresá un prefijo.'); return; }
            if (!/^[A-Z]{1,10}$/.test(nuevo)) { mostrarErrorPrefijo('Solo letras, máximo 10 caracteres.'); return; }

            const fd = new FormData();
            fd.append('prefijo', nuevo);
            try {
                const r = await postForm(window.servicioPrefijosUrl, fd);
                const d = await r.json();
                if (d.error) { mostrarErrorPrefijo(d.error); return; }

                actualizarSelectPrefijos(d.prefijos, nuevo);
                cerrarPanelesPrefijo();
                actualizarBtnEliminar();
                guardarUltimoPrefijo(nuevo);
                cargarSiguienteCodigo(nuevo);
            } catch {
                mostrarErrorPrefijo('Error de conexión.');
            }
        });
    }

    if (btnCancelarPrefijo) {
        btnCancelarPrefijo.addEventListener('click', () => {
            cerrarPanelesPrefijo();
        });
    }

    // Confirmar eliminar prefijo
    if (btnConfirmarElimPrefijo) {
        btnConfirmarElimPrefijo.addEventListener('click', async () => {
            const prefijo = selectPrefijo?.value;
            if (!prefijo) return;

            const fd = new FormData();
            fd.append('prefijo', prefijo);
            fd.append('accion', 'eliminar');
            try {
                const r = await postForm(window.servicioPrefijosUrl, fd);
                const d = await r.json();
                if (d.error) {
                    if (errorEliminarPrefijo) {
                        errorEliminarPrefijo.textContent  = d.error;
                        errorEliminarPrefijo.style.display = 'block';
                    }
                    return;
                }
                actualizarSelectPrefijos(d.prefijos, '');
                cerrarPanelesPrefijo();
                idCodigo.value            = '';
                codigoPreview.textContent = '—';
                codigoHint.textContent    = '';
                actualizarBtnEliminar();
            } catch {
                if (errorEliminarPrefijo) {
                    errorEliminarPrefijo.textContent  = 'Error de conexión.';
                    errorEliminarPrefijo.style.display = 'block';
                }
            }
        });
    }

    if (btnCancelarElimPrefijo) {
        btnCancelarElimPrefijo.addEventListener('click', () => {
            cerrarPanelesPrefijo();
        });
    }

    // Enter en input nuevo prefijo → confirmar
    if (inputNuevoPrefijo) {
        inputNuevoPrefijo.addEventListener('keydown', e => {
            if (e.key === 'Enter') { e.preventDefault(); btnConfirmarPrefijo?.click(); }
        });
        inputNuevoPrefijo.addEventListener('input', () => {
            inputNuevoPrefijo.value = inputNuevoPrefijo.value.toUpperCase();
        });
    }

    function mostrarErrorPrefijo(msg) {
        if (!errorNuevoPrefijo) return;
        errorNuevoPrefijo.textContent  = msg;
        errorNuevoPrefijo.style.display = 'block';
    }

    function actualizarSelectPrefijos(prefijos, seleccionado) {
        if (!selectPrefijo) return;
        selectPrefijo.innerHTML = '<option value="">— Prefijo —</option>';
        prefijos.forEach(p => {
            const opt = document.createElement('option');
            opt.value = p; opt.textContent = p;
            selectPrefijo.appendChild(opt);
        });
        if (seleccionado) selectPrefijo.value = seleccionado;
    }

    // ─── 3. AUTOFOCUS ────────────────────────────────────────────────────────

    // Modal servicio: foco en el select de prefijo (nuevo) o descripción (editar)
    if (modalEl) {
        modalEl.addEventListener('shown.bs.modal', () => {
            const pk = document.getElementById('servicioPk')?.value;
            if (!pk) {
                // Nuevo: foco en selector de prefijo
                selectPrefijo?.focus();
            } else {
                // Editar: foco en descripción (primer campo editable)
                document.getElementById('id_descripcion')?.focus();
            }
        });
    }

    // Modal eliminar: foco en botón confirmar
    if (elimModalEl) {
        elimModalEl.addEventListener('shown.bs.modal', () => {
            document.getElementById('confirmarEliminarBtn')?.focus();
        });
    }

    // ─── 4. RESET Y POBLACIÓN DEL FORMULARIO ────────────────────────────────

    function ocultarError() {
        if (formError) {
            formError.style.display = 'none';
            formError.classList.remove('alerta-aviso');
        }
        confirmarDuplicado = false;
        if (btnGuardar) btnGuardar.textContent = TEXTO_GUARDAR;
    }

    function resetForm(mantenerPrefijo) {
        if (!form) return;
        form.reset();
        document.getElementById('servicioPk').value = '';
        document.getElementById('id_activo').checked = true;
        document.getElementById('id_monto').value    = '';
        document.getElementById('id_descripcion').value = '';
        document.getElementById('id_proveedor').value   = '';
        idCodigo.value = '';
        if (selectTipoPrecio) selectTipoPrecio.value = 'fijo';
        if (inputRangoDesde)   inputRangoDesde.value   = '';
        if (inputRangoHasta)   inputRangoHasta.value   = '';
        if (inputAdicionalFijo) inputAdicionalFijo.value = '';
        actualizarVisibilidadRango();

        // Resetear selector de código: restaurar último prefijo si corresponde
        const ultimoPrefijo = mantenerPrefijo || leerUltimoPrefijo();
        if (selectPrefijo) {
            selectPrefijo.value = ultimoPrefijo || '';
        }
        if (ultimoPrefijo && selectPrefijo && selectPrefijo.value === ultimoPrefijo) {
            // Hay un prefijo recordado y existe en el select → cargar siguiente código
            cargarSiguienteCodigo(ultimoPrefijo);
        } else {
            if (codigoPreview) codigoPreview.textContent = '—';
            if (codigoHint)    codigoHint.textContent    = '';
        }
        cerrarPanelesPrefijo();
        actualizarBtnEliminar();

        // Mostrar selector, ocultar display edición
        if (codigoSelectorRow) codigoSelectorRow.style.display = '';
        if (codigoEditDisplay) codigoEditDisplay.style.display = 'none';

        ocultarError();
    }

    function poblarFormulario(servicio) {
        document.getElementById('servicioPk').value         = servicio.id;
        document.getElementById('id_descripcion').value     = servicio.descripcion;
        document.getElementById('id_proveedor').value       = servicio.proveedor || '';
        document.getElementById('id_activo').checked        = servicio.activo === true;
        document.getElementById('id_monto').value           = parseMonto(servicio.monto);
        if (inputAdicionalFijo) inputAdicionalFijo.value = servicio.adicional_fijo != null ? parseMonto(servicio.adicional_fijo) : '';
        if (selectTipoPrecio) selectTipoPrecio.value = servicio.tipo_precio || 'fijo';
        if (inputRangoDesde)  inputRangoDesde.value  = servicio.rango_desde != null ? parseMonto(servicio.rango_desde) : '';
        if (inputRangoHasta)  inputRangoHasta.value  = servicio.rango_hasta != null ? parseMonto(servicio.rango_hasta) : '';
        actualizarVisibilidadRango();

        // En edición el código no cambia: mostrar como badge, ocultar selector
        idCodigo.value = servicio.codigo;
        if (codigoEditBadge)    codigoEditBadge.textContent    = servicio.codigo;
        if (codigoSelectorRow)  codigoSelectorRow.style.display = 'none';
        if (codigoEditDisplay)  codigoEditDisplay.style.display = '';
        if (nuevoPrefijoPannel) nuevoPrefijoPannel.style.display = 'none';

        document.getElementById('servicioModalLabel').textContent = 'Editar servicio';
        ocultarError();
        window.kairosServicios?.ponerModo?.('uno', true);
    }

    // ─── Helper: agregar fila a la tabla sin recargar ────────────────────────

    function agregarFilaTabla(servicio) {
        if (!tbody) return;

        // Quitar fila vacía si existe
        const rowEmpty = tbody.querySelector('#rowEmpty, #rowLiveEmpty');
        if (rowEmpty) rowEmpty.remove();

        // Antes se deducía de si otra fila ya tenía botones: con la lista vacía,
        // el primer servicio creado quedaba sin Editar / Desactivar / Eliminar.
        const permisos     = window.servicioPermisos || {};
        const puedeEditar  = permisos.editar === true;
        const puedeEliminar= permisos.eliminar === true;
        const tieneAcciones= puedeEditar || puedeEliminar;

        const estadoClass = servicio.activo ? 'estado-activo' : 'estado-inactivo';
        const estadoText  = servicio.activo ? 'Activo' : 'Inactivo';
        const montoFmt    = parseFloat(servicio.monto).toFixed(2);
        const proveedor   = esc(servicio.proveedor || '—');
        const esRango     = (servicio.tipo_precio || 'fijo') === 'rango';
        const adicFijo    = parseFloat(servicio.adicional_fijo || 0);
        const rangoCell   = esRango
            ? `<span class="rango-badge">$${parseFloat(servicio.rango_desde || 0).toFixed(0)} – $${parseFloat(servicio.rango_hasta || 0).toFixed(0)}</span>`
            : `<span class="rango-badge rango-badge-fijo">Fijo</span>${adicFijo ? ` <span class="rango-badge" style="margin-left:.25rem;">+$${adicFijo.toFixed(0)} adic.</span>` : ''}`;

        const accionesHtml = tieneAcciones ? `
            <td>
                <div class="acciones-cell">
                    ${puedeEditar ? `
                    <button class="btn-accion btn-editar" data-id="${esc(servicio.id)}">Editar</button>
                    <button class="btn-accion btn-activar" data-id="${esc(servicio.id)}" data-activo="${servicio.activo}">
                        ${servicio.activo ? 'Desactivar' : 'Activar'}
                    </button>` : ''}
                    ${puedeEliminar ? `
                    <button class="btn-accion btn-eliminar" data-id="${esc(servicio.id)}" data-codigo="${esc(servicio.codigo)}">Eliminar</button>
                    ` : ''}
                </div>
            </td>` : '';

        const tr = document.createElement('tr');
        tr.dataset.id          = servicio.id;
        tr.dataset.codigo      = servicio.codigo;
        tr.dataset.descripcion = servicio.descripcion;
        tr.dataset.monto       = montoFmt;
        tr.dataset.proveedor   = servicio.proveedor || '';
        tr.dataset.activo      = servicio.activo ? 'true' : 'false';
        tr.dataset.tipoPrecio    = servicio.tipo_precio || 'fijo';
        tr.dataset.adicionalFijo = adicFijo.toFixed(2);
        tr.dataset.rangoDesde    = servicio.rango_desde != null ? servicio.rango_desde : '';
        tr.dataset.rangoHasta    = servicio.rango_hasta != null ? servicio.rango_hasta : '';
        tr.dataset.search        = `${servicio.codigo.toLowerCase()} ${servicio.descripcion.toLowerCase()} ${(servicio.proveedor || '').toLowerCase()}`;

        // Casilla para la edición masiva (servicios_masivo.js), igual que las filas del servidor.
        const selHtml = tieneAcciones ? `
            <td class="td-sel"><input type="checkbox" class="form-check-input sel-servicio"
                value="${esc(servicio.id)}" data-codigo="${esc(servicio.codigo)}"
                aria-label="Seleccionar ${esc(servicio.codigo)}"></td>` : '';

        tr.innerHTML = `${selHtml}
            <td><span class="codigo-badge">${esc(servicio.codigo)}</span></td>
            <td>${esc(servicio.descripcion)}</td>
            <td><strong>$${montoFmt}</strong></td>
            <td>${rangoCell}</td>
            <td>${proveedor}</td>
            <td><span class="estado-badge ${estadoClass}">${estadoText}</span></td>
            ${accionesHtml}
        `;

        // Agregar la nueva fila y re-aplicar el orden actual
        tbody.appendChild(tr);
        ordenarTabla(selectOrden?.value || ordenGuardado);

        // Reenlazar eventos de la nueva fila
        tr.querySelector('.btn-editar')?.addEventListener('click', () => {
            poblarFormulario({
                id: servicio.id, codigo: servicio.codigo,
                descripcion: servicio.descripcion, monto: servicio.monto,
                adicional_fijo: servicio.adicional_fijo,
                proveedor: servicio.proveedor, activo: servicio.activo === true,
                tipo_precio: servicio.tipo_precio, rango_desde: servicio.rango_desde,
                rango_hasta: servicio.rango_hasta
            });
            modal?.show();
        });
        tr.querySelector('.btn-activar')?.addEventListener('click', async (e) => {
            const btn2 = e.currentTarget;
            const fd = new FormData();
            fd.append('pk', btn2.dataset.id);
            fd.append('activo', btn2.dataset.activo !== 'true');
            try {
                const resp = await postForm(window.servicioActivarUrl, fd);
                const data = await resp.json();
                if (data.success) location.reload();
                else alert('Error al cambiar estado.');
            } catch { alert('Error de conexión.'); }
        });
        tr.querySelector('.btn-eliminar')?.addEventListener('click', (e) => {
            const btn2 = e.currentTarget;
            pkEliminar = btn2.dataset.id;
            document.getElementById('nombreEliminar').textContent = btn2.dataset.codigo;
            elimModal?.show();
        });

        // Actualizar contador
        const contador = document.getElementById('contadorServicios');
        if (contador) {
            const totalFilas = tbody.querySelectorAll('tr[data-id]').length;
            contador.textContent = `${totalFilas} servicio${totalFilas !== 1 ? 's' : ''} registrado${totalFilas !== 1 ? 's' : ''}`;
        }
    }

    if (btnNuevo) {
        btnNuevo.addEventListener('click', () => {
            resetForm();
            document.getElementById('servicioModalLabel').textContent = 'Nuevo servicio';
            window.kairosServicios?.ponerModo?.('uno', false);
            modal?.show();
        });
    }

    // ─── 6. BOTONES EDITAR ───────────────────────────────────────────────────

    document.querySelectorAll('.btn-editar').forEach(btn => {
        btn.addEventListener('click', () => {
            const row = btn.closest('tr');
            poblarFormulario({
                id:             row.dataset.id,
                codigo:         row.dataset.codigo,
                descripcion:    row.dataset.descripcion,
                monto:          row.dataset.monto,
                adicional_fijo: row.dataset.adicionalFijo || 0,
                proveedor:      row.dataset.proveedor,
                activo:         row.dataset.activo === 'true',
                tipo_precio:    row.dataset.tipoPrecio,
                rango_desde:    row.dataset.rangoDesde || null,
                rango_hasta:    row.dataset.rangoHasta || null
            });
            modal?.show();
        });
    });

    // ─── 7. GUARDAR ──────────────────────────────────────────────────────────

    if (btnGuardar) {
        btnGuardar.addEventListener('click', async () => {
            if (!form) return;

            // Validar que hay código seleccionado (solo en creación)
            const pk = document.getElementById('servicioPk')?.value;
            if (!pk && !idCodigo.value) {
                if (formError) {
                    formError.textContent  = 'Seleccioná un prefijo para generar el código.';
                    formError.style.display = 'block';
                }
                return;
            }

            const fd = new FormData(form);
            const confirmando = confirmarDuplicado;
            if (confirmando) fd.append('confirmar_duplicado', '1');
            ocultarError();
            btnGuardar.disabled    = true;
            btnGuardar.textContent = 'Guardando…';
            try {
                const resp = await postForm(window.servicioAccionesUrl, fd);
                const data = await resp.json();
                if (resp.status === 409 && data.requiere_confirmacion) {
                    mostrarAvisoDuplicado(data.duplicados);
                    return;
                }
                if (data.success) {
                    const pk = document.getElementById('servicioPk')?.value;
                    if (pk) {
                        // Edición: cerrar y recargar (comportamiento original)
                        modal?.hide();
                        location.reload();
                    } else {
                        // Creación: NO cerrar el modal, agregar fila y preparar siguiente
                        const prefijo = selectPrefijo?.value || leerUltimoPrefijo();
                        agregarFilaTabla(data.servicio);
                        resetForm(prefijo);
                        // Mostrar feedback breve sin cerrar
                        if (formError) {
                            formError.style.display = 'block';
                            formError.style.backgroundColor = 'light-dark(#d4edda, #12351c)';
                            formError.style.color = 'light-dark(#155724, #84e19a)';
                            formError.style.borderColor = 'light-dark(#c3e6cb, #30733f)';
                            formError.textContent = `Servicio ${data.servicio.codigo} guardado. Podés seguir cargando.`;
                            setTimeout(() => {
                                if (formError) formError.style.display = 'none';
                                formError.style.backgroundColor = '';
                                formError.style.color = '';
                                formError.style.borderColor = '';
                            }, 3000);
                        }
                        // Foco en descripción para agilizar la siguiente carga
                        setTimeout(() => document.getElementById('id_descripcion')?.focus(), 100);
                    }
                } else {
                    const err = Object.entries(data.errors || {})
                        .map(([k, v]) => (k === '__all__' ? '' : `${k}: `) + v.join(', '))
                        .join(' | ') || data.error;
                    if (formError) {
                        formError.textContent  = err || 'Error al guardar.';
                        formError.style.display = 'block';
                    }
                }
            } catch {
                if (formError) {
                    formError.textContent  = 'Error de conexión.';
                    formError.style.display = 'block';
                }
            } finally {
                btnGuardar.disabled    = false;
                btnGuardar.textContent = confirmarDuplicado ? 'Guardar igual' : TEXTO_GUARDAR;
            }
        });
    }

    // ─── 8. ACTIVAR / DESACTIVAR ─────────────────────────────────────────────

    document.querySelectorAll('.btn-activar').forEach(btn => {
        btn.addEventListener('click', async () => {
            const fd = new FormData();
            fd.append('pk', btn.dataset.id);
            fd.append('activo', btn.dataset.activo !== 'true');
            try {
                const resp = await postForm(window.servicioActivarUrl, fd);
                const data = await resp.json();
                if (data.success) location.reload();
                else alert('Error al cambiar estado.');
            } catch { alert('Error de conexión.'); }
        });
    });

    // ─── 9. ELIMINAR ─────────────────────────────────────────────────────────

    // Crea (una sola vez) el div de error dentro del modal eliminar
    let elimErrorDiv = document.getElementById('eliminarModalError');
    if (!elimErrorDiv && elimModalEl) {
        elimErrorDiv = document.createElement('div');
        elimErrorDiv.id = 'eliminarModalError';
        elimErrorDiv.className = 'alerta-inline alerta-error mt-2';
        elimErrorDiv.style.display = 'none';
        elimErrorDiv.style.fontSize = '.82rem';
        // Insertarlo después del párrafo de advertencia dentro del modal-body
        const modalBody = elimModalEl.querySelector('.modal-body');
        if (modalBody) modalBody.appendChild(elimErrorDiv);
    }

    function mostrarErrorEliminar(msg) {
        if (!elimErrorDiv) return;
        elimErrorDiv.textContent = msg;
        elimErrorDiv.style.display = 'block';
    }

    function ocultarErrorEliminar() {
        if (!elimErrorDiv) return;
        elimErrorDiv.style.display = 'none';
        elimErrorDiv.textContent = '';
    }

    // Limpiar el error cada vez que se abre el modal
    if (elimModalEl) {
        elimModalEl.addEventListener('show.bs.modal', () => ocultarErrorEliminar());
    }

    document.querySelectorAll('.btn-eliminar').forEach(btn => {
        btn.addEventListener('click', () => {
            pkEliminar = btn.dataset.id;
            document.getElementById('nombreEliminar').textContent = btn.dataset.codigo;
            ocultarErrorEliminar();
            elimModal?.show();
        });
    });

    const confirmarElim = document.getElementById('confirmarEliminarBtn');
    if (confirmarElim) {
        confirmarElim.addEventListener('click', async () => {
            if (!pkEliminar) return;
            ocultarErrorEliminar();
            confirmarElim.disabled = true;
            confirmarElim.textContent = 'Eliminando…';
            try {
                const fd = new FormData();
                fd.append('pk', pkEliminar);
                const resp = await postForm(window.servicioEliminarUrl, fd);
                const data = await resp.json();
                if (data.success) {
                    location.reload();
                } else {
                    mostrarErrorEliminar(data.error || 'No se pudo eliminar el servicio.');
                    confirmarElim.disabled = false;
                    confirmarElim.textContent = 'Eliminar';
                }
            } catch {
                mostrarErrorEliminar('Error de conexión. Intentá de nuevo.');
                confirmarElim.disabled = false;
                confirmarElim.textContent = 'Eliminar';
            }
        });
    }

    // ─── 10. IMPORTAR CSV ────────────────────────────────────────────────────

    const btnImportarServicios = document.getElementById('btnImportarServicios');
    const inputImportarCsv     = document.getElementById('inputImportarCsv');
    const importarModalEl      = document.getElementById('importarModal');
    const importarModal        = importarModalEl ? new bootstrap.Modal(importarModalEl) : null;
    const importarResumen      = document.getElementById('importarResumen');
    const importarErrores      = document.getElementById('importarErrores');

    if (btnImportarServicios && inputImportarCsv) {
        btnImportarServicios.addEventListener('click', () => inputImportarCsv.click());

        inputImportarCsv.addEventListener('change', async () => {
            const archivo = inputImportarCsv.files[0];
            if (!archivo) return;

            if (importarResumen) {
                importarResumen.style.display = 'block';
                importarResumen.className = 'alerta-inline';
                importarResumen.textContent = 'Importando…';
            }
            if (importarErrores) {
                importarErrores.style.display = 'none';
                importarErrores.innerHTML = '';
            }
            importarModal?.show();

            const fd = new FormData();
            fd.append('archivo', archivo);
            try {
                const resp = await postForm(window.servicioImportarUrl, fd);
                const data = await resp.json();

                if (data.success) {
                    if (importarResumen) {
                        importarResumen.className = 'alerta-inline alerta-exito';
                        importarResumen.textContent =
                            `${data.total} servicio(s) procesados: ${data.creados} nuevo(s), ${data.actualizados} actualizado(s).`;
                    }
                    setTimeout(() => location.reload(), 1500);
                } else {
                    if (importarResumen) {
                        importarResumen.className = 'alerta-inline alerta-error';
                        importarResumen.textContent = data.error || 'Error al importar.';
                    }
                    if (data.errores && importarErrores) {
                        importarErrores.style.display = 'block';
                        importarErrores.innerHTML = data.errores
                            .map(e => `<div class="alerta-inline alerta-error" style="margin-bottom:4px;">${e}</div>`)
                            .join('');
                    }
                }
            } catch {
                if (importarResumen) {
                    importarResumen.className = 'alerta-inline alerta-error';
                    importarResumen.textContent = 'Error de conexión.';
                }
            } finally {
                inputImportarCsv.value = '';
            }
        });
    }

    // Lo usa servicios_serie.js (alta de varios en serie).
    window.kairosServicios = Object.assign(window.kairosServicios || {}, {
        agregarFilaTabla, cargarSiguienteCodigo, leerUltimoPrefijo, guardarUltimoPrefijo,
        postForm, getCookie, esc, parseMonto, actualizarVisibilidadRango
    });
});
