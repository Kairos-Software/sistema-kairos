"""
servicios.py
Reglas de negocio de Servicio técnico. Las vistas llaman acá (y los tests
también), así la lógica vive en un solo lugar.

Órdenes
───────
Recorrido normal: ingresado → diagnóstico → presupuesto → aprobado →
reparación (↔ esperando repuesto) → listo para retirar → entregado.
Cada cambio queda en el historial. Al entregar, el total de la orden pasa a la
cuenta corriente del cliente como un cargo (una sola vez por orden); los
pagos (seña al ingresar, pago al retirar o pagos sueltos) son créditos.

Stock
─────
Cada repuesto o insumo que se agrega a una orden descuenta stock y se devuelve
si se quita de la orden o si la orden se cancela. Nunca queda stock negativo.

Cuenta corriente
────────────────
saldo = cargos − pagos (sin los anulados). Positivo: el cliente debe.
"""
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from core.models import Cliente, ClienteTelefono

from .models import (CERO, Articulo, EventoOrden, FichaTecnica, ItemOrden, MovimientoCuenta,
                     MovimientoStock, OrdenServicio, PlanMantenimiento)


class ErrorTecnico(Exception):
    """Operación no permitida por las reglas del área (se muestra al usuario)."""


def pesos(valor) -> str:
    valor = Decimal(valor or 0)
    texto = f'{abs(valor):,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')
    return f'{"-" if valor < 0 else ""}$ {texto}'


def saldo_texto(valor) -> str:
    """Saldo de cuenta corriente para mostrar: "$ 1.500,00" (debe), "A favor $ 500,00" o "Al día"."""
    valor = Decimal(valor or 0)
    if valor > 0:
        return pesos(valor)
    if valor < 0:
        return f'A favor {pesos(-valor)}'
    return 'Al día'


def decimal_de(valor, nombre='El importe', permitir_vacio=False):
    """Decimal con 2 decimales desde un texto ("1.234,50" o "1234.50")."""
    if valor in (None, '') and permitir_vacio:
        return None
    texto = str(valor if valor is not None else '').strip()
    if ',' in texto:                       # formato argentino: 1.234,50
        texto = texto.replace('.', '').replace(',', '.')
    try:
        d = Decimal(texto).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError):
        raise ErrorTecnico(f'{nombre} no es un número válido.')
    if not d.is_finite() or abs(d) >= Decimal('1000000000'):
        raise ErrorTecnico(f'{nombre} no es un número válido.')
    return d


def _usuario(u):
    return u if (u is not None and getattr(u, 'is_authenticated', False)) else None


# ══════════════════════════════════════════════════════════════════
#  FICHA / FAMILIA
# ══════════════════════════════════════════════════════════════════

def ficha_de(cliente, usuario=None):
    """La ficha del cliente en el área (se crea sola la primera vez)."""
    ficha = FichaTecnica.objects.filter(cliente=cliente).first()
    if ficha:
        return ficha
    return FichaTecnica.objects.create(cliente=cliente, creado_por=_usuario(usuario))


def saldo_cliente(cliente) -> Decimal:
    movs = MovimientoCuenta.objects.filter(cliente=cliente, anulado=False)
    cargos = movs.filter(tipo=MovimientoCuenta.TIPO_CARGO).aggregate(t=Sum('monto'))['t'] or CERO
    pagos = movs.filter(tipo=MovimientoCuenta.TIPO_PAGO).aggregate(t=Sum('monto'))['t'] or CERO
    return cargos - pagos


def buscar_clientes(q, limite=12):
    """Clientes por familia, DNI, N.º de cliente, nombre, apellido o teléfono."""
    q = (q or '').strip()
    if len(q) < 2:
        return Cliente.objects.none()
    limpio = q.replace('.', '').replace(' ', '')
    filtro = (Q(ficha_tecnica__familia__icontains=limpio) | Q(dni__icontains=limpio) |
              Q(codigo__icontains=q) | Q(razon_social__icontains=q) | Q(nombre_comercial__icontains=q) |
              Q(telefonos__numero__icontains=q))
    palabras = q.split()
    if len(palabras) > 1:
        todas = Q()
        for palabra in palabras:          # "perez juan": cada palabra en nombre o apellido
            todas &= Q(nombre__icontains=palabra) | Q(apellido__icontains=palabra)
        filtro |= todas
    else:
        filtro |= Q(nombre__icontains=q) | Q(apellido__icontains=q)
    return (Cliente.objects.filter(filtro).distinct()
            .select_related('ficha_tecnica').prefetch_related('telefonos')[:limite])


