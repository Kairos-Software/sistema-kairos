(() => {
  'use strict';
  const $ = (s, root = document) => root.querySelector(s);
  const all = (s, root = document) => [...root.querySelectorAll(s)];
  const json = id => JSON.parse(document.getElementById(id)?.textContent || 'null');
  const el = (tag, text, cls = '') => {
    const node = document.createElement(tag);
    node.className = cls;
    node.textContent = text;
    return node;
  };
  const pesos = n => (n < 0 ? '-' : '') + '$ ' + Math.abs(n).toLocaleString('es-AR', {
    minimumFractionDigits: 2, maximumFractionDigits: 2
  });
  async function request(url, options = {}) {
    const response = await fetch(url, {mode: 'same-origin', ...options});
    if (!response.headers.get('content-type')?.includes('application/json')) {
      throw new Error('No se pudo procesar la respuesta. Revisá tu sesión y volvé a intentar.');
    }
    return response.json();
  }
  const get = url => request(url);
  const post = (url, data) => request(url, {
    method: 'POST',
    headers: {'Content-Type': 'application/json',
      'X-CSRFToken': document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/)?.[1] || $('[name=csrfmiddlewaretoken]')?.value || ''},
    body: JSON.stringify(data)
  });
  function toast(texto, tipo = 'success') {
    const node = el('div', texto, 'st-box ' + (tipo.includes('error') ? 'bad' : tipo.includes('warning') ? 'wait' : 'good'));
    node.setAttribute('role', tipo.includes('error') ? 'alert' : 'status');
    $('.st-toasts').append(node);
    setTimeout(() => node.remove(), 5500);
  }
  function confirmar(texto) {
    return new Promise(resolve => {
      const root = $('#stConfirm'), modal = bootstrap.Modal.getOrCreateInstance(root);
      $('[data-question]', root).textContent = texto;
      const prev = document.activeElement;
      let accepted = false;
      $('[data-ok]', root).onclick = () => { accepted = true; modal.hide(); };
      root.addEventListener('hidden.bs.modal', () => { prev?.focus(); resolve(accepted); }, {once: true});
      modal.show();
    });
  }
  function errores(form, data = {}) {
    const alertBox = $('[role=alert]', form);
    alertBox.textContent = data.error || '';
    all('.st-error', form).forEach(n => n.remove());
    all('[aria-invalid]', form).forEach(n => n.removeAttribute('aria-invalid'));
    for (const [name, messages] of Object.entries(data.errors || {})) {
      const device = name.startsWith('equipo_');
      const input = all('[name]', device ? $('#newDevice', form) || form : form)
        .find(n => n.name === (device ? name.slice(7) : name));
      const message = [messages].flat().join(' ');
      if (!input) { alertBox.append(' ' + message); continue; }
      input.setAttribute('aria-invalid', 'true');
      const details = input.closest('details');
      if (details) details.open = true;
      input.after(el('small', message, 'st-error bad'));
    }
    if (data.error || data.errors) ($('[aria-invalid]', form) || alertBox).focus();
  }
  function buscador(input, url, render, alElegir) {
    const list = el('div', '', 'st-results');
    list.id = 'options-' + all('.st-results').length;
    list.setAttribute('role', 'listbox');
    list.setAttribute('aria-label', 'Resultados');
    input.closest('label').after(list);
    input.setAttribute('role', 'combobox');
    input.setAttribute('aria-autocomplete', 'list');
    input.setAttribute('aria-controls', list.id);
    let timer, version = 0, active = -1;
    function close() {
      clearTimeout(timer);
      version++;
      active = -1;
      list.hidden = true;
      list.replaceChildren();
      input.setAttribute('aria-expanded', 'false');
      input.removeAttribute('aria-activedescendant');
    }
    close();
    input.addEventListener('input', () => {
      close();
      const q = input.value.trim(), current = version;
      if (q.length < (input.dataset.client ? 2 : 1)) return;
      timer = setTimeout(async () => {
        try {
          const target = new URL(url, location.href);
          target.searchParams.set('q', q);
          const data = await get(target);
          if (version !== current) return;
          if (!data.success) throw new Error(data.error);
          data.resultados.forEach((item, i) => {
            const option = el('div', '');
            option.append(render(item));
            option.id = list.id + '-' + i;
            option.setAttribute('role', 'option');
            option.setAttribute('aria-selected', 'false');
            option.onmousedown = ev => ev.preventDefault();
            option.onclick = () => { close(); alElegir(item); };
            list.append(option);
          });
          if (!list.children.length) list.append(el('small', 'Sin resultados'));
          list.hidden = false;
          input.setAttribute('aria-expanded', 'true');
        } catch (e) { if (version === current) toast(e.message, 'error'); }
      }, 250);
    });
    input.addEventListener('blur', () => setTimeout(() => {
      if (document.activeElement !== input) close();
    }, 160));
    input.addEventListener('keydown', e => {
      if (e.key === 'Escape') { if (!list.hidden) e.stopPropagation(); close(); return; }
      if (e.key === 'Enter') {
        e.preventDefault();
        list.children[active]?.click();
        return;
      }
      const options = all('[role=option]', list);
      if (!options.length || !['ArrowDown', 'ArrowUp'].includes(e.key)) return;
      e.preventDefault();
      active = e.key === 'ArrowDown' ? (active + 1) % options.length : active <= 0 ? options.length - 1 : active - 1;
      options.forEach((o, i) => o.setAttribute('aria-selected', String(i === active)));
      input.setAttribute('aria-activedescendant', options[active].id);
      options[active].scrollIntoView({block: 'nearest'});
    });
  }
  window.ST = {post, get, toast, confirmar, errores, pesos, buscador};
  all('[data-django-mensaje]').forEach(n => toast(n.dataset.djangoMensaje, n.dataset.tipo));
  try {
    const aviso = sessionStorage.getItem('stAviso');
    if (aviso) { sessionStorage.removeItem('stAviso'); toast(aviso, /no |no respondió/.test(aviso) ? 'error' : 'success'); }
  } catch (e) { /* sin almacenamiento */ }
  all('[data-filters] input[type=radio]').forEach(n => n.onchange = () => n.form.requestSubmit());
  const counts = json('counts');
  all('[data-count]').forEach(n => n.textContent = counts[n.dataset.count] || 0);
  if ($('#openOrders')) $('#openOrders').textContent = all('[data-open]').reduce((sum, n) => sum + Number(n.dataset.open), 0);
  all('#cuenta .kpag a').forEach(a => a.hash = 'cuenta');

  function show(node, visible) {
    node.hidden = !visible;
    if (node.tagName === 'FIELDSET') node.disabled = !visible;
    else all('input,select,textarea', node).forEach(n => n.disabled = !visible);
  }
  function assign(n, value) {
    if (n.type === 'checkbox') n.checked = value === true || value === 'true';
    else n.value = value ?? '';
  }
  function fill(form, obj) {
    for (const n of form.elements) {
      if (n.name && Object.hasOwn(obj, n.name) && n.name !== 'remoto_clave') assign(n, obj[n.name]);
    }
  }
  all('[data-fill]').forEach(f => fill(f, json(f.dataset.fill)));
  for (const group of ['personales', 'laborales']) {
    const stored = json(group) || [];
    all('[data-phone=' + group + ']').forEach((row, i) => {
      if (stored[i]) all('[data-key]', row).forEach(n => assign(n, stored[i][n.dataset.key]));
      if (group === 'personales' && i) {
        const number = $('[data-key=numero]', row);
        number.oninput = () => $('[data-key=descripcion]', row).required = !!number.value.trim();
        number.oninput();
      }
    });
  }
  const newClient = $('#newClient');
  if (newClient) {
    // El alta rápida admite cero teléfonos. Si hay alguno, hace falta el titular.
    const numbers = all('[data-phone] [data-key=numero]', newClient);
    const requireHolder = () => { numbers[0].required = numbers.some(n => n.value.trim()); };
    numbers.forEach(n => n.addEventListener('input', requireHolder));
    newClient.addEventListener('reset', () => queueMicrotask(requireHolder));
    requireHolder();
    const type = newClient.elements.tipo;
    type.onchange = () => {
      show($('[data-persona]'), type.value === 'persona');
      show($('[data-empresa]'), type.value === 'empresa');
    };
    type.onchange();
  }
  const margin = () => {
    const f = $('#article form');
    $('#margin').textContent = 'Margen por unidad · ' + pesos(f.elements.precio_venta.value - f.elements.costo.value);
  };
  $('#article form')?.addEventListener('input', margin);
  all('#article,#adjust,#entry,#void,#plan').forEach(root => {
    root.addEventListener('show.bs.modal', ev => {
      const f = $('form', root), source = ev.relatedTarget?.closest('[data-id]');
      const data = source?.dataset.json ? json(source.dataset.json) : {...source?.dataset};
      f.reset();
      errores(f);
      if (root.id === 'entry' || root.id === 'adjust') {
        f.elements.id.value = data.id;
        if (root.id === 'entry') f.elements.costo.value = data.costo;
        $('[data-product]', root).textContent = data.nombre + ' · Stock actual ' + data.stock;
      } else fill(f, data);
      if (root.id === 'article') {
        show($('[data-initial-stock]', root), !data.id);
        margin();
      }
      if (root.id === 'plan') {
        const select = f.elements.equipo_id;
        all('[data-inactive]', select).forEach(option => option.remove());
        select.disabled = !!data.id;
        if (data.id && !select.value) {
          const option = new Option('Equipo dado de baja', data.equipo_id, false, true);
          option.dataset.inactive = '1';
          select.add(option);
        }
      }
    });
  });
  all('[data-toggle-secret]').forEach(b => b.onclick = () => {
    const input = $('input', b.parentElement);
    input.type = input.type === 'text' ? 'password' : 'text';
    b.textContent = input.type === 'text' ? 'Ocultar' : 'Mostrar';
  });
  all('[data-secret]').forEach(b => {
    const text = b.textContent, secret = $('#secret'), mask = secret.textContent;
    b.onclick = async () => {
      b.disabled = true;
      try {
        const reveal = b.textContent === text;
        if (reveal) {
          const data = await get(b.dataset.secret);
          if (!data.success) throw new Error(data.error);
          secret.textContent = data.clave ?? data.remoto_clave;
        } else secret.textContent = mask;
        b.textContent = reveal ? 'Ocultar' : text;
        const copy = $('[data-copy=secret]');
        if (copy) copy.hidden = !reveal;
      } catch (e) { toast(e.message, 'error'); }
      finally { b.disabled = false; }
    };
  });
  all('[data-copy]').forEach(b => b.onclick = async () => {
    try { await navigator.clipboard.writeText(document.getElementById(b.dataset.copy).textContent); toast('Copiado'); }
    catch { toast('No se pudo copiar. Seleccioná el texto y copialo manualmente.', 'error'); }
  });

  const receive = $('#receive'), device = $('[data-device]');
  let client;
  function selectedDevice() {
    return client?.equipos.find(e => String(e.id) === receive.elements.equipo_id?.value);
  }
  function updateDevice() {
    const chosen = receive && selectedDevice();
    const type = $('[name=tipo]', device).value;
    const printer = ['impresora', 'multifuncion'].includes(type);
    show($('[data-mobile]', device), ['celular', 'tablet', 'smartwatch'].includes(type));
    show($('[data-printer]', device), printer);
    if (!receive) return;
    show($('#newDevice'), !chosen && !receive.elements.orden_origen);
    show($('[data-counter]'), chosen ? chosen.es_impresora : printer);
    show($('[data-remote]'), chosen ? chosen.remoto : all('[data-remote-id]', device).some(n => n.value.trim()));
    const f = receive.elements;
    const summary = $('#summary');
    summary.replaceChildren();
    const lines = [client?.nombre || 'Elegí un cliente', client?.familia,
      chosen?.texto || [$('[name=tipo]', device).selectedOptions[0]?.text, f.marca.value, f.modelo.value].join(' '),
      f.tipo_servicio.selectedOptions[0]?.text, f.prioridad.selectedOptions[0]?.text,
      f.tecnico.selectedOptions[0]?.text, f.fecha_prometida.value.split('-').reverse().join('/'),
      f.sena?.value && 'Seña ' + pesos(f.sena.value)];
    lines.filter(Boolean).forEach(t => summary.append(el('div', t, 'st-line')));
  }
  if (device) {
    if (receive?.elements.orden_origen) receive.elements.tipo_servicio.value = 'garantia';
    (receive || device).addEventListener('input', updateDevice);
    (receive || device).addEventListener('change', updateDevice);
    updateDevice();
  }
  function clientLabel(c) {
    const block = el('div', c.nombre + ' ');
    if (c.familia) block.append(el('b', c.familia, 'st-chip'));
    block.append(el('small', ['DNI ' + (c.dni || '—'), 'N.º ' + c.codigo,
      c.telefonos.find(t => t.titular && t.uso === 'personal')?.numero].filter(Boolean).join(' · ')));
    return block;
  }
  function selectClient(c, initial = '') {
    client = c;
    const input = $('[data-client]');
    if (input) input.value = c.nombre;
    if (!receive) {
      $('#existing').replaceChildren(clientLabel(c));
      $('#enroll').hidden = c.tiene_ficha;
      $('#enroll').elements.cliente_id.value = c.id;
      if (c.tiene_ficha) {
        const a = el('a', 'Abrir ficha', 'st-btn');
        a.href = c.url;
        $('#existing').append(a);
      }
      return;
    }
    receive.elements.cliente_id.value = c.id;
    const card = $('#selectedClient');
    card.replaceChildren(clientLabel(c));
    for (const t of c.telefonos) {
      const main = t.titular && t.uso === 'personal';
      card.append(el('div', (main ? 'Titular' : t.descripcion || t.uso) + ' · ' + t.numero, main ? 'st-chip good' : ''));
    }
    const list = $('#deviceList');
    list.replaceChildren();
    const warranty = !!receive.elements.orden_origen;
    for (const e of [...c.equipos, {id: '', texto: 'Equipo nuevo'}]) {
      if (warranty && String(e.id) !== initial) continue;
      const label = el('label', '', 'st-choice big');
      const radio = el('input', '');
      radio.type = 'radio';
      radio.name = 'equipo_id';
      radio.value = e.id;
      radio.checked = String(e.id) === initial;
      label.append(radio, [e.texto, e.identificacion, e.remoto && 'KairosRemote'].filter(Boolean).join(' · '));
      list.append(label);
    }
    if (!list.children.length) list.append(el('p', 'El equipo de la garantía no está activo.', 'bad'));
    updateDevice();
  }
  if (json('clientData')) selectClient(json('clientData'), receive.dataset.initial);
  all('[data-client]').forEach(input => {
    buscador(input, input.dataset.client, clientLabel, selectClient);
    input.addEventListener('input', () => {
      if (receive) {
        client = null;
        receive.elements.cliente_id.value = '';
        $('#selectedClient').replaceChildren();
        $('#deviceList').replaceChildren();
        updateDevice();
      } else { $('#existing').replaceChildren(); $('#enroll').hidden = true; }
    });
  });
  all('input[data-stock]').forEach(input => {
    const f = input.form, fields = f.elements, hint = $('small', input.closest('.st-lookup'));
    function clear() {
      fields.articulo_id.value = '';
      hint.textContent = '';
    }
    input.addEventListener('input', clear);
    buscador(input, input.dataset.stock, a => [a.nombre, a.codigo, 'Stock ' + a.stock, a.precio_display].filter(Boolean).join(' · '), a => {
      input.value = a.nombre;
      fields.articulo_id.value = a.id;
      hint.textContent = 'Disponible ' + a.stock + ' · ' + a.precio_display;
      if (fields.descripcion) {
        fields.tipo.value = a.tipo;
        fields.descripcion.value = a.nombre;
        fields.precio_unitario.value = a.precio_venta;
      }
    });
    if (f.id === 'item') {
      fields.tipo.onchange = () => {
        clear();
        input.value = '';
        show($('[data-material]'), ['repuesto','insumo'].includes(fields.tipo.value));
      };
      fields.tipo.onchange();
    }
  });
  const state = $('#state form');
  if (state) {
    state.onchange = () => {
      const dest = state.elements.estado.value;
      all('[data-dest]', state).forEach(n => show(n, n.dataset.dest === dest));
      const required = dest === 'cancelado' || (dest === 'reparacion' && state.dataset.current === 'listo');
      state.elements.nota.required = required;
      $('[data-note]', state).textContent = required ? 'Motivo obligatorio' : 'Nota opcional';
    };
    state.onchange();
  }

  function payload(form) {
    const data = Object.fromEntries(new FormData(form));
    if (form.closest('#plan')) data.equipo_id = form.elements.equipo_id.value;
    all('input[type=checkbox][name]:enabled', form).forEach(n => data[n.name] = n.checked);
    if (form.querySelector('[data-phone]')) {
      for (const group of ['personales', 'laborales']) {
        data[group] = all('[data-phone=' + group + ']', form).map(row =>
          Object.fromEntries(all('[data-key]', row).map(n =>
            [n.dataset.key, n.type === 'checkbox' ? n.checked : n.value.trim()]
          ))).filter(t => t.numero);
      }
    }
    if (form === receive) {
      if (!data.cliente_id) throw new Error('Elegí un cliente de la lista o creá uno nuevo.');
      if (!data.equipo_id) {
        if (data.orden_origen) throw new Error('El equipo de la garantía no está disponible.');
        data.equipo = {};
        for (const n of all('[name]', device)) {
          if (Object.hasOwn(data, n.name)) data.equipo[n.name] = data[n.name];
          delete data[n.name];
        }
        delete data.equipo_id;
      }
      data.accesorios = [...all('[data-accessory]:checked', form).map(n => n.value), data.accesorios.trim()].filter(Boolean).join(', ');
    }
    if (form.dataset.fill === 'deviceData') {
      if (data.borrar_clave) data.remoto_clave = '';
      else if (!data.remoto_clave) delete data.remoto_clave;
      delete data.borrar_clave;
    }
    return data;
  }
  all('form[data-post]').forEach(form => form.addEventListener('submit', async ev => {
    ev.preventDefault();
    if (form.dataset.busy) return;
    const button = ev.submitter || [...form.elements].find(n => n.hasAttribute('data-loading'));
    form.dataset.busy = '1';
    button.disabled = true;
    errores(form);
    let leaving = false;
    try {
      const values = payload(form);
      if (form.dataset.confirm && !await confirmar(form.dataset.confirm)) return;
      const data = await post(form.dataset.post, values);
      if (!data.success) { errores(form, data); return; }
      if (form === receive) {
        $('#intake').hidden = true;
        const success = $('#success');
        $('h2', success).textContent = 'Orden ' + data.numero + ' creada';
        const links = all('a', success);
        links[0].href = data.url_imprimir;
        links[1].href = data.url;
        success.hidden = false;
        success.focus();
      } else if (form === newClient && receive) {
        selectClient(data.cliente);
        bootstrap.Modal.getInstance($('#family')).hide();
        toast('Se creó la familia ' + data.familia);
        form.reset();
        form.elements.tipo.onchange();
        all('[data-phone] [data-key=numero]', form).forEach(n => n.oninput?.());
      } else {
        leaving = true;
        if (data.mensaje) { try { sessionStorage.setItem('stAviso', data.mensaje); } catch (e) { /* sin almacenamiento */ } }
        if (data.url) location.assign(data.url);
        else location.reload();
      }
    } catch (e) { errores(form, {error: e.message}); }
    finally {
      if (!leaving) { delete form.dataset.busy; button.disabled = false; }
    }
  }));
})();
