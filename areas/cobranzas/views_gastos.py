"""
views_gastos.py
Gastos del negocio (rollos térmicos, resmas, impuestos municipales, luz...)
y el balance del mes: ganancia por adicionales − gastos del negocio.

Un gasto pagado con el efectivo de la caja del turno abierto crea su propio
retiro de caja (así el cierre del turno cuadra). Ese retiro se corrige o
anula solo desde acá, nunca desde Caja.
"""
import calendar
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views import View

from core.paginacion import paginar

from .models import (CierreDiario, Cobro, GastoGanancia, GastoNegocio, ItemCobro,
                     RecaudacionDiaria, RetiroCaja, Turno)
from .permisos_cobranzas import PERM_REGISTRAR_GASTOS, sin_permiso
from .validacion import (DatoInvalido, cargar_json, controlar_largo, entero, error_400,
                         fecha_segura, parse_monto, texto)

CERO = Decimal('0')
CATEGORIAS = dict(GastoNegocio.CATEGORIAS)
MEDIOS = dict(GastoNegocio.MEDIOS)
MESES = ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto',
         'septiembre', 'octubre', 'noviembre', 'diciembre']


# ─────────────────────────────────────────────────────────────
# BALANCE DEL MES
# ─────────────────────────────────────────────────────────────

def mes_elegido(valor):
    """'2026-12' → (2026, 12). Si no es válido, el mes actual."""
    try:
        anio, mes = (int(x) for x in str(valor or '').split('-'))
        if 2000 <= anio <= 2100 and 1 <= mes <= 12:
            return anio, mes
    except (TypeError, ValueError):
        pass
    hoy = timezone.localdate()
    return hoy.year, hoy.month


def _limites_mes(anio, mes):
    inicio = date(anio, mes, 1)
    fin = date(anio, mes, calendar.monthrange(anio, mes)[1])
    tz = timezone.get_current_timezone()
    desde = timezone.make_aware(datetime.combine(inicio, datetime.min.time()), tz)
    hasta = timezone.make_aware(datetime.combine(fin + timedelta(days=1), datetime.min.time()), tz)
    return inicio, fin, desde, hasta


def balance_mes(anio, mes):
    """
    Ganancia por adicionales del mes − gastos del negocio del mes.

    Adicionales: los turnos ya consolidados se toman del total guardado en su
    cierre diario (los cobros viejos se limpian cada mes); los que todavía no
    tienen cierre, en vivo de sus cobros. Se suma el redondeo detectado en las
    recaudaciones del mes, igual que en Ganancias.
    """
    inicio, fin, desde, hasta = _limites_mes(anio, mes)
    cierres = (CierreDiario.objects.filter(fecha_desde__gte=inicio, fecha_desde__lte=fin)
               .aggregate(adi=Sum('total_adicionales'), red=Sum('total_redondeos')))
    en_vivo = (ItemCobro.objects
               .filter(Q(cobro__turno__isnull=True) | Q(cobro__turno__cierre_diario__isnull=True),
                       cobro__estado=Cobro.ESTADO_CERRADO,
                       cobro__fecha_cierre__gte=desde, cobro__fecha_cierre__lt=hasta)
               .aggregate(adi=Sum('monto_adicional'), red=Sum('monto_redondeo')))
    redondeo_rec = (RecaudacionDiaria.objects.filter(fecha__gte=inicio, fecha__lte=fin)
                    .aggregate(t=Sum('redondeo'))['t'] or CERO)

    ganancia = (cierres['adi'] or CERO) + (en_vivo['adi'] or CERO) + redondeo_rec
    redondeos = (cierres['red'] or CERO) + (en_vivo['red'] or CERO) + redondeo_rec

    gastos_qs = GastoNegocio.objects.filter(fecha__gte=inicio, fecha__lte=fin)
    gastos = gastos_qs.aggregate(t=Sum('monto'))['t'] or CERO
    por_categoria = [
        {'clave': c['categoria'], 'nombre': CATEGORIAS.get(c['categoria'], c['categoria']),
         'total': c['total'], 'cant': c['cant'],
         'pct': round(float(c['total'] / gastos * 100), 1) if gastos else 0}
        for c in gastos_qs.values('categoria').annotate(total=Sum('monto'), cant=Count('id')).order_by('-total')
    ]
    retiros_ganancias = (GastoGanancia.objects.filter(fecha__gte=inicio, fecha__lte=fin)
                         .aggregate(t=Sum('monto'))['t'] or CERO)
    neto = ganancia - gastos
    return {
        'anio': anio, 'mes': mes, 'mes_iso': f'{anio:04d}-{mes:02d}',
        'titulo': f'{MESES[mes - 1].capitalize()} {anio}',
        'desde': inicio, 'hasta': fin,
        'ganancia': ganancia,
        'adicionales': ganancia - redondeos,
        'redondeos': redondeos,
        'gastos': gastos,
        'cant_gastos': sum(c['cant'] for c in por_categoria),
        'por_categoria': por_categoria,
        'neto': neto,
        'retiros_ganancias': retiros_ganancias,
        'disponible': neto - retiros_ganancias,
    }


