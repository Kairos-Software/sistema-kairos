// ═══════════════════════════════════════════════════════════
// GESTIÓN DE COBROS — gestion_cobros.js  (híbrido)
//
// LÓGICA DE MONTOS (crítico — no modificar sin revisar todo):
//   Servicio.monto  = nuestro ADICIONAL (ganancia fija por cobro)
//   importe         = monto de la FACTURA del cliente (lo ingresa el usuario)
//   subtotal        = (importe + adicional) × cantidad
//
//   CANTIDAD: en el estado del carrito, item.monto_factura e item.monto_adicional
//   son SIEMPRE valores UNITARIOS. item.cantidad (default 1, solo servicios fijos)
//   multiplica al mostrar y al enviar. Al backend se manda monto_servicio y
//   monto_adicional YA multiplicados (total de la línea) + cantidad aparte.
//
// DOS MODOS DE BÚSQUEDA:
//   Tab 1 — Inteligente: prefijo + importe → backend detecta servicio automáticamente
//   Tab 2 — Texto:       búsqueda libre (código / descripción / proveedor) → selección manual
//
// Ambos modos usan el mismo endpoint /cobros/buscar-servicio/ pero con parámetros distintos:
//   Inteligente: ?prefijo=EX&valor=1500
//   Texto:       ?q=luz
// ═══════════════════════════════════════════════════════════

console.log("Módulo Gestión Cobros (híbrido) cargado.");

// ════════════════════════════════════════════════════════════
// ESTADO GLOBAL
// ════════════════════════════════════════════════════════════
const estado = {
    items:                    [],
    pagos:                    [],
    // Tab inteligente
    smartServicio:            null,   // servicio detectado automáticamente
    smartImporte:             0,      // importe confirmado para ese servicio
    // Tab texto
    textoServicioSeleccionado: null,
    // Secuencias
    pagoIdSeq:                0,
    itemIdSeq:                0,
    // Si está activo, las boletas se cargan sin cobrar el adicional
    // (ej: familiar, conocido) — ver btnToggleAdicional.
    sinAdicional:             false,
    // Redondeo del total cobrado (ej. 242 → se cobran 300 = 58). Es ganancia:
    // el backend lo suma al adicional de un ítem, nunca a la factura. Se
    // borra cada vez que cambian las boletas (hay que volver a redondear).
    redondeo:                 0,
    // Clave única de este cobro. Si se corta la red después de que el
    // servidor lo guardó y el cajero vuelve a confirmar, el servidor reconoce
    // la clave y no lo duplica. Se renueva solo cuando el cobro se guardó.
    clave:                    nuevaClave(),
};

function nuevaClave() {
    if (window.crypto && typeof window.crypto.randomUUID === 'function') {
        return window.crypto.randomUUID();
    }
    return Date.now().toString(36) + '-' + Math.random().toString(36).slice(2) +
           Math.random().toString(36).slice(2);
}

const CANALES = {
    pagofacil:     'Pago Fácil',
    rapipago:      'Rapipago',
    western_union: 'Western Union',
    otro:          'Otro',
};

const METODOS_PAGO = {
    efectivo:      'Efectivo',
    transferencia: 'Transferencia',
    debito:        'Débito',
    credito:       'Crédito',
    qr:            'QR',
    cuenta_operador: 'A cuenta del operador',
};

// Boleta personal de un operario pagada sin poner la plata en la caja: se le
// descuenta del sueldo. Lista de operarios: gestion_cobros.html (json_script).
const OPERADORES = (() => {
    try { return JSON.parse(document.getElementById('cobroOperadores')?.textContent || '[]'); } catch { return []; }
})();
const escOp = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

// ════════════════════════════════════════════════════════════
// HELPERS
// ════════════════════════════════════════════════════════════
function fmt(n) {
    return '$' + parseFloat(n || 0).toLocaleString('es-AR', {
        minimumFractionDigits: 2, maximumFractionDigits: 2
    });
}

function getCsrf() {
    return document.cookie.split(';')
        .map(c => c.trim())
        .find(c => c.startsWith('csrftoken='))
        ?.split('=')[1] || '';
}

function esc(str) {
    return String(str)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;')
        .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

// Cantidad de una línea del carrito (entera, >= 1).
function cantOf(item) {
    const n = parseInt(item.cantidad, 10);
    return (isNaN(n) || n < 1) ? 1 : n;
}
// Total de la línea = (factura unitaria + adicional unitario) × cantidad.
function lineaTotal(item) {
    return (item.monto_factura + item.monto_adicional) * cantOf(item);
}
// Redondea a centavos para no arrastrar errores de punto flotante.
function r2(n) {
    return Math.round((n || 0) * 100) / 100;
}
// Suma de las boletas (facturas + adicionales), sin el redondeo.
function totalItems() {
    return r2(estado.items.reduce((s, i) => s + lineaTotal(i), 0));
}
// Lo que efectivamente se le cobra al cliente.
function totalACobrar() {
    return r2(totalItems() + (estado.redondeo || 0));
}


// ════════════════════════════════════════════════════════════
// TABS
// ════════════════════════════════════════════════════════════
const panelInteligente = document.getElementById('panelTabInteligente');
const panelTexto       = document.getElementById('panelTabTexto');

document.querySelectorAll('.cobro-tab').forEach(btn => {
    btn.addEventListener('click', () => {
        document.querySelectorAll('.cobro-tab').forEach(b => b.classList.remove('cobro-tab-active'));
        btn.classList.add('cobro-tab-active');

        const tab = btn.dataset.tab;
        panelInteligente.style.display = tab === 'inteligente' ? '' : 'none';
        panelTexto.style.display       = tab === 'texto'       ? '' : 'none';

        // Focus en el primer campo del tab activado
        if (tab === 'inteligente') {
            smartLimpiarResultado();
            document.getElementById('smartPrefijo').focus();
        } else {
            cerrarPanelCarga();
            document.getElementById('inputBuscarServicio').focus();
        }
    });
});


// ════════════════════════════════════════════════════════════
// TAB 1 — BÚSQUEDA INTELIGENTE (prefijo + importe)
// ════════════════════════════════════════════════════════════
const elSmartPrefijo       = document.getElementById('smartPrefijo');
const elSmartImporte       = document.getElementById('smartImporte');
const elSmartBuscando      = document.getElementById('smartBuscando');
const elSmartError         = document.getElementById('smartError');
const elSmartResultado     = document.getElementById('smartResultado');
const elSmartImporteConfirm = document.getElementById('smartImporteConfirm');
const elSmartCantidadWrap  = document.getElementById('smartCantidadWrap');
const elSmartCantidad      = document.getElementById('smartCantidad');

// ── Autocompletado de prefijos ──────────────────────────────────
const elPrefijoDropdown = document.getElementById('smartPrefijoDropdown');
let prefijosDisponibles = [];
let prefijoActivoIdx    = -1;

async function cargarPrefijosDisponibles() {
    if (!window.cobroPrefijosUrl) return;
    try {
        const res  = await fetch(window.cobroPrefijosUrl);
        const data = await res.json();
        prefijosDisponibles = data.prefijos || [];
    } catch {
        prefijosDisponibles = [];
    }
}
// El <script> que define window.cobroPrefijosUrl se carga DESPUÉS de este
// archivo (ver extra_js en gestion_cobros.html), así que no se puede leer
// en el top-level: hay que esperar a que termine de parsearse el documento.
document.addEventListener('DOMContentLoaded', cargarPrefijosDisponibles);

function ocultarDropdownPrefijos() {
    elPrefijoDropdown.style.display = 'none';
    elPrefijoDropdown.innerHTML     = '';
    prefijoActivoIdx = -1;
}

function marcarPrefijoActivo() {
    [...elPrefijoDropdown.children].forEach((el, i) => {
        el.classList.toggle('cobro-prefijo-item-activo', i === prefijoActivoIdx);
    });
    const activo = elPrefijoDropdown.children[prefijoActivoIdx];
    if (activo) activo.scrollIntoView({ block: 'nearest' });
}

function seleccionarPrefijo(prefijo) {
    elSmartPrefijo.value = prefijo;
    ocultarDropdownPrefijos();
    smartOcultarError();
    smartLimpiarResultado();
    elSmartImporte.focus();
}

function mostrarDropdownPrefijos() {
    const texto = elSmartPrefijo.value.trim().toUpperCase();
    if (!texto) { ocultarDropdownPrefijos(); return; }

    const coincidencias = prefijosDisponibles.filter(p => p.startsWith(texto));
    if (coincidencias.length === 0) { ocultarDropdownPrefijos(); return; }

    elPrefijoDropdown.innerHTML = coincidencias
        .map(p => `<div class="cobro-prefijo-item" data-prefijo="${esc(p)}">${esc(p)}</div>`)
        .join('');
    elPrefijoDropdown.style.display = '';
    prefijoActivoIdx = -1;

    elPrefijoDropdown.querySelectorAll('.cobro-prefijo-item').forEach(el => {
        // mousedown (no click) para que dispare ANTES del blur del input
        el.addEventListener('mousedown', e => {
            e.preventDefault();
            seleccionarPrefijo(el.dataset.prefijo);
        });
    });
}

function smartMostrarError(msg) {
    elSmartError.textContent   = msg;
    elSmartError.style.display = '';
}
function smartOcultarError() {
    elSmartError.style.display = 'none';
}

function smartLimpiarResultado() {
    elSmartResultado.style.display = 'none';
    estado.smartServicio           = null;
    estado.smartImporte            = 0;
    if (elSmartCantidad)     elSmartCantidad.value = '1';
    if (elSmartCantidadWrap) elSmartCantidadWrap.style.display = 'none';
    const op = document.getElementById('smartOpciones');
    if (op) op.style.display = 'none';
}

// Cantidad tipeada en el panel "servicio detectado" (entera, >= 1).
function smartCantidadActual() {
    const n = parseInt(elSmartCantidad ? elSmartCantidad.value : '1', 10);
    return (isNaN(n) || n < 1) ? 1 : n;
}

// Navegación del dropdown de prefijos + Enter en prefijo → foco a importe
elSmartPrefijo.addEventListener('keydown', e => {
    const hayDropdown = elPrefijoDropdown.style.display !== 'none' && elPrefijoDropdown.children.length > 0;

    if (hayDropdown && e.key === 'ArrowDown') {
        e.preventDefault();
        prefijoActivoIdx = Math.min(prefijoActivoIdx + 1, elPrefijoDropdown.children.length - 1);
        marcarPrefijoActivo();
        return;
    }
    if (hayDropdown && e.key === 'ArrowUp') {
        e.preventDefault();
        prefijoActivoIdx = Math.max(prefijoActivoIdx - 1, 0);
        marcarPrefijoActivo();
        return;
    }
    if (e.key === 'Escape') {
        ocultarDropdownPrefijos();
        return;
    }
    if (e.key === 'Enter') {
        e.preventDefault();
        if (hayDropdown) {
            // Sin selección explícita con flechas, Enter toma el primero de la lista.
            const idx = prefijoActivoIdx >= 0 ? prefijoActivoIdx : 0;
            seleccionarPrefijo(elPrefijoDropdown.children[idx].dataset.prefijo);
        } else {
            ocultarDropdownPrefijos();
            elSmartImporte.focus();
        }
    }
});

// Enter en importe → buscar
elSmartImporte.addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); document.getElementById('btnSmartBuscar').click(); }
});