# ══════════════════════════════════════════════════════════════════
#  CONTACTOS: hasta 3 personales (uno del titular) y 2 laborales
# ══════════════════════════════════════════════════════════════════

def guardar_contactos(cliente, personales, laborales):
    """
    Reemplaza los teléfonos del cliente.
    personales: [{'numero', 'tipo', 'descripcion', 'tiene_whatsapp'}] — el
                primero es el del titular; los otros dicen de quién son.
    laborales:  [{'numero', 'tipo', 'descripcion', 'tiene_whatsapp'}]
    """
    def limpiar(lista, uso, maximo):
        salida = []
        for t in lista or []:
            numero = str(t.get('numero') or '').strip()
            if not numero:
                continue
            if len(numero) > 30:
                raise ErrorTecnico(f'El número "{numero[:30]}…" es demasiado largo.')
            salida.append({
                'numero': numero,
                'tipo': t.get('tipo') if t.get('tipo') in ('movil', 'fijo') else 'movil',
                'descripcion': str(t.get('descripcion') or '').strip()[:100],
                'tiene_whatsapp': bool(t.get('tiene_whatsapp')),
                'uso': uso,
            })
        if len(salida) > maximo:
            raise ErrorTecnico(f'Se permiten hasta {maximo} números {"personales" if uso == "personal" else "laborales"}.')
        return salida

    pers = limpiar(personales, ClienteTelefono.USO_PERSONAL, ClienteTelefono.MAX_POR_USO['personal'])
    labs = limpiar(laborales, ClienteTelefono.USO_LABORAL, ClienteTelefono.MAX_POR_USO['laboral'])
    if not pers:
        raise ErrorTecnico('Cargá al menos el número personal del titular.')
    for t in pers[1:]:
        if not t['descripcion']:
            raise ErrorTecnico(f'Indicá a quién pertenece el número {t["numero"]}.')
    if not pers[0]['descripcion']:
        pers[0]['descripcion'] = 'Titular'

    with transaction.atomic():
        cliente.telefonos.all().delete()
        for i, t in enumerate(pers):
            ClienteTelefono.objects.create(cliente=cliente, es_titular=(i == 0), **t)
        for t in labs:
            ClienteTelefono.objects.create(cliente=cliente, es_titular=False, **t)
    return cliente.telefonos.all()


def contactos_de(cliente):
    tels = list(cliente.telefonos.all())
    personales = [t for t in tels if t.uso == ClienteTelefono.USO_PERSONAL]
    personales.sort(key=lambda t: (not t.es_titular, t.pk))
    laborales = [t for t in tels if t.uso == ClienteTelefono.USO_LABORAL]
    return personales, laborales


def telefono_titular(cliente):
    personales, _ = contactos_de(cliente)
    return personales[0] if personales else None


# ══════════════════════════════════════════════════════════════════
#  STOCK
# ══════════════════════════════════════════════════════════════════

def mover_stock(articulo, delta, tipo, usuario=None, motivo='', orden=None, costo=None, venta=None):
    """Suma (o resta) stock con bloqueo de fila. Nunca deja stock negativo."""
    delta = Decimal(delta)
    with transaction.atomic():
        art = Articulo.objects.select_for_update().get(pk=articulo.pk)
        nuevo = art.stock + delta
        if nuevo < 0:
            raise ErrorTecnico(f'Stock insuficiente de "{art.nombre}": hay {art.stock.normalize():f}.')
        art.stock = nuevo
        campos = ['stock']
        if tipo == 'compra' and costo is not None and costo > 0:
            art.costo = costo
            campos.append('costo')
        art.save(update_fields=campos)
        mov = MovimientoStock.objects.create(
            articulo=art, tipo=tipo, cantidad=delta, stock_resultante=nuevo, costo_unitario=costo,
            motivo=(motivo or '')[:200], orden=orden, venta=venta, usuario=_usuario(usuario))
    articulo.stock = nuevo
    return mov