def total_gastos_negocio():
    return GastoNegocio.objects.aggregate(t=Sum('monto'))['t'] or CERO


# ─────────────────────────────────────────────────────────────
# PÁGINA
# ─────────────────────────────────────────────────────────────

def _gasto_dict(g):
    return {
        'id': g.pk,
        'fecha': g.fecha.isoformat(),
        'categoria': g.categoria,
        'descripcion': g.descripcion,
        'monto': str(g.monto),
        'medio_pago': g.medio_pago,
        'proveedor': g.proveedor,
        'comprobante': g.comprobante,
        'observaciones': g.observaciones,
    }


class GastosNegocioView(LoginRequiredMixin, View):
    def get(self, request):
        anio, mes = mes_elegido(request.GET.get('mes'))
        balance = balance_mes(anio, mes)
        categoria = request.GET.get('categoria', '')
        if categoria not in CATEGORIAS:
            categoria = ''

        qs = (GastoNegocio.objects
              .filter(fecha__gte=balance['desde'], fecha__lte=balance['hasta'])
              .select_related('registrado_por', 'modificado_por', 'retiro__turno'))
        if categoria:
            qs = qs.filter(categoria=categoria)
        total_filtrado = qs.aggregate(t=Sum('monto'))['t'] or CERO
        pagina = paginar(request, qs.order_by('-fecha', '-fecha_registro'))
        gastos = list(pagina.object_list)
        for g in gastos:
            g.datos = _gasto_dict(g)

        anterior = date(anio, mes, 1) - timedelta(days=1)
        siguiente = date(anio, mes, 28) + timedelta(days=4)
        hoy = timezone.localdate()
        turno = Turno.objects.filter(estado=Turno.ESTADO_ABIERTO).first()
        return render(request, 'cobranzas/gastos_negocio.html', {
            'balance': balance,
            'pagina': pagina,
            'gastos': gastos,
            'total_filtrado': total_filtrado,
            'categoria': categoria,
            'categorias': GastoNegocio.CATEGORIAS,
            'medios': GastoNegocio.MEDIOS,
            'mes_anterior': f'{anterior.year:04d}-{anterior.month:02d}',
            'mes_siguiente': (f'{siguiente.year:04d}-{siguiente.month:02d}'
                              if (siguiente.year, siguiente.month) <= (hoy.year, hoy.month) else ''),
            'hoy': hoy,
            'turno_abierto': turno,
            'puede_registrar': sin_permiso(request.user, PERM_REGISTRAR_GASTOS) is None,
            'puede_eliminar': request.user.is_staff or request.user.is_superuser,
        })


# ─────────────────────────────────────────────────────────────
# AJAX: guardar (crear o modificar) y eliminar
# ─────────────────────────────────────────────────────────────

def _datos_gasto(data):
    fecha = fecha_segura(texto(data.get('fecha')))
    if fecha is None:
        raise DatoInvalido('Indicá la fecha del gasto.')
    if fecha > timezone.localdate():
        raise DatoInvalido('La fecha no puede ser futura.')
    categoria = texto(data.get('categoria'))
    if categoria not in CATEGORIAS:
        raise DatoInvalido('Elegí una categoría.')
    descripcion = texto(data.get('descripcion'))
    if not descripcion:
        raise DatoInvalido('Indicá qué se compró o pagó.')
    medio = texto(data.get('medio_pago'))
    if medio not in MEDIOS:
        raise DatoInvalido('Elegí con qué se pagó.')
    datos = {
        'fecha': fecha, 'categoria': categoria, 'descripcion': descripcion, 'medio_pago': medio,
        'monto': parse_monto(data.get('monto'), 'Monto', estricto_positivo=True),
        'proveedor': texto(data.get('proveedor')),
        'comprobante': texto(data.get('comprobante')),
        'observaciones': texto(data.get('observaciones')),
    }
    for campo, nombre in (('descripcion', 'La descripción'), ('proveedor', 'El proveedor'),
                          ('comprobante', 'El comprobante')):
        controlar_largo(GastoNegocio, campo, datos[campo], nombre)
    return datos