// Mostrar sugerencias + limpiar resultado al editar los campos de búsqueda
elSmartPrefijo.addEventListener('input', () => {
    smartOcultarError();
    smartLimpiarResultado();
    mostrarDropdownPrefijos();
});
elSmartPrefijo.addEventListener('focus', () => {
    if (elSmartPrefijo.value.trim()) mostrarDropdownPrefijos();
});
elSmartPrefijo.addEventListener('blur', () => ocultarDropdownPrefijos());
elSmartImporte.addEventListener('input', () => {
    smartOcultarError();
    smartLimpiarResultado();
});

const elSmartImporteConfirmLabel = document.getElementById('smartImporteConfirmLabel');
const elSmartImporteConfirmHint  = document.getElementById('smartImporteConfirmHint');
const elSmartOpciones      = document.getElementById('smartOpciones');
const elSmartOpcionesMsg   = document.getElementById('smartOpcionesMsg');
const elSmartOpcionesLista = document.getElementById('smartOpcionesLista');
const SMART_HINT_RANGO = 'Este es el importe que ingresaste. Si es incorrecto, usá el botón de cerrar para volver a buscar.';
const SMART_HINT_FIJO  = 'Precio base del servicio. El adicional (nuestra ganancia) se cobra aparte — el total ya lo incluye.';

