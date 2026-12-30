"""
views_caja.py
Vistas para la gestión de turnos, apertura/cierre de caja,
retiros y cierre diario.
"""
import json
import csv
from decimal import Decimal
from datetime import date, timedelta

from django.http import JsonResponse, HttpResponse
from django.shortcuts import render, get_object_or_404
from django.contrib.auth.mixins import LoginRequiredMixin
from django.views import View
from django.utils import timezone
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Sum, Q, Value, DecimalField, Subquery, OuterRef
from django.db.models.functions import Coalesce

from core.models import Usuario
from core.paginacion import paginar
from core.resumen import armar_resumen, pesos, serie_diaria
from .validacion import (cargar_json, texto, entero, fecha_filtro, numero_filtro, parse_monto, DatoInvalido, controlar_largo, error_400, lista_ids)
from .models import Turno, RetiroCaja, Cobro, PagoCobro, CierreDiario, ItemCobro
from .permisos_cobranzas import (
    PERM_OPERAR_CAJA, PERM_REABRIR_CAJA, PERM_CIERRE_CAJA, sin_permiso,
)


# ─────────────────────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────────────────────

def get_turno_abierto():
    """Devuelve el turno abierto actual o None."""
    return Turno.objects.filter(estado=Turno.ESTADO_ABIERTO).first()


def tipo_diferencia(diferencia):
    if diferencia > 0:
        return Turno.TIPO_DIF_SOBRANTE
    if diferencia < 0:
        return Turno.TIPO_DIF_FALTANTE
    return Turno.TIPO_DIF_SIN_DIF


def efectivo_esperado_periodo(turnos):
    """
    Efectivo que tiene que haber en el cajón al hacer el cierre diario de
    esos turnos (ordenados por apertura).

        Σ esperado de cada turno  −  Σ contado al cerrar cada turno, menos el último

    Antes se usaba "fondo del 1er turno + movimientos de todos", que supone
    que cada turno abre con exactamente lo que dejó el anterior. Si entre
    turnos se agregó o sacó efectivo (el turno 2 abrió con otro fondo), eso
    aparecía como sobrante o faltante falso. Con esta fórmula, cuando el
    cajón queda como lo dejó el último turno, la diferencia del cierre es la
    suma de las diferencias de los turnos.
    """
    turnos = list(turnos)
    if not turnos:
        return Decimal('0')
    esperado = sum((t.efectivo_esperado() for t in turnos), Decimal('0'))
    contado_intermedio = sum(
        ((t.efectivo_declarado if t.efectivo_declarado is not None else t.efectivo_esperado())
         for t in turnos[:-1]),
        Decimal('0'))
    return esperado - contado_intermedio


def resincronizar_turno_cerrado(turno):
    """
    Un turno cerrado guarda su efectivo del sistema y su diferencia contra
    lo declarado. Si después se corrige o borra un cobro suyo, esos números
    se recalculan para que sigan coincidiendo con los cobros. No hace nada
    con turnos abiertos (se calculan en vivo) ni consolidados (no se tocan).
    """
    if (turno is None or turno.estado != Turno.ESTADO_CERRADO
            or turno.cierre_diario_id or turno.efectivo_declarado is None):
        return
    turno.total_efectivo_sistema = turno.total_efectivo()
    turno.diferencia = turno.efectivo_declarado - turno.efectivo_esperado()
    turno.tipo_diferencia = tipo_diferencia(turno.diferencia)
    turno.save(update_fields=['total_efectivo_sistema', 'diferencia', 'tipo_diferencia'])


def _resumen_turno(turno):
    """Devuelve un dict con todos los totales del turno."""
    tot_efe   = float(turno.total_efectivo())
    tot_ret   = float(turno.total_retiros())
    tot_ing   = float(turno.total_ingresos())
    tot_ext   = float(turno.total_extracciones())
    tot_bol   = float(turno.total_boletas())
    tot_adi   = float(turno.total_adicionales())
    retiros = [
        {
            'id':     r.pk,
            'tipo':   r.tipo,
            'motivo': r.motivo,
            'monto':  float(r.monto),
            'fecha':  timezone.localtime(r.fecha).strftime('%d/%m/%Y %H:%M'),
            'operador_id': r.operador_efectivo.pk if r.operador_efectivo else None,
            'operador':    r.operador_nombre,
            'descontar_sueldo': r.descontar_sueldo,
            'destino': r.destino,
            'gasto_negocio': _es_gasto_negocio(r),
        }
        for r in (turno.retiros.filter(activo=True)
                  .select_related('operador', 'registrado_por', 'gasto_negocio').order_by('fecha'))
    ]
    return {
        'id':                   turno.pk,
        'numero':               turno.numero,
        'estado':               turno.estado,
        'cajero':               str(turno.cajero),
        'fecha_apertura':       timezone.localtime(turno.fecha_apertura).strftime('%d/%m/%Y %H:%M'),
        'monto_inicial':        float(turno.monto_inicial),
        'total_efectivo':       tot_efe,
        'total_transferencia':  float(turno.total_transferencia()),
        'total_debito':         float(turno.total_debito()),
        'total_credito':        float(turno.total_credito()),
        'total_qr':             float(turno.total_qr()),
        'total_cuenta_operador': float(turno.total_cuenta_operador()),
        'total_retiros':        tot_ret,
        'total_retiros_dep_pf': float(turno.total_retiros_deposito(RetiroCaja.DESTINO_DEP_PF)),
        'total_retiros_dep_rp': float(turno.total_retiros_deposito(RetiroCaja.DESTINO_DEP_RP)),
        'total_ingresos':       tot_ing,
        'total_extracciones':   tot_ext,
        'total_general':        float(turno.total_general()),
        'total_boletas':        tot_bol,
        'total_adicionales':    tot_adi,
        'total_facturado':      tot_bol + tot_adi,
        # Ya incluido en total_adicionales: solo informa qué parte fue redondeo.
        'total_redondeos':      float(turno.total_redondeos()),
        'efectivo_esperado':    float(turno.efectivo_esperado()),
        'cant_cobros':          turno.cobros.filter(estado=Cobro.ESTADO_CERRADO).count(),
        'retiros':              retiros,
    }


# ─────────────────────────────────────────────────────────────
# VISTA PRINCIPAL: página de caja
# ─────────────────────────────────────────────────────────────

class CajaView(LoginRequiredMixin, View):
    def get(self, request):
        turno_abierto = get_turno_abierto()
        return render(request, 'cobranzas/caja.html', {
            'turno_abierto': turno_abierto,
            'operadores': [{'id': u.pk, 'nombre': u.get_full_name() or u.username} for u in operadores_caja()],
        })


# ─────────────────────────────────────────────────────────────
# AJAX: estado actual de la caja
# ─────────────────────────────────────────────────────────────

class EstadoCajaAjax(LoginRequiredMixin, View):
    def get(self, request):
        turno = get_turno_abierto()
        if turno:
            return JsonResponse({'abierta': True, 'turno': _resumen_turno(turno)})
        return JsonResponse({'abierta': False, 'turno': None})


# ─────────────────────────────────────────────────────────────
# AJAX: abrir caja (crea un turno nuevo)
# ─────────────────────────────────────────────────────────────

class AbrirCajaAjax(LoginRequiredMixin, View):
    def post(self, request):
        denegado = sin_permiso(request.user, PERM_OPERAR_CAJA)
        if denegado:
            return denegado
        if get_turno_abierto():
            return JsonResponse(
                {'error': 'Ya hay un turno abierto. Cerralo antes de abrir uno nuevo.'},
                status=400
            )

        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        try:
            monto_inicial = parse_monto(data.get('monto_inicial'), 'Monto inicial', estricto_positivo=False)
        except DatoInvalido as e:
            return error_400(e)

        try:
            with transaction.atomic():
                turno = Turno.objects.create(
                    cajero=request.user,
                    monto_inicial=monto_inicial,
                    estado=Turno.ESTADO_ABIERTO,
                )
        except IntegrityError:
            # Otra persona abrió la caja en el mismo momento (la base no permite
            # dos turnos abiertos).
            return JsonResponse(
                {'error': 'Ya hay un turno abierto. Cerralo antes de abrir uno nuevo.'},
                status=400
            )

        return JsonResponse({'success': True, 'turno': _resumen_turno(turno)})


# ─────────────────────────────────────────────────────────────
# AJAX: cerrar turno
# ─────────────────────────────────────────────────────────────

