"""
views_cobros.py
Vistas del módulo de cobros.
CAMBIO: ConfirmarCobroAjax ahora requiere un turno abierto y
        asocia el cobro al turno activo.
NUEVO:  EditarCobroAjax permite corregir un cobro ya cerrado
        (ítems, pagos, fecha, observaciones) sin romper balances.
CAMBIO: resolver_adicional ahora consulta los campos estructurados
        familia/tipo_precio/rango_desde/rango_hasta de Servicio en vez
        de parsear con regex el texto de descripcion en cada request.
"""
import json
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from django.http import JsonResponse
from django.shortcuts import render, get_object_or_404
from django.contrib.auth.mixins import LoginRequiredMixin
from django.views import View
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q, Sum

from core.paginacion import paginar
from core.resumen import armar_resumen, serie_diaria

from .models import Servicio, Cobro, ItemCobro, PagoCobro, Turno, ExtraccionCajaGrande
from .permisos_cobranzas import PERM_OPERAR_CAJA, sin_permiso
from .validacion import (
    DatoInvalido, cargar_json, fecha_filtro, lista_ids, numero_filtro, parse_monto, texto,
)
from .views_caja import get_turno_abierto, resincronizar_turno_cerrado
from .views_caja_grande import get_efectivo_caja_grande


def _parse_cantidad(valor):
    """
    Normaliza la 'cantidad' de una línea de cobro. Siempre entero >= 1.
    (Solo tiene sentido > 1 en servicios de precio fijo; el front ya lo
    limita, pero acá lo blindamos igual.)
    """
    try:
        n = int(valor)
    except (TypeError, ValueError):
        return 1
    return n if n >= 1 else 1


# ═══════════════════════════════════════════════════════════
# REDONDEO DEL TOTAL COBRADO
#
# Cuando no hay cambio exacto se le cobra al cliente un total redondeado
# (ej. factura 142 + adicional 100 = 242 → se cobran 300). Esa diferencia
# es ganancia nuestra: se suma al ADICIONAL de un ítem, nunca a la factura,
# porque la factura tiene que coincidir con el ticket de PagoFácil/RapiPago.
# Además queda guardada en ItemCobro.monto_redondeo para saber qué parte del
# adicional vino del redondeo. Como queda adentro de monto_adicional, todas
# las sumas existentes (caja, ganancias, cierres) la incluyen sin cambios;
# para mostrar el adicional "propio" se resta monto_redondeo.
# ═══════════════════════════════════════════════════════════

def _parse_redondeo(valor) -> Decimal:
    """Redondeo enviado por el front: Decimal >= 0 con 2 decimales."""
    if valor in (None, ''):
        return Decimal('0')
    try:
        r = Decimal(str(valor)).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError):
        raise ValueError('Redondeo inválido.')
    if r < 0:
        raise ValueError('El redondeo no puede ser negativo. Para cobrar menos, '
                         'bajá el adicional de la boleta.')
    return r


def indice_item_redondeo(cantidades) -> int:
    """
    Índice del ítem al que se le suma el redondeo: el último con cantidad 1
    (así el adicional "por unidad" de un servicio ×N no queda con decimales
    raros); si todos tienen cantidad > 1, el último.
    """
    for idx in range(len(cantidades) - 1, -1, -1):
        if cantidades[idx] == 1:
            return idx
    return len(cantidades) - 1


def _aplicar_redondeo(items, redondeo: Decimal):
    """Suma el redondeo al monto_adicional (total de línea) de un ítem ya normalizado."""
    for item in items:
        item['monto_redondeo'] = Decimal('0')
    if redondeo <= 0 or not items:
        return
    idx = indice_item_redondeo([i['cantidad'] for i in items])
    items[idx]['monto_adicional'] += redondeo
    items[idx]['monto_redondeo'] = redondeo


def _redondeo_item_editado(item) -> Decimal:
    """
    Redondeo de un ítem que llega desde la edición de un cobro. Siempre entre
    0 y su monto_adicional (el redondeo es una parte del adicional).
    """
    try:
        r = Decimal(str(item.get('monto_redondeo', 0) or 0)).quantize(Decimal('0.01'))
        adic = Decimal(str(item.get('monto_adicional', 0) or 0))
    except (InvalidOperation, ValueError):
        return Decimal('0')
    return min(max(r, Decimal('0')), max(adic, Decimal('0')))


# ═══════════════════════════════════════════════════════════
# VALIDACIÓN DEL PAYLOAD DE UN COBRO
#
# Todo lo que manda el navegador se valida acá antes de tocar la base:
# montos numéricos, no negativos y que entren en la columna; servicio
# existente (y activo); canal y método de pago de las listas válidas.
# Sin esto el servidor guardaba montos negativos, métodos inventados (que
# ningún total cuenta) o se caía con un error 500.
# ═══════════════════════════════════════════════════════════

CANALES_VALIDOS = {c for c, _ in ItemCobro.CANALES}
METODOS_VALIDOS = {m for m, _ in PagoCobro.METODOS}

# Error de validación con un mensaje para mostrarle al cajero.
CobroInvalido = DatoInvalido