// Muestra el panel "servicio detectado".
//   FIJO : servicio.monto = precio base; adicional_fijo = nuestra ganancia.
//          El cliente paga monto + adicional_fijo.
//   RANGO: servicio.monto es el adicional del tramo; "factura" = importe ingresado.
function smartMostrarResultado(s, tipo, importe) {
    const esFijo    = tipo === 'fijo';
    const monto     = parseFloat(s.monto);
    const factura   = esFijo ? monto : (importe || 0);
    const adicional = esFijo ? parseFloat(s.adicional_fijo || 0) : monto;

    estado.smartServicio = { ...s, _tipo: tipo };
    estado.smartImporte  = factura;

    document.getElementById('smartSrvCodigo').textContent      = s.codigo;
    document.getElementById('smartSrvDescripcion').textContent = s.descripcion;
    document.getElementById('smartSrvProveedor').textContent   = s.proveedor || '';
    document.getElementById('smartSrvAdicional').textContent   =
        adicional.toLocaleString('es-AR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

    elSmartImporteConfirm.value = factura.toFixed(2);
    if (elSmartImporteConfirmLabel) {
        elSmartImporteConfirmLabel.textContent = esFijo ? 'Precio del servicio' : 'Importe de la factura';
    }
    if (elSmartImporteConfirmHint) {
        elSmartImporteConfirmHint.textContent = esFijo ? SMART_HINT_FIJO : SMART_HINT_RANGO;
    }

    // Cantidad: solo tiene sentido en servicios fijos (trámites repetibles).
    if (elSmartCantidad)     elSmartCantidad.value = '1';
    if (elSmartCantidadWrap) elSmartCantidadWrap.style.display = esFijo ? '' : 'none';
    const adLabel = document.getElementById('smartSrvAdicionalLabel');
    if (adLabel) adLabel.textContent = esFijo ? 'Adicional (nuestro, por unidad)' : 'Adicional (nuestro)';

    smartActualizarSubtotal();
    if (elSmartOpciones) elSmartOpciones.style.display = 'none';
    elSmartResultado.style.display = '';
}

// Recalcula el "Subtotal esta boleta" del panel inteligente con la cantidad actual.
function smartActualizarSubtotal() {
    const s = estado.smartServicio;
    if (!s) return;
    const esFijo    = s._tipo === 'fijo';
    const factura   = esFijo ? parseFloat(s.monto) : estado.smartImporte;
    const adicional = esFijo ? parseFloat(s.adicional_fijo || 0) : parseFloat(s.monto);
    const cant      = esFijo ? smartCantidadActual() : 1;
    document.getElementById('smartSubtotalMonto').textContent = fmt((factura + adicional) * cant);
}

if (elSmartCantidad) {
    elSmartCantidad.addEventListener('input', smartActualizarSubtotal);
    elSmartCantidad.addEventListener('blur', () => {
        elSmartCantidad.value = String(smartCantidadActual());
        smartActualizarSubtotal();
    });
}

// Cuando un prefijo tiene varios servicios fijos: mostrar botones para elegir.
function smartMostrarOpciones(mensaje, opciones) {
    if (!elSmartOpciones) return;
    elSmartOpcionesMsg.textContent = mensaje || 'Elegí el servicio:';
    elSmartOpcionesLista.innerHTML = opciones.map(o => {
        const adic = parseFloat(o.adicional_fijo || 0);
        const info = adic > 0 ? `${fmt(o.monto)} + ${fmt(adic)}` : fmt(o.monto);
        return `
        <div class="cobro-resultado-item" tabindex="0" data-op-id="${o.id}">
            <div class="cobro-resultado-top">
                <span class="codigo-badge">${esc(o.codigo)}</span>
                <span class="cobro-resultado-adicional">${info}</span>
            </div>
            <div class="cobro-resultado-desc">${esc(o.descripcion)}</div>
        </div>`;
    }).join('');
    elSmartOpcionesLista.querySelectorAll('.cobro-resultado-item').forEach((el, i) => {
        const elegir = () => smartMostrarResultado(opciones[i], 'fijo', 0);
        el.addEventListener('click', elegir);
        el.addEventListener('keydown', e => { if (e.key === 'Enter') elegir(); });
    });
    elSmartOpciones.style.display = '';
}

// Botón buscar
document.getElementById('btnSmartBuscar').addEventListener('click', async () => {
    ocultarDropdownPrefijos();
    smartOcultarError();
    smartLimpiarResultado();

    const prefijo = elSmartPrefijo.value.trim().toUpperCase();
    const importeRaw = elSmartImporte.value.trim();
    const importe = parseFloat(importeRaw);
    const hayImporte = importeRaw !== '' && !isNaN(importe) && importe > 0;

    if (!prefijo) {
        smartMostrarError('Ingresá el prefijo del servicio (ej: EX).');
        elSmartPrefijo.focus();
        return;
    }

    elSmartBuscando.style.display = '';
    document.getElementById('btnSmartBuscar').disabled = true;

    try {
        let url = `${window.cobroBuscarUrl}?prefijo=${encodeURIComponent(prefijo)}`;
        if (hayImporte) url += `&valor=${encodeURIComponent(importe)}`;
        const res  = await fetch(url);
        const data = await res.json();

        if (!data.encontrado) {
            if (data.elegir && data.opciones && data.opciones.length) {
                smartMostrarOpciones(data.mensaje, data.opciones);
            } else {
                smartMostrarError(data.mensaje || 'No se encontró ningún servicio para ese prefijo.');
                if (data.necesita_importe) elSmartImporte.focus();
            }
            return;
        }

        smartMostrarResultado(data.servicio, data.tipo, importe);

    } catch (err) {
        smartMostrarError('Error de red. Intentá de nuevo.');
        console.error(err);
    } finally {
        elSmartBuscando.style.display = 'none';
        document.getElementById('btnSmartBuscar').disabled = false;
    }
});

// Botón limpiar resultado
document.getElementById('btnSmartLimpiar').addEventListener('click', () => {
    smartLimpiarResultado();
    elSmartPrefijo.value  = '';
    elSmartImporte.value  = '';
    smartOcultarError();
    elSmartPrefijo.focus();
});

// Agregar boleta desde modo inteligente
document.getElementById('btnSmartAgregar').addEventListener('click', () => {
    const s = estado.smartServicio;
    if (!s) return;

    const canal     = document.getElementById('smartCanal').value;
    const monto     = parseFloat(s.monto);
    const esFijo    = s._tipo === 'fijo';
    const factura   = esFijo ? monto : estado.smartImporte;
    const adicional = esFijo ? parseFloat(s.adicional_fijo || 0) : monto;
    const cantidad  = esFijo ? smartCantidadActual() : 1;

    // Rango: hace falta un importe válido. Fijo: alcanza con que el total sea > 0.
    if (!esFijo && (!factura || factura <= 0)) return;
    if (factura + adicional <= 0) return;

    estado.itemIdSeq++;
    estado.items.push({
        _id:                      estado.itemIdSeq,
        servicio_id:              s.id,
        codigo:                   s.codigo,
        descripcion:              s.descripcion,
        proveedor:                s.proveedor || '',
        monto_factura:            factura,   // unitario
        monto_adicional:          estado.sinAdicional ? 0 : adicional,  // unitario
        monto_adicional_original: adicional, // unitario
        cantidad,
        esFijo,
        canal,
        _modo:           'inteligente',   // solo para trazabilidad interna, no se envía
    });

    renderCarrito();

    // Limpiar para la próxima boleta
    smartLimpiarResultado();
    elSmartPrefijo.value = '';
    elSmartImporte.value = '';
    elSmartPrefijo.focus();
});


// ════════════════════════════════════════════════════════════
// TAB 2 — BÚSQUEDA POR TEXTO (código / descripción / proveedor)
// ════════════════════════════════════════════════════════════
const inputBuscar     = document.getElementById('inputBuscarServicio');
const btnLimpiar      = document.getElementById('btnLimpiarBusqueda');
const elPlaceholder   = document.getElementById('buscarPlaceholder');
const elSinResultados = document.getElementById('sinResultados');
const elResultados    = document.getElementById('resultadosBusqueda');
const listaResultados = document.getElementById('listaResultados');
const panelAgregar    = document.getElementById('panelAgregar');

let searchTimer = null;

inputBuscar.addEventListener('input', () => {
    const q = inputBuscar.value.trim();
    btnLimpiar.style.display = q ? '' : 'none';
    clearTimeout(searchTimer);
    if (!q) { mostrarEstadoBusqueda('placeholder'); return; }
    searchTimer = setTimeout(() => buscarServicios(q), 280);
});

// Enter → busca ya (sin esperar el debounce) y toma el primer resultado.
inputBuscar.addEventListener('keydown', async e => {
    if (e.key !== 'Enter') return;
    e.preventDefault();
    const q = inputBuscar.value.trim();
    if (!q) return;
    clearTimeout(searchTimer);
    await buscarServicios(q);
    const primero = listaResultados.querySelector('.cobro-resultado-item');
    if (primero) primero.click();
});

btnLimpiar.addEventListener('click', () => {
    inputBuscar.value = '';
    btnLimpiar.style.display = 'none';
    mostrarEstadoBusqueda('placeholder');
    cerrarPanelCarga();
});

document.getElementById('btnDeseleccionar').addEventListener('click', () => {
    cerrarPanelCarga();
    inputBuscar.value = '';
    btnLimpiar.style.display = 'none';
    mostrarEstadoBusqueda('placeholder');
    inputBuscar.focus();
});

function mostrarEstadoBusqueda(cual) {
    elPlaceholder.style.display   = cual === 'placeholder' ? '' : 'none';
    elSinResultados.style.display = cual === 'vacio'       ? '' : 'none';
    elResultados.style.display    = cual === 'resultados'  ? '' : 'none';
}

async function buscarServicios(q) {
    try {
        const res  = await fetch(`${window.cobroBuscarUrl}?q=${encodeURIComponent(q)}`);
        const data = await res.json();

        if (!data.servicios || !data.servicios.length) {
            mostrarEstadoBusqueda('vacio');
            return;
        }

        // "monto": en fijo es el precio base; en rango es el adicional del tramo.
        // "adicional_fijo": solo fijo, nuestra ganancia que se cobra aparte.
        listaResultados.innerHTML = data.servicios.map(s => {
            const esFijo = (s.tipo_precio || 'fijo') === 'fijo';
            const adic   = parseFloat(s.adicional_fijo || 0);
            const infoDerecha = esFijo
                ? (adic > 0 ? `${fmt(s.monto)} + ${fmt(adic)} adic.` : `${fmt(s.monto)} (fijo)`)
                : `+${fmt(s.monto)} adicional`;
            return `
            <div class="cobro-resultado-item" tabindex="0"
                 data-id="${s.id}"
                 data-codigo="${esc(s.codigo)}"
                 data-descripcion="${esc(s.descripcion)}"
                 data-monto="${s.monto}"
                 data-adicional-fijo="${s.adicional_fijo || 0}"
                 data-tipo="${esc(s.tipo_precio || 'fijo')}"
                 data-proveedor="${esc(s.proveedor || '')}">
                <div class="cobro-resultado-top">
                    <span class="codigo-badge">${esc(s.codigo)}</span>
                    <span class="cobro-resultado-adicional">${infoDerecha}</span>
                </div>
                <div class="cobro-resultado-desc">${esc(s.descripcion)}</div>
                ${s.proveedor ? `<div class="cobro-resultado-proveedor">${esc(s.proveedor)}</div>` : ''}
            </div>`;
        }).join('');

        mostrarEstadoBusqueda('resultados');

        listaResultados.querySelectorAll('.cobro-resultado-item').forEach(el => {
            const abrir = () => seleccionarServicio({
                id:           parseInt(el.dataset.id),
                codigo:       el.dataset.codigo,
                descripcion:  el.dataset.descripcion,
                monto:        parseFloat(el.dataset.monto),
                adicionalFijo: parseFloat(el.dataset.adicionalFijo || 0),
                tipo:         el.dataset.tipo || 'fijo',
                proveedor:    el.dataset.proveedor,
            });
            el.addEventListener('click', abrir);
            el.addEventListener('keydown', e => { if (e.key === 'Enter') abrir(); });
        });

    } catch (err) {
        console.error('Error buscando servicios:', err);
    }
}

// ── Panel de carga manual ────────────────────────────────────
const agrImporte       = document.getElementById('agrImporte');
const agrCantidadWrap  = document.getElementById('agrCantidadWrap');
const agrCantidad       = document.getElementById('agrCantidad');

// Cantidad tipeada en el panel de carga manual (entera, >= 1).
function agrCantidadActual() {
    const n = parseInt(agrCantidad ? agrCantidad.value : '1', 10);
    return (isNaN(n) || n < 1) ? 1 : n;
}

function seleccionarServicio(s) {
    estado.textoServicioSeleccionado = s;

    const esFijo    = s.tipo === 'fijo';
    // Fijo: monto es el precio base; adicionalFijo es nuestra ganancia (se cobra aparte).
    // Rango: monto es el adicional del tramo; la factura la tipea el cajero.
    const adicional = esFijo ? (s.adicionalFijo || 0) : s.monto;

    document.getElementById('agrCodigo').textContent      = s.codigo;
    document.getElementById('agrDescripcion').textContent = s.descripcion;
    document.getElementById('agrProveedor').textContent   = s.proveedor || '';
    document.getElementById('agrAdicional').textContent   =
        adicional.toLocaleString('es-AR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });

    // Servicio fijo: precargar el precio base (queda editable). Rango: en blanco,
    // lo tipea el cajero.
    agrImporte.value = esFijo ? s.monto.toFixed(2) : '';
    const agrImporteLabelText = document.getElementById('agrImporteLabelText');
    if (agrImporteLabelText) {
        agrImporteLabelText.textContent = esFijo ? 'Precio del servicio' : 'Importe de la factura';
    }
    const agrImporteHint = document.getElementById('agrImporteHint');
    if (agrImporteHint) {
        agrImporteHint.textContent = esFijo
            ? 'Precio base del servicio. El adicional se cobra aparte; el subtotal ya lo suma.'
            : 'Lo que dice la boleta del cliente (luz, SUBE, etc.).';
    }

    // Cantidad: solo servicios fijos (trámites repetibles).
    if (agrCantidad)     agrCantidad.value = '1';
    if (agrCantidadWrap) agrCantidadWrap.style.display = esFijo ? '' : 'none';
    const agrAdLabel = document.getElementById('agrAdicionalLabel');
    if (agrAdLabel) agrAdLabel.textContent = esFijo ? 'Adicional (nuestro, por unidad)' : 'Adicional (nuestro)';

    agrImporte.dispatchEvent(new Event('input'));
    panelAgregar.style.display = '';

    // Marca el ítem seleccionado en la lista
    listaResultados.querySelectorAll('.cobro-resultado-item').forEach(el => {
        el.classList.toggle('cobro-resultado-selected', parseInt(el.dataset.id) === s.id);
    });

    setTimeout(() => agrImporte.focus(), 50);
}

function cerrarPanelCarga() {
    panelAgregar.style.display = 'none';
    estado.textoServicioSeleccionado = null;
    if (agrCantidad)     agrCantidad.value = '1';
    if (agrCantidadWrap) agrCantidadWrap.style.display = 'none';
}

// Subtotal en tiempo real
function agrActualizarSubtotal() {
    const s = estado.textoServicioSeleccionado;
    if (!s) return;
    const esFijo    = s.tipo === 'fijo';
    const importe   = parseFloat(agrImporte.value) || 0;
    const adicional = esFijo ? (s.adicionalFijo || 0) : s.monto;
    const cant      = esFijo ? agrCantidadActual() : 1;
    const subtotal  = (importe + adicional) * cant;
    const preview   = document.getElementById('subtotalPreview');
    const montoEl   = document.getElementById('subtotalPreviewMonto');
    if (subtotal > 0) {
        montoEl.textContent = fmt(subtotal);
        preview.style.visibility = '';
    } else {
        preview.style.visibility = 'hidden';
    }
}
agrImporte.addEventListener('input', agrActualizarSubtotal);
if (agrCantidad) {
    agrCantidad.addEventListener('input', agrActualizarSubtotal);
    agrCantidad.addEventListener('blur', () => {
        agrCantidad.value = String(agrCantidadActual());
        agrActualizarSubtotal();
    });
}

// Enter en importe → agregar
agrImporte.addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); document.getElementById('btnAgregarItem').click(); }
});