def ajustar_stock(articulo, stock_real, usuario=None, motivo=''):
    stock_real = decimal_de(stock_real, 'El stock contado')
    if stock_real < 0:
        raise ErrorTecnico('El stock no puede ser negativo.')
    delta = stock_real - Articulo.objects.get(pk=articulo.pk).stock
    if delta == 0:
        raise ErrorTecnico('El stock contado es igual al del sistema.')
    return mover_stock(articulo, delta, 'ajuste', usuario, motivo or 'Ajuste de inventario')


# ══════════════════════════════════════════════════════════════════
#  ÓRDENES
# ══════════════════════════════════════════════════════════════════

def registrar_evento(orden, tipo, texto='', usuario=None, visible=False, anterior='', nuevo=''):
    return EventoOrden.objects.create(orden=orden, tipo=tipo, texto=(texto or '')[:2000],
                                      visible_cliente=visible, usuario=_usuario(usuario),
                                      estado_anterior=anterior, estado_nuevo=nuevo)


def crear_orden(cliente, equipo, usuario=None, sena=None, medio_sena='efectivo', **datos):
    """Ingreso de un equipo al taller. `sena` (opcional) se registra como pago."""
    if equipo.cliente_id != cliente.pk:
        raise ErrorTecnico('El equipo elegido no es de ese cliente.')
    if not equipo.activo:
        raise ErrorTecnico('El equipo está dado de baja.')
    with transaction.atomic():
        ficha_de(cliente, usuario)
        orden = OrdenServicio.objects.create(cliente=cliente, equipo=equipo,
                                             recibido_por=_usuario(usuario), **datos)
        registrar_evento(orden, 'estado', 'Ingresó al taller.' if not orden.remoto else 'Atención remota abierta.',
                         usuario, visible=True, nuevo=orden.estado)
        if orden.contador_ingreso and equipo.es_impresora:
            equipo.contador_paginas = orden.contador_ingreso
            equipo.save(update_fields=['contador_paginas', 'fecha_modificacion'])
        if sena:
            registrar_pago(cliente, sena, medio_sena, usuario, orden=orden,
                           concepto=f'Seña orden {orden.numero}')
    return orden


def _devolver_stock(orden, usuario):
    for item in orden.items.filter(articulo__isnull=False, stock_devuelto=False):
        mover_stock(item.articulo, item.cantidad, 'devolucion', usuario,
                    f'Orden {orden.numero} cancelada', orden=orden)
        item.stock_devuelto = True
        item.save(update_fields=['stock_devuelto'])