def normalizar_cobro(data, servicios_permitidos_inactivos=(), operador_previo_id=None):
    """
    Valida el JSON de un cobro (alta o edición) y devuelve
    (items, pagos, observaciones) con Decimal y el Servicio ya resuelto.

    servicios_permitidos_inactivos: ids de servicio que se aceptan aunque
    estén desactivados (al editar un cobro viejo que ya los usaba).
    operador_previo_id: al editar, el operador del pago "A cuenta del operador"
    que ya tenía el cobro (se mantiene si no se manda otro).
    """
    if not isinstance(data, dict):
        raise CobroInvalido('JSON inválido.')
    items_raw = data.get('items') or []
    pagos_raw = data.get('pagos') or []
    if not isinstance(items_raw, list) or not isinstance(pagos_raw, list):
        raise CobroInvalido('Formato de cobro inválido.')
    if not items_raw:
        raise CobroInvalido('No hay ítems en el cobro.')

    observaciones = data.get('observaciones') or ''
    if not isinstance(observaciones, str):
        observaciones = str(observaciones)

    items = []
    for n, it in enumerate(items_raw, start=1):
        if not isinstance(it, dict):
            raise CobroInvalido(f'Boleta {n}: formato inválido.')
        try:
            servicio_id = int(it.get('servicio_id'))
        except (TypeError, ValueError):
            raise CobroInvalido(f'Boleta {n}: falta el servicio.')
        canal = it.get('canal') or ItemCobro.CANAL_PAGOFACIL
        if canal not in CANALES_VALIDOS:
            raise CobroInvalido(f'Boleta {n}: canal inválido.')
        items.append({
            'servicio_id':     servicio_id,
            'monto_servicio':  parse_monto(it.get('monto_servicio'), f'Boleta {n} (factura)'),
            'monto_adicional': parse_monto(it.get('monto_adicional'), f'Boleta {n} (adicional)'),
            'monto_redondeo_raw': it.get('monto_redondeo'),
            'cantidad':        _parse_cantidad(it.get('cantidad')),
            'canal':           canal,
        })

    pagos = []
    for n, p in enumerate(pagos_raw, start=1):
        if not isinstance(p, dict):
            raise CobroInvalido(f'Pago {n}: formato inválido.')
        monto = parse_monto(p.get('monto'), f'Pago {n}')
        if monto == 0:
            continue
        if p.get('metodo') not in METODOS_VALIDOS:
            raise CobroInvalido(f'Pago {n}: método de pago inválido.')
        operador = None
        if p['metodo'] == PagoCobro.METODO_CUENTA_OPERADOR:
            operador = _operador_a_cuenta(p.get('operador'), operador_previo_id)
            if operador is None:
                raise CobroInvalido(f'Pago {n}: elegí a qué operador se le descuenta la boleta del sueldo.')
        pagos.append({'metodo': p['metodo'], 'monto': monto, 'operador': operador})
    if not pagos:
        raise CobroInvalido('Debe registrar al menos un método de pago.')

    servicios = Servicio.objects.in_bulk({i['servicio_id'] for i in items})
    for n, it in enumerate(items, start=1):
        s = servicios.get(it['servicio_id'])
        if s is None:
            raise CobroInvalido(f'Boleta {n}: el servicio no existe.')
        if not s.activo and s.pk not in servicios_permitidos_inactivos:
            raise CobroInvalido(f'Boleta {n}: el servicio {s.codigo} está desactivado.')
        it['servicio'] = s

    return items, pagos, observaciones.strip()


def _operador_a_cuenta(valor, operador_previo_id=None):
    """Operador activo elegido para "A cuenta del operador" (o el que ya tenía el cobro)."""
    from core.models import Usuario
    try:
        pk = int(valor)
    except (TypeError, ValueError):
        pk = None
    if pk:
        u = Usuario.objects.filter(pk=pk, is_active=True).first()
        if u is not None:
            return u
        if pk == operador_previo_id:
            return Usuario.objects.filter(pk=pk).first()
        return None
    if operador_previo_id:
        return Usuario.objects.filter(pk=operador_previo_id).first()
    return None


def controlar_pagos(items, pagos):
    """Los pagos tienen que ser EXACTAMENTE el total (el vuelto no se registra)."""
    total_items = sum((i['monto_servicio'] + i['monto_adicional'] for i in items), Decimal('0'))
    total_pagos = sum((p['monto'] for p in pagos), Decimal('0'))
    if total_pagos < total_items:
        raise CobroInvalido(
            f'Los pagos (${total_pagos:,.2f}) no cubren el total (${total_items:,.2f}).')
    if total_pagos > total_items:
        raise CobroInvalido(
            f'Los pagos (${total_pagos:,.2f}) superan el total (${total_items:,.2f}) por '
            f'${total_pagos - total_items:,.2f}. El vuelto no se registra: cargá solo lo que '
            f'cubre el total. Si redondeaste, usá "Redondear total".')


def _es_extraccion(item) -> bool:
    return (item['servicio'].familia or '').strip().upper() == 'EX'


def total_extraccion(items) -> Decimal:
    return sum((i['monto_servicio'] for i in items if _es_extraccion(i)), Decimal('0'))


# ═══════════════════════════════════════════════════════════
# LÓGICA DE RANGOS
# ═══════════════════════════════════════════════════════════

def resolver_adicional(clave: str, valor_boleta=None):
    """
    Resuelve qué Servicio corresponde a lo que el cajero escribió en
    "Prefijo/Código" (puede ser un prefijo de familia o el código completo).

    - tipo 'fijo': no depende del importe. Se resuelve si hay exactamente
      un servicio fijo en la familia, o si `clave` es el código exacto de
      un servicio fijo (ej. "ACN2"). Si la familia tiene varios fijos
      distintos, devuelve tipo 'elegir' con la lista.
    - tipo 'rango': necesita `valor_boleta` para elegir el tramo por
      rango_desde/rango_hasta. Si no viene el importe y la familia solo
      tiene tramos rango, devuelve tipo 'necesita_importe'.
    """
    clave = clave.strip().upper()

    # Código exacto de un servicio fijo (ej. "ACN2", "EC1") → directo.
    exacto_fijo = Servicio.objects.filter(
        activo=True, codigo__iexact=clave, tipo_precio=Servicio.TIPO_FIJO,
    ).first()
    if exacto_fijo:
        return {'servicio': exacto_fijo, 'tipo': 'fijo'}

    familia = clave
    fijos = list(Servicio.objects.filter(
        activo=True, familia__iexact=familia, tipo_precio=Servicio.TIPO_FIJO,
    ))
    rangos_familia = Servicio.objects.filter(
        activo=True, familia__iexact=familia, tipo_precio=Servicio.TIPO_RANGO,
    )

    if valor_boleta is not None:
        rangos_coinciden = list(rangos_familia.filter(
            rango_desde__lte=valor_boleta, rango_hasta__gte=valor_boleta,
        ))
        if not rangos_coinciden:
            # Los tramos se cargan con límites enteros ("hasta $600.000" /
            # "desde $600.001"), pero las boletas tienen centavos: $600.000,50
            # no entraba en ninguno. Si el importe cae en ese hueco de menos de
            # $1 antes del inicio de un tramo, corresponde a ese tramo (ya pasó
            # el "hasta" del anterior).
            rangos_coinciden = list(rangos_familia.filter(
                rango_desde__gt=valor_boleta,
                rango_desde__lt=Decimal(str(valor_boleta)) + 1,
                rango_hasta__gte=valor_boleta,
            ))
        if len(rangos_coinciden) == 1:
            return {'servicio': rangos_coinciden[0], 'tipo': 'rango'}
        if len(rangos_coinciden) > 1:
            return {'servicio': None, 'tipo': 'conflicto', 'conflicto': rangos_coinciden}

    if len(fijos) == 1:
        return {'servicio': fijos[0], 'tipo': 'fijo'}
    if len(fijos) > 1:
        # No es un error de carga: una familia puede tener varios trámites
        # fijos (ej. ACN1/ACN2/ACN3). El cajero tiene que elegir cuál.
        return {'servicio': None, 'tipo': 'elegir', 'opciones': fijos}

    # Sin servicio fijo. Si la familia tiene tramos rango pero todavía no
    # sabemos el importe de la boleta, hay que pedirlo.
    if rangos_familia.exists() and valor_boleta is None:
        return {'servicio': None, 'tipo': 'necesita_importe'}

    return {'servicio': None, 'tipo': 'no_encontrado'}