document.getElementById('btnAgregarItem').addEventListener('click', () => {
    const s = estado.textoServicioSeleccionado;
    if (!s) return;

    const importe   = parseFloat(agrImporte.value) || 0;
    const esFijo    = s.tipo === 'fijo';
    const adicional = esFijo ? (s.adicionalFijo || 0) : s.monto;
    const cantidad  = esFijo ? agrCantidadActual() : 1;
    // Rango: hace falta un importe > 0. Fijo: alcanza con que el total sea > 0.
    const invalido = esFijo ? (importe + adicional <= 0) : (importe <= 0);
    if (invalido) {
        agrImporte.focus();
        agrImporte.classList.add('cobro-input-error');
        setTimeout(() => agrImporte.classList.remove('cobro-input-error'), 1200);
        return;
    }

    const canal = document.getElementById('agrCanal').value;

    estado.itemIdSeq++;
    estado.items.push({
        _id:                      estado.itemIdSeq,
        servicio_id:              s.id,
        codigo:                   s.codigo,
        descripcion:              s.descripcion,
        proveedor:                s.proveedor || '',
        monto_factura:            importe,   // unitario
        monto_adicional:          estado.sinAdicional ? 0 : adicional,  // unitario
        monto_adicional_original: adicional, // unitario
        cantidad,
        esFijo,
        canal,
        _modo:           'texto',
    });

    renderCarrito();

    cerrarPanelCarga();
    inputBuscar.value = '';
    btnLimpiar.style.display = 'none';
    mostrarEstadoBusqueda('placeholder');
    inputBuscar.focus();
});


// ════════════════════════════════════════════════════════════
// CARRITO
// ════════════════════════════════════════════════════════════
const carritoVacio     = document.getElementById('carritoVacio');
const carritoContenido = document.getElementById('carritoContenido');
const listaItems       = document.getElementById('listaItems');
const cobroLayout      = document.getElementById('cobroLayout');