class CerrarTurnoAjax(LoginRequiredMixin, View):
    def post(self, request):
        denegado = sin_permiso(request.user, PERM_OPERAR_CAJA)
        if denegado:
            return denegado
        turno = get_turno_abierto()
        if not turno:
            return JsonResponse({'error': 'No hay turno abierto.'}, status=400)

        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        try:
            efectivo_declarado = parse_monto(data.get('efectivo_declarado'), 'Efectivo declarado', estricto_positivo=False)
        except DatoInvalido as e:
            return error_400(e)

        with transaction.atomic():
            # Bloquea el turno: si justo se está guardando un cobro o un
            # movimiento, el cierre espera a que termine y lo cuenta; y dos
            # cierres simultáneos no pueden cerrar el mismo turno dos veces.
            turno = Turno.objects.select_for_update().get(pk=turno.pk)
            if turno.estado != Turno.ESTADO_ABIERTO:
                return JsonResponse({'error': 'El turno ya fue cerrado.'}, status=400)
            tot_efe   = turno.total_efectivo()
            tot_ret   = turno.total_retiros()
            ef_esperado = turno.efectivo_esperado()
            diferencia  = efectivo_declarado - ef_esperado
            tipo_dif    = tipo_diferencia(diferencia)

            turno.estado                  = Turno.ESTADO_CERRADO
            turno.fecha_cierre            = timezone.now()
            turno.efectivo_declarado      = efectivo_declarado
            turno.total_efectivo_sistema  = tot_efe
            turno.diferencia              = diferencia
            turno.tipo_diferencia         = tipo_dif
            turno.save()

        tot_bol = float(turno.total_boletas())
        tot_adi = float(turno.total_adicionales())
        return JsonResponse({
            'success':             True,
            'numero':              turno.numero,
            'efectivo_esperado':   float(ef_esperado),
            'efectivo_declarado':  float(efectivo_declarado),
            'diferencia':          float(diferencia),
            'tipo_diferencia':     turno.get_tipo_diferencia_display(),
            'total_general':       float(turno.total_general()),
            'total_boletas':       tot_bol,
            'total_adicionales':   tot_adi,
            'total_redondeos':     float(turno.total_redondeos()),
            'total_facturado':     tot_bol + tot_adi,
        })


# ─────────────────────────────────────────────────────────────
# AJAX: reabrir un turno cerrado
# ─────────────────────────────────────────────────────────────

class ReabrirTurnoAjax(LoginRequiredMixin, View):
    """
    Reabre un turno cerrado siempre que:
      - No tenga cierre diario asignado (ya consolidado = intocable).
      - No haya otro turno abierto en este momento.

    Al reabrir se limpian los campos de cierre (fecha_cierre,
    efectivo_declarado, total_efectivo_sistema, diferencia,
    tipo_diferencia) y el estado vuelve a ABIERTO.
    Los cobros y retiros del turno quedan intactos.
    """
    def post(self, request):
        denegado = sin_permiso(request.user, PERM_REABRIR_CAJA)
        if denegado:
            return denegado
        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        try:
            turno_id = int(data.get('turno_id'))
        except (TypeError, ValueError, AttributeError):
            return JsonResponse({'error': 'turno_id requerido'}, status=400)

        turno = get_object_or_404(Turno, pk=turno_id)

        # Validaciones de negocio
        if turno.estado == Turno.ESTADO_ABIERTO:
            return JsonResponse({'error': 'El turno ya está abierto.'}, status=400)

        if turno.cierre_diario_id:
            return JsonResponse(
                {'error': (
                    f'El turno #{turno.numero} ya fue incluido en el Cierre #{turno.cierre_diario_id} '
                    f'y no puede reabrirse. El cierre diario consolida los datos de forma definitiva.'
                )},
                status=400
            )

        if get_turno_abierto():
            return JsonResponse(
                {'error': 'Ya hay un turno abierto. Cerralo antes de reabrir otro.'},
                status=400
            )

        # Solo el último turno y solo el mismo día: los cobros nuevos toman la
        # fecha de apertura del turno para el cierre diario, así que reabrir uno
        # viejo los mandaría a un día que ya pasó (o los mezclaría con turnos
        # posteriores). Para corregir un cobro de un turno cerrado alcanza con
        # editarlo desde el historial.
        ultimo_numero = Turno.objects.order_by('-numero').values_list('numero', flat=True).first()
        if turno.numero != ultimo_numero:
            return JsonResponse(
                {'error': f'Solo se puede reabrir el último turno (#{ultimo_numero}). Para corregir '
                          f'un cobro del turno #{turno.numero}, editalo desde el historial de cobros.'},
                status=400
            )
        if timezone.localtime(turno.fecha_apertura).date() != timezone.localdate():
            return JsonResponse(
                {'error': f'El turno #{turno.numero} es de otro día. Abrí un turno nuevo; para '
                          f'corregir un cobro de ese turno, editalo desde el historial de cobros.'},
                status=400
            )

        try:
            with transaction.atomic():
                turno.estado                 = Turno.ESTADO_ABIERTO
                turno.fecha_cierre           = None
                turno.efectivo_declarado     = None
                turno.total_efectivo_sistema = None
                turno.diferencia             = None
                turno.tipo_diferencia        = None
                turno.save()
        except IntegrityError:
            return JsonResponse(
                {'error': 'Ya hay un turno abierto. Cerralo antes de reabrir otro.'},
                status=400
            )

        return JsonResponse({
            'success': True,
            'turno_id': turno.pk,
            'numero': turno.numero,
        })


# ─────────────────────────────────────────────────────────────
# AJAX: registrar movimiento de caja (retiro o ingreso)
# ─────────────────────────────────────────────────────────────

def _es_gasto_negocio(retiro):
    """El retiro lo creó un gasto del negocio pagado con la caja del turno."""
    try:
        return retiro.gasto_negocio is not None
    except RetiroCaja.gasto_negocio.RelatedObjectDoesNotExist:
        return False


def _destino_elegido(data, tipo):
    """'' (retiro común) o para qué depósito se sacó la plata. Un ingreso no tiene destino."""
    destino = texto(data.get('destino'))
    if destino not in dict(RetiroCaja.DESTINOS):
        raise DatoInvalido('Destino del retiro inválido.')
    return destino if tipo == RetiroCaja.TIPO_RETIRO else RetiroCaja.DESTINO_COMUN


def _motivo_movimiento(data, destino):
    """El motivo es obligatorio, salvo en un retiro para depósito (se completa solo)."""
    motivo = texto(data.get('motivo'))
    if not motivo and destino:
        motivo = f'Retiro para depósito {RetiroCaja.DESTINO_ENTIDAD_NOMBRE[destino]}'
    if not motivo:
        raise DatoInvalido('El motivo es obligatorio.')
    controlar_largo(RetiroCaja, 'motivo', motivo, 'El motivo')
    return motivo


def _respuesta_movimiento(retiro, turno):
    return JsonResponse({
        'success':           True,
        'retiro_id':         retiro.pk,
        'tipo':              retiro.tipo,
        'monto':             float(retiro.monto),
        'motivo':            retiro.motivo,
        'operador_id':       retiro.operador_efectivo.pk if retiro.operador_efectivo else None,
        'operador':          retiro.operador_nombre,
        'descontar_sueldo':  retiro.descontar_sueldo,
        'destino':           retiro.destino,
        'gasto_negocio':     False,
        'fecha':             timezone.localtime(retiro.fecha).strftime('%d/%m/%Y %H:%M'),
        'efectivo_esperado': float(turno.efectivo_esperado()),
        'total_retiros':     float(turno.total_retiros()),
        'total_retiros_dep_pf': float(turno.total_retiros_deposito(RetiroCaja.DESTINO_DEP_PF)),
        'total_retiros_dep_rp': float(turno.total_retiros_deposito(RetiroCaja.DESTINO_DEP_RP)),
        'total_ingresos':    float(turno.total_ingresos()),
    })


ERROR_GASTO_NEGOCIO = ('Este retiro es un gasto del negocio pagado con la caja: '
                       'modificalo o eliminalo desde "Gastos del negocio".')


def operadores_caja():
    """Usuarios que pueden figurar como operador de un movimiento de caja."""
    return Usuario.objects.filter(is_active=True).order_by('first_name', 'last_name', 'username')


def _operador_elegido(data, usuario):
    """Operador elegido en el formulario; si no se eligió, el usuario que registra."""
    valor = data.get('operador')
    if valor in (None, ''):
        return usuario
    pk = entero(valor)
    operador = Usuario.objects.filter(pk=pk, is_active=True).first() if pk else None
    if operador is None:
        raise DatoInvalido('El usuario / operador elegido no existe o está inactivo.')
    return operador