# ═══════════════════════════════════════════════════════════
# EXTRACCIONES (familia EX) — validación de efectivo disponible
#
# En una extracción el cliente transfiere el importe y recibe ese mismo
# monto en efectivo desde la caja (ver Turno.total_extracciones()). Si la
# caja del turno no tiene suficiente efectivo en ese momento, el faltante
# se cubre con el efectivo de Caja Grande (lo recaudado y todavía no
# depositado). Si tampoco alcanza ahí, se rechaza el cobro.
# ═══════════════════════════════════════════════════════════

def _verificar_extraccion_caja_grande(turno, items, pagos=()):
    """
    Devuelve (monto_cubierto_por_caja_grande, efectivo_turno_antes, error).
    - error es un string si el cobro debe rechazarse (no hay efectivo
      suficiente ni en la caja del turno ni en Caja Grande).
    - Si no hay extracción en items, o la caja del turno ya alcanza
      sola, devuelve (Decimal('0'), efectivo_turno, None).

    `items` son los ítems ya normalizados (con el Servicio resuelto), así
    que el control no depende de si el navegador mandó el id como número
    o como texto. El efectivo que el cliente paga en ESTE mismo cobro
    también entra a la caja, así que cuenta como disponible.
    """
    monto_extraccion = total_extraccion(items)
    efectivo_turno = turno.efectivo_esperado()

    if monto_extraccion <= 0:
        return Decimal('0'), efectivo_turno, None

    efectivo_del_cobro = sum(
        (p['monto'] for p in pagos if p['metodo'] == PagoCobro.METODO_EFECTIVO), Decimal('0'))
    disponible_turno = efectivo_turno + efectivo_del_cobro

    faltante = monto_extraccion - disponible_turno
    if faltante <= 0:
        return Decimal('0'), efectivo_turno, None

    # Si la caja del turno ya está en negativo, Caja Grande tiene que cubrir
    # solo la extracción (lo negativo previo ya se cubrió antes o es un
    # descuadre a revisar), nunca más que el monto extraído.
    faltante = min(faltante, monto_extraccion)
    pendiente_cg = get_efectivo_caja_grande()
    if pendiente_cg < faltante:
        max_extraible = max(disponible_turno, Decimal('0')) + max(pendiente_cg, Decimal('0'))
        if max_extraible < 0:
            max_extraible = Decimal('0')
        return None, efectivo_turno, (
            f'No hay suficiente efectivo para esta extracción. Entre la caja del turno '
            f'y Caja Grande, ahora mismo se puede entregar como máximo ${max_extraible:,.2f}. '
            f'Ingresá un monto menor.'
        )

    return faltante, efectivo_turno, None


# ═══════════════════════════════════════════════════════════
# HELPER FILTROS
# ═══════════════════════════════════════════════════════════

def _qs_por_filtros(filtros: dict):
    qs = Cobro.objects.filter(estado=Cobro.ESTADO_CERRADO)

    desde     = fecha_filtro(filtros.get('desde'))
    hasta     = fecha_filtro(filtros.get('hasta'))
    usuario   = texto(filtros.get('usuario'))
    metodo    = texto(filtros.get('metodo'))
    codigo    = texto(filtros.get('codigo'))
    monto_min = texto(filtros.get('monto_min'))
    monto_max = texto(filtros.get('monto_max'))

    if desde:
        qs = qs.filter(fecha_cierre__date__gte=desde)
    if hasta:
        qs = qs.filter(fecha_cierre__date__lte=hasta)
    if usuario:
        qs = qs.filter(creado_por__username__icontains=usuario)
    if metodo:
        qs = qs.filter(pagos__metodo=metodo)
    if codigo:
        qs = qs.filter(items__servicio__codigo__icontains=codigo)
    if numero_filtro(monto_min) is not None:
        qs = qs.filter(items__monto_servicio__gte=numero_filtro(monto_min))
    if numero_filtro(monto_max) is not None:
        qs = qs.filter(items__monto_servicio__lte=numero_filtro(monto_max))

    return qs.distinct()


# ═══════════════════════════════════════════════════════════
# HELPER PERMISOS — reemplazá con tu sistema cuando esté listo
# ═══════════════════════════════════════════════════════════

def puede_editar_cobros(user):
    """
    Retorna True si el usuario puede editar cobros.
    Cuando tengas tu sistema de permisos personalizado, reemplazá
    esta función. Ejemplo:
        return user.perfil.tiene_permiso('editar_cobros') or user.is_superuser
    """
    return user.is_staff or user.is_superuser


# ═══════════════════════════════════════════════════════════
# VISTAS PRINCIPALES
# ═══════════════════════════════════════════════════════════

class GestionCobrosView(LoginRequiredMixin, View):
    def get(self, request):
        from .views_caja import operadores_caja
        turno = get_turno_abierto()
        return render(request, 'cobranzas/gestion_cobros.html', {
            'turno_abierto': turno,
            # Para "A cuenta del operador" (boleta personal que se descuenta del sueldo).
            'operadores': [{'id': u.pk, 'nombre': u.get_full_name() or u.username} for u in operadores_caja()],
            # Cobro atrasado en un turno cerrado (solo administradores).
            'turnos_atrasados': [{
                'id': t.pk, 'numero': t.numero, 'cajero': str(t.cajero or '—'),
                'desde': timezone.localtime(t.fecha_apertura).strftime('%Y-%m-%dT%H:%M'),
                'hasta': timezone.localtime(t.fecha_cierre).strftime('%Y-%m-%dT%H:%M'),
                'texto': f'#{t.numero} · {timezone.localtime(t.fecha_apertura):%d/%m %H:%M} a '
                         f'{timezone.localtime(t.fecha_cierre):%H:%M} · {t.cajero or "—"}',
            } for t in turnos_para_cobro_atrasado()] if (request.user.is_superuser or request.user.is_staff) else [],
        })