// ── Quitar una boleta (con "Deshacer") o cancelar todas ──────────────────
// Nada de esto toca la caja: el cobro recién se guarda al confirmarlo.
let ultimaQuitada = null;
function avisoDeshacer(texto, alDeshacer) {
    let t = document.getElementById('cobroAvisoDeshacer');
    if (!t) {
        t = document.createElement('div');
        t.id = 'cobroAvisoDeshacer';
        t.className = 'cobro-aviso-deshacer';
        t.setAttribute('role', 'status');
        document.body.appendChild(t);
    }
    t.innerHTML = `<span></span><button type="button">Deshacer</button>`;
    t.querySelector('span').textContent = texto;
    t.querySelector('button').onclick = () => { alDeshacer(); t.hidden = true; };
    t.hidden = false;
    clearTimeout(t._timer);
    t._timer = setTimeout(() => { t.hidden = true; }, 7000);
}

function quitarBoleta(iid) {
    const idx = estado.items.findIndex(i => i._id === iid);
    if (idx < 0) return;
    const [quitada] = estado.items.splice(idx, 1);
    ultimaQuitada = { item: quitada, idx };
    renderCarrito();
    actualizarBalance();
    avisoDeshacer(`Se quitó la boleta ${quitada.codigo}.`, () => {
        if (!ultimaQuitada) return;
        estado.items.splice(Math.min(ultimaQuitada.idx, estado.items.length), 0, ultimaQuitada.item);
        ultimaQuitada = null;
        renderCarrito();
        actualizarBalance();
    });
}

(function () {
    const btn = document.getElementById('btnCancelarTodo');
    const conf = document.getElementById('cancelarTodoConfirmar');
    if (!btn || !conf) return;
    const cerrar = () => { conf.hidden = true; btn.hidden = false; };
    btn.addEventListener('click', () => {
        const n = estado.items.length;
        document.getElementById('cancelarTodoTexto').textContent =
            `¿Quitar ${n === 1 ? 'la boleta cargada' : `las ${n} boletas cargadas`}?`;
        btn.hidden = true;
        conf.hidden = false;
        document.getElementById('btnCancelarTodoNo').focus();
    });
    document.getElementById('btnCancelarTodoNo').addEventListener('click', cerrar);
    document.getElementById('btnCancelarTodoSi').addEventListener('click', () => {
        const copia = estado.items.slice();
        const pagos = estado.pagos.map(p => ({ ...p }));
        cerrar();
        estado.items = [];
        ultimaQuitada = null;
        renderCarrito();
        estado.pagos = [];
        renderPagos();
        agregarFilaPago('efectivo', 0);
        actualizarBalance();
        avisoDeshacer(`Se quitaron ${copia.length === 1 ? 'la boleta' : `las ${copia.length} boletas`} del cobro.`, () => {
            estado.items = copia;
            estado.pagos = pagos;
            renderCarrito();
            renderPagos();
            actualizarBalance();
        });
    });
})();

function renderCarrito() {
    // Cambiaron las boletas: el redondeo anterior ya no vale.
    quitarRedondeo();
    const hay = estado.items.length > 0;
    const wrapCancelar = document.getElementById('cancelarTodoWrap');
    if (wrapCancelar) wrapCancelar.hidden = !hay;
    cobroLayout.classList.toggle('cobro-layout--vacio', !hay);
    carritoVacio.style.display     = hay ? 'none' : '';
    carritoContenido.style.display = hay ? ''     : 'none';
    if (!hay) return;

    document.getElementById('badgeCount').textContent = estado.items.length;

    listaItems.innerHTML = estado.items.map(item => {
        const cant   = cantOf(item);
        const esFijo = !!item.esFijo;
        const lblFac = esFijo ? 'Factura c/u' : 'Factura';
        const lblAdi = esFijo ? 'Adicional c/u' : 'Adicional';
        const cantidadCtrl = esFijo ? `
                <div class="cobro-item-cantidad-wrap" title="Cantidad de este trámite">
                    <span class="cobro-item-cantidad-x">×</span>
                    <input type="number" class="cobro-item-cantidad" min="1" step="1"
                           data-iid="${item._id}" value="${cant}" aria-label="Cantidad">
                </div>` : '';
        return `
        <div class="cobro-item-row">
            <div class="cobro-item-header">
                <span class="codigo-badge">${esc(item.codigo)}</span>
                <span class="cobro-item-canal cobro-canal-${item.canal}">${CANALES[item.canal]}</span>
                ${cantidadCtrl}
                <button type="button" class="cobro-item-remove" data-iid="${item._id}" title="Quitar esta boleta del cobro" aria-label="Quitar boleta ${esc(item.codigo)}"><i class="bi bi-trash3" aria-hidden="true"></i><span>Quitar</span></button>
            </div>
            <div class="cobro-item-desc">${esc(item.descripcion)}</div>
            <div class="cobro-item-montos">
                <div class="cobro-item-monto-col">
                    <span class="cobro-monto-label">${lblFac}</span>
                    <div class="cobro-monto-edit-wrap">
                        <span class="cobro-monto-edit-signo">$</span>
                        <input type="number" class="cobro-monto-edit-input" min="0" step="0.01"
                               data-iid="${item._id}" data-field="monto_factura"
                               value="${item.monto_factura.toFixed(2)}">
                    </div>
                </div>
                <span class="cobro-monto-mas">+</span>
                <div class="cobro-item-monto-col">
                    <span class="cobro-monto-label">${lblAdi}</span>
                    <div class="cobro-monto-edit-wrap">
                        <span class="cobro-monto-edit-signo">$</span>
                        <input type="number" class="cobro-monto-edit-input cobro-monto-adicional" min="0" step="0.01"
                               data-iid="${item._id}" data-field="monto_adicional"
                               value="${item.monto_adicional.toFixed(2)}">
                    </div>
                </div>
                <span class="cobro-monto-mas">=</span>
                <div class="cobro-item-monto-col cobro-item-subtotal">
                    <span class="cobro-monto-label" data-subtlabel-iid="${item._id}">Subtotal${cant > 1 ? ` (×${cant})` : ''}</span>
                    <span class="cobro-monto-val cobro-monto-total" data-subtotal-iid="${item._id}">${fmt(lineaTotal(item))}</span>
                </div>
            </div>
        </div>`;
    }).join('');

    listaItems.querySelectorAll('.cobro-item-remove').forEach(btn => {
        btn.addEventListener('click', () => quitarBoleta(parseInt(btn.dataset.iid)));
    });

    // Factura y adicional editables — para poder redondear el total a mano
    // (no siempre hay cambio exacto: ej. 152,23 + 10 = 162,23 se redondea a
    // 165/170/200, y no sabemos de antemano cuál de los dos montos absorbe
    // la diferencia). No se re-renderiza la lista completa en cada tecleo
    // para no perder el foco del input mientras se escribe.
    listaItems.querySelectorAll('.cobro-monto-edit-input').forEach(inp => {
        inp.addEventListener('input', () => {
            const item = estado.items.find(i => i._id === parseInt(inp.dataset.iid));
            if (!item) return;
            let val = parseFloat(inp.value);
            if (isNaN(val) || val < 0) val = 0;
            item[inp.dataset.field] = val;

            const subtotalEl = listaItems.querySelector(`[data-subtotal-iid="${item._id}"]`);
            if (subtotalEl) subtotalEl.textContent = fmt(lineaTotal(item));

            quitarRedondeo();
            actualizarTotales();
            sincronizarPago();
        });
        inp.addEventListener('blur', () => {
            const item = estado.items.find(i => i._id === parseInt(inp.dataset.iid));
            if (item) inp.value = item[inp.dataset.field].toFixed(2);
        });
    });

    // Cantidad por línea (solo servicios fijos)
    listaItems.querySelectorAll('.cobro-item-cantidad').forEach(inp => {
        inp.addEventListener('input', () => {
            const item = estado.items.find(i => i._id === parseInt(inp.dataset.iid));
            if (!item) return;
            let n = parseInt(inp.value, 10);
            if (isNaN(n) || n < 1) n = 1;
            item.cantidad = n;

            const subtotalEl = listaItems.querySelector(`[data-subtotal-iid="${item._id}"]`);
            if (subtotalEl) subtotalEl.textContent = fmt(lineaTotal(item));
            const labelEl = listaItems.querySelector(`[data-subtlabel-iid="${item._id}"]`);
            if (labelEl) labelEl.textContent = n > 1 ? `Subtotal (×${n})` : 'Subtotal';

            quitarRedondeo();
            actualizarTotales();
            sincronizarPago();
        });
        inp.addEventListener('blur', () => {
            const item = estado.items.find(i => i._id === parseInt(inp.dataset.iid));
            if (!item) return;
            inp.value = String(cantOf(item));
        });
    });

    actualizarTotales();
    sincronizarPago();
}