class RetiroCajaAjax(LoginRequiredMixin, View):
    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and request.method in ('POST', 'PUT', 'DELETE'):
            denegado = sin_permiso(request.user, PERM_OPERAR_CAJA)
            if denegado:
                return denegado
        return super().dispatch(request, *args, **kwargs)

    def post(self, request):
        turno = get_turno_abierto()
        if not turno:
            return JsonResponse({'error': 'No hay turno abierto.'}, status=400)

        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        tipo = texto(data.get('tipo')) or RetiroCaja.TIPO_RETIRO
        if tipo not in (RetiroCaja.TIPO_RETIRO, RetiroCaja.TIPO_INGRESO):
            return JsonResponse({'error': 'Tipo de movimiento inválido.'}, status=400)

        try:
            destino = _destino_elegido(data, tipo)
            motivo = _motivo_movimiento(data, destino)
            monto = parse_monto(data.get('monto'), 'Monto', estricto_positivo=True)
            operador = _operador_elegido(data, request.user)
        except DatoInvalido as e:
            return error_400(e)

        with transaction.atomic():
            # Si el turno se cerró mientras tanto, el movimiento no puede
            # quedar colgado de un turno ya cerrado (no entraría en su cierre).
            turno = Turno.objects.select_for_update().get(pk=turno.pk)
            if turno.estado != Turno.ESTADO_ABIERTO:
                return JsonResponse({'error': 'No hay turno abierto.'}, status=400)
            retiro = RetiroCaja.objects.create(
                turno=turno,
                tipo=tipo,
                motivo=motivo,
                monto=monto,
                registrado_por=request.user,
                operador=operador,
                # Solo un retiro común puede ser adelanto de sueldo (un ingreso
                # o la plata para un depósito, no).
                descontar_sueldo=(bool(data.get('descontar_sueldo')) and tipo == RetiroCaja.TIPO_RETIRO
                                  and not destino),
                destino=destino,
            )

        return _respuesta_movimiento(retiro, turno)

    def put(self, request):
        """Edita un movimiento (retiro o ingreso) ya registrado, por si el cajero se equivocó."""
        turno = get_turno_abierto()
        if not turno:
            return JsonResponse({'error': 'No hay turno abierto.'}, status=400)

        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        tipo = texto(data.get('tipo')) or RetiroCaja.TIPO_RETIRO
        if tipo not in (RetiroCaja.TIPO_RETIRO, RetiroCaja.TIPO_INGRESO):
            return JsonResponse({'error': 'Tipo de movimiento inválido.'}, status=400)

        retiro = get_object_or_404(RetiroCaja, pk=entero(data.get('id')) or 0, turno=turno, activo=True)
        if _es_gasto_negocio(retiro):
            return JsonResponse({'error': ERROR_GASTO_NEGOCIO}, status=400)
        try:
            # Si no se manda destino, se mantiene el que tenía.
            destino = (_destino_elegido(data, tipo) if 'destino' in data
                       else (retiro.destino if tipo == RetiroCaja.TIPO_RETIRO else ''))
            motivo = _motivo_movimiento(data, destino)
            monto = parse_monto(data.get('monto'), 'Monto', estricto_positivo=True)
        except DatoInvalido as e:
            return error_400(e)

        try:
            # Si no se manda operador, se mantiene el que tenía.
            operador = (_operador_elegido(data, request.user) if data.get('operador') not in (None, '')
                        else retiro.operador_efectivo)
        except DatoInvalido as e:
            return error_400(e)
        retiro.tipo     = tipo
        retiro.motivo   = motivo
        retiro.monto    = monto
        retiro.operador = operador
        if 'descontar_sueldo' in data:
            retiro.descontar_sueldo = bool(data.get('descontar_sueldo'))
        retiro.destino = destino
        if tipo != RetiroCaja.TIPO_RETIRO or destino:
            retiro.descontar_sueldo = False
        retiro.save()

        return _respuesta_movimiento(retiro, turno)

    def delete(self, request):
        """Anula un movimiento (retiro o ingreso) por su ID."""
        turno = get_turno_abierto()
        if not turno:
            return JsonResponse({'error': 'No hay turno abierto.'}, status=400)

        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        retiro = get_object_or_404(RetiroCaja, pk=entero(data.get('id')) or 0, turno=turno)
        if _es_gasto_negocio(retiro):
            return JsonResponse({'error': ERROR_GASTO_NEGOCIO}, status=400)
        retiro.activo = False
        retiro.save()

        return JsonResponse({
            'success':           True,
            'efectivo_esperado': float(turno.efectivo_esperado()),
            'total_retiros':     float(turno.total_retiros()),
            'total_retiros_dep_pf': float(turno.total_retiros_deposito(RetiroCaja.DESTINO_DEP_PF)),
            'total_retiros_dep_rp': float(turno.total_retiros_deposito(RetiroCaja.DESTINO_DEP_RP)),
            'total_ingresos':    float(turno.total_ingresos()),
        })


# ─────────────────────────────────────────────────────────────
# AJAX: previsualizar cierre diario (sin guardar)
# ─────────────────────────────────────────────────────────────

class PrevisualizarCierreDiarioAjax(LoginRequiredMixin, View):
    def post(self, request):
        denegado = sin_permiso(request.user, PERM_CIERRE_CAJA)
        if denegado:
            return denegado
        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        desde_str = texto(data.get('desde'))
        hasta_str = texto(data.get('hasta'))

        if not desde_str or not hasta_str:
            return JsonResponse({'error': 'Las fechas desde y hasta son obligatorias.'}, status=400)

        try:
            desde = date.fromisoformat(desde_str)
            hasta = date.fromisoformat(hasta_str)
        except ValueError:
            return JsonResponse({'error': 'Formato de fecha inválido. Usá YYYY-MM-DD.'}, status=400)

        if desde > hasta:
            return JsonResponse({'error': 'La fecha "desde" no puede ser mayor que "hasta".'}, status=400)

        if get_turno_abierto():
            return JsonResponse(
                {'error': 'Hay un turno abierto. Cerralo antes de hacer el cierre diario.'},
                status=400
            )

        turnos = Turno.objects.filter(
            estado=Turno.ESTADO_CERRADO,
            cierre_diario__isnull=True,
            fecha_apertura__date__gte=desde,
            fecha_apertura__date__lte=hasta,
        ).order_by('fecha_apertura')

        if not turnos.exists():
            return JsonResponse(
                {'error': 'No hay turnos cerrados pendientes en ese rango de fechas.'},
                status=400
            )

        ids_turnos = list(turnos.values_list('pk', flat=True))

        pagos_qs = PagoCobro.objects.filter(
            cobro__turno_id__in=ids_turnos,
            cobro__estado=Cobro.ESTADO_CERRADO,
        )

        def _sum_metodo(metodo):
            return float(
                pagos_qs.filter(metodo=metodo).aggregate(t=Sum('monto'))['t'] or 0
            )

        tot_adicionales = float(
            ItemCobro.objects.filter(
                cobro__turno_id__in=ids_turnos,
                cobro__estado=Cobro.ESTADO_CERRADO,
            ).aggregate(t=Sum('monto_adicional'))['t'] or 0
        )
        tot_boletas = float(
            ItemCobro.objects.filter(
                cobro__turno_id__in=ids_turnos,
                cobro__estado=Cobro.ESTADO_CERRADO,
            ).aggregate(t=Sum('monto_servicio'))['t'] or 0
        )
        tot_redondeos = float(
            ItemCobro.objects.filter(
                cobro__turno_id__in=ids_turnos,
                cobro__estado=Cobro.ESTADO_CERRADO,
            ).aggregate(t=Sum('monto_redondeo'))['t'] or 0
        )

        tot_efe   = _sum_metodo(PagoCobro.METODO_EFECTIVO)
        tot_tra   = _sum_metodo(PagoCobro.METODO_TRANSFERENCIA)
        tot_deb   = _sum_metodo(PagoCobro.METODO_DEBITO)
        tot_cre   = _sum_metodo(PagoCobro.METODO_CREDITO)
        tot_qr    = _sum_metodo(PagoCobro.METODO_QR)
        tot_cta   = _sum_metodo(PagoCobro.METODO_CUENTA_OPERADOR)
        tot_ret   = float(
            RetiroCaja.objects.filter(turno_id__in=ids_turnos, activo=True, tipo=RetiroCaja.TIPO_RETIRO)
            .aggregate(t=Sum('monto'))['t'] or 0
        )
        tot_ing   = float(
            RetiroCaja.objects.filter(turno_id__in=ids_turnos, activo=True, tipo=RetiroCaja.TIPO_INGRESO)
            .aggregate(t=Sum('monto'))['t'] or 0
        )
        tot_ext   = float(
            ItemCobro.objects.filter(
                cobro__turno_id__in=ids_turnos, cobro__estado=Cobro.ESTADO_CERRADO,
                servicio__familia__iexact='EX',
            ).aggregate(t=Sum('monto_servicio'))['t'] or 0
        )
        tot_general = tot_efe + tot_tra + tot_deb + tot_cre + tot_qr + tot_cta

        monto_inicial_dia = float(turnos.first().monto_inicial)
        efectivo_esperado_dia = float(efectivo_esperado_periodo(turnos))
        # Efectivo que se agregó (+) o sacó (−) entre un turno y el siguiente:
        # fondo de cada turno − lo que se contó al cerrar el anterior.
        ajuste_entre_turnos = efectivo_esperado_dia - (
            monto_inicial_dia + tot_efe + tot_ing - tot_ret - tot_ext)

        # Cada turno ya calculó su propia diferencia al cerrarse, con su propio
        # fondo inicial. La suma de esas diferencias es el descuadre real del
        # período, sin depender de cómo se maneje el fondo entre turnos. Si no
        # coincide con (efectivo_fisico − efectivo_esperado_dia) del cierre,
        # esa brecha es en sí misma un dato para revisar.
        suma_diferencias_turnos = float(
            turnos.aggregate(t=Sum('diferencia'))['t'] or 0
        )
        suma_ef_declarado = float(
            turnos.aggregate(t=Sum('efectivo_declarado'))['t'] or 0
        )
        suma_monto_inicial = float(
            turnos.aggregate(t=Sum('monto_inicial'))['t'] or 0
        )

        resumen_turnos = []
        for t in turnos:
            esp = float(t.efectivo_esperado())
            decl = float(t.efectivo_declarado or 0)
            resumen_turnos.append({
                'numero':      t.numero,
                'cajero':      str(t.cajero),
                'fecha':       timezone.localtime(t.fecha_apertura).strftime('%d/%m/%Y'),
                'monto_inicial': float(t.monto_inicial),
                'tot_gral':    float(t.total_general()),
                'ef_esperado': esp,
                'ef_decl':     decl,
                'diferencia':  float(t.diferencia if t.diferencia is not None else decl - esp),
            })

        return JsonResponse({
            'success':            True,
            'cant_turnos':        turnos.count(),
            'total_efectivo':     tot_efe,
            'total_transferencia': tot_tra,
            'total_debito':       tot_deb,
            'total_credito':      tot_cre,
            'total_qr':           tot_qr,
            'total_cuenta_operador': tot_cta,
            'total_retiros':      tot_ret,
            'total_ingresos':     tot_ing,
            'total_extracciones': tot_ext,
            'total_general':      tot_general,
            'total_boletas':      tot_boletas,
            'total_adicionales':  tot_adicionales,
            'total_redondeos':    tot_redondeos,
            'monto_inicial_dia':  monto_inicial_dia,
            'suma_monto_inicial': suma_monto_inicial,
            'efectivo_esperado':  efectivo_esperado_dia,
            'ajuste_entre_turnos': round(ajuste_entre_turnos, 2),
            'suma_diferencias_turnos': suma_diferencias_turnos,
            'suma_ef_declarado':  suma_ef_declarado,
            'turnos':             resumen_turnos,
        })