class BuscarServicioAjax(LoginRequiredMixin, View):
    def get(self, request):
        prefijo   = request.GET.get('prefijo', '').strip()
        valor_raw = request.GET.get('valor', '').strip()

        if prefijo:
            valor = None
            if valor_raw:
                valor = numero_filtro(valor_raw)
                if valor is None:
                    return JsonResponse({'error': 'El valor de boleta debe ser un número.'}, status=400)

            resultado = resolver_adicional(prefijo, valor)

            if resultado['tipo'] == 'necesita_importe':
                return JsonResponse({
                    'encontrado': False,
                    'necesita_importe': True,
                    'mensaje': f'El servicio con prefijo "{prefijo.upper()}" se cobra según el '
                               f'importe de la boleta. Ingresá el importe y buscá de nuevo.',
                })
            if resultado['tipo'] == 'no_encontrado':
                detalle = f' que cubra el valor ${valor:,.2f}' if valor is not None else ''
                return JsonResponse({
                    'encontrado': False,
                    'mensaje': f'No se encontró ningún servicio activo con prefijo '
                               f'"{prefijo.upper()}"{detalle}.',
                })
            if resultado['tipo'] == 'elegir':
                # Varios servicios fijos en la familia — el cajero elige uno.
                return JsonResponse({
                    'encontrado': False,
                    'elegir': True,
                    'mensaje': f'Con "{prefijo.upper()}" hay varios servicios. Elegí cuál:',
                    'opciones': [
                        {'id': s.pk, 'codigo': s.codigo, 'descripcion': s.descripcion,
                         'monto': str(s.monto), 'adicional_fijo': str(s.adicional_fijo)}
                        for s in resultado['opciones']
                    ],
                })
            if resultado['tipo'] == 'conflicto':
                codigos = ', '.join(s.codigo for s in resultado['conflicto'])
                return JsonResponse({
                    'encontrado': False,
                    'mensaje': f'Hay rangos superpuestos ({codigos}) para ese importe. '
                               f'Revisá los rangos cargados en ABM Servicios.',
                })
            s = resultado['servicio']
            return JsonResponse({
                'encontrado': True,
                'tipo': resultado['tipo'],
                'servicio': {
                    'id':             s.pk,
                    'codigo':         s.codigo,
                    'descripcion':    s.descripcion,
                    'monto':          str(s.monto),
                    'adicional_fijo': str(s.adicional_fijo),
                    'proveedor':      s.proveedor,
                },
            })

        q = request.GET.get('q', '').strip()
        if not q:
            return JsonResponse({'servicios': []})

        qs = Servicio.objects.filter(activo=True)
        monto_val = numero_filtro(q)
        if monto_val is not None:
            qs = qs.filter(
                Q(codigo__icontains=q) | Q(descripcion__icontains=q) |
                Q(proveedor__icontains=q) | Q(monto=monto_val)
            )
        else:
            qs = qs.filter(
                Q(codigo__icontains=q) | Q(descripcion__icontains=q) | Q(proveedor__icontains=q)
            )
        servicios = list(qs.values(
            'id', 'codigo', 'descripcion', 'monto', 'adicional_fijo',
            'tipo_precio', 'proveedor'
        )[:20])
        return JsonResponse({'servicios': servicios})


class ConfirmarCobroAjax(LoginRequiredMixin, View):
    def post(self, request):
        denegado = sin_permiso(request.user, PERM_OPERAR_CAJA)
        if denegado:
            return denegado

        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        try:
            items, pagos, observaciones = normalizar_cobro(data)
            redondeo = _parse_redondeo(data.get('redondeo'))
            total_sin_redondeo = sum(
                (i['monto_servicio'] + i['monto_adicional'] for i in items), Decimal('0'))
            if redondeo > total_sin_redondeo:
                raise CobroInvalido(
                    'El redondeo no puede ser mayor que el total de las boletas. '
                    'Si el cliente pagó con un billete más grande, eso es vuelto, no redondeo.')
            # El redondeo pasa a ser parte del adicional de un ítem (nunca de la factura).
            _aplicar_redondeo(items, redondeo)
            controlar_pagos(items, pagos)
        except ValueError as e:  # CobroInvalido o el de _parse_redondeo
            return JsonResponse({'error': str(e)}, status=400)

        # Clave que genera el navegador para este cobro (ver Cobro.clave_idempotencia).
        clave = texto(data.get('clave'))[:64] or None

        # Cobro atrasado: una boleta de un día anterior que no se cargó, en su
        # turno ya cerrado (ver _cobro_atrasado).
        if data.get('turno_atrasado') not in (None, ''):
            return _cobro_atrasado(request, data, items, pagos, observaciones, clave)

        with transaction.atomic():
            # El turno se bloquea mientras se registra el cobro: dos cobros
            # simultáneos (ej. dos extracciones) no pueden pasar los dos el
            # control de efectivo con el mismo saldo de caja.
            turno = (Turno.objects.select_for_update()
                     .filter(estado=Turno.ESTADO_ABIERTO).order_by('-fecha_apertura').first())

            # ¿Es un reintento de un cobro que ya se guardó (se cortó la red
            # antes de que llegara la respuesta)? Se devuelve el mismo cobro.
            if clave:
                ya_guardado = Cobro.objects.filter(clave_idempotencia=clave).first()
                if ya_guardado:
                    usado_cg = (ya_guardado.extracciones_caja_grande
                                .aggregate(t=Sum('monto'))['t'] or Decimal('0'))
                    return _respuesta_cobro(ya_guardado, usado_cg, repetido=True)

            if not turno:
                return JsonResponse({
                    'error': 'No hay caja abierta. Abrí la caja antes de registrar cobros.',
                    'sin_turno': True,
                }, status=400)

            monto_cg, efectivo_turno_antes, error_extraccion = _verificar_extraccion_caja_grande(
                turno, items, pagos)
            if error_extraccion:
                return JsonResponse({'error': error_extraccion}, status=400)

            cobro = Cobro.objects.create(
                turno=turno,
                estado=Cobro.ESTADO_CERRADO,
                fecha_cierre=timezone.now(),
                creado_por=request.user,
                observaciones=observaciones,
                clave_idempotencia=clave,
            )
            for orden, item in enumerate(items):
                ItemCobro.objects.create(
                    cobro=cobro,
                    servicio=item['servicio'],
                    monto_servicio=item['monto_servicio'],
                    monto_adicional=item['monto_adicional'],
                    monto_redondeo=item['monto_redondeo'],
                    cantidad=item['cantidad'],
                    canal=item['canal'],
                    orden=orden,
                )
            for pago in pagos:
                PagoCobro.objects.create(cobro=cobro, metodo=pago['metodo'], monto=pago['monto'],
                                         operador=pago.get('operador'))
            if monto_cg > 0:
                ExtraccionCajaGrande.objects.create(
                    cobro=cobro,
                    turno=turno,
                    monto=monto_cg,
                    efectivo_turno_antes=efectivo_turno_antes,
                )

            # Si hoy ya se registró la recaudación, su redondeo cambia.
            from .views_recaudaciones import recalcular_redondeo_recaudaciones
            recalcular_redondeo_recaudaciones([timezone.localtime(cobro.fecha_cierre).date()])

        return _respuesta_cobro(cobro, monto_cg)