// ── Toggle "Sin adicional en esta operación" ──────────────────
// Zera (o restaura) el adicional de todas las boletas ya cargadas y
// determina si las próximas boletas que se agreguen entran sin adicional.
const btnToggleAdicional = document.getElementById('btnToggleAdicional');
btnToggleAdicional.addEventListener('click', () => {
    estado.sinAdicional = !estado.sinAdicional;
    btnToggleAdicional.classList.toggle('cobro-btn-sin-adicional-activo', estado.sinAdicional);

    estado.items.forEach(item => {
        item.monto_adicional = estado.sinAdicional ? 0 : item.monto_adicional_original;
    });
    renderCarrito();
});

function totalAdicionalesItems() {
    return r2(estado.items.reduce((s, i) => s + i.monto_adicional * cantOf(i), 0));
}

function actualizarTotales() {
    const totFacturas  = r2(estado.items.reduce((s, i) => s + i.monto_factura  * cantOf(i), 0));
    const totAdicional = totalAdicionalesItems();

    document.getElementById('totalFacturas').textContent    = fmt(totFacturas);
    document.getElementById('totalAdicionales').textContent = fmt(totAdicional);
    document.getElementById('totalGeneral').textContent     = fmt(totalACobrar());

    const filaRed = document.getElementById('filaRedondeo');
    filaRed.style.display = estado.redondeo > 0 ? '' : 'none';
    document.getElementById('totalRedondeo').textContent = `+${fmt(estado.redondeo)}`;
    btnRedondear.lastChild.textContent = estado.redondeo > 0 ? ' Cambiar redondeo' : ' Redondear total';

    actualizarBalance();
}


// ════════════════════════════════════════════════════════════
// REDONDEO DEL TOTAL
// El cajero escribe cuánto le cobra al cliente (ej. 300 en vez de 242) y
// la diferencia queda como redondeo: se suma al ADICIONAL (ganancia), la
// factura no se toca para que siga coincidiendo con la plataforma.
// ════════════════════════════════════════════════════════════
const btnRedondear       = document.getElementById('btnRedondear');
const panelRedondeo      = document.getElementById('panelRedondeo');
const inputTotalCobrado  = document.getElementById('inputTotalCobrado');
const redondeoPreview    = document.getElementById('redondeoPreview');
const redondeoSugerencias = document.getElementById('redondeoSugerencias');
// Más que esto ya no parece un redondeo (puede ser el billete que dio el cliente).
const REDONDEO_AVISO = 1000;

function quitarRedondeo() {
    estado.redondeo = 0;
    cerrarPanelRedondeo();
}

function cerrarPanelRedondeo() {
    panelRedondeo.style.display = 'none';
    btnRedondear.setAttribute('aria-expanded', 'false');
}

// Próximos totales "redondos" por encima del total: múltiplos de 10/50/100/500.
function sugerenciasRedondeo(total) {
    const out = [];
    [10, 50, 100, 500].forEach(m => {
        const v = r2(Math.ceil((total + 0.001) / m) * m);
        if (v > total && !out.includes(v)) out.push(v);
    });
    return out.slice(0, 3);
}

// Valida lo tipeado en "¿Cuánto le cobrás?" y devuelve el redondeo, o null.
function evaluarRedondeo() {
    const base   = totalItems();
    const valor  = parseFloat(inputTotalCobrado.value);
    redondeoPreview.className = 'cobro-redondeo-preview';
    if (isNaN(valor) || valor <= 0) {
        redondeoPreview.textContent = `El total de las boletas es ${fmt(base)}.`;
        return null;
    }
    const dif = r2(valor - base);
    if (dif < 0) {
        redondeoPreview.classList.add('cobro-redondeo-error');
        redondeoPreview.textContent =
            `Es menos que el total (${fmt(base)}). Para cobrar menos, bajá el adicional de la boleta.`;
        return null;
    }
    if (dif === 0) {
        redondeoPreview.textContent = 'Es el total exacto: no hay redondeo.';
        return 0;
    }
    if (dif > base) {
        redondeoPreview.classList.add('cobro-redondeo-error');
        redondeoPreview.textContent =
            `Son ${fmt(dif)} de más: eso no es un redondeo. Si el cliente pagó con un billete más grande, es vuelto.`;
        return null;
    }
    const adicNuevo = r2(totalAdicionalesItems() + dif);
    redondeoPreview.innerHTML =
        `Redondeo <strong>+${fmt(dif)}</strong>: el adicional pasa de ` +
        `${fmt(totalAdicionalesItems())} a <strong>${fmt(adicNuevo)}</strong>.`;
    if (dif >= REDONDEO_AVISO) {
        redondeoPreview.classList.add('cobro-redondeo-aviso');
        redondeoPreview.innerHTML += ' <br>Ojo: es mucho para un redondeo. Si el cliente pagó con un ' +
            'billete más grande, eso es vuelto y no se carga acá.';
    }
    return dif;
}

function aplicarRedondeo() {
    const dif = evaluarRedondeo();
    if (dif === null) { inputTotalCobrado.focus(); return; }
    estado.redondeo = dif;
    cerrarPanelRedondeo();
    actualizarTotales();
    sincronizarPago();
    btnRedondear.focus();
}

btnRedondear.addEventListener('click', () => {
    if (panelRedondeo.style.display !== 'none') { cerrarPanelRedondeo(); return; }
    const base = totalItems();
    redondeoSugerencias.innerHTML = sugerenciasRedondeo(base).map(v =>
        `<button type="button" class="cobro-redondeo-chip" data-valor="${v}">
            <strong>${fmt(v)}</strong><span>+${fmt(r2(v - base))}</span>
        </button>`).join('');
    redondeoSugerencias.querySelectorAll('.cobro-redondeo-chip').forEach(chip => {
        chip.addEventListener('click', () => {
            inputTotalCobrado.value = chip.dataset.valor;
            aplicarRedondeo();
        });
    });
    inputTotalCobrado.value = estado.redondeo > 0 ? totalACobrar().toFixed(2) : '';
    panelRedondeo.style.display = '';
    btnRedondear.setAttribute('aria-expanded', 'true');
    evaluarRedondeo();
    inputTotalCobrado.focus();
});
inputTotalCobrado.addEventListener('input', evaluarRedondeo);
inputTotalCobrado.addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); aplicarRedondeo(); }
    if (e.key === 'Escape') { e.preventDefault(); cerrarPanelRedondeo(); btnRedondear.focus(); }
});
document.getElementById('btnAplicarRedondeo').addEventListener('click', aplicarRedondeo);
document.getElementById('btnQuitarRedondeo').addEventListener('click', () => {
    quitarRedondeo();
    actualizarTotales();
    sincronizarPago();
    btnRedondear.focus();
});