# ─────────────────────────────────────────────────────────────
# AJAX: ejecutar cierre diario
# ─────────────────────────────────────────────────────────────

class EjecutarCierreDiarioAjax(LoginRequiredMixin, View):
    def post(self, request):
        denegado = sin_permiso(request.user, PERM_CIERRE_CAJA)
        if denegado:
            return denegado
        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        desde_str = texto(data.get('desde'))
        hasta_str = texto(data.get('hasta'))

        try:
            desde = date.fromisoformat(desde_str)
            hasta = date.fromisoformat(hasta_str)
        except ValueError:
            return JsonResponse({'error': 'Fechas inválidas.'}, status=400)

        try:
            efectivo_fisico = parse_monto(data.get('efectivo_fisico'), 'Efectivo físico', estricto_positivo=False)
        except DatoInvalido as e:
            return error_400(e)

        if get_turno_abierto():
            return JsonResponse(
                {'error': 'Hay un turno abierto. Cerralo primero.'},
                status=400
            )

        with transaction.atomic():
            return self._ejecutar(request, desde, hasta, efectivo_fisico)

    def _ejecutar(self, request, desde, hasta, efectivo_fisico):
        # Bloquea los turnos pendientes: si dos personas ejecutan el cierre al
        # mismo tiempo, la segunda espera y después ya no encuentra turnos
        # pendientes (antes se creaban dos cierres con los mismos turnos y
        # Caja Grande / Ganancias los contaban dos veces).
        ids_turnos = list(
            Turno.objects.select_for_update()
            .filter(
                estado=Turno.ESTADO_CERRADO,
                cierre_diario__isnull=True,
                fecha_apertura__date__gte=desde,
                fecha_apertura__date__lte=hasta,
            )
            .values_list('pk', flat=True)
        )
        if not ids_turnos:
            return JsonResponse({'error': 'No hay turnos pendientes en ese rango.'}, status=400)
        turnos = Turno.objects.filter(pk__in=ids_turnos)

        pagos_qs = PagoCobro.objects.filter(
            cobro__turno_id__in=ids_turnos,
            cobro__estado=Cobro.ESTADO_CERRADO,
        )

        def _sum_metodo(metodo):
            return Decimal(
                pagos_qs.filter(metodo=metodo).aggregate(t=Sum('monto'))['t'] or 0
            )

        tot_adicionales = Decimal(
            ItemCobro.objects.filter(
                cobro__turno_id__in=ids_turnos,
                cobro__estado=Cobro.ESTADO_CERRADO,
            ).aggregate(t=Sum('monto_adicional'))['t'] or 0
        )
        tot_redondeos = Decimal(
            ItemCobro.objects.filter(
                cobro__turno_id__in=ids_turnos,
                cobro__estado=Cobro.ESTADO_CERRADO,
            ).aggregate(t=Sum('monto_redondeo'))['t'] or 0
        )

        tot_efe  = _sum_metodo(PagoCobro.METODO_EFECTIVO)
        tot_tra  = _sum_metodo(PagoCobro.METODO_TRANSFERENCIA)
        tot_deb  = _sum_metodo(PagoCobro.METODO_DEBITO)
        tot_cre  = _sum_metodo(PagoCobro.METODO_CREDITO)
        tot_qr   = _sum_metodo(PagoCobro.METODO_QR)
        tot_cta  = _sum_metodo(PagoCobro.METODO_CUENTA_OPERADOR)
        tot_ret  = Decimal(
            RetiroCaja.objects.filter(turno_id__in=ids_turnos, activo=True, tipo=RetiroCaja.TIPO_RETIRO)
            .aggregate(t=Sum('monto'))['t'] or 0
        )
        tot_ing  = Decimal(
            RetiroCaja.objects.filter(turno_id__in=ids_turnos, activo=True, tipo=RetiroCaja.TIPO_INGRESO)
            .aggregate(t=Sum('monto'))['t'] or 0
        )
        tot_ext  = Decimal(
            ItemCobro.objects.filter(
                cobro__turno_id__in=ids_turnos, cobro__estado=Cobro.ESTADO_CERRADO,
                servicio__familia__iexact='EX',
            ).aggregate(t=Sum('monto_servicio'))['t'] or 0
        )
        tot_general = tot_efe + tot_tra + tot_deb + tot_cre + tot_qr + tot_cta

        ef_esperado = efectivo_esperado_periodo(turnos.order_by('fecha_apertura'))
        diferencia  = efectivo_fisico - ef_esperado

        with transaction.atomic():
            cierre = CierreDiario.objects.create(
                fecha_desde         = desde,
                fecha_hasta         = hasta,
                realizado_por       = request.user,
                cant_turnos         = turnos.count(),
                total_efectivo      = tot_efe,
                total_transferencia = tot_tra,
                total_debito        = tot_deb,
                total_credito       = tot_cre,
                total_qr            = tot_qr,
                total_cuenta_operador = tot_cta,
                total_retiros       = tot_ret,
                total_ingresos      = tot_ing,
                total_extracciones  = tot_ext,
                total_general       = tot_general,
                total_adicionales   = tot_adicionales,
                total_redondeos     = tot_redondeos,
                efectivo_fisico     = efectivo_fisico,
                diferencia_caja     = diferencia,
            )
            turnos.update(cierre_diario=cierre)

        return JsonResponse({
            'success':           True,
            'cierre_id':         cierre.pk,
            'cant_turnos':       cierre.cant_turnos,
            'total_general':     float(cierre.total_general),
            'total_adicionales': float(cierre.total_adicionales),
            'total_redondeos':   float(cierre.total_redondeos),
            'efectivo_fisico':   float(cierre.efectivo_fisico),
            'diferencia_caja':   float(cierre.diferencia_caja),
            'fecha':             timezone.localtime(cierre.fecha).strftime('%d/%m/%Y %H:%M'),
        })


# ─────────────────────────────────────────────────────────────
# HISTORIAL DE TURNOS (con filtros avanzados)
# ─────────────────────────────────────────────────────────────

def _subq_metodo(metodo):
    """Suma por turno de los pagos de un método (cobros cerrados)."""
    return Subquery(
        PagoCobro.objects.filter(cobro__turno=OuterRef('pk'), cobro__estado=Cobro.ESTADO_CERRADO, metodo=metodo)
        .values('cobro__turno').annotate(s=Sum('monto')).values('s')[:1]
    )