def turnos_para_cobro_atrasado():
    """Turnos cerrados que todavía pueden recibir un cobro atrasado: los que no
    entraron en un cierre diario (ese cierre es definitivo)."""
    return (Turno.objects.filter(estado=Turno.ESTADO_CERRADO, cierre_diario__isnull=True)
            .exclude(efectivo_declarado__isnull=True).select_related('cajero').order_by('-numero')[:15])


def _cobro_atrasado(request, data, items, pagos, observaciones, clave):
    """
    Registra un cobro que se hizo un día anterior y no se cargó, dentro de SU
    turno ya cerrado y con su fecha y hora reales. Así la boleta cuenta para la
    recaudación de ese día (el ticket de la entidad coincide) y el efectivo va
    a la caja de ese turno, no a la de hoy. El turno recalcula su efectivo
    esperado y su diferencia con lo que se contó al cerrar.

    Solo para administradores, solo en turnos que no entraron en un cierre
    diario y sin extracciones (sacan efectivo de una caja que ya se contó).
    """
    from .views_caja import resincronizar_turno_cerrado
    from .views_recaudaciones import recalcular_redondeo_recaudaciones
    if not (request.user.is_superuser or request.user.is_staff):
        return JsonResponse({'error': 'Solo un administrador puede cargar un cobro en un turno ya cerrado.'},
                            status=403)
    try:
        turno_id = int(data.get('turno_atrasado'))
    except (TypeError, ValueError):
        return JsonResponse({'error': 'Turno inválido.'}, status=400)
    fecha = parse_datetime(str(data.get('fecha_atrasado') or '').strip()) if data.get('fecha_atrasado') else None
    if fecha is None:
        return JsonResponse({'error': 'Indicá la fecha y hora en que se hizo el cobro.'}, status=400)
    if timezone.is_naive(fecha):
        fecha = timezone.make_aware(fecha)
    if total_extraccion(items) > 0:
        return JsonResponse({'error': 'Una extracción no se puede cargar en un turno cerrado: '
                                      'saca efectivo de una caja que ya se contó.'}, status=400)

    with transaction.atomic():
        turno = Turno.objects.select_for_update().filter(pk=turno_id).first()
        if turno is None or turno.estado != Turno.ESTADO_CERRADO:
            return JsonResponse({'error': 'Elegí un turno cerrado.'}, status=400)
        if turno.cierre_diario_id:
            return JsonResponse({'error': f'El turno #{turno.numero} ya entró en el Cierre #{turno.cierre_diario_id} '
                                          f'y no puede recibir cobros.'}, status=400)
        if not (turno.fecha_apertura <= fecha <= turno.fecha_cierre):
            desde = timezone.localtime(turno.fecha_apertura).strftime('%d/%m/%Y %H:%M')
            hasta = timezone.localtime(turno.fecha_cierre).strftime('%d/%m/%Y %H:%M')
            return JsonResponse({'error': f'La hora tiene que estar dentro del turno #{turno.numero} '
                                          f'({desde} a {hasta}).'}, status=400)
        if clave:
            ya_guardado = Cobro.objects.filter(clave_idempotencia=clave).first()
            if ya_guardado:
                return _respuesta_cobro(ya_guardado, Decimal('0'), repetido=True)

        autor = request.user.get_full_name() or request.user.username
        nota = f'[Cargado tarde el {timezone.localtime():%d/%m/%Y %H:%M} por {autor}]'
        cobro = Cobro.objects.create(
            turno=turno, estado=Cobro.ESTADO_CERRADO, fecha_cierre=fecha,
            creado_por=request.user, observaciones=f'{nota} {observaciones}'.strip(),
            clave_idempotencia=clave,
        )
        for orden, item in enumerate(items):
            ItemCobro.objects.create(
                cobro=cobro, servicio=item['servicio'], monto_servicio=item['monto_servicio'],
                monto_adicional=item['monto_adicional'], monto_redondeo=item['monto_redondeo'],
                cantidad=item['cantidad'], canal=item['canal'], orden=orden,
            )
        for pago in pagos:
            PagoCobro.objects.create(cobro=cobro, metodo=pago['metodo'], monto=pago['monto'],
                                     operador=pago.get('operador'))
        resincronizar_turno_cerrado(turno)
        recalcular_redondeo_recaudaciones([timezone.localtime(fecha).date()])
        turno.refresh_from_db()

    resp = _respuesta_cobro(cobro, Decimal('0'))
    import json as _json
    datos = _json.loads(resp.content)
    datos['atrasado'] = {
        'turno': turno.numero,
        'diferencia': float(turno.diferencia or 0),
        'tipo_diferencia': turno.tipo_diferencia,
    }
    return JsonResponse(datos)


