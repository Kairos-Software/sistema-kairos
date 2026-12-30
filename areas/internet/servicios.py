"""
servicios.py
Reglas de negocio del área Internet. Las vistas y el comando de mora llaman
acá para no repetir lógica (y para poder testearla sin HTTP).

Estado de cuenta
────────────────
saldo = cargos no anulados − pagos.  Positivo: el abonado debe. Negativo:
saldo a favor. Los pagos se imputan a los cargos más viejos primero (FIFO);
`imputar_pagos` recalcula todo desde cero, así que es idempotente y se puede
llamar después de cualquier alta/baja de cargos o pagos.

Mora
────
Un abonado está en mora si tiene un cargo impago cuyo vencimiento + días de
gracia ya pasó. `procesar_mora` suspende a los activos en mora (si tienen la
suspensión automática prendida) y reactiva a los suspendidos por mora que ya
no deben nada vencido.
"""
import calendar
from datetime import date, timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import F as models_F, Sum
from django.utils import timezone

from .models import Abonado, CambioPlan, Cargo, EventoAbonado, Pago, Plan

CERO = Decimal('0.00')

MESES = ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio',
         'agosto', 'septiembre', 'octubre', 'noviembre', 'diciembre']


def registrar_evento(abonado, tipo, descripcion, usuario=None):
    return EventoAbonado.objects.create(
        abonado=abonado, tipo=tipo, descripcion=descripcion[:300],
        usuario=usuario if (usuario and usuario.is_authenticated) else None,
    )


def primer_dia(fecha: date) -> date:
    return fecha.replace(day=1)


def nombre_periodo(periodo: date) -> str:
    return f'{MESES[periodo.month - 1]} {periodo.year}'


# ── Estado de cuenta ─────────────────────────────────────────────

def saldo(abonado) -> Decimal:
    cargos = abonado.cargos.filter(anulado=False).aggregate(t=Sum('monto'))['t'] or CERO
    pagos = abonado.pagos.aggregate(t=Sum('monto'))['t'] or CERO
    return cargos - pagos


def deuda_vencida(abonado, hoy=None) -> Decimal:
    """Lo impago de los cargos cuyo vencimiento + días de gracia ya pasó."""
    hoy = hoy or timezone.localdate()
    limite = hoy - timedelta(days=abonado.dias_gracia)
    total = CERO
    for c in abonado.cargos.filter(anulado=False, fecha_vencimiento__lt=limite):
        total += max(c.monto - c.pagado, CERO)
    return total


def imputar_pagos(abonado):
    """Reparte el total pagado entre los cargos, del más viejo al más nuevo."""
    with transaction.atomic():
        Abonado.objects.select_for_update().filter(pk=abonado.pk).first()
        disponible = abonado.pagos.aggregate(t=Sum('monto'))['t'] or CERO
        cambios = []
        for c in abonado.cargos.order_by('fecha_vencimiento', 'id'):
            if c.anulado:
                nuevo = CERO
            else:
                nuevo = min(c.monto, disponible)
                disponible -= nuevo
            if c.pagado != nuevo:
                c.pagado = nuevo
                cambios.append(c)
        if cambios:
            Cargo.objects.bulk_update(cambios, ['pagado'])


def registrar_pago(abonado, monto, medio, usuario, fecha=None, referencia=''):
    with transaction.atomic():
        pago = Pago.objects.create(
            abonado=abonado, monto=monto, medio=medio, referencia=referencia,
            fecha=fecha or timezone.localdate(), registrado_por=usuario,
        )
        imputar_pagos(abonado)
        registrar_evento(abonado, 'pago', f'Pago de ${monto} ({pago.get_medio_display()}).', usuario)
        # Si estaba suspendido por mora y ya no debe nada vencido, se reactiva solo.
        abonado.refresh_from_db()
        if (abonado.estado == Abonado.ESTADO_SUSPENDIDO and abonado.suspendido_por_mora
                and deuda_vencida(abonado) <= 0):
            cambiar_estado(abonado, Abonado.ESTADO_ACTIVO, usuario, 'Pago registrado: se regularizó la deuda.')
    return pago