class HistorialTurnosView(LoginRequiredMixin, View):
    def get(self, request):
        # Obtener parámetros de filtro
        desde = fecha_filtro(request.GET.get('desde'))
        hasta = fecha_filtro(request.GET.get('hasta'))
        estado = request.GET.get('estado', '')
        metodos_raw = request.GET.getlist('metodos') or request.GET.get('metodos', '').split(',')
        metodos = [m for m in metodos_raw if m]  # limpiar vacíos
        canales_raw = request.GET.getlist('canales') or request.GET.get('canales', '').split(',')
        canales = [c for c in canales_raw if c]
        diferencia = request.GET.get('diferencia', '')
        tiene_cierre = request.GET.get('tiene_cierre', '')
        order_by = request.GET.get('order_by', '-fecha_apertura')

        # Base queryset con relaciones necesarias
        qs = Turno.objects.select_related('cajero', 'cierre_diario')

        # Filtros de fecha
        if desde:
            qs = qs.filter(fecha_apertura__date__gte=desde)
        if hasta:
            qs = qs.filter(fecha_apertura__date__lte=hasta)

        # Filtro por estado
        if estado:
            qs = qs.filter(estado=estado)

        # Filtro por si tiene cierre diario asignado
        if tiene_cierre == 'si':
            qs = qs.filter(cierre_diario__isnull=False)
        elif tiene_cierre == 'no':
            qs = qs.filter(cierre_diario__isnull=True)

        # Filtro por tipo de diferencia (solo para turnos cerrados)
        if diferencia:
            qs = qs.filter(tipo_diferencia=diferencia)

        # Subconsultas para totales por método y canal
        subq_efe = Subquery(
            PagoCobro.objects.filter(
                cobro__turno=OuterRef('pk'),
                cobro__estado=Cobro.ESTADO_CERRADO,
                metodo=PagoCobro.METODO_EFECTIVO
            ).values('cobro__turno').annotate(s=Sum('monto')).values('s')[:1]
        )
        subq_tra = Subquery(
            PagoCobro.objects.filter(
                cobro__turno=OuterRef('pk'),
                cobro__estado=Cobro.ESTADO_CERRADO,
                metodo=PagoCobro.METODO_TRANSFERENCIA
            ).values('cobro__turno').annotate(s=Sum('monto')).values('s')[:1]
        )
        subq_deb = Subquery(
            PagoCobro.objects.filter(
                cobro__turno=OuterRef('pk'),
                cobro__estado=Cobro.ESTADO_CERRADO,
                metodo=PagoCobro.METODO_DEBITO
            ).values('cobro__turno').annotate(s=Sum('monto')).values('s')[:1]
        )
        subq_cre = Subquery(
            PagoCobro.objects.filter(
                cobro__turno=OuterRef('pk'),
                cobro__estado=Cobro.ESTADO_CERRADO,
                metodo=PagoCobro.METODO_CREDITO
            ).values('cobro__turno').annotate(s=Sum('monto')).values('s')[:1]
        )
        subq_qr = Subquery(
            PagoCobro.objects.filter(
                cobro__turno=OuterRef('pk'),
                cobro__estado=Cobro.ESTADO_CERRADO,
                metodo=PagoCobro.METODO_QR
            ).values('cobro__turno').annotate(s=Sum('monto')).values('s')[:1]
        )

        def _subq_canal(canal):
            return Subquery(
                ItemCobro.objects.filter(
                    cobro__turno=OuterRef('pk'),
                    cobro__estado=Cobro.ESTADO_CERRADO,
                    canal=canal,
                ).values('cobro__turno').annotate(s=Sum('monto_servicio')).values('s')[:1]
            )
        subq_pf   = _subq_canal(ItemCobro.CANAL_PAGOFACIL)
        subq_rp   = _subq_canal(ItemCobro.CANAL_RAPIPAGO)
        subq_wu   = _subq_canal(ItemCobro.CANAL_WESTERN_UNION)
        subq_otro = _subq_canal(ItemCobro.CANAL_OTRO)

        qs = qs.annotate(
            total_efe=Coalesce(subq_efe, Value(0, output_field=DecimalField())),
            total_tra=Coalesce(subq_tra, Value(0, output_field=DecimalField())),
            total_deb=Coalesce(subq_deb, Value(0, output_field=DecimalField())),
            total_cre=Coalesce(subq_cre, Value(0, output_field=DecimalField())),
            total_qr=Coalesce(subq_qr, Value(0, output_field=DecimalField())),
            total_cta=Coalesce(_subq_metodo(PagoCobro.METODO_CUENTA_OPERADOR), Value(0, output_field=DecimalField())),
            total_pf=Coalesce(subq_pf, Value(0, output_field=DecimalField())),
            total_rp=Coalesce(subq_rp, Value(0, output_field=DecimalField())),
            total_wu=Coalesce(subq_wu, Value(0, output_field=DecimalField())),
            total_otro=Coalesce(subq_otro, Value(0, output_field=DecimalField())),
        )
        # Retiros / ingresos / extracciones también por subconsulta: la tabla los
        # mostraba con métodos del modelo (≈7 consultas por fila).
        def _subq_mov(tipo):
            return Subquery(
                RetiroCaja.objects.filter(turno=OuterRef('pk'), activo=True, tipo=tipo)
                .values('turno').annotate(s=Sum('monto')).values('s')[:1]
            )
        subq_ext = Subquery(
            ItemCobro.objects.filter(
                cobro__turno=OuterRef('pk'), cobro__estado=Cobro.ESTADO_CERRADO,
                servicio__familia__iexact='EX',
            ).values('cobro__turno').annotate(s=Sum('monto_servicio')).values('s')[:1]
        )
        cero = Value(0, output_field=DecimalField())
        qs = qs.annotate(
            total_ret=Coalesce(_subq_mov(RetiroCaja.TIPO_RETIRO), cero),
            total_ing=Coalesce(_subq_mov(RetiroCaja.TIPO_INGRESO), cero),
            total_ext=Coalesce(subq_ext, cero),
        ).annotate(
            total_gral=(F('total_efe') + F('total_tra') + F('total_deb') + F('total_cre') + F('total_qr')
                        + F('total_cta')),
            total_otros_medios=F('total_tra') + F('total_deb') + F('total_cre') + F('total_qr') + F('total_cta'),
        )

        # Filtrar por métodos: si se seleccionaron, el turno debe tener algún monto > 0 en esos métodos
        if metodos:
            q_metodos = Q()
            for met in metodos:
                if met == PagoCobro.METODO_EFECTIVO:
                    q_metodos |= Q(total_efe__gt=0)
                elif met == PagoCobro.METODO_TRANSFERENCIA:
                    q_metodos |= Q(total_tra__gt=0)
                elif met == PagoCobro.METODO_DEBITO:
                    q_metodos |= Q(total_deb__gt=0)
                elif met == PagoCobro.METODO_CREDITO:
                    q_metodos |= Q(total_cre__gt=0)
                elif met == PagoCobro.METODO_QR:
                    q_metodos |= Q(total_qr__gt=0)
                elif met == PagoCobro.METODO_CUENTA_OPERADOR:
                    q_metodos |= Q(total_cta__gt=0)
            qs = qs.filter(q_metodos)

        # Filtrar por canales
        if canales:
            q_canales = Q()
            for can in canales:
                if can == ItemCobro.CANAL_PAGOFACIL:
                    q_canales |= Q(total_pf__gt=0)
                elif can == ItemCobro.CANAL_RAPIPAGO:
                    q_canales |= Q(total_rp__gt=0)
                elif can == ItemCobro.CANAL_WESTERN_UNION:
                    q_canales |= Q(total_wu__gt=0)
                elif can == ItemCobro.CANAL_OTRO:
                    q_canales |= Q(total_otro__gt=0)
            qs = qs.filter(q_canales)

        # Ordenamiento ('total_general' no es un campo del modelo: antes rompía la
        # página con un error 500. Se ordena por la suma de los métodos de pago.)
        if order_by in ('numero', 'fecha_apertura', 'fecha_cierre', 'estado', 'monto_inicial'):
            qs = qs.order_by(order_by)
        elif order_by == 'total_general':
            qs = qs.order_by('total_gral')
        else:
            qs = qs.order_by('-fecha_apertura')

        # Se pagina sobre los ids (las subconsultas de totales solo se calculan
        # para filtrar u ordenar) y después se traen con sus totales únicamente
        # los turnos de la página.
        pagina = paginar(request, qs.values_list('pk', flat=True))
        ids = list(pagina.object_list)
        por_id = {t.pk: t for t in qs.order_by().filter(pk__in=ids)}
        pagina.object_list = [por_id[i] for i in ids if i in por_id]

        # Resumen del período filtrado (todos los turnos, no solo la página).
        pagos = PagoCobro.objects.filter(cobro__estado=Cobro.ESTADO_CERRADO,
                                         cobro__turno__in=qs.order_by().values('pk'))
        tot = pagos.aggregate(total=Sum('monto'), efectivo=Sum('monto', filter=Q(metodo=PagoCobro.METODO_EFECTIVO)))
        dif = qs.order_by().aggregate(sob=Sum('diferencia', filter=Q(diferencia__gt=0)),
                                      fal=Sum('diferencia', filter=Q(diferencia__lt=0)))
        cantidad = pagina.paginator.count
        resumen = armar_resumen(
            [('Turnos', cantidad),
             ('Total cobrado', pesos(tot['total'])),
             ('En efectivo', pesos(tot['efectivo'])),
             ('Promedio por turno', pesos((tot['total'] or 0) / cantidad if cantidad else 0)),
             ('Sobrantes', pesos(dif['sob'])),
             ('Faltantes', pesos(dif['fal']))],
            serie_diaria(pagos, 'cobro__fecha_cierre', 'monto'),
            'Total cobrado por día',
        ) if cantidad else None

        return render(request, 'cobranzas/historial_turnos.html', {
            'turnos': pagina,
            'pagina': pagina,
            'resumen': resumen,
            'desde':  desde,
            'hasta':  hasta,
            'estado': estado,
            'metodos_seleccionados': metodos,
            'canales_seleccionados': canales,
            'diferencia': diferencia,
            'tiene_cierre': tiene_cierre,
            'order_by': order_by,
        })


# ─────────────────────────────────────────────────────────────
# EXPORTAR TURNOS A CSV
# ─────────────────────────────────────────────────────────────