def _respuesta_cobro(cobro, monto_cg, repetido=False):
    totales_por_metodo = {
        (f'{p.get_metodo_display()} ({p.operador_nombre})' if p.operador_id else p.get_metodo_display()): float(p.monto)
        for p in cobro.pagos.select_related('operador')
    }
    return JsonResponse({
        'success':           True,
        'cobro_id':          cobro.pk,
        'total_general':     float(cobro.total_general()),
        'total_boletas':     float(cobro.total_boletas()),
        'total_adicionales': float(cobro.total_adicionales()),
        'redondeo':          float(cobro.total_redondeo()),
        'pagos':             totales_por_metodo,
        'fecha':             timezone.localtime(cobro.fecha_cierre).strftime('%d/%m/%Y %H:%M'),
        'turno_numero':      cobro.turno.numero if cobro.turno_id else None,
        'monto_caja_grande_usado': float(monto_cg),
        # True = era un reintento de un cobro que ya estaba guardado.
        'repetido':          repetido,
    })


class HistorialCobrosView(LoginRequiredMixin, View):
    def get(self, request):
        cobros = (
            Cobro.objects
            .filter(estado=Cobro.ESTADO_CERRADO)
            .select_related('creado_por', 'turno')
            .prefetch_related('items__servicio', 'pagos__operador')
        )

        desde       = fecha_filtro(request.GET.get('desde'))
        hasta       = fecha_filtro(request.GET.get('hasta'))
        usuario     = request.GET.get('usuario', '').strip()
        metodos_sel = request.GET.getlist('metodos')
        canales_sel = request.GET.getlist('canales')

        if desde:
            cobros = cobros.filter(fecha_cierre__date__gte=desde)
        if hasta:
            cobros = cobros.filter(fecha_cierre__date__lte=hasta)
        if usuario:
            cobros = cobros.filter(creado_por__username__icontains=usuario)
        if metodos_sel:
            cobros = cobros.filter(pagos__metodo__in=metodos_sel)
        if canales_sel:
            cobros = cobros.filter(items__canal__in=canales_sel)

        cobros = cobros.distinct()

        # Redondeo que quedó DENTRO de las facturas y se detectó al registrar la
        # recaudación de esos días (ver RecaudacionDiaria.redondeo). No es de
        # ningún cobro en particular: solo se suma a las tarjetas del resumen,
        # y solo si lo que se ve es el día completo de esa entidad (sin filtro
        # de usuario o método de pago). Los totales ya son de todo lo filtrado,
        # no solo de la página que se ve.
        redondeo_recaudaciones = Decimal('0')
        if not usuario and not metodos_sel:
            from .models import RecaudacionDiaria
            from .views_recaudaciones import CANAL_POR_ENTIDAD
            rq = RecaudacionDiaria.objects.filter(redondeo__gt=0)
            if desde:
                rq = rq.filter(fecha__gte=desde)
            if hasta:
                rq = rq.filter(fecha__lte=hasta)
            if canales_sel:
                rq = rq.filter(entidad__in=[e for e, c in CANAL_POR_ENTIDAD.items() if c in canales_sel])
            redondeo_recaudaciones = rq.aggregate(t=Sum('redondeo'))['t'] or Decimal('0')

        cobros = cobros.order_by('-fecha_creacion', '-pk')
        # Se pagina sobre los ids y solo se traen (con ítems y pagos) los de la página.
        pagina = paginar(request, cobros.values_list('pk', flat=True))
        ids = list(pagina.object_list)
        por_id = {c.pk: c for c in cobros.order_by().filter(pk__in=ids)}
        pagina.object_list = [por_id[i] for i in ids if i in por_id]

        # Totales de TODOS los cobros filtrados (las tarjetas ya no suman solo
        # las filas de la página).
        items = ItemCobro.objects.filter(cobro_id__in=cobros.order_by().values('pk'))
        tot = items.aggregate(boletas=Sum('monto_servicio'), adicionales=Sum('monto_adicional'),
                              redondeos=Sum('monto_redondeo'))
        totales = {k: (v or Decimal('0')) for k, v in tot.items()}
        totales['general'] = totales['boletas'] + totales['adicionales']
        totales['cantidad'] = pagina.paginator.count
        serie = serie_diaria(items, 'cobro__fecha_cierre', F('monto_servicio') + F('monto_adicional'))
        resumen = armar_resumen([], serie, 'Total cobrado por día') if serie else None

        return render(request, 'cobranzas/historial_cobros.html', {
            'cobros':                pagina,
            'pagina':                pagina,
            'totales':               totales,
            'resumen':               resumen,
            'redondeo_recaudaciones': redondeo_recaudaciones,
            'desde':                 desde,
            'hasta':                 hasta,
            'usuario':               usuario,
            'metodos_seleccionados': metodos_sel,
            'canales_seleccionados': canales_sel,
            'metodos_choices':       PagoCobro.METODOS,
        })


# ═══════════════════════════════════════════════════════════
# EDICIÓN DE COBROS
# ═══════════════════════════════════════════════════════════