def cambiar_estado(orden, nuevo, usuario=None, nota='', visible=True, resultado='', medio_aprobacion='',
                   entregado_a='', pago=None, medio_pago='efectivo'):
    """Pasa la orden a otro estado validando el recorrido y lo que cada paso necesita.
    Siempre parte del estado guardado (con la fila bloqueada): dos cambios a la
    vez se hacen uno después del otro y el segundo se valida contra el primero."""
    if nuevo not in dict(OrdenServicio.ESTADOS):
        raise ErrorTecnico('Estado inválido.')
    ahora = timezone.now()
    nota = (nota or '').strip()

    with transaction.atomic():
        orden = OrdenServicio.objects.select_for_update().get(pk=orden.pk)
        anterior = orden.estado
        if nuevo not in OrdenServicio.TRANSICIONES.get(anterior, []):
            raise ErrorTecnico(f'No se puede pasar de "{orden.get_estado_display()}" a '
                               f'"{dict(OrdenServicio.ESTADOS)[nuevo]}".')

        if nuevo == 'presupuestado':
            if orden.total <= 0:
                raise ErrorTecnico('Para enviar el presupuesto cargá primero la mano de obra o los repuestos.')
            if not orden.diagnostico.strip():
                raise ErrorTecnico('Para enviar el presupuesto completá el diagnóstico.')
            orden.fecha_presupuesto = ahora
            orden.fecha_aprobacion = None
            orden.medio_aprobacion = ''
        elif nuevo == 'aprobado':
            if medio_aprobacion not in dict(OrdenServicio.MEDIOS_APROBACION):
                raise ErrorTecnico('Indicá cómo aprobó el cliente el presupuesto.')
            orden.fecha_aprobacion = ahora
            orden.medio_aprobacion = medio_aprobacion
        elif nuevo == 'listo':
            if anterior == 'rechazado':
                resultado = 'rechazado'
            resultado = resultado or 'reparado'
            if resultado not in dict(OrdenServicio.RESULTADOS):
                raise ErrorTecnico('Resultado inválido.')
            if resultado == 'reparado' and not orden.trabajo_realizado.strip():
                raise ErrorTecnico('Completá el trabajo realizado antes de marcarla lista.')
            orden.resultado = resultado
            orden.fecha_listo = ahora
        elif nuevo == 'reparacion' and anterior == 'listo':
            if not nota:
                raise ErrorTecnico('Indicá por qué se reabre la orden.')
            orden.resultado = ''
            orden.fecha_listo = None
        elif nuevo == 'entregado':
            entregado_a = (entregado_a or '').strip()
            if not entregado_a:
                raise ErrorTecnico('Indicá quién retira el equipo.')
            orden.entregado_a = entregado_a[:150]
            orden.entregado_por = _usuario(usuario)
            orden.fecha_entrega = ahora
        elif nuevo == 'cancelado':
            if not nota:
                raise ErrorTecnico('Indicá el motivo de la cancelación.')
            _devolver_stock(orden, usuario)

        orden.estado = nuevo
        orden.save()

        texto = dict(OrdenServicio.ESTADOS)[nuevo]
        if nuevo == 'listo':
            texto += f' — {orden.get_resultado_display()}'
        if nuevo == 'aprobado':
            texto += f' ({orden.get_medio_aprobacion_display().lower()})'
        if nuevo == 'entregado':
            texto += f' a {orden.entregado_a}'
        registrar_evento(orden, 'estado', texto + (f'. {nota}' if nota else '.'), usuario,
                         visible=visible, anterior=anterior, nuevo=nuevo)

        if nuevo == 'entregado':
            _facturar(orden, usuario)
            if pago:
                registrar_pago(orden.cliente, pago, medio_pago, usuario, orden=orden,
                               concepto=f'Pago orden {orden.numero}')
            plan = orden.plan_mantenimiento
            if plan:
                hoy = timezone.localdate()
                plan.ultima_fecha = hoy
                plan.proxima_fecha = hoy + timedelta(days=plan.frecuencia_dias)
                plan.save(update_fields=['ultima_fecha', 'proxima_fecha'])
    return orden


def _facturar(orden, usuario):
    """El total de la orden pasa a la cuenta corriente (un solo cargo vigente)."""
    total = orden.total
    if total <= 0 or orden.movimientos.filter(tipo=MovimientoCuenta.TIPO_CARGO, anulado=False).exists():
        return None
    return MovimientoCuenta.objects.create(
        cliente=orden.cliente, tipo=MovimientoCuenta.TIPO_CARGO, monto=total, orden=orden,
        concepto=f'Orden {orden.numero} — {orden.get_tipo_servicio_display()} {orden.equipo}'[:200],
        registrado_por=_usuario(usuario))


def agregar_item(orden, tipo, descripcion='', cantidad=1, precio_unitario=None, articulo=None, usuario=None):
    if not orden.editable:
        raise ErrorTecnico('La orden ya está cerrada: no se pueden cambiar los ítems.')
    if tipo not in dict(ItemOrden.TIPOS):
        raise ErrorTecnico('Tipo de ítem inválido.')
    cantidad = decimal_de(cantidad, 'La cantidad')
    if cantidad <= 0:
        raise ErrorTecnico('La cantidad tiene que ser mayor a cero.')
    if articulo is not None:
        if not articulo.activo:
            raise ErrorTecnico('Ese artículo está dado de baja.')
        tipo = articulo.tipo
        descripcion = descripcion or articulo.nombre
        if precio_unitario in (None, ''):
            precio_unitario = articulo.precio_venta
    elif tipo in ('repuesto', 'insumo') and not descripcion:
        raise ErrorTecnico('Elegí el repuesto del stock o escribí una descripción.')
    descripcion = (descripcion or '').strip()
    if not descripcion:
        raise ErrorTecnico('Escribí la descripción del ítem.')
    precio = decimal_de(precio_unitario, 'El precio')
    if precio < 0:
        raise ErrorTecnico('El precio no puede ser negativo.')

    with transaction.atomic():
        item = ItemOrden.objects.create(orden=orden, tipo=tipo, articulo=articulo, descripcion=descripcion[:200],
                                        cantidad=cantidad, precio_unitario=precio,
                                        costo_unitario=articulo.costo if articulo else CERO,
                                        usuario=_usuario(usuario))
        if articulo is not None:
            mover_stock(articulo, -cantidad, 'uso_orden', usuario, f'Orden {orden.numero}', orden=orden)
        registrar_evento(orden, 'item', f'Se agregó: {descripcion} × {cantidad.normalize():f} ({pesos(item.subtotal)}).',
                         usuario)
    return item