def vencimiento_para(periodo: date, dia: int) -> date:
    ultimo = calendar.monthrange(periodo.year, periodo.month)[1]
    return periodo.replace(day=min(dia, ultimo))


def generar_abonos(periodo: date, usuario=None):
    """
    Crea el cargo del abono mensual del período para cada abonado activo o
    suspendido que ya tenía el servicio iniciado. Si ya existe, lo saltea
    (también lo impide la restricción única de la base).
    Devuelve (creados, omitidos).
    """
    periodo = primer_dia(periodo)
    fin_mes = vencimiento_para(periodo, 31)
    creados = omitidos = 0
    abonados = (Abonado.objects
                .filter(estado__in=Abonado.ESTADOS_FACTURABLES)
                .select_related('plan'))
    for ab in abonados:
        inicio = ab.fecha_inicio_servicio or ab.fecha_instalacion or ab.fecha_alta
        if inicio and inicio > fin_mes:
            omitidos += 1
            continue
        with transaction.atomic():
            existe = ab.cargos.filter(tipo='abono', periodo=periodo, anulado=False).exists()
            monto = ab.precio_mensual
            if existe or monto <= 0:
                omitidos += 1
                continue
            Cargo.objects.create(
                abonado=ab, tipo='abono', periodo=periodo,
                concepto=f'Abono {ab.plan.nombre} — {nombre_periodo(periodo)}',
                monto=monto, fecha_emision=timezone.localdate(),
                fecha_vencimiento=vencimiento_para(periodo, ab.dia_vencimiento),
                creado_por=usuario if (usuario and usuario.is_authenticated) else None,
            )
            imputar_pagos(ab)   # si tenía saldo a favor, se aplica al abono nuevo
            creados += 1
    return creados, omitidos


# ── Estados del servicio ─────────────────────────────────────────

TRANSICIONES = {
    Abonado.ESTADO_PENDIENTE:  {Abonado.ESTADO_ACTIVO, Abonado.ESTADO_BAJA},
    Abonado.ESTADO_ACTIVO:     {Abonado.ESTADO_SUSPENDIDO, Abonado.ESTADO_BAJA},
    Abonado.ESTADO_SUSPENDIDO: {Abonado.ESTADO_ACTIVO, Abonado.ESTADO_BAJA},
    Abonado.ESTADO_BAJA:       {Abonado.ESTADO_ACTIVO},
}

EVENTO_POR_ESTADO = {
    Abonado.ESTADO_ACTIVO:     'reactivacion',
    Abonado.ESTADO_SUSPENDIDO: 'suspension',
    Abonado.ESTADO_BAJA:       'baja',
}


class TransicionInvalida(ValueError):
    pass


def cambiar_estado(abonado, nuevo, usuario=None, motivo='', por_mora=False):
    actual = abonado.estado
    if nuevo == actual:
        raise TransicionInvalida('El abonado ya está en ese estado.')
    if nuevo not in TRANSICIONES.get(actual, set()):
        raise TransicionInvalida(
            f'No se puede pasar de "{abonado.get_estado_display()}" a '
            f'"{dict(Abonado.ESTADOS).get(nuevo, nuevo)}".')

    hoy = timezone.localdate()
    abonado.estado = nuevo
    abonado.suspendido_por_mora = bool(por_mora and nuevo == Abonado.ESTADO_SUSPENDIDO)
    campos = ['estado', 'suspendido_por_mora', 'fecha_modificacion']
    if nuevo == Abonado.ESTADO_BAJA:
        abonado.fecha_baja = hoy
        abonado.motivo_baja = (motivo or '')[:200]
        campos += ['fecha_baja', 'motivo_baja']
    elif nuevo == Abonado.ESTADO_ACTIVO:
        if actual == Abonado.ESTADO_PENDIENTE:
            abonado.fecha_instalacion = abonado.fecha_instalacion or hoy
            abonado.fecha_inicio_servicio = abonado.fecha_inicio_servicio or hoy
            campos += ['fecha_instalacion', 'fecha_inicio_servicio']
        if actual == Abonado.ESTADO_BAJA:
            abonado.fecha_baja = None
            abonado.motivo_baja = ''
            campos += ['fecha_baja', 'motivo_baja']
    abonado.save(update_fields=campos)

    tipo = 'instalacion' if actual == Abonado.ESTADO_PENDIENTE and nuevo == Abonado.ESTADO_ACTIVO \
        else EVENTO_POR_ESTADO[nuevo]
    texto = f'{dict(Abonado.ESTADOS)[actual]} → {dict(Abonado.ESTADOS)[nuevo]}'
    if motivo:
        texto += f'. {motivo}'
    registrar_evento(abonado, tipo, texto, usuario)
    return abonado