class EditarCobroAjax(LoginRequiredMixin, View):
    """
    Edita un cobro ya cerrado reemplazando sus ItemCobro y PagoCobro.

    - El Cobro en sí (turno, creado_por, estado) NO se toca.
    - Si se envía fecha_cierre, se actualiza.
    - Los totales de caja se recalculan solos porque total_general(),
      total_boletas() y total_adicionales() son métodos calculados
      sobre los ítems y pagos relacionados, no campos guardados.

    Payload POST JSON:
    {
        "items": [
            {
                "servicio_id":     <int>,
                "monto_servicio":  <float>,   # total de la línea (ya × cantidad)
                "monto_adicional": <float>,   # total de la línea (ya × cantidad)
                "cantidad":        <int>,     # opcional, default 1 (solo fijos)
                "canal":           "pagofacil" | "rapipago" | "otro"
            }
        ],
        "pagos": [
            {
                "metodo": "efectivo" | "transferencia" | "debito" | "credito" | "qr",
                "monto":  <float>
            }
        ],
        "observaciones": <str>,
        "fecha_cierre":  <str>  "YYYY-MM-DDTHH:MM"  (null = no cambiar)
    }
    """

    def post(self, request, cobro_id):
        # ── Permiso ───────────────────────────────────────────────────────────
        if not puede_editar_cobros(request.user):
            return JsonResponse(
                {'error': 'No tenés permiso para editar cobros.'},
                status=403,
            )

        # ── Parse body ────────────────────────────────────────────────────────
        data, error_json = cargar_json(request)
        if error_json:
            return error_json
        if not isinstance(data, dict):
            return JsonResponse({'error': 'JSON inválido.'}, status=400)

        # ── Validar y parsear fecha ───────────────────────────────────────────
        fecha_raw = data.get('fecha_cierre') or ''
        nueva_fecha = None
        if fecha_raw:
            try:
                nueva_fecha = parse_datetime(str(fecha_raw).strip())
            except ValueError:
                nueva_fecha = None
            if nueva_fecha is None:
                return JsonResponse(
                    {'error': 'Formato de fecha inválido. Usá YYYY-MM-DDTHH:MM.'},
                    status=400,
                )
            if timezone.is_naive(nueva_fecha):
                nueva_fecha = timezone.make_aware(nueva_fecha)

        # ── Transacción: reemplazar ítems y pagos ─────────────────────────────
        with transaction.atomic():
            cobro = get_object_or_404(
                Cobro.objects.select_for_update(), pk=cobro_id, estado=Cobro.ESTADO_CERRADO)
            turno = (Turno.objects.select_for_update().get(pk=cobro.turno_id)
                     if cobro.turno_id else None)

            # Un turno incluido en un cierre diario quedó consolidado: el cierre
            # guarda sus totales y de ahí salen Caja Grande y Ganancias. Editarlo
            # dejaría esos números distintos a los cobros.
            if turno and turno.cierre_diario_id:
                return JsonResponse({
                    'error': f'Este cobro es del turno #{turno.numero}, que ya está incluido en el '
                             f'Cierre #{turno.cierre_diario_id}. Los turnos consolidados no se pueden '
                             f'modificar: para corregir la factura usá "Corregir boletas" en Recaudaciones, '
                             f'o eliminá el cierre diario y volvé a hacerlo.'
                }, status=400)

            servicios_actuales = set(cobro.items.values_list('servicio_id', flat=True))
            try:
                operador_previo = (cobro.pagos.filter(metodo=PagoCobro.METODO_CUENTA_OPERADOR)
                                   .values_list('operador_id', flat=True).first())
                items, pagos, observaciones = normalizar_cobro(
                    data, servicios_permitidos_inactivos=servicios_actuales,
                    operador_previo_id=operador_previo)
                for it in items:
                    # El redondeo viene adentro del adicional; solo se marca qué parte es.
                    try:
                        r = parse_monto(it['monto_redondeo_raw'], 'Redondeo')
                    except CobroInvalido:
                        r = Decimal('0')
                    it['monto_redondeo'] = min(r, it['monto_adicional'])
                controlar_pagos(items, pagos)
            except CobroInvalido as e:
                return JsonResponse({'error': str(e)}, status=400)

            # ── Extracciones: no se puede sacar más efectivo del que hay ─────
            ex_anterior = (cobro.items.filter(servicio__familia__iexact='EX')
                           .aggregate(t=Sum('monto_servicio'))['t'] or Decimal('0'))
            ex_nueva = total_extraccion(items)
            if ex_nueva > ex_anterior:
                if turno is None or turno.estado != Turno.ESTADO_ABIERTO:
                    return JsonResponse({
                        'error': 'No se puede aumentar una extracción de un turno cerrado. '
                                 'Cargá la diferencia como un cobro nuevo.'
                    }, status=400)
                efe = PagoCobro.METODO_EFECTIVO
                efe_anterior = (cobro.pagos.filter(metodo=efe)
                                .aggregate(t=Sum('monto'))['t'] or Decimal('0'))
                efe_nuevo = sum((p['monto'] for p in pagos if p['metodo'] == efe), Decimal('0'))
                queda = (turno.efectivo_esperado() - efe_anterior + efe_nuevo
                         + ex_anterior - ex_nueva)
                if queda < 0:
                    return JsonResponse({
                        'error': f'No hay efectivo suficiente en la caja del turno para aumentar la '
                                 f'extracción (quedaría en ${queda:,.2f}). Cargá la diferencia como '
                                 f'un cobro nuevo.'
                    }, status=400)

            fecha_anterior = (timezone.localtime(cobro.fecha_cierre).date()
                              if cobro.fecha_cierre else None)

            # Borrar todo lo anterior
            cobro.items.all().delete()
            cobro.pagos.all().delete()

            for orden, item in enumerate(items):
                ItemCobro.objects.create(
                    cobro=cobro,
                    servicio=item['servicio'],
                    monto_servicio=item['monto_servicio'],
                    monto_adicional=item['monto_adicional'],
                    monto_redondeo=item['monto_redondeo'],
                    cantidad=item['cantidad'],
                    canal=item['canal'],
                    orden=orden,
                )
            for pago in pagos:
                PagoCobro.objects.create(cobro=cobro, metodo=pago['metodo'], monto=pago['monto'],
                                         operador=pago.get('operador'))

            # Si la extracción bajó, lo cubierto con Caja Grande no puede ser
            # más que la extracción que quedó.
            _ajustar_extracciones_caja_grande(cobro, ex_nueva)

            # Actualizar campos del cobro
            campos_a_guardar = ['observaciones']
            cobro.observaciones = observaciones
            if nueva_fecha:
                cobro.fecha_cierre = nueva_fecha
                campos_a_guardar.append('fecha_cierre')
            cobro.save(update_fields=campos_a_guardar)

            # El turno cerrado guardó su diferencia con los cobros de antes.
            resincronizar_turno_cerrado(turno)

            # Si ese día (o el nuevo) ya tiene recaudación, su redondeo cambia.
            from .views_recaudaciones import recalcular_redondeo_recaudaciones
            recalcular_redondeo_recaudaciones(
                [fecha_anterior, timezone.localtime(cobro.fecha_cierre).date()])

        # ── Respuesta ─────────────────────────────────────────────────────────
        totales_por_metodo = {
            p.get_metodo_display(): float(p.monto)
            for p in cobro.pagos.all()
        }
        return JsonResponse({
            'success':           True,
            'cobro_id':          cobro.pk,
            'total_general':     float(cobro.total_general()),
            'total_boletas':     float(cobro.total_boletas()),
            'total_adicionales': float(cobro.total_adicionales()),
            'redondeo':          float(cobro.total_redondeo()),
            'pagos':             totales_por_metodo,
            'fecha':             timezone.localtime(cobro.fecha_cierre).strftime('%d/%m/%Y %H:%M'),
        })