def export_turnos_csv(request):
    """Exportar los turnos filtrados a CSV (mismos filtros que HistorialTurnosView)"""
    if not request.user.is_authenticated:
        return HttpResponse("No autorizado", status=401)

    desde = fecha_filtro(request.GET.get('desde'))
    hasta = fecha_filtro(request.GET.get('hasta'))
    estado = request.GET.get('estado', '')
    metodos_raw = request.GET.getlist('metodos') or request.GET.get('metodos', '').split(',')
    metodos = [m for m in metodos_raw if m]
    canales_raw = request.GET.getlist('canales') or request.GET.get('canales', '').split(',')
    canales = [c for c in canales_raw if c]
    diferencia = request.GET.get('diferencia', '')
    tiene_cierre = request.GET.get('tiene_cierre', '')

    qs = Turno.objects.select_related('cajero', 'cierre_diario')

    if desde:
        qs = qs.filter(fecha_apertura__date__gte=desde)
    if hasta:
        qs = qs.filter(fecha_apertura__date__lte=hasta)
    if estado:
        qs = qs.filter(estado=estado)
    if tiene_cierre == 'si':
        qs = qs.filter(cierre_diario__isnull=False)
    elif tiene_cierre == 'no':
        qs = qs.filter(cierre_diario__isnull=True)
    if diferencia:
        qs = qs.filter(tipo_diferencia=diferencia)

    # Subconsultas
    subq_efe = Subquery(
        PagoCobro.objects.filter(cobro__turno=OuterRef('pk'), cobro__estado=Cobro.ESTADO_CERRADO, metodo=PagoCobro.METODO_EFECTIVO)
        .values('cobro__turno').annotate(s=Sum('monto')).values('s')[:1]
    )
    subq_tra = Subquery(
        PagoCobro.objects.filter(cobro__turno=OuterRef('pk'), cobro__estado=Cobro.ESTADO_CERRADO, metodo=PagoCobro.METODO_TRANSFERENCIA)
        .values('cobro__turno').annotate(s=Sum('monto')).values('s')[:1]
    )
    subq_deb = Subquery(
        PagoCobro.objects.filter(cobro__turno=OuterRef('pk'), cobro__estado=Cobro.ESTADO_CERRADO, metodo=PagoCobro.METODO_DEBITO)
        .values('cobro__turno').annotate(s=Sum('monto')).values('s')[:1]
    )
    subq_cre = Subquery(
        PagoCobro.objects.filter(cobro__turno=OuterRef('pk'), cobro__estado=Cobro.ESTADO_CERRADO, metodo=PagoCobro.METODO_CREDITO)
        .values('cobro__turno').annotate(s=Sum('monto')).values('s')[:1]
    )
    subq_qr = Subquery(
        PagoCobro.objects.filter(cobro__turno=OuterRef('pk'), cobro__estado=Cobro.ESTADO_CERRADO, metodo=PagoCobro.METODO_QR)
        .values('cobro__turno').annotate(s=Sum('monto')).values('s')[:1]
    )
    subq_pf = Subquery(
        ItemCobro.objects.filter(cobro__turno=OuterRef('pk'), cobro__estado=Cobro.ESTADO_CERRADO, canal=ItemCobro.CANAL_PAGOFACIL)
        .values('cobro__turno').annotate(s=Sum('monto_servicio')).values('s')[:1]
    )
    subq_rp = Subquery(
        ItemCobro.objects.filter(cobro__turno=OuterRef('pk'), cobro__estado=Cobro.ESTADO_CERRADO, canal=ItemCobro.CANAL_RAPIPAGO)
        .values('cobro__turno').annotate(s=Sum('monto_servicio')).values('s')[:1]
    )
    subq_wu = Subquery(
        ItemCobro.objects.filter(cobro__turno=OuterRef('pk'), cobro__estado=Cobro.ESTADO_CERRADO, canal=ItemCobro.CANAL_WESTERN_UNION)
        .values('cobro__turno').annotate(s=Sum('monto_servicio')).values('s')[:1]
    )
    subq_otro = Subquery(
        ItemCobro.objects.filter(cobro__turno=OuterRef('pk'), cobro__estado=Cobro.ESTADO_CERRADO, canal=ItemCobro.CANAL_OTRO)
        .values('cobro__turno').annotate(s=Sum('monto_servicio')).values('s')[:1]
    )

    qs = qs.annotate(
        total_efe=Coalesce(subq_efe, Value(0, output_field=DecimalField())),
        total_tra=Coalesce(subq_tra, Value(0, output_field=DecimalField())),
        total_deb=Coalesce(subq_deb, Value(0, output_field=DecimalField())),
        total_cre=Coalesce(subq_cre, Value(0, output_field=DecimalField())),
        total_qr=Coalesce(subq_qr, Value(0, output_field=DecimalField())),
        total_cta=Coalesce(_subq_metodo(PagoCobro.METODO_CUENTA_OPERADOR), Value(0, output_field=DecimalField())),
        total_pf=Coalesce(subq_pf, Value(0, output_field=DecimalField())),
        total_rp=Coalesce(subq_rp, Value(0, output_field=DecimalField())),
        total_wu=Coalesce(subq_wu, Value(0, output_field=DecimalField())),
        total_otro=Coalesce(subq_otro, Value(0, output_field=DecimalField())),
    )

    if metodos:
        q_metodos = Q()
        for met in metodos:
            if met == PagoCobro.METODO_EFECTIVO:
                q_metodos |= Q(total_efe__gt=0)
            elif met == PagoCobro.METODO_TRANSFERENCIA:
                q_metodos |= Q(total_tra__gt=0)
            elif met == PagoCobro.METODO_DEBITO:
                q_metodos |= Q(total_deb__gt=0)
            elif met == PagoCobro.METODO_CREDITO:
                q_metodos |= Q(total_cre__gt=0)
            elif met == PagoCobro.METODO_QR:
                q_metodos |= Q(total_qr__gt=0)
            elif met == PagoCobro.METODO_CUENTA_OPERADOR:
                q_metodos |= Q(total_cta__gt=0)
        qs = qs.filter(q_metodos)

    if canales:
        q_canales = Q()
        for can in canales:
            if can == ItemCobro.CANAL_PAGOFACIL:
                q_canales |= Q(total_pf__gt=0)
            elif can == ItemCobro.CANAL_RAPIPAGO:
                q_canales |= Q(total_rp__gt=0)
            elif can == ItemCobro.CANAL_WESTERN_UNION:
                q_canales |= Q(total_wu__gt=0)
            elif can == ItemCobro.CANAL_OTRO:
                q_canales |= Q(total_otro__gt=0)
        qs = qs.filter(q_canales)

    qs = qs.order_by('fecha_apertura')

    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="turnos_export.csv"'
    writer = csv.writer(response, delimiter=';')
    writer.writerow([
        'Número', 'Cajero', 'Fecha apertura', 'Fecha cierre', 'Estado',
        'Fondo inicial', 'Total efectivo', 'Total transferencia', 'Total débito',
        'Total crédito', 'Total QR', 'A cuenta de operadores', 'Total retiros', 'Total ingresos', 'Total extracciones',
        'Total general', 'Total PagoFácil', 'Total Rapipago', 'Total Western Union',
        'Total Otro canal', 'Efectivo declarado', 'Diferencia', 'Cierre diario ID'
    ])

    for t in qs:
        writer.writerow([
            t.numero,
            str(t.cajero),
            timezone.localtime(t.fecha_apertura).strftime('%Y-%m-%d %H:%M:%S'),
            timezone.localtime(t.fecha_cierre).strftime('%Y-%m-%d %H:%M:%S') if t.fecha_cierre else '',
            t.get_estado_display(),
            float(t.monto_inicial),
            float(getattr(t, 'total_efe', 0)),
            float(getattr(t, 'total_tra', 0)),
            float(getattr(t, 'total_deb', 0)),
            float(getattr(t, 'total_cre', 0)),
            float(getattr(t, 'total_qr', 0)),
            float(getattr(t, 'total_cta', 0)),
            float(t.total_retiros()),
            float(t.total_ingresos()),
            float(t.total_extracciones()),
            float(t.total_general()),
            float(getattr(t, 'total_pf', 0)),
            float(getattr(t, 'total_rp', 0)),
            float(getattr(t, 'total_wu', 0)),
            float(getattr(t, 'total_otro', 0)),
            float(t.efectivo_declarado or 0),
            float(t.diferencia or 0),
            t.cierre_diario_id or '',
        ])

    return response


# ─────────────────────────────────────────────────────────────
# HISTORIAL GLOBAL DE MOVIMIENTOS DE CAJA (ingresos / retiros)
#
# La carga y edición de movimientos sigue siendo por turno abierto
# (RetiroCajaAjax). Esto es SOLO una vista de consulta/análisis de
# todos los movimientos de todos los turnos, con filtros y export.
# No permite editar ni anular — un movimiento de un turno ya cerrado
# o consolidado no debe tocarse desde acá.
# ─────────────────────────────────────────────────────────────

_MOV_ORDEN_VALIDO = {
    'fecha', '-fecha', 'monto', '-monto', 'tipo', '-tipo',
}


def _filtros_movimientos(GET):
    return {
        'desde':     fecha_filtro(GET.get('desde')),
        'hasta':     fecha_filtro(GET.get('hasta')),
        'tipo':      GET.get('tipo', '').strip(),       # '', 'retiro', 'ingreso'
        'estado':    GET.get('estado', '').strip(),     # '', 'activo', 'anulado'
        'turno':     GET.get('turno', '').strip(),      # número de turno
        'usuario':   GET.get('usuario', '').strip(),    # registrado_por username
        'operador':  GET.get('operador', '').strip(),   # id del usuario / operador
        'mes':       GET.get('mes', '').strip(),        # AAAA-MM (desde ese mes)
        'mes_hasta': GET.get('mes_hasta', '').strip(),  # AAAA-MM (hasta ese mes)
        'anio':      GET.get('anio', '').strip(),       # AAAA
        'motivo':    GET.get('motivo', '').strip(),
        'monto_min': GET.get('monto_min', '').strip(),
        'monto_max': GET.get('monto_max', '').strip(),
        'order_by':  GET.get('order_by', '-fecha').strip(),
    }


