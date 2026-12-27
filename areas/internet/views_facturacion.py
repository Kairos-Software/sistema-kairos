"""
Estado de cuenta del área Internet: generación del abono mensual, cargos
extra, pagos (imputados FIFO) y suspensión por mora.
"""
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Exists, F, OuterRef, Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone

from . import servicios
from .forms import CargoForm
from .models import Abonado, Cargo, Pago
from .permisos_internet import PERM_ESTADO, PERM_FACTURACION
from .validacion import (DatoInvalido, controlar_largo, entero, error_400, errores_form, fecha_segura,
                         mes_filtro, opcion, parse_monto, texto)
from .views import _deuda_subquery
from .views_base import AjaxInternet, VistaInternet, error, ok, paginar

CERO = Decimal('0.00')


class FacturacionView(VistaInternet):
    def get(self, request):
        hoy = timezone.localdate()
        periodo = mes_filtro(request.GET.get('periodo')) or hoy.replace(day=1)
        siguiente = (periodo.replace(day=28) + timedelta(days=4)).replace(day=1)

        cargos_periodo = Cargo.objects.filter(anulado=False, periodo=periodo, tipo='abono')
        facturado = cargos_periodo.aggregate(t=Sum('monto'))['t'] or CERO
        cobrado_periodo = cargos_periodo.aggregate(t=Sum('pagado'))['t'] or CERO
        pagos_mes = Pago.objects.filter(fecha__gte=periodo, fecha__lt=siguiente)
        cobrado_mes = pagos_mes.aggregate(t=Sum('monto'))['t'] or CERO
        vencido = Cargo.objects.filter(anulado=False, fecha_vencimiento__lt=hoy, monto__gt=F('pagado'))

        morosos_qs = (Abonado.objects.select_related('cliente', 'plan')
                      .annotate(deuda=_deuda_subquery(),
                                en_mora=Exists(vencido.filter(abonado=OuterRef('pk'))))
                      .filter(en_mora=True).order_by('-deuda'))
        pagina, params = paginar(request, morosos_qs)
        facturables = Abonado.objects.filter(estado__in=Abonado.ESTADOS_FACTURABLES).count()
        return self.pagina(request, 'internet/facturacion.html', {
            'periodo': periodo, 'periodo_nombre': servicios.nombre_periodo(periodo),
            'periodo_valor': periodo.strftime('%Y-%m'),
            'facturado': facturado, 'cobrado_periodo': cobrado_periodo,
            'pct_cobrado': round(cobrado_periodo * 100 / facturado) if facturado else 0,
            'cobrado_mes': cobrado_mes, 'pagos_mes': pagos_mes.count(),
            'deuda_vencida': vencido.aggregate(t=Sum(F('monto') - F('pagado')))['t'] or CERO,
            'abonos_generados': cargos_periodo.count(), 'facturables': facturables,
            'morosos': pagina, 'params': params,
            'ultimos_pagos': Pago.objects.select_related('abonado__cliente', 'registrado_por')[:10],
            'hoy': hoy,
        })


class GenerarAbonosAjax(AjaxInternet):
    permiso = PERM_FACTURACION

    def post(self, request):
        periodo = mes_filtro(request.POST.get('periodo'))
        if not periodo:
            return error('Elegí un período válido (mes y año).')
        hoy = timezone.localdate()
        if periodo > hoy.replace(day=1) + timedelta(days=62):
            return error('Solo se puede facturar hasta el mes siguiente.')
        creados, omitidos = servicios.generar_abonos(periodo, request.user)
        return ok(mensaje=f'Se generaron {creados} abono{"s" if creados != 1 else ""} de '
                          f'{servicios.nombre_periodo(periodo)}. Omitidos: {omitidos} (ya facturados o sin servicio).')


class ProcesarMoraAjax(AjaxInternet):
    permiso = PERM_ESTADO

    def post(self, request):
        suspendidos, reactivados = servicios.procesar_mora(usuario=request.user)
        return ok(mensaje=f'Suspendidos por mora: {suspendidos}. Reactivados: {reactivados}.')


class PagoRegistrarAjax(AjaxInternet):
    permiso = PERM_FACTURACION

    def post(self, request, pk):
        ab = get_object_or_404(Abonado, pk=pk)
        try:
            monto = parse_monto(request.POST.get('monto'), 'Monto', estricto_positivo=True)
            medio = opcion(request.POST.get('medio'), Pago.MEDIOS, 'Medio de pago')
            referencia = controlar_largo(Pago, 'referencia', texto(request.POST.get('referencia')), 'Referencia')
            fecha_txt = texto(request.POST.get('fecha'))
            fecha = fecha_segura(fecha_txt)
            if fecha_txt and not fecha:
                raise DatoInvalido('Fecha: no es una fecha válida.')
            if fecha and fecha > timezone.localdate():
                raise DatoInvalido('Fecha: no puede ser futura.')
        except DatoInvalido as e:
            return error_400(e)
        servicios.registrar_pago(ab, monto, medio, request.user, fecha=fecha, referencia=referencia)
        ab.refresh_from_db()
        return ok(saldo=str(servicios.saldo(ab)), estado=ab.estado)


class PagoEliminarAjax(AjaxInternet):
    permiso = PERM_FACTURACION

    def post(self, request, pk):
        pago = get_object_or_404(Pago, pk=pk)
        ab = pago.abonado
        with transaction.atomic():
            pago.delete()
            servicios.imputar_pagos(ab)
            servicios.registrar_evento(ab, 'pago', f'Se anuló un pago de ${pago.monto} del {pago.fecha:%d/%m/%Y}.',
                                       request.user)
        return ok()


class CargoCrearAjax(AjaxInternet):
    permiso = PERM_FACTURACION

    def post(self, request, pk):
        ab = get_object_or_404(Abonado, pk=pk)
        form = CargoForm(request.POST)
        if not form.is_valid():
            return errores_form(form)
        with transaction.atomic():
            cargo = form.save(commit=False)
            cargo.abonado = ab
            cargo.creado_por = request.user
            cargo.save()
            servicios.imputar_pagos(ab)
        return ok(id=cargo.pk)


class CargoAnularAjax(AjaxInternet):
    permiso = PERM_FACTURACION

    def post(self, request, pk):
        cargo = get_object_or_404(Cargo, pk=pk)
        if cargo.anulado:
            return error('El cargo ya estaba anulado.')
        with transaction.atomic():
            cargo.anulado = True
            cargo.save(update_fields=['anulado'])
            servicios.imputar_pagos(cargo.abonado)
            servicios.registrar_evento(cargo.abonado, 'nota', f'Cargo anulado: {cargo.concepto} (${cargo.monto}).',
                                       request.user)
        return ok()