# ═══════════════════════════════════════════════════════════
# ELIMINACIÓN DE COBROS
#
# Caja Grande y Ganancias salen de los totales GUARDADOS en cada cierre
# diario (ver views_caja_grande / views_ganancias), así que borrar cobros
# de turnos ya consolidados (limpieza del historial) no cambia esos
# números. Los cobros de turnos sin consolidar sí cuentan en vivo: al
# borrarlos se vuelve a calcular la diferencia del turno (si está cerrado)
# y el redondeo de las recaudaciones de esos días.
# ═══════════════════════════════════════════════════════════

def _ajustar_extracciones_caja_grande(cobro, extraccion_total: Decimal):
    """Lo cubierto con Caja Grande para un cobro nunca supera su extracción."""
    registros = list(ExtraccionCajaGrande.objects.filter(cobro=cobro).order_by('-fecha', '-pk'))
    exceso = sum((r.monto for r in registros), Decimal('0')) - extraccion_total
    for r in registros:
        if exceso <= 0:
            break
        quita = min(r.monto, exceso)
        if quita == r.monto:
            r.delete()
        else:
            r.monto -= quita
            r.save(update_fields=['monto'])
        exceso -= quita


def eliminar_cobros(qs) -> int:
    """Borra los cobros del queryset dejando caja y recaudaciones cuadradas. Devuelve cuántos."""
    from .views_recaudaciones import recalcular_redondeo_recaudaciones

    cobros = list(Cobro.objects.filter(pk__in=qs.values('pk')).select_related('turno'))
    if not cobros:
        return 0
    sin_consolidar = [c for c in cobros if not (c.turno_id and c.turno.cierre_diario_id)]
    turnos_ids = {c.turno_id for c in sin_consolidar if c.turno_id}
    fechas = {timezone.localtime(c.fecha_cierre).date() for c in sin_consolidar if c.fecha_cierre}

    Cobro.objects.filter(pk__in=[c.pk for c in cobros]).delete()

    for turno in Turno.objects.filter(pk__in=turnos_ids):
        resincronizar_turno_cerrado(turno)
    recalcular_redondeo_recaudaciones(fechas)
    return len(cobros)


def limpiar_cobros_consolidados(anio: int, mes: int):
    """
    Borra los cobros cerrados de ese mes cuyos turnos ya tienen cierre diario.
    Devuelve (borrados, sin_consolidar_que_quedaron).
    """
    del_mes = Cobro.objects.filter(
        estado=Cobro.ESTADO_CERRADO, fecha_cierre__year=anio, fecha_cierre__month=mes)
    consolidados = del_mes.filter(turno__cierre_diario__isnull=False)
    sin_consolidar = del_mes.exclude(pk__in=consolidados.values('pk')).count()
    return eliminar_cobros(consolidados), sin_consolidar

class EliminarCobrosAjax(LoginRequiredMixin, View):
    def post(self, request):
        if not (request.user.is_staff or request.user.is_superuser):
            return JsonResponse({'error': 'Solo administradores pueden eliminar cobros.'}, status=403)

        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        if 'ids' in data:
            ids = data['ids']
            if not ids:
                return JsonResponse({'error': 'No se recibieron IDs.'}, status=400)
            ids = lista_ids(ids)
            if not ids:
                return JsonResponse({'error': 'IDs inválidos.'}, status=400)

            with transaction.atomic():
                eliminados = eliminar_cobros(Cobro.objects.filter(pk__in=ids))
            return JsonResponse({'success': True, 'eliminados': eliminados})

        if 'filtros' in data:
            filtros = data['filtros']
            if not isinstance(filtros, dict):
                return JsonResponse({'error': 'Filtros inválidos.'}, status=400)

            try:
                qs = _qs_por_filtros(filtros)
                total = qs.count()
            except (ValidationError, ValueError):
                return JsonResponse({'error': 'Alguna fecha del filtro es inválida.'}, status=400)

            if total == 0:
                return JsonResponse({'error': 'Ningún cobro coincide con los criterios indicados.'}, status=400)

            with transaction.atomic():
                eliminados = eliminar_cobros(qs)
            return JsonResponse({'success': True, 'eliminados': eliminados})

        return JsonResponse({'error': 'Parámetros inválidos. Enviá "ids" o "filtros".'}, status=400)


class PrevisualizarElimFiltroAjax(LoginRequiredMixin, View):
    def post(self, request):
        if not (request.user.is_staff or request.user.is_superuser):
            return JsonResponse({'error': 'Sin permiso.'}, status=403)

        filtros, error_json = cargar_json(request)
        if error_json:
            return error_json

        if not isinstance(filtros, dict):
            return JsonResponse({'error': 'Formato inválido.'}, status=400)

        try:
            count = _qs_por_filtros(filtros).count()
        except (ValidationError, ValueError):
            return JsonResponse({'error': 'Alguna fecha del filtro es inválida.'}, status=400)
        return JsonResponse({'count': count})


class LimpiezaAutomaticaAjax(LoginRequiredMixin, View):
    def post(self, request):
        if not (request.user.is_staff or request.user.is_superuser):
            return JsonResponse({'error': 'Sin permiso.'}, status=403)

        hoy = timezone.localdate()
        if hoy.day < 20:
            return JsonResponse({
                'error': f'La limpieza automática se activa a partir del día 20. Hoy es {hoy.day}.'
            }, status=400)

        if hoy.month == 1:
            mes_anterior  = 12
            anio_anterior = hoy.year - 1
        else:
            mes_anterior  = hoy.month - 1
            anio_anterior = hoy.year

        with transaction.atomic():
            eliminados, sin_consolidar = limpiar_cobros_consolidados(anio_anterior, mes_anterior)

        mes_nombre = [
            '', 'Enero', 'Febrero', 'Marzo', 'Abril', 'Mayo', 'Junio',
            'Julio', 'Agosto', 'Septiembre', 'Octubre', 'Noviembre', 'Diciembre'
        ][mes_anterior]

        return JsonResponse({
            'success':    True,
            'eliminados': eliminados,
            # Cobros de ese mes que NO se borraron porque su turno todavía no
            # tiene cierre diario (borrarlos cambiaría la caja y las ganancias).
            'sin_consolidar': sin_consolidar,
            'periodo':    f'{mes_nombre} {anio_anterior}',
        })