def _motivo_retiro(descripcion):
    return f'Gasto del negocio: {descripcion}'[:200]


def _soltar_retiro(retiro):
    """Anula el retiro de caja de un gasto (deja de descontarse del turno)."""
    from .views_caja import resincronizar_turno_cerrado
    if retiro.turno.cierre_diario_id:
        raise DatoInvalido(f'Se pagó con la caja del turno #{retiro.turno.numero}, que ya está en un '
                           'cierre diario: no se puede cambiar el monto ni el medio de pago.')
    retiro.activo = False
    retiro.save(update_fields=['activo'])
    resincronizar_turno_cerrado(retiro.turno)


def _retiro_de_caja(usuario, datos):
    turno = Turno.objects.select_for_update().filter(estado=Turno.ESTADO_ABIERTO).first()
    if turno is None:
        raise DatoInvalido('No hay un turno abierto para sacar el efectivo de la caja. '
                           'Abrí la caja o elegí otro medio de pago.')
    return RetiroCaja.objects.create(
        turno=turno, tipo=RetiroCaja.TIPO_RETIRO, motivo=_motivo_retiro(datos['descripcion']),
        monto=datos['monto'], registrado_por=usuario, operador=usuario)


class GuardarGastoNegocioAjax(LoginRequiredMixin, View):
    def post(self, request):
        denegado = sin_permiso(request.user, PERM_REGISTRAR_GASTOS)
        if denegado:
            return denegado
        data, error_json = cargar_json(request)
        if error_json:
            return error_json
        try:
            datos = _datos_gasto(data)
            with transaction.atomic():
                gasto_id = entero(data.get('id'))
                if gasto_id:
                    gasto = (GastoNegocio.objects.select_for_update()
                             .select_related('retiro__turno').filter(pk=gasto_id).first())
                    if gasto is None:
                        return JsonResponse({'error': 'No se encontró el gasto.'}, status=404)
                    self._actualizar(request.user, gasto, datos)
                else:
                    if datos['medio_pago'] == GastoNegocio.MEDIO_CAJA:
                        # Sale del cajón de hoy: es un gasto de hoy.
                        datos['fecha'] = timezone.localdate()
                        datos['retiro'] = _retiro_de_caja(request.user, datos)
                    gasto = GastoNegocio.objects.create(registrado_por=request.user, **datos)
        except DatoInvalido as e:
            return error_400(e)
        return JsonResponse({'success': True, 'id': gasto.pk, 'gasto': _gasto_dict(gasto)})

    def _actualizar(self, usuario, gasto, datos):
        from .views_caja import resincronizar_turno_cerrado
        retiro = gasto.retiro if gasto.retiro and gasto.retiro.activo else None
        if datos['medio_pago'] == GastoNegocio.MEDIO_CAJA:
            if retiro:
                if retiro.monto != datos['monto'] and retiro.turno.cierre_diario_id:
                    raise DatoInvalido(f'Se pagó con la caja del turno #{retiro.turno.numero}, que ya '
                                       'está en un cierre diario: el monto no se puede cambiar.')
                retiro.monto = datos['monto']
                retiro.motivo = _motivo_retiro(datos['descripcion'])
                retiro.save(update_fields=['monto', 'motivo'])
                resincronizar_turno_cerrado(retiro.turno)
                datos['fecha'] = gasto.fecha   # sigue siendo el día de ese turno
            else:
                datos['fecha'] = timezone.localdate()
                retiro = _retiro_de_caja(usuario, datos)
            datos['retiro'] = retiro
        else:
            if retiro:
                _soltar_retiro(retiro)
            datos['retiro'] = None
        for campo, valor in datos.items():
            setattr(gasto, campo, valor)
        gasto.modificado_por = usuario
        gasto.save()


class EliminarGastoNegocioAjax(LoginRequiredMixin, View):
    def post(self, request):
        if not (request.user.is_staff or request.user.is_superuser):
            return JsonResponse({'error': 'Solo administradores pueden eliminar gastos.'}, status=403)
        data, error_json = cargar_json(request)
        if error_json:
            return error_json
        try:
            with transaction.atomic():
                gasto = (GastoNegocio.objects.select_for_update().select_related('retiro__turno')
                         .filter(pk=entero(data.get('id')) or 0).first())
                if gasto is None:
                    return JsonResponse({'error': 'No se encontró el gasto.'}, status=404)
                if gasto.retiro and gasto.retiro.activo:
                    _soltar_retiro(gasto.retiro)
                gasto.delete()
        except DatoInvalido as e:
            return error_400(e)
        return JsonResponse({'success': True})