def procesar_mora(hoy=None, usuario=None):
    """Devuelve (suspendidos, reactivados)."""
    hoy = hoy or timezone.localdate()
    suspendidos = reactivados = 0
    for ab in Abonado.objects.filter(estado=Abonado.ESTADO_ACTIVO, suspension_automatica=True):
        deuda = deuda_vencida(ab, hoy)
        if deuda > 0:
            cambiar_estado(ab, Abonado.ESTADO_SUSPENDIDO, usuario,
                           f'Suspensión automática por mora (deuda vencida ${deuda}).', por_mora=True)
            suspendidos += 1
    for ab in Abonado.objects.filter(estado=Abonado.ESTADO_SUSPENDIDO, suspendido_por_mora=True):
        if deuda_vencida(ab, hoy) <= 0:
            cambiar_estado(ab, Abonado.ESTADO_ACTIVO, usuario, 'Reactivación automática: sin deuda vencida.')
            reactivados += 1
    return suspendidos, reactivados


# ── Planes ───────────────────────────────────────────────────────

def cambiar_plan(abonado, plan_nuevo: Plan, usuario=None, motivo='', fecha=None):
    if plan_nuevo.pk == abonado.plan_id:
        raise TransicionInvalida('El abonado ya tiene ese plan.')
    if not plan_nuevo.activo:
        raise TransicionInvalida('Ese plan está inactivo.')
    with transaction.atomic():
        anterior = abonado.plan
        precio_anterior = abonado.precio_mensual
        abonado.plan = plan_nuevo
        abonado.save(update_fields=['plan', 'fecha_modificacion'])
        cambio = CambioPlan.objects.create(
            abonado=abonado, plan_anterior=anterior, plan_nuevo=plan_nuevo,
            precio_anterior=precio_anterior, precio_nuevo=abonado.precio_mensual,
            fecha=fecha or timezone.localdate(), motivo=(motivo or '')[:200],
            usuario=usuario if (usuario and usuario.is_authenticated) else None,
        )
        registrar_evento(abonado, 'cambio_plan',
                         f'{anterior.nombre} → {plan_nuevo.nombre}' + (f'. {motivo}' if motivo else ''), usuario)
    return cambio


# ── Consulta pública (portal de clientes) ────────────────────────

def _pesos(valor: Decimal) -> str:
    texto = f'{valor:,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')
    return f'$ {texto}'


def resumen_publico(cliente):
    """
    Lo que ve el cliente en "Consultá tu cuenta": plan, velocidad, domicilio,
    saldo y próximo vencimiento. Sin credenciales ni datos técnicos.
    """
    items = []
    abonados = (Abonado.objects.filter(cliente=cliente, portal_habilitado=True)
                .select_related('plan').order_by('estado', 'numero'))
    for ab in abonados:
        partes = [f'Velocidad {ab.plan.velocidad_display}', ab.domicilio()]
        if ab.estado != Abonado.ESTADO_BAJA:
            s = saldo(ab)
            if s > 0:
                partes.append(f'Saldo pendiente {_pesos(s)}')
            elif s < 0:
                partes.append(f'Saldo a favor {_pesos(-s)}')
            else:
                partes.append('Cuenta al día')
            proximo = (ab.cargos.filter(anulado=False, pagado__lt=models_F('monto'))
                       .order_by('fecha_vencimiento').first())
            if proximo:
                partes.append(f'Vence el {proximo.fecha_vencimiento:%d/%m/%Y}')
        items.append({
            'nombre': f'Internet {ab.plan.nombre}',
            'descripcion': ' · '.join(p for p in partes if p),
            'identificador': ab.numero,
            'estado': ab.estado,
            'estado_display': ab.get_estado_display(),
        })
    return items


