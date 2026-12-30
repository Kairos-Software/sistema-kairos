"""
views_ganancias.py
Ganancias por adicionales: total ganado (suma de ItemCobro.monto_adicional
de cobros cerrados), gastos/retiros registrados por persona, y saldo
disponible = ganado - gastado.
"""
import json
from decimal import Decimal, InvalidOperation

from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.db.models import Q, Sum, Count
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views import View

from core.models import Usuario

from .validacion import (cargar_json, texto, entero, fecha_segura, parse_monto, DatoInvalido, controlar_largo, error_400)
from .models import CierreDiario, Cobro, ItemCobro, GastoGanancia, RecaudacionDiaria
from .permisos_cobranzas import PERM_REGISTRAR_GASTOS, sin_permiso


# ─────────────────────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────────────────────

def _sin_consolidar():
    """Ítems de cobros cuyo turno todavía no tiene cierre diario (o sin turno)."""
    return Q(cobro__turno__isnull=True) | Q(cobro__turno__cierre_diario__isnull=True)


def _sumar_adicionales(campo_item: str, campo_cierre: str) -> Decimal:
    """
    Turnos consolidados → total GUARDADO en su cierre diario (así la limpieza
    mensual del historial de cobros no hace bajar las ganancias).
    Turnos sin cierre → suma en vivo de sus cobros.
    """
    consolidado = CierreDiario.objects.aggregate(t=Sum(campo_cierre))['t'] or Decimal('0')
    en_vivo = (
        ItemCobro.objects
        .filter(_sin_consolidar(), cobro__estado=Cobro.ESTADO_CERRADO)
        .aggregate(t=Sum(campo_item))['t'] or Decimal('0')
    )
    return consolidado + en_vivo


def _ganado_total() -> Decimal:
    """Suma de todos los adicionales de cobros cerrados (todo el historial)."""
    return _sumar_adicionales('monto_adicional', 'total_adicionales')


def _gastado_total() -> Decimal:
    return GastoGanancia.objects.aggregate(t=Sum('monto'))['t'] or Decimal('0')


def _totales() -> dict:
    # Redondeo que quedó cargado DENTRO de las facturas (no en el adicional) y
    # se detectó con el ticket de cada recaudación: también es ganancia.
    redondeo_recaudaciones = (
        RecaudacionDiaria.objects.aggregate(t=Sum('redondeo'))['t'] or Decimal('0')
    )
    from .views_gastos import total_gastos_negocio
    ganado  = _ganado_total() + redondeo_recaudaciones
    gastado = _gastado_total()
    gastos_negocio = total_gastos_negocio()
    saldo   = ganado - gastado - gastos_negocio
    # Parte de 'ganado' que vino de redondear el total cobrado. La de los
    # cobros ya está incluida en monto_adicional: es solo informativa.
    redondeos = _sumar_adicionales('monto_redondeo', 'total_redondeos') + redondeo_recaudaciones
    return {
        'ganado':      ganado,
        'gastado':     gastado,
        'gastos_negocio': gastos_negocio,
        'saldo':       saldo,
        'redondeos':   redondeos,
        'adicionales': ganado - redondeos,   # adicional propio, sin redondeos
    }


def _por_persona():
    return (
        GastoGanancia.objects
        .values('persona')
        .annotate(total=Sum('monto'), cantidad=Count('id'))
        .order_by('-total')
    )


def _gasto_as_dict(g: GastoGanancia) -> dict:
    return {
        'id':             g.pk,
        'fecha':          g.fecha.strftime('%d/%m/%Y'),
        'fecha_iso':      str(g.fecha),
        'persona':        g.persona,
        'motivo':         g.motivo,
        'monto':          float(g.monto),
        'observaciones':  g.observaciones or '',
        'registrado_por': (
            g.registrado_por.get_full_name() or g.registrado_por.username
            if g.registrado_por else '—'
        ),
    }


ORDENES = {
    'fecha_desc': ('-fecha', '-fecha_registro'),
    'fecha_asc':  ('fecha', 'fecha_registro'),
    'monto_desc': ('-monto',),
    'monto_asc':  ('monto',),
}


def _sugerencias_persona():
    """
    Nombres para el autocompletado del campo "persona" (que sigue siendo
    texto libre, no un FK): combina las personas ya usadas en gastos
    anteriores con los usuarios activos del sistema, por si la persona
    que retira plata también es alguien con cuenta en Kairos.
    """
    previas = set(
        GastoGanancia.objects.exclude(persona='').values_list('persona', flat=True)
    )
    usuarios = {
        u.get_full_name()
        for u in Usuario.objects.filter(is_active=True)
    }
    return sorted(previas | usuarios, key=str.lower)


def _gastos_filtrados(persona: str = '', desde=None, hasta=None, orden: str = 'fecha_desc'):
    qs = GastoGanancia.objects.select_related('registrado_por')
    if persona:
        qs = qs.filter(persona=persona)
    if desde:
        qs = qs.filter(fecha__gte=desde)
    if hasta:
        qs = qs.filter(fecha__lte=hasta)
    return qs.order_by(*ORDENES.get(orden, ORDENES['fecha_desc']))


