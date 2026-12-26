"""
views_caja_grande.py
Vistas para la Caja Grande (acumulado global de todos los cierres).
Los depósitos bancarios se gestionan desde views_depositos.py.

Caja Grande = SUM(CierreDiario.total_general)
              (histórico total recaudado, sin relación directa con depósitos)
"""
from decimal import Decimal

from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Q, Sum
from django.http import JsonResponse
from django.shortcuts import render
from django.views import View

from .models import CierreDiario, DepositoBancario, ItemCobro, Cobro, ExtraccionCajaGrande


# ─────────────────────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────────────────────

def get_total_caja_grande() -> Decimal:
    """Suma de total_general de todos los CierreDiario."""
    return (
        CierreDiario.objects
        .aggregate(t=Sum('total_general'))['t'] or Decimal('0')
    )


def get_total_depositado() -> Decimal:
    """Suma de todos los depósitos bancarios registrados."""
    return (
        DepositoBancario.objects
        .aggregate(t=Sum('monto'))['t'] or Decimal('0')
    )


def _sin_consolidar(prefijo='cobro__'):
    """Filtro de cobros cerrados cuyo turno todavía no tiene cierre diario (o sin turno)."""
    return (Q(**{f'{prefijo}turno__isnull': True}) |
            Q(**{f'{prefijo}turno__cierre_diario__isnull': True}))


def get_total_extracciones() -> Decimal:
    """
    Efectivo entregado, en toda la historia, por servicios de familia EX
    (extracciones). Ese efectivo sale de lo recaudado antes de llegar
    a depositarse, así que se descuenta de "pendiente de depositar".

    Los turnos ya consolidados se toman del total GUARDADO en su cierre
    diario (así una limpieza del historial de cobros no lo cambia); los
    que todavía no tienen cierre se suman en vivo.
    """
    consolidado = CierreDiario.objects.aggregate(t=Sum('total_extracciones'))['t'] or Decimal('0')
    en_vivo = (
        ItemCobro.objects
        .filter(_sin_consolidar(), cobro__estado=Cobro.ESTADO_CERRADO,
                servicio__familia__iexact='EX')
        .aggregate(t=Sum('monto_servicio'))['t'] or Decimal('0')
    )
    return consolidado + en_vivo


def get_pendiente_caja_grande() -> Decimal:
    """
    Pendiente de depositar (mezcla efectivo y lo que ya está en el banco):
    lo recaudado, menos lo ya depositado, menos lo entregado por
    extracciones (que nunca llega a depositarse porque se le dio en mano
    al cliente). NO sirve para saber cuánto EFECTIVO hay: para eso está
    get_efectivo_caja_grande().
    """
    return get_total_caja_grande() - get_total_depositado() - get_total_extracciones()


def get_efectivo_caja_grande() -> Decimal:
    """
    Efectivo FÍSICO disponible en Caja Grande (con esto se decide si una
    extracción grande se puede cubrir).

      + efectivo cobrado en los turnos consolidados (CierreDiario.total_efectivo)
      − efectivo entregado por extracciones en esos turnos (total_extracciones)
      − efectivo físico ya depositado (DepositoBancario.monto_efectivo_fisico)
      − lo que Caja Grande ya le prestó a turnos que todavía no tienen cierre
        (ExtraccionCajaGrande). En los turnos consolidados eso ya está
        compensado dentro de total_efectivo − total_extracciones.

    Antes se usaba get_pendiente_caja_grande(), que incluye transferencias,
    débito, crédito y QR: plata que está en el banco, no en la caja, y que
    no se le puede entregar en mano a un cliente.
    """
    cierres = CierreDiario.objects.aggregate(
        efe=Sum('total_efectivo'), ext=Sum('total_extracciones'))
    depositado_efe = (DepositoBancario.objects
                      .aggregate(t=Sum('monto_efectivo_fisico'))['t'] or Decimal('0'))
    prestado = (ExtraccionCajaGrande.objects
                .filter(turno__cierre_diario__isnull=True)
                .aggregate(t=Sum('monto'))['t'] or Decimal('0'))
    return ((cierres['efe'] or Decimal('0')) - (cierres['ext'] or Decimal('0'))
            - depositado_efe - prestado)


# ─────────────────────────────────────────────────────────────
# VISTA: Caja Grande
# ─────────────────────────────────────────────────────────────

class CajaGrandeView(LoginRequiredMixin, View):
    def get(self, request):
        total_recaudado    = get_total_caja_grande()
        total_depositado   = get_total_depositado()
        total_extracciones = get_total_extracciones()
        pendiente           = total_recaudado - total_depositado - total_extracciones

        cant_cierres   = CierreDiario.objects.count()
        cant_depositos = DepositoBancario.objects.count()

        def _dep_ent(ent):
            return (DepositoBancario.objects.filter(entidad=ent)
                    .aggregate(t=Sum('monto'))['t'] or Decimal('0'))
        depositos_pf = _dep_ent(DepositoBancario.ENTIDAD_PAGOFACIL)
        depositos_rp = _dep_ent(DepositoBancario.ENTIDAD_RAPIPAGO)
        depositos_wu = _dep_ent(DepositoBancario.ENTIDAD_WESTERN_UNION)

        ultimos_cierres = (
            CierreDiario.objects
            .select_related('realizado_por')[:8]
        )

        extracciones_caja_grande = (
            ExtraccionCajaGrande.objects
            .select_related('cobro', 'turno')[:15]
        )
        cant_extracciones_cg = ExtraccionCajaGrande.objects.count()

        return render(request, 'cobranzas/caja_grande.html', {
            'total_recaudado':          total_recaudado,
            'total_depositado':         total_depositado,
            'total_extracciones':       total_extracciones,
            'pendiente':                pendiente,
            'efectivo_disponible':      get_efectivo_caja_grande(),
            'cant_cierres':             cant_cierres,
            'cant_depositos':           cant_depositos,
            'depositos_pf':             depositos_pf,
            'depositos_rp':             depositos_rp,
            'depositos_wu':             depositos_wu,
            'ultimos_cierres':          ultimos_cierres,
            'extracciones_caja_grande': extracciones_caja_grande,
            'cant_extracciones_cg':     cant_extracciones_cg,
        })


# ─────────────────────────────────────────────────────────────
# AJAX: estado de caja grande
# ─────────────────────────────────────────────────────────────

class EstadoCajaGrandeAjax(LoginRequiredMixin, View):
    def get(self, request):
        total = get_total_caja_grande()
        dep   = get_total_depositado()
        ext   = get_total_extracciones()
        return JsonResponse({
            'total_recaudado':    float(total),
            'total_depositado':   float(dep),
            'total_extracciones': float(ext),
            'pendiente':          float(total - dep - ext),
            'efectivo_disponible': float(get_efectivo_caja_grande()),
        })