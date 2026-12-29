/*
 * ABM Servicios: alta de VARIOS servicios del mismo prefijo, numerados en
 * serie (S5, S6, S7…). Se arma la lista, se corrige cada fila (descripción,
 * monto, adicional, tramo) y se crean todos juntos. El servidor asigna los
 * códigos definitivos, valida todo y avisa las descripciones repetidas.
 * Usa lo que expone gestion_servicios.js en window.kairosServicios.
 */
document.addEventListener('DOMContentLoaded', function () {
    'use strict';

    const K = window.kairosServicios;
    const modalEl = document.getElementById('servicioModal');
    const panel = document.getElementById('panelSerie');
    if (!K || !modalEl || !panel) return;

    const $ = id => document.getElementById(id);
    const modoWrap = $('modoAltaWrap');
    const btnUno = $('modoAltaUno');
    const btnSerie = $('modoAltaSerie');
    const btnGuardarUno = $('btnGuardarServicio');
    const btnGuardar = $('btnSerieGuardar');
    const formError = $('formError');
    const selectPrefijo = $('selectPrefijo');
    const idCodigo = $('id_codigo');
    const codigoPreview = $('codigoPreview');
    const selectTipo = $('id_tipo_precio');
    const inCantidad = $('serieCantidad');
    const inBase = $('serieDescBase');
    const inNumDesde = $('serieNumDesde');
    const inNumPaso = $('serieNumPaso');
    const inMonto = $('serieMonto');
    const inAdic = $('serieAdicional');
    const inAdicPaso = $('serieAdicionalPaso');
    const inRangoDesde = $('serieRangoDesde');
    const inRangoAncho = $('serieRangoAncho');
    const tablaWrap = $('serieTablaWrap');
    const tbody = $('serieTbody');
    const resumen = $('serieResumen');
    const mensaje = $('serieMensaje');
    const avisoRegenerar = $('serieAvisoRegenerar');
    const confirmarWrap = $('serieConfirmarWrap');
    const chkConfirmar = $('serieConfirmarDup');

    let modo = 'uno';
    let filas = [];            // [{descripcion, monto, adicional, desde, hasta}]
    let editadaAMano = false;
    let marcas = {};           // fila → {tipo: 'error'|'dup', texto} que devolvió el servidor
    let enviando = false;

    // ── Utilidades ──────────────────────────────────────────────────────────

    const esRango = () => selectTipo?.value === 'rango';
    const num = v => {
        const n = parseFloat(String(v ?? '').replace(',', '.'));
        return Number.isFinite(n) ? n : null;
    };
    const dos = n => (Math.round(n * 100) / 100).toFixed(2);
    // Número para la descripción: 1000 → "1000", 2.5 → "2.5" (sin ceros de más).
    const numTexto = n => String(Math.round(n * 100) / 100);
    const pesos = n => '$' + (Math.round(n * 100) / 100).toLocaleString('es-AR', { maximumFractionDigits: 2 });
    const normalizar = t => String(t || '').normalize('NFD').replace(/\p{M}/gu, '')
        .toLowerCase().replace(/\s+/g, ' ').trim();

    function primerCodigo() {
        const m = /^([A-Z]+)(\d+)$/.exec((idCodigo?.value || '').toUpperCase());
        return m ? { prefijo: m[1], numero: parseInt(m[2], 10) } : null;
    }

    function codigos() {
        const c = primerCodigo();
        return filas.map((_, i) => (c ? c.prefijo + (c.numero + i) : '—'));
    }

    function mostrarMensaje(tipo, texto, html) {
        if (!texto && !html) { mensaje.hidden = true; mensaje.textContent = ''; return; }
        mensaje.className = 'serie-mensaje serie-mensaje--' + tipo;
        if (html) mensaje.innerHTML = html; else mensaje.textContent = texto;
        mensaje.hidden = false;
    }

    function ocultarConfirmacion() {
        confirmarWrap.hidden = true;
        chkConfirmar.checked = false;
    }

    // ── Modo uno / serie ────────────────────────────────────────────────────

    function ponerModo(nuevo, editando) {
        modo = nuevo === 'serie' && !editando ? 'serie' : 'uno';
        if (modoWrap) modoWrap.hidden = !!editando;
        const serie = modo === 'serie';
        modalEl.classList.toggle('modo-serie', serie);
        panel.hidden = !serie;
        btnGuardarUno.hidden = serie;
        btnGuardar.hidden = !serie;
        btnUno.classList.toggle('activo', !serie);
        btnSerie.classList.toggle('activo', serie);
        btnUno.setAttribute('aria-selected', String(!serie));
        btnSerie.setAttribute('aria-selected', String(serie));
        if (formError) formError.style.display = 'none';
        if (serie) {
            actualizarTipo();
            pintar();
        }
    }

    btnUno?.addEventListener('click', () => ponerModo('uno', false));
    btnSerie?.addEventListener('click', () => {
        ponerModo('serie', false);
        (selectPrefijo?.value ? inCantidad : selectPrefijo)?.focus();
    });

    // ── Tipo de precio y forma de la descripción ────────────────────────────

    function actualizarTipo() {
        const rango = esRango();
        panel.querySelectorAll('[data-serie-fijo]').forEach(el => { el.hidden = rango; });
        panel.querySelectorAll('[data-serie-rango]').forEach(el => { el.hidden = !rango; });
        $('serieMontoLabel').textContent = rango ? 'Ganancia del tramo ($)' : 'Monto ($)';
        $('serieThMonto').textContent = rango ? 'Ganancia' : 'Monto';
    }

    selectTipo?.addEventListener('change', () => {
        if (modo !== 'serie') return;
        actualizarTipo();
        marcas = {};
        pintar();
    });

    function modoDescripcion() {
        return panel.querySelector('input[name="serieDescModo"]:checked')?.value || 'numerada';
    }

    function actualizarModoDescripcion() {
        const m = modoDescripcion();
        inBase.disabled = m === 'libre';
        inBase.placeholder = m === 'misma' ? 'Ej: Adicional SUBE' : 'Ej: Adicional SUBE {n}';
        panel.querySelectorAll('[data-serie-numerada]').forEach(el => { el.hidden = m !== 'numerada'; });
    }
    panel.querySelectorAll('input[name="serieDescModo"]').forEach(r =>
        r.addEventListener('change', actualizarModoDescripcion));
    actualizarModoDescripcion();

    // ── Generar la lista ────────────────────────────────────────────────────

    function construir() {
        const n = parseInt(inCantidad.value, 10);
        const m = modoDescripcion();
        const base = inBase.value.trim();
        const desde = num(inNumDesde.value) ?? 1;
        const paso = num(inNumPaso.value) ?? 1;
        const monto = num(inMonto.value);
        const adic = num(inAdic.value) ?? 0;
        const adicPaso = num(inAdicPaso.value) ?? 0;
        const rIni = num(inRangoDesde.value);
        const rAncho = num(inRangoAncho.value);

        filas = Array.from({ length: n }, (_, i) => {
            let descripcion = '';
            if (m === 'misma') descripcion = base;
            else if (m === 'numerada') {
                const nro = numTexto(desde + i * paso);
                descripcion = base.includes('{n}') ? base.split('{n}').join(nro) : (base ? `${base} ${nro}` : nro);
            }
            const fila = {
                descripcion,
                monto: monto != null ? dos(monto) : '',
                adicional: dos(Math.max(0, adic + i * adicPaso)),
                desde: '', hasta: '',
            };
            if (rIni != null && rAncho > 0) {
                fila.desde = dos(rIni + i * rAncho + (i > 0 ? 0.01 : 0));
                fila.hasta = dos(rIni + (i + 1) * rAncho);
            }
            return fila;
        });
        editadaAMano = false;
        marcas = {};
        avisoRegenerar.hidden = true;
        ocultarConfirmacion();
        mostrarMensaje();
        pintar();
        tbody.querySelector('input')?.focus();
    }

    $('btnSerieGenerar').addEventListener('click', () => {
        if (!primerCodigo()) {
            mostrarMensaje('error', 'Primero elegí el prefijo: así se sabe con qué número empieza la serie.');
            selectPrefijo?.focus();
            return;
        }
        const n = parseInt(inCantidad.value, 10);
        if (!(n >= 1 && n <= 100)) {
            mostrarMensaje('error', 'La cantidad tiene que ser de 1 a 100.');
            inCantidad.focus();
            return;
        }
        if (filas.length && editadaAMano) {
            avisoRegenerar.hidden = false;
            $('btnSerieRegenerarSi').focus();
            return;
        }
        construir();
    });
    $('btnSerieRegenerarSi').addEventListener('click', construir);
    $('btnSerieRegenerarNo').addEventListener('click', () => { avisoRegenerar.hidden = true; });

    // ── Tabla editable ──────────────────────────────────────────────────────

    function celdaInput(campo, i, valor, extra) {
        return `<input class="form-control form-control-sm" data-campo="${campo}" data-fila="${i}"
                    value="${K.esc(valor)}" ${extra}>`;
    }

    function pintar() {
        tablaWrap.hidden = filas.length === 0;
        const rango = esRango();
        const cods = codigos();
        tbody.innerHTML = filas.map((f, i) => `
            <tr data-fila="${i}">
                <td><span class="codigo-badge">${K.esc(cods[i])}</span></td>
                <td class="serie-td-desc">
                    ${celdaInput('descripcion', i, f.descripcion, 'type="text" maxlength="300" aria-label="Descripción de ' + K.esc(cods[i]) + '"')}
                    <div class="serie-estado" data-estado="${i}"></div>
                </td>
                <td>${celdaInput('monto', i, f.monto, 'type="number" step="0.01" min="0" aria-label="Monto de ' + K.esc(cods[i]) + '"')}</td>
                <td ${rango ? 'hidden' : ''}>${celdaInput('adicional', i, f.adicional, 'type="number" step="0.01" min="0" aria-label="Adicional de ' + K.esc(cods[i]) + '"')}</td>
                <td ${rango ? '' : 'hidden'}>${celdaInput('desde', i, f.desde, 'type="number" step="0.01" min="0" aria-label="Desde de ' + K.esc(cods[i]) + '"')}</td>
                <td ${rango ? '' : 'hidden'}>${celdaInput('hasta', i, f.hasta, 'type="number" step="0.01" min="0" aria-label="Hasta de ' + K.esc(cods[i]) + '"')}</td>
                <td><button type="button" class="serie-quitar" data-quitar="${i}" title="Quitar ${K.esc(cods[i])}"
                        aria-label="Quitar ${K.esc(cods[i])}"><i class="bi bi-x-lg" aria-hidden="true"></i></button></td>
            </tr>`).join('');
        validar();
    }

    // Errores y repetidas que se ven sin ir al servidor.
    function validar() {
        const rango = esRango();
        const cods = codigos();
        const vistas = {};
        let errores = 0, repetidas = 0;
        filas.forEach((f, i) => {
            const avisos = [];
            let tipo = '';
            if (!f.descripcion.trim()) { avisos.push('Falta la descripción.'); tipo = 'error'; }
            const monto = num(f.monto);
            if (monto == null || monto < 0) { avisos.push(rango ? 'Falta la ganancia.' : 'Falta el monto.'); tipo = 'error'; }
            if (!rango && (num(f.adicional) ?? 0) < 0) { avisos.push('El adicional no puede ser negativo.'); tipo = 'error'; }
            if (rango) {
                const d = num(f.desde), h = num(f.hasta);
                if (d == null || h == null) { avisos.push('Falta el tramo desde / hasta.'); tipo = 'error'; }
                else if (d > h) { avisos.push('"Desde" es mayor que "hasta".'); tipo = 'error'; }
            }
            const clave = normalizar(f.descripcion);
            if (clave) {
                if (clave in vistas) {
                    avisos.push(`Descripción repetida con ${cods[vistas[clave]]}.`);
                    if (!tipo) tipo = 'dup';
                    repetidas++;
                } else vistas[clave] = i;
            }
            const m = marcas[i];
            if (m) {
                avisos.push(m.texto);
                if (m.tipo === 'error') tipo = 'error'; else if (!tipo) tipo = 'dup';
            }
            if (tipo === 'error') errores++;
            const tr = tbody.querySelector(`tr[data-fila="${i}"]`);
            if (!tr) return;
            tr.classList.toggle('serie-fila--error', tipo === 'error');
            tr.classList.toggle('serie-fila--dup', tipo === 'dup');
            tr.querySelector('.serie-estado').textContent = avisos.join(' ');
        });

        if (filas.length) {
            let txt = `${filas.length} servicio${filas.length !== 1 ? 's' : ''}: ${cods[0]}`
                + (filas.length > 1 ? ` a ${cods[cods.length - 1]}` : '');
            if (!rango) {
                const total = filas.reduce((s, f) => s + (num(f.adicional) || 0), 0);
                txt += ` · adicionales ${pesos(total)}`;
            }
            if (errores) txt += ` · ${errores} con datos por corregir`;
            if (repetidas) txt += ` · ${repetidas} descripción${repetidas !== 1 ? 'es' : ''} repetida${repetidas !== 1 ? 's' : ''}`;
            resumen.textContent = txt;
        } else {
            resumen.textContent = '';
        }
        btnGuardar.disabled = enviando || !filas.length || errores > 0 || !primerCodigo();
        btnGuardar.textContent = filas.length
            ? `Crear ${filas.length} servicio${filas.length !== 1 ? 's' : ''}` : 'Revisar y crear';
    }

    tbody.addEventListener('input', e => {
        const el = e.target.closest('input[data-campo]');
        if (!el) return;
        const i = +el.dataset.fila;
        filas[i][el.dataset.campo] = el.value;
        editadaAMano = true;
        if (marcas[i]) delete marcas[i];
        ocultarConfirmacion();
        validar();
    });

    tbody.addEventListener('click', e => {
        const b = e.target.closest('[data-quitar]');
        if (!b) return;
        filas.splice(+b.dataset.quitar, 1);
        editadaAMano = true;
        marcas = {};
        ocultarConfirmacion();
        pintar();
    });

    // Enter → mismo campo de la fila siguiente.
    tbody.addEventListener('keydown', e => {
        const el = e.target.closest('input[data-campo]');
        if (!el || e.key !== 'Enter') return;
        e.preventDefault();
        const sig = tbody.querySelector(`input[data-campo="${el.dataset.campo}"][data-fila="${+el.dataset.fila + (e.shiftKey ? -1 : 1)}"]`);
        if (sig) { sig.focus(); sig.select?.(); }
    });

    // El código inicial cambia al elegir otro prefijo: renumerar la lista.
    if (codigoPreview) {
        new MutationObserver(() => {
            if (modo === 'serie' && filas.length) { marcas = {}; pintar(); }
            else if (modo === 'serie') validar();
        }).observe(codigoPreview, { childList: true, characterData: true, subtree: true });
    }

    // ── Crear ───────────────────────────────────────────────────────────────

    async function crear() {
        const c = primerCodigo();
        if (!c || !filas.length) return;
        const rango = esRango();
        const confirmar = !confirmarWrap.hidden && chkConfirmar.checked;
        const pedido = {
            prefijo: c.prefijo,
            tipo_precio: rango ? 'rango' : 'fijo',
            proveedor: $('id_proveedor')?.value.trim() || '',
            activo: $('id_activo')?.checked !== false,
            filas: filas.map(f => ({
                descripcion: f.descripcion.trim(),
                monto: f.monto,
                adicional_fijo: rango ? '0' : (f.adicional || '0'),
                rango_desde: rango ? f.desde : null,
                rango_hasta: rango ? f.hasta : null,
            })),
            previsualizar: false,
            confirmar_duplicados: confirmar,
        };

        enviando = true;
        validar();
        btnGuardar.textContent = 'Creando…';
        mostrarMensaje();
        let data = null, status = 0;
        try {
            const r = await fetch(window.servicioSerieUrl, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': K.getCookie('csrftoken') },
                body: JSON.stringify(pedido),
            });
            status = r.status;
            data = await r.json();
        } catch {
            data = null;
        }
        enviando = false;

        if (!data) {
            validar();
            mostrarMensaje('error', 'Error de conexión. No se creó ningún servicio.');
            return;
        }
        if (status !== 200) {
            validar();
            mostrarMensaje('error', data.error || 'No se pudieron crear los servicios.');
            return;
        }

        if (data.guardado) {
            const creados = data.creados || [];
            creados.forEach(s => K.agregarFilaTabla(s));
            filas = [];
            marcas = {};
            editadaAMano = false;
            ocultarConfirmacion();
            pintar();
            K.guardarUltimoPrefijo?.(c.prefijo);
            K.cargarSiguienteCodigo(c.prefijo);
            const primero = creados[0]?.codigo, ultimo = creados[creados.length - 1]?.codigo;
            mostrarMensaje('ok', `Se crearon ${creados.length} servicio${creados.length !== 1 ? 's' : ''}`
                + (primero ? `: ${primero}${creados.length > 1 ? ' a ' + ultimo : ''}` : '') + '. Podés seguir cargando.');
            return;
        }

        // No se guardó: marcar cada fila con lo que dijo el servidor.
        marcas = {};
        const cods = data.codigos || [];
        let general = '';
        (data.errores || []).forEach(e => {
            if (e.fila == null) { general += (general ? ' ' : '') + e.error; return; }
            marcas[e.fila] = { tipo: 'error', texto: e.error };
        });
        (data.duplicados || []).forEach(d => {
            if (d.tipo !== 'existente') return;   // las repetidas dentro de la lista ya se marcan acá
            const texto = d.tipo === 'existente'
                ? 'Ya existe: ' + (d.con || []).map(s => `${s.codigo}${s.activo ? '' : ' (inactivo)'}`).join(', ') + '.'
                : `Repetida con ${cods[d.con_fila] || 'otra fila'}.`;
            if (marcas[d.fila]?.tipo === 'error') return;
            const previo = marcas[d.fila];
            if (previo && previo.texto.includes(texto)) return;
            marcas[d.fila] = { tipo: 'dup', texto: previo ? `${previo.texto} ${texto}` : texto };
        });
        pintar();

        if ((data.errores || []).length) {
            mostrarMensaje('error', general || 'Hay filas con datos por corregir (marcadas en rojo). No se creó ningún servicio.');
        } else if (data.requiere_confirmacion) {
            confirmarWrap.hidden = false;
            chkConfirmar.checked = false;
            mostrarMensaje('aviso', 'Hay descripciones repetidas (marcadas en amarillo). Cambialas para no repetir servicios, '
                + 'o marcá la casilla de abajo para crearlos igual.');
            chkConfirmar.focus();
        }
        const primera = tbody.querySelector('.serie-fila--error input, .serie-fila--dup input');
        primera?.scrollIntoView({ block: 'nearest' });
    }

    btnGuardar.addEventListener('click', crear);

    window.kairosServicios.ponerModo = ponerModo;
});