# ─────────────────────────────────────────────────────────────
# VISTA PRINCIPAL
# ─────────────────────────────────────────────────────────────

class GananciasView(LoginRequiredMixin, View):
    def get(self, request):
        totales    = _totales()
        por_persona = list(_por_persona())
        gastos = _gastos_filtrados()[:30]
        personas_previas = _sugerencias_persona()

        totales_json = {k: float(v) for k, v in totales.items()}

        return render(request, 'cobranzas/ganancias.html', {
            'totales':          totales,
            'totales_json':     totales_json,
            'por_persona':      por_persona,
            'gastos':           gastos,
            'personas_previas': personas_previas,
            'hoy':              timezone.localdate(),
        })


# ─────────────────────────────────────────────────────────────
# AJAX: registrar gasto
# ─────────────────────────────────────────────────────────────

class RegistrarGastoAjax(LoginRequiredMixin, View):
    def post(self, request):
        denegado = sin_permiso(request.user, PERM_REGISTRAR_GASTOS)
        if denegado:
            return denegado
        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        fecha_raw = texto(data.get('fecha'))
        if not fecha_raw:
            return JsonResponse({'error': 'La fecha es obligatoria.'}, status=400)
        fecha = fecha_segura(fecha_raw)
        if fecha is None:
            return JsonResponse({'error': 'Fecha inválida. Usá el formato AAAA-MM-DD.'}, status=400)
        if fecha > timezone.localdate():
            return JsonResponse({'error': 'La fecha no puede ser futura.'}, status=400)

        persona = texto(data.get('persona'))
        if not persona:
            return JsonResponse({'error': 'Indicá quién usó el dinero.'}, status=400)

        motivo = texto(data.get('motivo'))
        if not motivo:
            return JsonResponse({'error': 'Indicá para qué se usó.'}, status=400)

        try:
            monto = parse_monto(data.get('monto'), 'Monto', estricto_positivo=True)
        except DatoInvalido as e:
            return error_400(e)

        observaciones = texto(data.get('observaciones'))
        try:
            controlar_largo(GastoGanancia, 'persona', persona, 'La persona')
            controlar_largo(GastoGanancia, 'motivo', motivo, 'El motivo')
        except DatoInvalido as e:
            return error_400(e)

        with transaction.atomic():
            gasto = GastoGanancia.objects.create(
                fecha=fecha,
                persona=persona,
                motivo=motivo,
                monto=monto,
                observaciones=observaciones,
                registrado_por=request.user,
            )

        totales = _totales()

        return JsonResponse({
            'success':     True,
            'gasto':       _gasto_as_dict(gasto),
            'ganado':      float(totales['ganado']),
            'gastado':     float(totales['gastado']),
            'saldo':       float(totales['saldo']),
            'por_persona': list(_por_persona()),
        })


# ─────────────────────────────────────────────────────────────
# AJAX: listar gastos con filtro (persona, rango de fechas) y orden
# ─────────────────────────────────────────────────────────────

class ListarGastosAjax(LoginRequiredMixin, View):
    """
    GET ?persona=&desde=&hasta=&orden=fecha_desc|fecha_asc|monto_desc|monto_asc
    Devuelve los gastos que matchean, más la suma total del subconjunto
    filtrado (para mostrar "N gastos por $X" arriba de la tabla).
    """
    def get(self, request):
        persona = request.GET.get('persona', '').strip()
        orden   = request.GET.get('orden', 'fecha_desc').strip()
        if orden not in ORDENES:
            orden = 'fecha_desc'

        desde = fecha_segura(request.GET.get('desde'))
        hasta = fecha_segura(request.GET.get('hasta'))

        qs = _gastos_filtrados(persona=persona, desde=desde, hasta=hasta, orden=orden)
        total_filtrado = qs.aggregate(t=Sum('monto'))['t'] or Decimal('0')

        return JsonResponse({
            'gastos':         [_gasto_as_dict(g) for g in qs[:200]],
            'cantidad':       qs.count(),
            'total_filtrado': float(total_filtrado),
        })


# ─────────────────────────────────────────────────────────────
# AJAX: eliminar gasto (solo staff/superuser)
# ─────────────────────────────────────────────────────────────

class EliminarGastoAjax(LoginRequiredMixin, View):
    def post(self, request):
        if not (request.user.is_staff or request.user.is_superuser):
            return JsonResponse(
                {'error': 'Solo administradores pueden eliminar gastos.'},
                status=403
            )

        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        gasto_id = entero(data.get('id'))
        if not gasto_id:
            return JsonResponse({'error': 'No se recibió el ID.'}, status=400)

        with transaction.atomic():
            eliminados, _ = GastoGanancia.objects.filter(pk=gasto_id).delete()

        if not eliminados:
            return JsonResponse({'error': 'No se encontró el gasto.'}, status=404)

        totales = _totales()
        return JsonResponse({
            'success':     True,
            'ganado':      float(totales['ganado']),
            'gastado':     float(totales['gastado']),
            'saldo':       float(totales['saldo']),
            'por_persona': list(_por_persona()),
        })