def quitar_item(item, usuario=None):
    orden = item.orden
    if not orden.editable:
        raise ErrorTecnico('La orden ya está cerrada: no se pueden cambiar los ítems.')
    with transaction.atomic():
        if item.articulo_id and not item.stock_devuelto:
            mover_stock(item.articulo, item.cantidad, 'devolucion', usuario,
                        f'Quitado de la orden {orden.numero}', orden=orden)
        registrar_evento(orden, 'item', f'Se quitó: {item.descripcion} ({pesos(item.subtotal)}).', usuario)
        item.delete()


# ══════════════════════════════════════════════════════════════════
#  CUENTA CORRIENTE
# ══════════════════════════════════════════════════════════════════

def registrar_pago(cliente, monto, medio, usuario=None, orden=None, concepto='', referencia='', fecha=None):
    monto = decimal_de(monto, 'El monto')
    if monto <= 0:
        raise ErrorTecnico('El monto tiene que ser mayor a cero.')
    if medio not in dict(MovimientoCuenta.MEDIOS):
        raise ErrorTecnico('Elegí el medio de pago.')
    if orden is not None and orden.cliente_id != cliente.pk:
        raise ErrorTecnico('La orden no es de ese cliente.')
    if fecha and fecha > timezone.localdate():
        raise ErrorTecnico('La fecha no puede ser futura.')
    with transaction.atomic():
        ficha_de(cliente, usuario)
        mov = MovimientoCuenta.objects.create(
            cliente=cliente, tipo=MovimientoCuenta.TIPO_PAGO, monto=monto, medio=medio, orden=orden,
            concepto=(concepto or (f'Pago orden {orden.numero}' if orden else 'Pago a cuenta'))[:200],
            referencia=(referencia or '')[:100], fecha=fecha or timezone.localdate(),
            registrado_por=_usuario(usuario))
        if orden is not None:
            registrar_evento(orden, 'pago', f'Pago {pesos(monto)} ({mov.get_medio_display().lower()}).', usuario)
    return mov


def registrar_cargo(cliente, concepto, monto=None, usuario=None, articulo=None, cantidad=None, fecha=None):
    """Cargo manual o venta de un insumo/repuesto (descuenta stock)."""
    concepto = (concepto or '').strip()
    if articulo is not None:
        cantidad = decimal_de(cantidad or 1, 'La cantidad')
        if cantidad <= 0:
            raise ErrorTecnico('La cantidad tiene que ser mayor a cero.')
        if monto in (None, ''):
            monto = (articulo.precio_venta * cantidad).quantize(Decimal('0.01'))
        concepto = concepto or f'Venta: {articulo.nombre} × {cantidad.normalize():f}'
    if not concepto:
        raise ErrorTecnico('Escribí el concepto del cargo.')
    monto = decimal_de(monto, 'El monto')
    if monto <= 0:
        raise ErrorTecnico('El monto tiene que ser mayor a cero.')
    if fecha and fecha > timezone.localdate():
        raise ErrorTecnico('La fecha no puede ser futura.')
    with transaction.atomic():
        ficha_de(cliente, usuario)
        mov = MovimientoCuenta.objects.create(cliente=cliente, tipo=MovimientoCuenta.TIPO_CARGO, monto=monto,
                                              concepto=concepto[:200], fecha=fecha or timezone.localdate(),
                                              registrado_por=_usuario(usuario))
        if articulo is not None:
            mover_stock(articulo, -cantidad, 'venta', usuario, concepto, venta=mov)
    return mov