// Si el pago registrado supera el total (la forma vieja de "redondear"),
// ofrecer pasar esa diferencia a redondeo para que quede como ganancia.
document.getElementById('btnExcedenteARedondeo').addEventListener('click', () => {
    const asignado = estado.pagos.reduce((s, p) => s + p.monto, 0);
    const exceso   = r2(asignado - totalACobrar());
    if (exceso <= 0) return;
    if (r2(estado.redondeo + exceso) > totalItems()) {
        mostrarError(`Son ${fmt(exceso)} de más: eso no es un redondeo. Corregí el monto del pago.`);
        return;
    }
    estado.redondeo = r2(estado.redondeo + exceso);
    actualizarTotales();
});

function sincronizarPago() {
    // Si hay exactamente un método de pago, le auto-asigna el total
    if (estado.pagos.length === 1) {
        const total = totalACobrar();
        estado.pagos[0].monto = total;
        const inp = document.querySelector(`[data-pago-id="${estado.pagos[0].id}"] .cobro-pago-monto`);
        if (inp) inp.value = total.toFixed(2);
        actualizarBalance();
    }
}


// ════════════════════════════════════════════════════════════
// PAGOS
// ════════════════════════════════════════════════════════════
const listaPagos = document.getElementById('listaPagos');

function agregarFilaPago(metodo, monto) {
    estado.pagoIdSeq++;
    estado.pagos.push({ id: estado.pagoIdSeq, metodo: metodo || 'efectivo', monto: monto || 0 });
    renderPagos();
}

function renderPagos() {
    listaPagos.innerHTML = estado.pagos.map(p => `
        <div class="cobro-pago-row" data-pago-id="${p.id}">
            <select class="cobro-select cobro-pago-metodo" data-pago-id="${p.id}">
                ${Object.entries(METODOS_PAGO).map(([val, lbl]) =>
                    `<option value="${val}" ${p.metodo === val ? 'selected' : ''}>${lbl}</option>`
                ).join('')}
            </select>
            ${p.metodo === 'cuenta_operador' ? `
            <select class="cobro-select cobro-pago-operador" data-pago-id="${p.id}" aria-label="Operador al que se le descuenta">
                <option value="">Elegí operador…</option>
                ${OPERADORES.map(o => `<option value="${o.id}" ${p.operador === o.id ? 'selected' : ''}>${escOp(o.nombre)}</option>`).join('')}
            </select>` : ''}
            <div class="cobro-pago-monto-wrap">
                <span class="cobro-pago-signo">$</span>
                <input type="number" class="cobro-input-monto cobro-pago-monto"
                       data-pago-id="${p.id}"
                       value="${p.monto > 0 ? p.monto.toFixed(2) : ''}"
                       placeholder="0,00" min="0" step="0.01">
            </div>
            ${estado.pagos.length > 1
                ? `<button class="cobro-pago-remove" data-pago-id="${p.id}" aria-label="Quitar método de pago"><i class="bi bi-x-lg" aria-hidden="true"></i></button>`
                : '<span></span>'}
        </div>
    `).join('');

    listaPagos.querySelectorAll('.cobro-pago-metodo').forEach(sel => {
        sel.addEventListener('change', () => {
            const p = estado.pagos.find(x => x.id === parseInt(sel.dataset.pagoId));
            if (p) {
                p.metodo = sel.value;
                if (p.metodo !== 'cuenta_operador') p.operador = null;
                renderPagos();   // muestra / oculta el selector de operador
            }
        });
    });

    listaPagos.querySelectorAll('.cobro-pago-operador').forEach(sel => {
        sel.addEventListener('change', () => {
            const p = estado.pagos.find(x => x.id === parseInt(sel.dataset.pagoId));
            if (p) p.operador = parseInt(sel.value) || null;
        });
    });

    listaPagos.querySelectorAll('.cobro-pago-monto').forEach(inp => {
        inp.addEventListener('input', () => {
            const p = estado.pagos.find(x => x.id === parseInt(inp.dataset.pagoId));
            if (p) p.monto = parseFloat(inp.value) || 0;
            actualizarBalance();
        });
    });

    listaPagos.querySelectorAll('.cobro-pago-remove').forEach(btn => {
        btn.addEventListener('click', () => {
            estado.pagos = estado.pagos.filter(x => x.id !== parseInt(btn.dataset.pagoId));
            renderPagos();
            actualizarBalance();
        });
    });
}

document.getElementById('btnAgregarPago').addEventListener('click', () => {
    agregarFilaPago('efectivo', 0);
});

function actualizarBalance() {
    const total     = totalACobrar();
    const asignado  = estado.pagos.reduce((s, p) => s + p.monto, 0);
    const pendiente = r2(total - asignado);

    document.getElementById('totalAsignado').textContent = fmt(asignado);

    const balMonto = document.getElementById('balanceMonto');
    const balLabel = document.getElementById('balanceLabel');
    const aviso    = document.getElementById('avisoExcedente');
    aviso.style.display = 'none';

    if (Math.abs(pendiente) < 0.01) {
        balMonto.textContent = 'Cubierto';
        balMonto.className   = 'cobro-balance-ok';
        balLabel.textContent = 'Estado';
    } else if (pendiente > 0) {
        balMonto.textContent = `${fmt(pendiente)} faltan`;
        balMonto.className   = 'cobro-balance-pendiente';
        balLabel.textContent = 'Falta asignar';
    } else {
        balMonto.textContent = `${fmt(Math.abs(pendiente))} de más`;
        balMonto.className   = 'cobro-balance-exceso';
        balLabel.textContent = 'Excedente';
        // Antes, "cobrar redondeado" se hacía poniendo un pago mayor al total, y
        // esa plata quedaba en la caja sin figurar como ganancia.
        if (estado.items.length) {
            document.getElementById('avisoExcedenteTexto').innerHTML =
                `Estás registrando <strong>${fmt(-pendiente)}</strong> más que el total. ` +
                `Si es porque redondeaste, sumalo al adicional. Si no, corregí el monto del pago ` +
                `(el vuelto no se carga acá).`;
            aviso.style.display = '';
        }
    }
}


