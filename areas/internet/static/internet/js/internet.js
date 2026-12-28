/*
 * internet.js — comportamiento común del área Internet.
 * Todo es declarativo con atributos data-*, así las plantillas no repiten JS:
 *
 *   <form data-ajax-form action="…">           envía por fetch; muestra errores; recarga o redirige
 *   <button data-abrir-modal="#id" data-json='{…}' data-titulo="…">  abre un modal y precarga el form
 *   <button data-confirmar="¿Seguro?" data-url="…" data-pk="…">       confirma y hace POST
 *   <input data-autocomplete="url" data-destino="#hidden">             buscador con lista
 *   <button data-toggle-secreto="#id"> / <button data-copiar="texto">  claves PPPoE
 *   <select data-autosubmit>                                           envía el form de filtros al cambiar
 *   <form data-ajax-form data-evento="…">      no recarga: emite net:guardado / net:rechazado
 *   <button data-nuevo-cliente="#buscador">    alta rápida de cliente en ventana flotante
 */
(function () {
    'use strict';

    function getCookie(name) {
        const m = document.cookie.match('(?:^|; )' + name + '=([^;]*)');
        return m ? decodeURIComponent(m[1]) : null;
    }

    function toast(texto, tipo) {
        let cont = document.querySelector('.net-toasts');
        if (!cont) {
            cont = document.createElement('div');
            cont.className = 'net-toasts';
            cont.setAttribute('role', 'status');
            cont.setAttribute('aria-live', 'polite');
            document.body.appendChild(cont);
        }
        const el = document.createElement('div');
        el.className = 'net-toast' + (tipo === 'error' ? ' net-toast--error' : '');
        el.textContent = texto;
        cont.appendChild(el);
        setTimeout(() => el.remove(), 5200);
    }
    window.netToast = toast;

    // Mensajes que vienen del servidor después de recargar.
    function mostrarPendiente() {
        try {
            const m = sessionStorage.getItem('net-toast');
            if (m) { sessionStorage.removeItem('net-toast'); toast(m); }
        } catch (e) { /* sin storage */ }
    }
    function recargarConAviso(mensaje, url) {
        try { if (mensaje) sessionStorage.setItem('net-toast', mensaje); } catch (e) { /* nada */ }
        if (url) window.location.href = url; else window.location.reload();
    }

    async function postear(url, body) {
        const resp = await fetch(url, {
            method: 'POST',
            headers: { 'X-CSRFToken': getCookie('csrftoken'), 'X-Requested-With': 'XMLHttpRequest' },
            body: body,
            credentials: 'same-origin',
        });
        let data = {};
        try { data = await resp.json(); } catch (e) { data = { error: 'Respuesta inesperada del servidor (' + resp.status + ').' }; }
        return { ok: resp.ok && data.success !== false, status: resp.status, data: data };
    }

    // ── Errores en formularios ─────────────────────────────────────
    function limpiarErrores(form) {
        form.querySelectorAll('.is-invalid').forEach(el => el.classList.remove('is-invalid'));
        form.querySelectorAll('.invalid-feedback.js').forEach(el => el.remove());
        const box = form.querySelector('.form-errores');
        if (box) { box.classList.remove('show'); box.innerHTML = ''; }
    }

    function mostrarErrores(form, data) {
        const box = form.querySelector('.form-errores');
        const generales = [];
        if (data.error) generales.push(data.error);
        if (data.errors) {
            Object.entries(data.errors).forEach(([campo, msgs]) => {
                const lista = Array.isArray(msgs) ? msgs : [msgs];
                const input = form.querySelector('[name="' + campo + '"]:not([type=hidden])');
                if (input) {
                    input.classList.add('is-invalid');
                    const fb = document.createElement('div');
                    fb.className = 'invalid-feedback js';
                    fb.textContent = lista.join(' ');
                    (input.closest('.input-wrap') || input).insertAdjacentElement('afterend', fb);
                } else {
                    const label = campo === '__all__' ? '' : (campo + ': ');
                    lista.forEach(m => generales.push(label + m));
                }
            });
        }
        if (box && generales.length) {
            box.innerHTML = '<ul>' + generales.map(g => '<li></li>').join('') + '</ul>';
            box.querySelectorAll('li').forEach((li, i) => { li.textContent = generales[i]; });
            box.classList.add('show');
        } else if (!box && generales.length) {
            toast(generales.join(' '), 'error');
        }
        const primero = form.querySelector('.is-invalid') || box;
        if (primero && primero.scrollIntoView) primero.scrollIntoView({ block: 'center', behavior: 'smooth' });
    }

    // ── Formularios AJAX ───────────────────────────────────────────
    document.addEventListener('submit', async function (ev) {
        const form = ev.target.closest('form[data-ajax-form]');
        if (!form) return;
        ev.preventDefault();
        limpiarErrores(form);
        const boton = form.querySelector('[type=submit]') || document.querySelector('[form="' + form.id + '"][type=submit]');
        const textoOriginal = boton ? boton.innerHTML : '';
        if (boton) { boton.disabled = true; boton.innerHTML = 'Guardando…'; }
        try {
            const r = await postear(form.action, new FormData(form));
            if (r.ok && form.dataset.evento) {
                // El que escucha decide qué hacer (ej.: elegir el cliente recién creado).
                if (boton) { boton.disabled = false; boton.innerHTML = textoOriginal; }
                form.dispatchEvent(new CustomEvent('net:guardado', { detail: r.data, bubbles: true }));
                return;
            }
            if (r.ok) {
                recargarConAviso(r.data.mensaje || form.dataset.exito || 'Guardado.', r.data.redirect);
                return;
            }
            form.dispatchEvent(new CustomEvent('net:rechazado', { detail: r.data, bubbles: true }));
            mostrarErrores(form, r.data);
        } catch (e) {
            mostrarErrores(form, { error: 'No se pudo conectar con el servidor.' });
        }
        if (boton) { boton.disabled = false; boton.innerHTML = textoOriginal; }
    });

    // ── Abrir modal con datos precargados ──────────────────────────
    function rellenar(form, datos) {
        Object.entries(datos || {}).forEach(([nombre, valor]) => {
            if (nombre === '_action') { form.action = valor; return; }   // modal compartido entre filas
            const campos = form.querySelectorAll('[name="' + nombre + '"]');
            campos.forEach(el => {
                if (el.type === 'checkbox') el.checked = valor === true || valor === 'true' || valor === 'on';
                else if (el.type === 'radio') el.checked = String(el.value) === String(valor);
                else el.value = valor === null || valor === undefined ? '' : valor;
                el.dispatchEvent(new Event('change', { bubbles: true }));
            });
        });
    }

    document.addEventListener('click', function (ev) {
        const btn = ev.target.closest('[data-abrir-modal]');
        if (!btn) return;
        const modalEl = document.querySelector(btn.dataset.abrirModal);
        if (!modalEl) return;
        const form = modalEl.querySelector('form');
        if (form) {
            form.reset();
            limpiarErrores(form);
            form.querySelectorAll('input[type=hidden][data-limpiar]').forEach(h => { h.value = ''; });
            modalEl.querySelectorAll('[data-autocomplete]').forEach(i => resetAutocomplete(i));
            let datos = {};
            try { datos = btn.dataset.json ? JSON.parse(btn.dataset.json) : {}; } catch (e) { datos = {}; }
            rellenar(form, datos);
        }
        const titulo = modalEl.querySelector('[data-modal-titulo]');
        if (titulo && btn.dataset.titulo) titulo.textContent = btn.dataset.titulo;
        bootstrap.Modal.getOrCreateInstance(modalEl).show();
    });

    // ── Confirmar y ejecutar ───────────────────────────────────────
    let accionPendiente = null;
    document.addEventListener('click', function (ev) {
        const btn = ev.target.closest('[data-confirmar]');
        if (!btn) return;
        ev.preventDefault();
        const modalEl = document.getElementById('netConfirmar');
        if (!modalEl) return;
        accionPendiente = btn;
        modalEl.querySelector('[data-confirmar-texto]').textContent = btn.dataset.confirmar;
        const ok = modalEl.querySelector('[data-confirmar-ok]');
        ok.textContent = btn.dataset.confirmarBoton || 'Confirmar';
        bootstrap.Modal.getOrCreateInstance(modalEl).show();
    });

    document.addEventListener('click', async function (ev) {
        const ok = ev.target.closest('[data-confirmar-ok]');
        if (!ok || !accionPendiente) return;
        const btn = accionPendiente;
        ok.disabled = true;
        const fd = new FormData();
        Object.entries(btn.dataset).forEach(([k, v]) => {
            if (k.startsWith('campo')) fd.append(k.slice(5).toLowerCase(), v);
        });
        if (btn.dataset.pk) fd.append('pk', btn.dataset.pk);
        try {
            const r = await postear(btn.dataset.url, fd);
            if (r.ok) {
                recargarConAviso(r.data.mensaje || btn.dataset.exito || 'Listo.', r.data.redirect);
                return;
            }
            bootstrap.Modal.getOrCreateInstance(document.getElementById('netConfirmar')).hide();
            toast(r.data.error || 'No se pudo completar la acción.', 'error');
        } catch (e) {
            toast('No se pudo conectar con el servidor.', 'error');
        }
        ok.disabled = false;
        accionPendiente = null;
    });

    // ── Autocompletar (clientes / abonados) ────────────────────────
    // El chip de la selección vive junto al buscador; [data-autocomplete-scope]
    // marca el contenedor cuando el buscador va envuelto (p. ej. con botones al lado).
    function chipDe(wrap) {
        return (wrap.closest('[data-autocomplete-scope]') || wrap.parentElement).querySelector('.seleccion-chip');
    }

    function resetAutocomplete(input) {
        const wrap = input.closest('.autocomplete-wrap');
        if (!wrap) return;
        const destino = document.querySelector(input.dataset.destino);
        const chip = chipDe(wrap);
        if (input.dataset.fijo === 'true') return;
        input.value = '';
        input.hidden = false;
        if (destino) destino.value = '';
        if (chip) chip.classList.remove('show');
        botonesNuevoCliente(input).forEach(b => { b.hidden = false; });
    }

    function botonesNuevoCliente(input) {
        return input.id ? document.querySelectorAll('[data-nuevo-cliente="#' + input.id + '"]') : [];
    }

    function initAutocomplete(input) {
        const wrap = input.closest('.autocomplete-wrap');
        const lista = wrap.querySelector('.autocomplete-list');
        const destino = document.querySelector(input.dataset.destino);
        const chip = chipDe(wrap);
        let timer = null;
        let ultimo = '';

        function elegir(item) {
            if (destino) destino.value = item.id;
            if (chip) {
                chip.querySelector('strong').textContent = item.label;
                chip.querySelector('small').textContent = item.detalle || '';
                chip.classList.add('show');
                input.hidden = true;
            }
            lista.classList.remove('show');
            botonesNuevoCliente(input).forEach(b => { b.hidden = true; });
            input.dispatchEvent(new CustomEvent('net:elegido', { detail: item, bubbles: true }));
        }
        input._netElegir = elegir;   // lo usa el alta rápida de cliente

        input.addEventListener('input', function () {
            clearTimeout(timer);
            const q = input.value.trim();
            if (q.length < 2) { lista.classList.remove('show'); return; }
            timer = setTimeout(async () => {
                ultimo = q;
                try {
                    const resp = await fetch(input.dataset.autocomplete + '?q=' + encodeURIComponent(q), { credentials: 'same-origin' });
                    const data = await resp.json();
                    if (q !== ultimo) return;
                    lista.innerHTML = '';
                    (data.resultados || []).forEach(item => {
                        const b = document.createElement('button');
                        b.type = 'button';
                        b.className = 'autocomplete-item';
                        b.innerHTML = '<strong></strong><small></small>';
                        b.querySelector('strong').textContent = item.label;
                        b.querySelector('small').textContent = item.detalle || '';
                        b.addEventListener('click', () => elegir(item));
                        lista.appendChild(b);
                    });
                    if (!lista.children.length) {
                        lista.innerHTML = '<div class="net-vacio">Sin resultados</div>';
                    }
                    if (input.hasAttribute('data-crear-cliente') && document.getElementById('modalClienteRapido')) {
                        // Siempre se ofrece crear: puede haber homónimos que no son la misma persona.
                        const c = document.createElement('button');
                        c.type = 'button';
                        c.className = 'autocomplete-crear';
                        c.innerHTML = 'Crear cliente <span></span>';
                        c.querySelector('span').textContent = '«' + q + '»';
                        c.addEventListener('click', () => { lista.classList.remove('show'); abrirClienteRapido(input, q); });
                        lista.appendChild(c);
                    }
                    lista.classList.add('show');
                } catch (e) { lista.classList.remove('show'); }
            }, 220);
        });
        document.addEventListener('click', e => { if (!wrap.contains(e.target)) lista.classList.remove('show'); });
        if (chip) {
            const quitar = chip.querySelector('[data-quitar]');
            if (quitar) quitar.addEventListener('click', () => { resetAutocomplete(input); input.focus(); });
        }
    }

    // ── Alta rápida de cliente ─────────────────────────────────────
    // Se guarda en el maestro de clientes (core) y, sin salir del área, queda
    // elegido en el buscador que abrió la ventana. Sin buscador (listados),
    // sigue al alta del abonado con ese cliente precargado.
    let clienteObjetivo = null;
    let clienteExistente = null;

    function capitalizar(t) {
        return t.toLowerCase().replace(/(^|[\s'-])(\p{L})/gu, (m, sep, l) => sep + l.toUpperCase());
    }

    function aplicarTipoCliente(form) {
        const marcado = form.querySelector('[name="tipo"]:checked');
        const tipo = marcado ? marcado.value : 'persona';
        form.querySelectorAll('[data-solo]').forEach(el => {
            const activo = el.dataset.solo === tipo;
            el.hidden = !activo;
            el.querySelectorAll('input, select, textarea').forEach(i => { i.disabled = !activo; });
        });
    }

    function precargarCliente(form, texto) {
        const q = (texto || '').trim();
        if (!q || /^GK-/i.test(q)) return;
        const set = (n, v) => { const el = form.querySelector('[name="' + n + '"]'); if (el) el.value = v; };
        const digitos = q.replace(/\D/g, '');
        if (/^[\d.\-\s]+$/.test(q)) {
            if (digitos.length === 11) set('cuil', q); else set('dni', digitos);
            return;
        }
        // El buscador pide "apellido…": la primera palabra se toma como apellido.
        const partes = q.split(/\s+/);
        set('apellido', capitalizar(partes[0]));
        if (partes.length > 1) set('nombre', capitalizar(partes.slice(1).join(' ')));
    }

    function mostrarExistente(modalEl, item) {
        const box = modalEl.querySelector('[data-cliente-existente]');
        clienteExistente = item || null;
        if (!box) return;
        box.hidden = !item;
        if (item) {
            box.querySelector('[data-existente-nombre]').textContent = item.label;
            box.querySelector('[data-existente-detalle]').textContent = item.detalle || '';
        }
    }

    function abrirClienteRapido(input, texto) {
        const modalEl = document.getElementById('modalClienteRapido');
        if (!modalEl) return;
        const form = modalEl.querySelector('form');
        form.reset();
        limpiarErrores(form);
        mostrarExistente(modalEl, null);
        const persona = form.querySelector('[name="tipo"][value="persona"]');
        if (persona) persona.checked = true;
        aplicarTipoCliente(form);
        precargarCliente(form, texto);
        clienteObjetivo = input || null;
        bootstrap.Modal.getOrCreateInstance(modalEl).show();
    }

    function usarCliente(item, mensaje) {
        const modalEl = document.getElementById('modalClienteRapido');
        const form = modalEl.querySelector('form');
        if (clienteObjetivo && clienteObjetivo._netElegir) {
            clienteObjetivo._netElegir(item);
            bootstrap.Modal.getOrCreateInstance(modalEl).hide();
            toast(mensaje || ('Cliente elegido: ' + item.label + '.'));
            clienteObjetivo = null;
            return;
        }
        const sep = form.dataset.continuar.indexOf('?') === -1 ? '?' : '&';
        recargarConAviso(mensaje || ('Cliente elegido: ' + item.label + '.'),
            form.dataset.continuar + sep + 'cliente=' + encodeURIComponent(item.id));
    }

    document.addEventListener('click', function (ev) {
        const btn = ev.target.closest('[data-nuevo-cliente]');
        if (btn) {
            const input = btn.dataset.nuevoCliente ? document.querySelector(btn.dataset.nuevoCliente) : null;
            abrirClienteRapido(input, input && !input.hidden ? input.value : '');
            return;
        }
        if (ev.target.closest('[data-usar-existente]') && clienteExistente) {
            usarCliente(clienteExistente);
        }
    });
    document.addEventListener('change', function (ev) {
        if (ev.target.matches('#formClienteRapido [name="tipo"]')) {
            const form = ev.target.form;
            aplicarTipoCliente(form);
            const primero = form.querySelector('[data-solo]:not([hidden]) input');
            if (primero) primero.focus();
        }
    });
    document.addEventListener('net:guardado', function (ev) {
        if (ev.target.id === 'formClienteRapido' && ev.detail.cliente) usarCliente(ev.detail.cliente, ev.detail.mensaje);
    });
    document.addEventListener('net:rechazado', function (ev) {
        if (ev.target.id !== 'formClienteRapido') return;
        mostrarExistente(ev.target.closest('.modal'), ev.detail.existente);
    });
    document.addEventListener('shown.bs.modal', function (ev) {
        if (ev.target.id !== 'modalClienteRapido') return;
        const vacio = Array.from(ev.target.querySelectorAll('.modal-body input:not([type=radio]):not([type=checkbox]):not([disabled])'))
            .find(i => !i.value);
        if (vacio && window.matchMedia('(min-width: 576px)').matches) vacio.focus();
    });

    // ── Claves: mostrar / copiar ───────────────────────────────────
    document.addEventListener('click', function (ev) {
        const t = ev.target.closest('[data-toggle-secreto]');
        if (t) {
            const el = document.querySelector(t.dataset.toggleSecreto);
            if (!el) return;
            const visible = el.dataset.visible === 'true';
            el.textContent = visible ? '••••••••' : el.dataset.valor;
            el.dataset.visible = visible ? 'false' : 'true';
            t.textContent = visible ? 'Ver' : 'Ocultar';
            return;
        }
        const c = ev.target.closest('[data-copiar]');
        if (c) {
            const texto = c.dataset.copiar;
            (navigator.clipboard ? navigator.clipboard.writeText(texto) : Promise.reject())
                .then(() => toast('Copiado al portapapeles.'))
                .catch(() => toast('No se pudo copiar.', 'error'));
        }
    });

    document.addEventListener('change', function (ev) {
        const s = ev.target.closest('[data-autosubmit]');
        if (s && s.form) s.form.submit();
    });

    document.addEventListener('DOMContentLoaded', function () {
        mostrarPendiente();
        document.querySelectorAll('[data-autocomplete]').forEach(initAutocomplete);

        // Pestañas: recordar la activa en el hash (#tab-cuenta) para volver ahí tras recargar.
        const tabs = document.querySelectorAll('[data-net-tabs] [data-bs-toggle="tab"]');
        tabs.forEach(t => t.addEventListener('shown.bs.tab', () => {
            history.replaceState(null, '', t.dataset.bsTarget.replace('#panel-', '#tab-'));
        }));
        const hash = window.location.hash;
        if (hash.startsWith('#tab-')) {
            const t = document.querySelector('[data-bs-target="' + hash.replace('#tab-', '#panel-') + '"]');
            if (t) bootstrap.Tab.getOrCreateInstance(t).show();
        }

        // Mensajes de Django (redirect tras guardar el formulario del abonado).
        document.querySelectorAll('[data-django-mensaje]').forEach(m => toast(m.dataset.djangoMensaje, m.dataset.tipo));
    });
})();