def anular_movimiento(mov, usuario=None, motivo=''):
    motivo = (motivo or '').strip()
    if mov.anulado:
        raise ErrorTecnico('El movimiento ya está anulado.')
    if not motivo:
        raise ErrorTecnico('Indicá el motivo de la anulación.')
    with transaction.atomic():
        mov.anulado = True
        mov.motivo_anulacion = motivo[:200]
        mov.anulado_por = _usuario(usuario)
        mov.save(update_fields=['anulado', 'motivo_anulacion', 'anulado_por'])
        # Si era una venta, el artículo vuelve al stock.
        for ms in mov.movimientos_stock.filter(cantidad__lt=0):
            mover_stock(ms.articulo, -ms.cantidad, 'devolucion', usuario, f'Anulación: {mov.concepto}'[:200])
        if mov.orden_id:
            registrar_evento(mov.orden, 'pago' if mov.tipo == 'pago' else 'sistema',
                             f'Se anuló {mov.get_tipo_display().lower()} de {pesos(mov.monto)}: {motivo}', usuario)
    return mov


# ══════════════════════════════════════════════════════════════════
#  MANTENIMIENTO
# ══════════════════════════════════════════════════════════════════

def generar_orden_mantenimiento(plan, usuario=None):
    if not plan.activo:
        raise ErrorTecnico('El plan está desactivado.')
    abierta = plan.orden_abierta
    if abierta:
        raise ErrorTecnico(f'Ya hay una orden abierta para este mantenimiento ({abierta.numero}).')
    equipo = plan.equipo
    with transaction.atomic():
        orden = crear_orden(
            equipo.cliente, equipo, usuario,
            tipo_servicio='mantenimiento', remoto=plan.remoto, plan_mantenimiento=plan,
            falla_reportada=f'{plan.nombre}.' + (f'\nTareas: {plan.tareas}' if plan.tareas else ''),
            fecha_prometida=max(plan.proxima_fecha, timezone.localdate()), garantia_dias=0,
        )
        if plan.precio:
            agregar_item(orden, 'servicio', plan.nombre, 1, plan.precio, usuario=usuario)
    return orden


# ══════════════════════════════════════════════════════════════════
#  CONSULTA PÚBLICA (portal de clientes)
# ══════════════════════════════════════════════════════════════════

def resumen_publico(cliente):
    """
    Lo que ve el cliente en "Consultá tu cuenta": equipos en el taller y los
    entregados en los últimos 30 días, saldo y último pago. Nunca claves,
    notas internas ni costos.
    """
    desde = timezone.now() - timedelta(days=30)
    ordenes = (OrdenServicio.objects.filter(cliente=cliente)
               .filter(Q(estado__in=OrdenServicio.ESTADOS_EN_TALLER) |
                       Q(estado='entregado', fecha_entrega__gte=desde))
               .select_related('equipo').order_by('-fecha_ingreso')[:10])
    equipos = []
    for o in ordenes:
        presupuesto = o.total if o.estado in ('presupuestado', 'aprobado', 'reparacion', 'espera_repuesto',
                                              'listo', 'entregado') else CERO
        equipos.append({
            'numero': o.numero,
            'equipo': str(o.equipo),
            'falla': o.falla_reportada[:140],
            'ingreso': timezone.localtime(o.fecha_ingreso).date(),
            'estado': o.estado,
            'estado_display': o.get_estado_display(),
            'presupuesto': pesos(presupuesto) if presupuesto > 0 else '',
            'saldo': pesos(o.saldo) if o.saldo > 0 and o.estado in ('listo', 'entregado') else '',
            'listo_para_retirar': o.estado == 'listo',
            'observaciones': o.observaciones_cliente,
            'fecha_prometida': o.fecha_prometida,
            'garantia_hasta': o.garantia_hasta,
        })
    ficha = FichaTecnica.objects.filter(cliente=cliente).first()
    if not equipos and not ficha:
        return None
    saldo = saldo_cliente(cliente)
    ultimo = (MovimientoCuenta.objects.filter(cliente=cliente, tipo=MovimientoCuenta.TIPO_PAGO, anulado=False)
              .order_by('-fecha', '-id').first())
    return {
        'clave': 'asistencia',
        'nombre': 'Servicio técnico',
        'familia': ficha.familia if ficha else '',
        'equipos': equipos,
        'en_taller': sum(1 for e in equipos if e['estado'] != 'entregado'),
        'saldo': saldo,
        'saldo_display': pesos(saldo),
        'ultimo_pago': ({'fecha': ultimo.fecha, 'monto': pesos(ultimo.monto), 'monto_num': ultimo.monto,
                         'medio': ultimo.get_medio_display()} if ultimo else None),
    }