// ════════════════════════════════════════════════════════════
// CONFIRMAR COBRO
// ════════════════════════════════════════════════════════════
document.getElementById('btnConfirmarCobro').addEventListener('click', async () => {
    document.getElementById('cobroError').style.display = 'none';

    if (!estado.items.length) {
        mostrarError('No hay boletas cargadas.');
        return;
    }

    const total    = totalACobrar();
    const asignado = estado.pagos.reduce((s, p) => s + p.monto, 0);

    if (!asignado) {
        mostrarError('Ingresá al menos un monto de pago.');
        return;
    }
    if (Math.round(asignado * 100) < Math.round(total * 100)) {
        mostrarError(`Los pagos (${fmt(asignado)}) no cubren el total (${fmt(total)}).`);
        return;
    }
    if (Math.round(asignado * 100) > Math.round(total * 100)) {
        mostrarError(`Los pagos superan el total por ${fmt(asignado - total)}. Si redondeaste, ` +
                     `tocá "Es redondeo: sumarlo al adicional"; si no, corregí el monto del pago.`);
        return;
    }

    const sinOperador = estado.pagos.find(p => p.monto > 0 && p.metodo === 'cuenta_operador' && !p.operador);
    if (sinOperador) {
        mostrarError('Elegí a qué operador se le descuenta la boleta del sueldo.');
        listaPagos.querySelector(`.cobro-pago-operador[data-pago-id="${sinOperador.id}"]`)?.focus();
        return;
    }

    // Payload — solo datos necesarios para el backend, sin campos internos (_id, _modo, etc.)
    const payload = {
        items: estado.items.map(i => ({
            servicio_id:     i.servicio_id,
            // El backend recibe el TOTAL de la línea (ya × cantidad) + la cantidad aparte.
            monto_servicio:  i.monto_factura  * cantOf(i),
            monto_adicional: i.monto_adicional * cantOf(i),
            cantidad:        cantOf(i),
            canal:           i.canal,
        })),
        pagos: estado.pagos.filter(p => p.monto > 0).map(p => ({
            metodo: p.metodo,
            monto:  p.monto,
            ...(p.metodo === 'cuenta_operador' ? { operador: p.operador } : {}),
        })),
        // El backend lo suma al adicional de un ítem (nunca a la factura).
        redondeo: r2(estado.redondeo),
        observaciones: document.getElementById('cobroObservaciones').value.trim(),
        clave: estado.clave,
    };
    // Cobro atrasado: va a su turno ya cerrado, con su fecha y hora reales.
    const selAtrasado = document.getElementById('atrasadoTurno');
    if (selAtrasado?.value) {
        const fechaAtr = document.getElementById('atrasadoFecha').value;
        if (!fechaAtr) {
            mostrarError('Indicá la fecha y hora en que se hizo el cobro atrasado.');
            document.getElementById('atrasadoFecha').focus();
            return;
        }
        payload.turno_atrasado = selAtrasado.value;
        payload.fecha_atrasado = fechaAtr;
    }

    const btn = document.getElementById('btnConfirmarCobro');
    btn.disabled    = true;
    btn.textContent = 'Guardando...';

    try {
        const res  = await fetch(window.cobroConfirmarUrl, {
            method:  'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrf() },
            body:    JSON.stringify(payload),
        });
        let data = null;
        try {
            data = await res.json();
        } catch {
            data = null;   // el servidor no respondió JSON (error inesperado)
        }

        if (data && data.success) {
            mostrarExito(data);
        } else if (data) {
            mostrarError(data.error || 'Error al guardar.');
        } else {
            mostrarError(`Error del servidor (${res.status}). Intentá de nuevo: si el cobro ` +
                         `ya se había guardado, no se va a duplicar.`);
        }
    } catch (err) {
        mostrarError('Error de red. Intentá de nuevo: si el cobro ya se había guardado, ' +
                     'no se va a duplicar.');
        console.error(err);
    } finally {
        btn.disabled = false;
        btn.innerHTML = `<svg viewBox="0 0 16 16" fill="none" width="14" height="14">
            <path d="M3 8.5l3.5 3.5L13 4" stroke="currentColor" stroke-width="2"
                  stroke-linecap="round" stroke-linejoin="round"/></svg> Confirmar cobro`;
    }
});

function mostrarError(msg) {
    const el = document.getElementById('cobroError');
    el.textContent   = msg;
    el.style.display = '';
}


// ════════════════════════════════════════════════════════════
// MODAL ÉXITO
// ════════════════════════════════════════════════════════════
// ── Cobro atrasado: elegir el turno habilita la fecha dentro de ese turno ──
(function () {
    const sel = document.getElementById('atrasadoTurno');
    const inp = document.getElementById('atrasadoFecha');
    if (!sel || !inp) return;
    sel.addEventListener('change', () => {
        const op = sel.selectedOptions[0];
        inp.disabled = !sel.value;
        inp.min = op?.dataset.desde || '';
        inp.max = op?.dataset.hasta || '';
        inp.value = sel.value ? (op.dataset.hasta || '') : '';
        document.getElementById('cobroAtrasado')?.classList.toggle('is-activo', !!sel.value);
    });
})();

function mostrarExito(data) {
    document.getElementById('exitoCobroId').textContent = data.repetido
        ? `Cobro #${data.cobro_id} (ya estaba guardado, no se registró de nuevo)`
        : `Cobro #${data.cobro_id}`;
    document.getElementById('exitoFecha').textContent   = data.fecha;
    const exAtr = document.getElementById('exitoAtrasado');
    if (exAtr) {
        if (data.atrasado) {
            const d = data.atrasado.diferencia;
            exAtr.textContent = `Cargado en el turno #${data.atrasado.turno} (ya cerrado). ` + (Math.abs(d) < 0.01
                ? 'Su caja sigue sin diferencia.'
                : `Su diferencia de caja ahora es ${d > 0 ? 'un sobrante' : 'un faltante'} de ${fmt(Math.abs(d))}.`);
            exAtr.hidden = false;
            // El próximo cobro vuelve a ser de hoy.
            const sel = document.getElementById('atrasadoTurno');
            if (sel) { sel.value = ''; sel.dispatchEvent(new Event('change')); }
        } else {
            exAtr.hidden = true;
        }
    }

    document.getElementById('exitoTotales').innerHTML = `
        <div class="cobro-exito-fila"><span>Facturas</span><strong>${fmt(data.total_boletas)}</strong></div>
        <div class="cobro-exito-fila"><span>Adicionales</span><strong>${fmt(data.total_adicionales - (data.redondeo || 0))}</strong></div>
        ${data.redondeo > 0 ? `
        <div class="cobro-exito-fila cobro-exito-redondeo"><span>Redondeo</span><strong>+${fmt(data.redondeo)}</strong></div>` : ''}
        <div class="cobro-exito-fila cobro-exito-total"><span>Total cobrado</span><strong>${fmt(data.total_general)}</strong></div>
        ${data.monto_caja_grande_usado > 0 ? `
        <div class="cobro-exito-fila cobro-exito-caja-grande">
            <span class="cobro-exito-caja-grande-label">
                <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
                    <path d="M2 6.5 8 3l6 3.5M3.5 7.5v4.5M6.5 7.5v4.5M9.5 7.5v4.5M12.5 7.5v4.5M2 13h12"
                          stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>
                </svg>
                Cubierto con Caja Grande
            </span><strong>${fmt(data.monto_caja_grande_usado)}</strong>
        </div>` : ''}
    `;
    document.getElementById('exitoPagos').innerHTML = Object.entries(data.pagos)
        .map(([m, v]) => `<div class="cobro-exito-fila"><span>${m}</span><strong>${fmt(v)}</strong></div>`)
        .join('');

    new bootstrap.Modal(document.getElementById('modalExito')).show();
}

// Resetear siempre que el modal se cierre, sin importar si fue con el botón,
// la X, Escape o clic fuera — así el carrito nunca queda con datos del cobro anterior.
document.getElementById('modalExito').addEventListener('hidden.bs.modal', resetear);
document.getElementById('btnNuevoCobro').addEventListener('click', resetear);

function resetear() {
    estado.items                     = [];
    estado.pagos                     = [];
    estado.smartServicio             = null;
    estado.smartImporte              = 0;
    estado.textoServicioSeleccionado = null;
    estado.pagoIdSeq                 = 0;
    estado.itemIdSeq                 = 0;
    estado.sinAdicional              = false;
    estado.redondeo                  = 0;
    estado.clave                     = nuevaClave();
    btnToggleAdicional.classList.remove('cobro-btn-sin-adicional-activo');

    // Limpiar tab inteligente
    elSmartPrefijo.value  = '';
    elSmartImporte.value  = '';
    smartOcultarError();
    smartLimpiarResultado();

    // Limpiar tab texto
    inputBuscar.value = '';
    btnLimpiar.style.display = 'none';
    mostrarEstadoBusqueda('placeholder');
    cerrarPanelCarga();

    // Reiniciar carrito y pagos
    renderCarrito();
    renderPagos();
    agregarFilaPago('efectivo', 0);
    document.getElementById('cobroObservaciones').value = '';
    document.getElementById('cobroError').style.display = 'none';

    // Volver al tab inteligente y darle foco
    document.querySelectorAll('.cobro-tab').forEach(b => b.classList.remove('cobro-tab-active'));
    document.querySelector('[data-tab="inteligente"]').classList.add('cobro-tab-active');
    panelInteligente.style.display = '';
    panelTexto.style.display       = 'none';
    elSmartPrefijo.focus();
}


// ════════════════════════════════════════════════════════════
// INIT
// ════════════════════════════════════════════════════════════
agregarFilaPago('efectivo', 0);
if (!window.matchMedia('(pointer: coarse)').matches) elSmartPrefijo.focus();