def _mes(valor):
    """'2026-03' → date(2026, 3, 1); cualquier otra cosa → None."""
    try:
        anio, mes = (int(x) for x in (valor or '').split('-')[:2])
        return date(anio, mes, 1) if 2000 <= anio <= 2100 else None
    except (TypeError, ValueError):
        return None


def _fin_de_mes(d):
    siguiente = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return siguiente - timedelta(days=1)


def _filtrar_periodo(qs, campo, f):
    """Filtra un campo fecha-hora por los filtros de período del historial:
    desde / hasta (días), mes (solo ese mes) o mes + mes_hasta (de un mes a
    otro) y año. Se pueden combinar."""
    if f['desde']:
        qs = qs.filter(**{f'{campo}__date__gte': f['desde']})
    if f['hasta']:
        qs = qs.filter(**{f'{campo}__date__lte': f['hasta']})
    mes_desde, mes_hasta = _mes(f['mes']), _mes(f['mes_hasta'])
    if mes_desde and not mes_hasta:
        mes_hasta = mes_desde
    if mes_desde:
        qs = qs.filter(**{f'{campo}__date__gte': mes_desde})
    if mes_hasta:
        qs = qs.filter(**{f'{campo}__date__lte': _fin_de_mes(mes_hasta)})
    anio = entero(f['anio'])
    if anio and 2000 <= anio <= 2100:
        qs = qs.filter(**{f'{campo}__year': anio})
    return qs


def descuentos_sueldo(f):
    """Lo que hay que descontarle del sueldo a cada operador en el período:
    boletas personales pagadas "A cuenta del operador" y retiros marcados
    "se descuenta del sueldo". Devuelve (por_operador, detalle)."""
    operador = entero(f.get('operador'))
    boletas = (PagoCobro.objects
               .filter(metodo=PagoCobro.METODO_CUENTA_OPERADOR, cobro__estado=Cobro.ESTADO_CERRADO)
               .select_related('operador', 'cobro').prefetch_related('cobro__items__servicio'))
    boletas = _filtrar_periodo(boletas, 'cobro__fecha_cierre', f)
    adelantos = (RetiroCaja.objects
                 .filter(activo=True, tipo=RetiroCaja.TIPO_RETIRO, descontar_sueldo=True)
                 .select_related('operador', 'registrado_por', 'turno'))
    adelantos = _filtrar_periodo(adelantos, 'fecha', f)
    if operador:
        boletas = boletas.filter(operador_id=operador)
        adelantos = adelantos.filter(Q(operador_id=operador) | Q(operador__isnull=True, registrado_por_id=operador))

    detalle, por_operador = [], {}

    def sumar(usuario, campo, monto):
        clave = usuario.pk if usuario else None
        d = por_operador.setdefault(clave, {
            'id': clave, 'nombre': (usuario.get_full_name() or usuario.username) if usuario else 'Sin usuario',
            'boletas': Decimal('0'), 'adelantos': Decimal('0'), 'total': Decimal('0'), 'cant': 0})
        d[campo] += monto
        d['total'] += monto
        d['cant'] += 1
        return d['nombre']

    for p in boletas:
        items = list(p.cobro.items.all())
        texto_boleta = ', '.join(f'{i.servicio.codigo} {i.servicio.descripcion}'.strip() for i in items)[:120]
        canales = ', '.join(sorted({i.get_canal_display() for i in items}))
        nombre = sumar(p.operador, 'boletas', p.monto)
        detalle.append({'fecha': p.cobro.fecha_cierre, 'tipo': 'Boleta personal', 'operador': nombre,
                        'detalle': f'{texto_boleta} ({canales}) · cobro #{p.cobro_id}', 'monto': p.monto})
    for r in adelantos:
        nombre = sumar(r.operador_efectivo, 'adelantos', r.monto)
        detalle.append({'fecha': r.fecha, 'tipo': 'Adelanto de caja', 'operador': nombre,
                        'detalle': f'{r.motivo} · turno #{r.turno.numero}', 'monto': r.monto})
    detalle.sort(key=lambda x: x['fecha'], reverse=True)
    return sorted(por_operador.values(), key=lambda x: -x['total']), detalle


def _qs_movimientos(f):
    qs = RetiroCaja.objects.all()

    qs = _filtrar_periodo(qs, 'fecha', f)

    if f['tipo'] in (RetiroCaja.TIPO_RETIRO, RetiroCaja.TIPO_INGRESO):
        qs = qs.filter(tipo=f['tipo'])

    if f['estado'] == 'activo':
        qs = qs.filter(activo=True)
    elif f['estado'] == 'anulado':
        qs = qs.filter(activo=False)

    if entero(f['turno']) is not None:
        qs = qs.filter(turno__numero=entero(f['turno']))

    if f['usuario']:
        qs = qs.filter(registrado_por__username__icontains=f['usuario'])
    operador = entero(f['operador'])
    if operador:
        # Los movimientos viejos sin operador cuentan para quien los registró.
        qs = qs.filter(Q(operador_id=operador) | Q(operador__isnull=True, registrado_por_id=operador))

    if f['motivo']:
        qs = qs.filter(motivo__icontains=f['motivo'])

    for key, lookup in (('monto_min', 'monto__gte'), ('monto_max', 'monto__lte')):
        valor = numero_filtro(f[key])
        if valor is not None:
            qs = qs.filter(**{lookup: valor})

    ob = f['order_by'] if f['order_by'] in _MOV_ORDEN_VALIDO else '-fecha'
    return qs.order_by(ob, '-id')


class HistorialMovimientosView(LoginRequiredMixin, View):
    def get(self, request):
        f = _filtros_movimientos(request.GET)
        qs = _qs_movimientos(f)

        # Resumen sobre el conjunto filtrado (antes de recortar a 500).
        activos = qs.filter(activo=True)
        tot_ret = float(
            activos.filter(tipo=RetiroCaja.TIPO_RETIRO)
            .aggregate(t=Sum('monto'))['t'] or 0
        )
        tot_ing = float(
            activos.filter(tipo=RetiroCaja.TIPO_INGRESO)
            .aggregate(t=Sum('monto'))['t'] or 0
        )
        total_movimientos = qs.count()
        anulados = qs.filter(activo=False).count()

        pagina = paginar(request, qs.select_related(
            'turno', 'turno__cajero', 'turno__cierre_diario', 'registrado_por', 'operador'
        ))

        # Totales por usuario / operador del período filtrado.
        operadores = list(operadores_caja())
        nombres = {u.pk: (u.get_full_name() or u.username) for u in operadores}
        por_operador = []
        filas = (qs.filter(activo=True).order_by()
                 .annotate(op=Coalesce('operador', 'registrado_por'))
                 .values('op')
                 .annotate(cant=Count('id'),
                           retiros=Sum('monto', filter=Q(tipo=RetiroCaja.TIPO_RETIRO)),
                           ingresos=Sum('monto', filter=Q(tipo=RetiroCaja.TIPO_INGRESO))))
        for fila in filas:
            nombre = nombres.get(fila['op'])
            if nombre is None and fila['op']:
                u = Usuario.objects.filter(pk=fila['op']).first()
                nombre = (u.get_full_name() or u.username) if u else None
            por_operador.append({'id': fila['op'], 'nombre': nombre or 'Sin usuario', 'cant': fila['cant'],
                                 'retiros': fila['retiros'] or 0, 'ingresos': fila['ingresos'] or 0})
        por_operador.sort(key=lambda x: -(x['retiros'] + x['ingresos']))
        anios = [d.year for d in RetiroCaja.objects.dates('fecha', 'year', order='DESC')]
        descuentos = descuentos_sueldo(f)

        ctx = dict(f)
        ctx.update({
            'movimientos':        pagina,
            'pagina':             pagina,
            'tot_retiros':        tot_ret,
            'tot_ingresos':       tot_ing,
            'neto':               tot_ing - tot_ret,
            'total_movimientos':  total_movimientos,
            'anulados':           anulados,
            'TIPO_RETIRO':        RetiroCaja.TIPO_RETIRO,
            'TIPO_INGRESO':       RetiroCaja.TIPO_INGRESO,
            'operadores':         operadores,
            'operador_id':        entero(f['operador']),
            'por_operador':       por_operador,
            'anios':              anios,
            'atajos_periodo':     _atajos_periodo(),
            'descuentos_por_operador': descuentos[0],
            'descuentos_detalle':      descuentos[1][:300],
            'descuentos_total':        sum((d['total'] for d in descuentos[0]), Decimal('0')),
        })
        return render(request, 'cobranzas/historial_movimientos.html', ctx)