def portal_cliente(cliente):
    """
    Cuenta online de Internet para la consulta pública: un bloque por abonado
    con el portal habilitado. Estado de cuenta, último pago, equipos, reclamos
    y visitas. Nunca credenciales, IP, MAC ni datos técnicos.
    """
    from .models import Equipo, OrdenTrabajo, Ticket
    hoy = timezone.localdate()
    bloques = []
    abonados = (Abonado.objects.filter(cliente=cliente, portal_habilitado=True)
                .select_related('plan').order_by('estado', 'numero'))
    for ab in abonados:
        activo = ab.estado != Abonado.ESTADO_BAJA
        s = saldo(ab) if activo else CERO
        pendientes = list(ab.cargos.filter(anulado=False, pagado__lt=models_F('monto'))
                          .order_by('fecha_vencimiento')[:6]) if activo else []
        # El próximo que todavía no venció (lo vencido se muestra aparte, como deuda).
        proximo = next((c for c in pendientes if c.fecha_vencimiento >= hoy), None)
        ultimo = ab.pagos.order_by('-fecha', '-id').first()
        equipos = ab.equipos.exclude(estado=Equipo.ESTADO_BAJA).order_by('tipo')
        bloques.append({
            'numero': ab.numero,
            'nombre': f'Internet {ab.plan.nombre}',
            'velocidad': ab.plan.velocidad_display,
            'tecnologia': ab.plan.get_tecnologia_display(),
            'domicilio': ab.domicilio(),
            'estado': ab.estado,
            'estado_display': ab.get_estado_display(),
            'abono': _pesos(ab.precio_mensual),
            'saldo': s,
            'saldo_texto': ('Cuenta al día' if s == 0 else
                            f'Saldo pendiente {_pesos(s)}' if s > 0 else f'Saldo a favor {_pesos(-s)}'),
            'deuda_vencida': deuda_vencida(ab, hoy) if activo else CERO,
            'proximo_vencimiento': ({'fecha': proximo.fecha_vencimiento, 'monto': _pesos(proximo.pendiente),
                                     'concepto': proximo.concepto} if proximo else None),
            'cargos_pendientes': [{'concepto': c.concepto, 'vence': c.fecha_vencimiento,
                                   'pendiente': _pesos(c.pendiente), 'estado': c.estado,
                                   'estado_display': c.estado_display} for c in pendientes],
            'ultimo_pago': ({'fecha': ultimo.fecha, 'monto': _pesos(ultimo.monto), 'monto_num': ultimo.monto,
                             'medio': ultimo.get_medio_display()} if ultimo else None),
            'pagos': [{'fecha': p.fecha, 'monto': _pesos(p.monto), 'medio': p.get_medio_display()}
                      for p in ab.pagos.order_by('-fecha', '-id')[:4]],
            'equipos': [{'tipo': e.get_tipo_display(), 'modelo': f'{e.marca} {e.modelo}'.strip(),
                         'estado': e.estado, 'estado_display': e.get_estado_display()} for e in equipos],
            'reclamos': [{'numero': t.numero, 'asunto': t.asunto, 'categoria': t.get_categoria_display(),
                          'estado': t.estado, 'estado_display': t.get_estado_display(),
                          'fecha': timezone.localtime(t.fecha_apertura).date()}
                         for t in ab.tickets.filter(estado__in=Ticket.ESTADOS_ABIERTOS).order_by('-fecha_apertura')[:5]],
            'visitas': [{'numero': o.numero, 'tipo': o.get_tipo_display(), 'estado': o.estado,
                         'estado_display': o.get_estado_display(),
                         'fecha': timezone.localtime(o.fecha_programada) if o.fecha_programada else None}
                        for o in ab.ordenes.filter(estado__in=OrdenTrabajo.ESTADOS_ABIERTOS)[:5]],
        })
    return bloques