def _atajos_periodo():
    """Botones rápidos: este mes, mes anterior, últimos 3 meses, este año."""
    hoy = timezone.localdate()
    este = date(hoy.year, hoy.month, 1)
    anterior = (este - timedelta(days=1)).replace(day=1)
    hace3 = este
    for _ in range(2):
        hace3 = (hace3 - timedelta(days=1)).replace(day=1)
    return [
        ('Este mes', f'mes={este:%Y-%m}'),
        ('Mes anterior', f'mes={anterior:%Y-%m}'),
        ('Últimos 3 meses', f'mes={hace3:%Y-%m}&mes_hasta={este:%Y-%m}'),
        ('Este año', f'anio={hoy.year}'),
    ]


def export_movimientos_csv(request):
    """Exporta los movimientos filtrados a CSV (mismos filtros que la vista)."""
    if not request.user.is_authenticated:
        return HttpResponse("No autorizado", status=401)

    f = _filtros_movimientos(request.GET)
    qs = _qs_movimientos(f).select_related(
        'turno', 'turno__cajero', 'turno__cierre_diario', 'registrado_por', 'operador'
    )

    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="movimientos_caja.csv"'
    writer = csv.writer(response, delimiter=';')
    writer.writerow([
        'ID', 'Fecha', 'Tipo', 'Usuario / operador', 'Se descuenta del sueldo', 'Motivo', 'Monto', 'Turno',
        'Cajero del turno', 'Registrado por', 'Cierre diario', 'Estado',
    ])
    for r in qs:
        writer.writerow([
            r.pk,
            timezone.localtime(r.fecha).strftime('%Y-%m-%d %H:%M:%S'),
            r.get_tipo_display(),
            r.operador_nombre,
            'Sí' if r.descontar_sueldo else '',
            r.motivo,
            float(r.monto),
            r.turno.numero if r.turno_id else '',
            str(r.turno.cajero) if (r.turno_id and r.turno.cajero_id) else '',
            str(r.registrado_por) if r.registrado_por_id else '',
            r.turno.cierre_diario_id if (r.turno_id and r.turno.cierre_diario_id) else '',
            'Activo' if r.activo else 'Anulado',
        ])
    return response


# ─────────────────────────────────────────────────────────────
# AJAX: turnos pendientes de cierre diario
# ─────────────────────────────────────────────────────────────

class TurnosPendientesAjax(LoginRequiredMixin, View):
    def get(self, request):
        from django.db.models import Min, Max
        pendientes = Turno.objects.filter(
            estado=Turno.ESTADO_CERRADO,
            cierre_diario__isnull=True,
        )
        count = pendientes.count()
        if count == 0:
            return JsonResponse({'count': 0, 'desde': None, 'hasta': None})
        agg = pendientes.aggregate(
            desde=Min('fecha_apertura'),
            hasta=Max('fecha_apertura'),
        )
        desde_str = agg['desde'].date().isoformat() if agg['desde'] else None
        hasta_str  = agg['hasta'].date().isoformat()  if agg['hasta']  else None
        return JsonResponse({'count': count, 'desde': desde_str, 'hasta': hasta_str})


# ─────────────────────────────────────────────────────────────
# HISTORIAL DE CIERRES DIARIOS
# ─────────────────────────────────────────────────────────────

class HistorialCierresDiariosView(LoginRequiredMixin, View):
    def get(self, request):
        desde = fecha_filtro(request.GET.get('desde'))
        hasta = fecha_filtro(request.GET.get('hasta'))
        diferencia = request.GET.get('diferencia', '')
        metodos_raw = request.GET.getlist('metodos') or request.GET.get('metodos', '').split(',')
        metodos = [m for m in metodos_raw if m]

        qs = CierreDiario.objects.select_related('realizado_por').all()

        if desde:
            qs = qs.filter(fecha__date__gte=desde)
        if hasta:
            qs = qs.filter(fecha__date__lte=hasta)

        # Filtro por diferencia
        if diferencia == 'sobrante':
            qs = qs.filter(diferencia_caja__gt=0)
        elif diferencia == 'faltante':
            qs = qs.filter(diferencia_caja__lt=0)
        elif diferencia == 'sin_diferencia':
            qs = qs.filter(diferencia_caja=0)

        # Filtro por métodos de pago: mostrar cierres que tengan al menos un monto >0 en los métodos seleccionados
        if metodos:
            q_metodos = Q()
            for met in metodos:
                if met == PagoCobro.METODO_EFECTIVO:
                    q_metodos |= Q(total_efectivo__gt=0)
                elif met == PagoCobro.METODO_TRANSFERENCIA:
                    q_metodos |= Q(total_transferencia__gt=0)
                elif met == PagoCobro.METODO_DEBITO:
                    q_metodos |= Q(total_debito__gt=0)
                elif met == PagoCobro.METODO_CREDITO:
                    q_metodos |= Q(total_credito__gt=0)
                elif met == PagoCobro.METODO_QR:
                    q_metodos |= Q(total_qr__gt=0)
                elif met == PagoCobro.METODO_CUENTA_OPERADOR:
                    q_metodos |= Q(total_cuenta_operador__gt=0)
            qs = qs.filter(q_metodos)

        qs = qs.order_by('-fecha', '-pk')
        pagina = paginar(request, qs)
        tot = qs.aggregate(total=Sum('total_general'), dif=Sum('diferencia_caja'))
        resumen = armar_resumen(
            [('Cierres', pagina.paginator.count),
             ('Total general', pesos(tot['total'])),
             ('Diferencia acumulada', pesos(tot['dif']))],
            serie_diaria(qs, 'fecha', 'total_general'),
            'Total general por cierre (por día)',
        ) if pagina.paginator.count else None

        return render(request, 'cobranzas/historial_cierres.html', {
            'cierres': pagina,
            'pagina': pagina,
            'resumen': resumen,
            'desde': desde,
            'hasta': hasta,
            'diferencia': diferencia,
            'metodos_seleccionados': metodos,
        })


# ─────────────────────────────────────────────────────────────
# AJAX: eliminar turnos (solo staff/superuser)
# ─────────────────────────────────────────────────────────────

class EliminarTurnosAjax(LoginRequiredMixin, View):
    def post(self, request):
        if not (request.user.is_staff or request.user.is_superuser):
            return JsonResponse({'error': 'Solo administradores pueden eliminar turnos.'}, status=403)
        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        ids = data.get('ids', [])
        if not ids:
            return JsonResponse({'error': 'No se recibieron IDs.'}, status=400)
        ids = lista_ids(ids)
        if not ids:
            return JsonResponse({'error': 'IDs inválidos.'}, status=400)

        turnos = list(Turno.objects.filter(pk__in=ids))
        abiertos = [t.numero for t in turnos if t.estado == Turno.ESTADO_ABIERTO]
        if abiertos:
            return JsonResponse({
                'error': f'El turno #{abiertos[0]} está abierto. Cerralo antes de eliminarlo.'
            }, status=400)
        consolidados = [t for t in turnos if t.cierre_diario_id]
        if consolidados:
            t = consolidados[0]
            return JsonResponse({
                'error': f'El turno #{t.numero} está incluido en el Cierre #{t.cierre_diario_id}. '
                         f'Eliminá primero ese cierre diario.'
            }, status=400)

        from .views_cobros import eliminar_cobros
        with transaction.atomic():
            eliminar_cobros(Cobro.objects.filter(turno_id__in=ids))
            eliminados, _ = Turno.objects.filter(pk__in=ids).delete()

        return JsonResponse({'success': True, 'eliminados': eliminados})


class EliminarCierresAjax(LoginRequiredMixin, View):
    def post(self, request):
        if not (request.user.is_staff or request.user.is_superuser):
            return JsonResponse({'error': 'Solo administradores pueden eliminar cierres.'}, status=403)
        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        ids = data.get('ids', [])
        if not ids:
            return JsonResponse({'error': 'No se recibieron IDs.'}, status=400)
        ids = lista_ids(ids)
        if not ids:
            return JsonResponse({'error': 'IDs inválidos.'}, status=400)

        # Si los cobros de un cierre ya se depuraron (limpieza mensual) o
        # cambiaron, sus turnos volverían a contarse en vivo con otros números
        # y Caja Grande / Ganancias se descuadrarían. En ese caso no se borra.
        for cierre in CierreDiario.objects.filter(pk__in=ids):
            turnos_ids = list(cierre.turnos.values_list('pk', flat=True))
            vivo_general = (PagoCobro.objects.filter(cobro__turno_id__in=turnos_ids,
                                                     cobro__estado=Cobro.ESTADO_CERRADO)
                            .aggregate(t=Sum('monto'))['t'] or Decimal('0'))
            vivo_adic = (ItemCobro.objects.filter(cobro__turno_id__in=turnos_ids,
                                                  cobro__estado=Cobro.ESTADO_CERRADO)
                         .aggregate(t=Sum('monto_adicional'))['t'] or Decimal('0'))
            if vivo_general != cierre.total_general or vivo_adic != cierre.total_adicionales:
                return JsonResponse({
                    'error': f'El Cierre #{cierre.pk} ya no coincide con sus cobros (se depuraron o '
                             f'modificaron después de cerrarlo). Eliminarlo descuadraría Caja Grande '
                             f'y Ganancias, así que no se puede.'
                }, status=400)

        with transaction.atomic():
            Turno.objects.filter(cierre_diario_id__in=ids).update(cierre_diario=None)
            eliminados, _ = CierreDiario.objects.filter(pk__in=ids).delete()

        return JsonResponse({'success': True, 'eliminados': eliminados})