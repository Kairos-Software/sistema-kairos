"""
views_depositos.py
Vistas para el módulo de Depósitos Bancarios.
"""
import json
import logging
from decimal import Decimal, InvalidOperation

from django.contrib.auth.mixins import LoginRequiredMixin
from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q, Sum, Min, Max
from django.http import JsonResponse
from django.shortcuts import render, get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views import View
from django.db import transaction
from django.utils.dateparse import parse_datetime
from core.paginacion import paginar
from core.resumen import armar_resumen, pesos, serie_diaria
from .validacion import (cargar_json, texto, entero, fecha_filtro, fecha_segura, parse_monto, DatoInvalido, controlar_largo, error_400, lista_ids)
from .models import DepositoBancario, DepositoTicket, RecaudacionDiaria, AjusteSaldoFavor
from .views_recaudaciones import (
    _totales_por_entidad, _ultima_diferencia, _recaudado_pendiente,
    ENTIDADES_VALIDAS,
)
from .permisos_cobranzas import PERM_REGISTRAR_DEPOSITOS, sin_permiso

logger = logging.getLogger(__name__)

# Tope para la foto/captura de un comprobante.
MAX_TAMANO_TICKET = 10 * 1024 * 1024  # 10 MB


def _ultimo_deposito(entidad: str):
    """El depósito vigente de la entidad (el mismo criterio que _ultima_diferencia)."""
    return (DepositoBancario.objects.filter(entidad=entidad)
            .order_by('-fecha', '-fecha_registro').first())


def _error_fecha_anterior_al_ultimo(entidad: str, fecha, que: str):
    """
    El saldo a favor se arrastra desde el ÚLTIMO depósito (por fecha). Un
    depósito o un uso de saldo cargado con una fecha anterior a ese queda
    fuera de la cadena y se ignora sin avisar, así que se rechaza.
    """
    ultimo = _ultimo_deposito(entidad)
    if ultimo and fecha < ultimo.fecha:
        return JsonResponse({
            'error': f'{que} no puede tener una fecha anterior al último depósito de esta entidad '
                     f'({ultimo.fecha:%d/%m/%Y}): el saldo a favor se calcula desde ese depósito y '
                     f'quedaría fuera de la cuenta.'
        }, status=400)
    return None


def _periodo_pendiente(entidad: str):
    """Rango de fechas (min, max) de la recaudación todavía no cubierta, o None."""
    agregado = (
        RecaudacionDiaria.objects
        .filter(entidad=entidad, cubierta_por__isnull=True)
        .aggregate(desde=Min('fecha'), hasta=Max('fecha'))
    )
    if agregado['desde'] is None:
        return None
    return agregado['desde'], agregado['hasta']


def _marcar_tickets_cargados(depositos):
    """
    Adjunta a cada DepositoBancario un set `.tickets_cargados` con los
    `tipo` que ya tienen ticket cargado (requiere que el queryset venga
    con `.prefetch_related('tickets')` para no disparar N+1 queries).
    """
    depositos = list(depositos)
    for d in depositos:
        d.tickets_cargados = {t.tipo for t in d.tickets.all()}
    return depositos


def retiros_caja_para_deposito(entidad: str):
    """Efectivo sacado de la caja del día para completar el próximo depósito
    de la entidad (retiros "Para depósito ..." posteriores al último depósito)."""
    from .models import RetiroCaja
    destino = {v: k for k, v in RetiroCaja.DESTINO_ENTIDAD.items()}.get(entidad)
    if not destino:
        return RetiroCaja.objects.none()
    qs = (RetiroCaja.objects.filter(activo=True, tipo=RetiroCaja.TIPO_RETIRO, destino=destino)
          .select_related('turno', 'operador', 'registrado_por').order_by('fecha'))
    ultimo = _ultimo_deposito(entidad)
    if ultimo:
        qs = qs.filter(fecha__gt=ultimo.fecha_registro)
    return qs


class DepositosView(LoginRequiredMixin, View):
    def get(self, request):
        PF = DepositoBancario.ENTIDAD_PAGOFACIL
        RP = DepositoBancario.ENTIDAD_RAPIPAGO
        WU = DepositoBancario.ENTIDAD_WESTERN_UNION

        entidad = request.GET.get('entidad', PF)
        if entidad not in ENTIDADES_VALIDAS:
            entidad = PF

        ultimos = _marcar_tickets_cargados(
            DepositoBancario.objects
            .filter(entidad=entidad)
            .select_related('realizado_por')
            .prefetch_related('tickets')[:10]
        )

        def _cant(ent):
            return DepositoBancario.objects.filter(entidad=ent).count()
        cant_pf, cant_rp, cant_wu = _cant(PF), _cant(RP), _cant(WU)

        # Pendiente/a-favor de cada entidad, para el pill del selector (igual
        # que en recaudaciones.html) — 'pendiente' se mantiene con signo para
        # otros cálculos, pero en pantalla siempre se separa en dos valores
        # no-negativos (pendiente_mostrar / a_favor).
        tot_pf = _totales_por_entidad(PF)
        tot_rp = _totales_por_entidad(RP)
        tot_wu = _totales_por_entidad(WU)
        tot_por_entidad = {PF: tot_pf, RP: tot_rp, WU: tot_wu}

        # ── Mensajes clave (igual que FrmDeposito del Excel de referencia) ──
        # 'Neto a depositar' nunca debe mostrarse negativo: si ya se depositó
        # de más, lo que "falta depositar" es $0 (el sobrante se ve aparte en
        # 'Última diferencia').
        neto_a_depositar    = tot_por_entidad[entidad]['pendiente_mostrar']
        saldo_anterior      = _ultima_diferencia(entidad)
        recaudado_pendiente = _recaudado_pendiente(entidad)
        periodo             = _periodo_pendiente(entidad)

        retiros_dep = list(retiros_caja_para_deposito(entidad))

        usos_saldo = (
            AjusteSaldoFavor.objects
            .filter(entidad=entidad)
            .select_related('registrado_por')[:15]
        )

        return render(request, 'cobranzas/depositos.html', {
            'entidad':             entidad,
            'entidad_label':       dict(DepositoBancario.ENTIDADES).get(entidad, entidad),
            'ultimos':             ultimos,
            'cant_pf':             cant_pf,
            'cant_rp':             cant_rp,
            'cant_wu':             cant_wu,
            'tot_pf':              tot_pf,
            'tot_rp':              tot_rp,
            'tot_wu':              tot_wu,
            'neto_a_depositar':    neto_a_depositar,
            'saldo_anterior':      saldo_anterior,
            'recaudado_pendiente': recaudado_pendiente,
            'periodo_desde':       periodo[0] if periodo else None,
            'periodo_hasta':       periodo[1] if periodo else None,
            'usos_saldo':          usos_saldo,
            'retiros_dep':         retiros_dep,
            'retiros_dep_total':   sum((r.monto for r in retiros_dep), Decimal('0')),
            'ENTIDAD_PF':          PF,
            'ENTIDAD_RP':          RP,
            'ENTIDAD_WU':          WU,
            'hoy':                 timezone.localdate(),
        })


class PendientesRecaudacionAjax(LoginRequiredMixin, View):
    """
    GET ?entidad=pagofacil|rapipago|western_union
    Devuelve las recaudaciones sin cubrir de esa entidad, para el selector de
    días al registrar un depósito.
    """
    def get(self, request):
        entidad = request.GET.get('entidad', '').strip()
        if entidad not in ENTIDADES_VALIDAS:
            return JsonResponse({'error': 'Entidad inválida.'}, status=400)

        pendientes = (
            RecaudacionDiaria.objects
            .filter(entidad=entidad, cubierta_por__isnull=True)
            .order_by('fecha')
        )
        return JsonResponse({
            'pendientes': [
                {
                    'id':            r.pk,
                    'fecha':         str(r.fecha),
                    'fecha_display': r.fecha.strftime('%d/%m/%Y'),
                    'monto':         float(r.monto),
                }
                for r in pendientes
            ],
        })


class RegistrarDepositoAjax(LoginRequiredMixin, View):
    raise_exception = True  # Devuelve 403 JSON-friendly en vez de redirect 302

    def post(self, request):
        denegado = sin_permiso(request.user, PERM_REGISTRAR_DEPOSITOS)
        if denegado:
            return denegado
        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        entidad = texto(data.get('entidad'))
        if entidad not in ENTIDADES_VALIDAS:
            return JsonResponse({'error': 'Entidad inválida.'}, status=400)

        fecha_raw = texto(data.get('fecha'))
        if not fecha_raw:
            return JsonResponse({'error': 'La fecha es obligatoria.'}, status=400)
        fecha = fecha_segura(fecha_raw)
        if fecha is None:
            return JsonResponse({'error': 'Fecha inválida. Usá el formato AAAA-MM-DD.'}, status=400)
        if fecha > timezone.localdate():
            return JsonResponse({'error': 'La fecha no puede ser futura.'}, status=400)
        error_fecha = _error_fecha_anterior_al_ultimo(entidad, fecha, 'El depósito')
        if error_fecha:
            return error_fecha

        def _parse_componente(nombre):
            try:
                return parse_monto(data.get(nombre), nombre)
            except DatoInvalido:
                return None

        monto_efectivo_fisico  = _parse_componente('monto_efectivo_fisico')
        monto_ya_en_banco      = _parse_componente('monto_ya_en_banco')
        if None in (monto_efectivo_fisico, monto_ya_en_banco):
            return JsonResponse({'error': 'Los montos deben ser números válidos, no negativos.'}, status=400)
        # La vieja "corrección" se sumaba al depósito; si llega, la página
        # quedó abierta desde antes de este cambio y calcularía distinto.
        if _parse_componente('monto_saldo_plataforma'):
            return JsonResponse({'error': 'La página está desactualizada. Recargala y volvé a cargar el depósito.'},
                                status=400)

        # Saldo a favor REAL que muestra la plataforma después de este depósito
        # (vacío = lo calcula el sistema). Ver DepositoBancario.diferencia_calculada.
        saldo_real = None
        if data.get('saldo_favor_real') not in (None, ''):
            saldo_real = _parse_componente('saldo_favor_real')
            if saldo_real is None:
                return JsonResponse({'error': 'El saldo a favor real tiene que ser un número, no negativo.'},
                                    status=400)
            saldo_real = saldo_real.quantize(Decimal('0.01'))

        monto = monto_efectivo_fisico + monto_ya_en_banco

        numero_comprobante = texto(data.get('numero_comprobante'))
        try:
            controlar_largo(DepositoBancario, 'numero_comprobante', numero_comprobante, 'El comprobante')
        except DatoInvalido as e:
            return error_400(e)
        observaciones      = texto(data.get('observaciones'))

        try:
            recaudaciones_ids = [int(i) for i in data.get('recaudaciones_ids', [])]
        except (ValueError, TypeError):
            return JsonResponse({'error': 'IDs de recaudación inválidos.'}, status=400)

        # Sin plata depositada solo se puede corregir el saldo, sin cubrir días.
        if monto <= 0:
            if saldo_real is None:
                return JsonResponse({'error': 'El monto total debe ser mayor a cero.'}, status=400)
            if recaudaciones_ids:
                return JsonResponse({'error': 'Para cubrir días de recaudación tiene que haber plata '
                                              'depositada. Si solo querés corregir el saldo, destildá los días.'},
                                    status=400)

        try:
            with transaction.atomic():
                # Recaudaciones seleccionadas para este depósito: se valida
                # que sean de esta entidad y sigan sin cubrir (protege contra
                # dos personas depositando casi al mismo tiempo).
                seleccionadas = list(
                    RecaudacionDiaria.objects
                    .select_for_update()
                    .filter(pk__in=recaudaciones_ids, entidad=entidad, cubierta_por__isnull=True)
                )
                if len(seleccionadas) != len(set(recaudaciones_ids)):
                    return JsonResponse({
                        'error': 'Alguna recaudación seleccionada ya no está disponible '
                                 '(puede que otra persona ya la haya cubierto). Recargá la página.'
                    }, status=409)

                # Snapshot del cálculo ANTES de este depósito → 'diferencia'
                # (y el resto de los campos) reflejan el cálculo tal como
                # estaba en ese momento, igual que
                # ModDepositos.bas::RegistrarRecaudacion del Excel de
                # referencia, pero guardado para que el historial quede
                # auditable (no solo el resultado final).
                saldo_anterior_momento = _ultima_diferencia(entidad)  # None = sin depósito previo
                recaudado_pendiente_momento = sum((r.monto for r in seleccionadas), Decimal('0'))
                pendiente_al_momento = recaudado_pendiente_momento - (saldo_anterior_momento or Decimal('0'))
                neto_a_depositar_momento = max(pendiente_al_momento, Decimal('0'))
                diferencia = monto - pendiente_al_momento
                diferencia_calculada = None
                if saldo_real is not None and saldo_real != diferencia:
                    diferencia_calculada, diferencia = diferencia, saldo_real

                if seleccionadas:
                    periodo_desde_momento = min(r.fecha for r in seleccionadas)
                    periodo_hasta_momento = max(r.fecha for r in seleccionadas)
                else:
                    periodo_desde_momento = periodo_hasta_momento = None

                deposito = DepositoBancario.objects.create(
                    entidad=entidad,
                    fecha=fecha,
                    monto_efectivo_fisico=monto_efectivo_fisico,
                    monto_ya_en_banco=monto_ya_en_banco,
                    monto=monto,
                    numero_comprobante=numero_comprobante,
                    diferencia=diferencia,
                    diferencia_calculada=diferencia_calculada,
                    recaudado_pendiente_momento=recaudado_pendiente_momento,
                    saldo_anterior_momento=saldo_anterior_momento,
                    neto_a_depositar_momento=neto_a_depositar_momento,
                    periodo_desde_momento=periodo_desde_momento,
                    periodo_hasta_momento=periodo_hasta_momento,
                    observaciones=observaciones,
                    realizado_por=request.user,
                )

                RecaudacionDiaria.objects.filter(pk__in=[r.pk for r in seleccionadas]).update(
                    cubierta_por=deposito
                )
        except Exception:
            # El detalle técnico va al log del servidor, no a la pantalla.
            logger.exception('Error al registrar un depósito de %s', entidad)
            return JsonResponse({'error': 'No se pudo guardar el depósito. Probá de nuevo; si '
                                          'sigue fallando, avisá al administrador.'}, status=500)

        nuevo_total = (
            DepositoBancario.objects.filter(entidad=entidad)
            .aggregate(t=Sum('monto'))['t'] or Decimal('0')
        )

        fecha_display = deposito.fecha.strftime('%d/%m/%Y')

        try:
            realizado_por_str = request.user.get_full_name() or request.user.username
        except Exception:
            realizado_por_str = str(request.user.pk)

        periodo_str = None
        if deposito.periodo_desde_momento:
            periodo_str = (
                f"{deposito.periodo_desde_momento.strftime('%d/%m/%Y')} al "
                f"{deposito.periodo_hasta_momento.strftime('%d/%m/%Y')}"
            )

        return JsonResponse({
            'success':            True,
            'deposito_id':        deposito.pk,
            'entidad':            entidad,
            'entidad_label':      deposito.get_entidad_display(),
            'fecha':              fecha_display,
            'monto_efectivo_fisico':  float(deposito.monto_efectivo_fisico),
            'monto_ya_en_banco':      float(deposito.monto_ya_en_banco),
            'monto_saldo_plataforma': float(deposito.monto_saldo_plataforma),
            'monto':              float(deposito.monto),
            'numero_comprobante': deposito.numero_comprobante or '',
            'diferencia':         float(deposito.diferencia) if deposito.diferencia is not None else None,
            'diferencia_calculada': (float(deposito.diferencia_calculada)
                                     if deposito.diferencia_calculada is not None else None),
            'recaudado_pendiente_momento': float(deposito.recaudado_pendiente_momento) if deposito.recaudado_pendiente_momento is not None else None,
            'saldo_anterior_momento':      float(deposito.saldo_anterior_momento) if deposito.saldo_anterior_momento is not None else None,
            'neto_a_depositar_momento':    float(deposito.neto_a_depositar_momento) if deposito.neto_a_depositar_momento is not None else None,
            'periodo_momento':    periodo_str,
            'recaudaciones_cubiertas_ids': [r.pk for r in seleccionadas],
            'observaciones':      deposito.observaciones or '',
            'realizado_por':      realizado_por_str,
            'nuevo_total':        float(nuevo_total),
        })


class HistorialDepositosView(LoginRequiredMixin, View):
    def get(self, request):
        desde         = fecha_filtro(request.GET.get('desde'))
        hasta         = fecha_filtro(request.GET.get('hasta'))
        entidad       = request.GET.get('entidad', '').strip()

        qs = (
            DepositoBancario.objects
            .select_related('realizado_por')
            .prefetch_related('recaudaciones_cubiertas', 'tickets')
            .all()
        )

        if desde:
            qs = qs.filter(fecha__gte=desde)
        if hasta:
            qs = qs.filter(fecha__lte=hasta)
        if entidad in ENTIDADES_VALIDAS:
            qs = qs.filter(entidad=entidad)

        total_filtrado = qs.aggregate(t=Sum('monto'))['t'] or Decimal('0')

        def _total_ent(ent):
            return (qs.filter(entidad=ent).aggregate(t=Sum('monto'))['t']
                    or Decimal('0'))
        total_pf_filtrado = _total_ent(DepositoBancario.ENTIDAD_PAGOFACIL)
        total_rp_filtrado = _total_ent(DepositoBancario.ENTIDAD_RAPIPAGO)
        total_wu_filtrado = _total_ent(DepositoBancario.ENTIDAD_WESTERN_UNION)

        pagina = paginar(request, qs)
        pagina.object_list = _marcar_tickets_cargados(list(pagina.object_list))
        resumen = armar_resumen([], serie_diaria(qs, 'fecha', 'monto', es_fecha_hora=False),
                                'Depositado por día')

        return render(request, 'cobranzas/historial_depositos.html', {
            'depositos':          pagina,
            'pagina':             pagina,
            'resumen':            resumen,
            'desde':              desde,
            'hasta':              hasta,
            'entidad':            entidad,
            'total_filtrado':     total_filtrado,
            'total_pf_filtrado':  total_pf_filtrado,
            'total_rp_filtrado':  total_rp_filtrado,
            'total_wu_filtrado':  total_wu_filtrado,
            'ENTIDAD_PF':         DepositoBancario.ENTIDAD_PAGOFACIL,
            'ENTIDAD_RP':         DepositoBancario.ENTIDAD_RAPIPAGO,
            'ENTIDAD_WU':         DepositoBancario.ENTIDAD_WESTERN_UNION,
        })
    

class TicketDepositoAjax(LoginRequiredMixin, View):
    """
    Ver/editar el comprobante asociado a un DepositoBancario. Un depósito
    puede tener hasta 3 tickets (uno por componente: efectivo/banco/
    plataforma) — el parámetro `tipo` identifica cuál.
    """

    CAMPOS_TEXTO = [
        'numero_operacion', 'banco', 'titular_nombre', 'titular_cuit',
        'cuenta_origen', 'destinatario', 'cuenta_destino', 'sucursal',
        'concepto', 'estado', 'observaciones',
    ]

    def _validar_tipo(self, tipo):
        return tipo if tipo in dict(DepositoTicket.TIPOS) else None

    def get(self, request):
        deposito_id = entero(request.GET.get('deposito_id')) or 0
        tipo = self._validar_tipo(request.GET.get('tipo', ''))
        if tipo is None:
            return JsonResponse({'error': 'Tipo de ticket inválido.'}, status=400)

        deposito = get_object_or_404(DepositoBancario, pk=deposito_id)
        ticket = DepositoTicket.objects.filter(deposito=deposito, tipo=tipo).first()

        if ticket is None:
            return JsonResponse({'existe': False})

        data = {campo: getattr(ticket, campo) for campo in self.CAMPOS_TEXTO}
        fecha_hora_local = (
            timezone.localtime(ticket.fecha_hora_ticket) if ticket.fecha_hora_ticket else None
        )
        data.update({
            'existe':            True,
            'fecha_hora_ticket': fecha_hora_local.isoformat() if fecha_hora_local else '',
            'monto_ticket':      float(ticket.monto_ticket) if ticket.monto_ticket is not None else None,
            'imagen_url':        ticket.imagen.url if ticket.imagen else '',
        })
        return JsonResponse(data)

    def post(self, request):
        denegado = sin_permiso(request.user, PERM_REGISTRAR_DEPOSITOS)
        if denegado:
            return denegado
        try:
            deposito_id = int(request.POST.get('deposito_id'))
        except (TypeError, ValueError):
            return JsonResponse({'error': 'Depósito inválido.'}, status=400)
        tipo = self._validar_tipo(request.POST.get('tipo', ''))
        if tipo is None:
            return JsonResponse({'error': 'Tipo de ticket inválido.'}, status=400)

        # Todo se valida ANTES de crear el ticket (antes quedaba un ticket
        # vacío creado aunque después el monto fuera inválido).
        monto_raw = request.POST.get('monto_ticket', '').strip()
        monto_ticket = None
        if monto_raw:
            try:
                monto_ticket = Decimal(monto_raw.replace(',', '.'))
            except InvalidOperation:
                return JsonResponse({'error': 'El monto del ticket es inválido.'}, status=400)
            if not monto_ticket.is_finite() or abs(monto_ticket) > Decimal('9999999999.99'):
                return JsonResponse({'error': 'El monto del ticket es inválido.'}, status=400)

        try:
            for campo in self.CAMPOS_TEXTO:
                controlar_largo(DepositoTicket, campo, texto(request.POST.get(campo)),
                                campo.replace('_', ' ').capitalize())
        except DatoInvalido as e:
            return error_400(e)

        imagen = request.FILES.get('imagen')
        if imagen is not None:
            if imagen.size > MAX_TAMANO_TICKET:
                return JsonResponse({'error': 'La imagen es demasiado grande (máximo 10 MB).'}, status=400)
            try:
                # Verifica con Pillow que sea realmente una imagen (no solo la extensión).
                forms.ImageField().clean(imagen)
            except ValidationError:
                return JsonResponse({'error': 'El archivo no es una imagen válida (JPG, PNG, etc.).'},
                                    status=400)
            imagen.seek(0)

        deposito = get_object_or_404(DepositoBancario, pk=deposito_id)
        ticket, _ = DepositoTicket.objects.get_or_create(deposito=deposito, tipo=tipo)

        for campo in self.CAMPOS_TEXTO:
            setattr(ticket, campo, texto(request.POST.get(campo)))

        fecha_hora_raw = request.POST.get('fecha_hora_ticket', '').strip()
        try:
            fecha_hora_parsed = parse_datetime(fecha_hora_raw) if fecha_hora_raw else None
        except ValueError:
            fecha_hora_parsed = None
        if fecha_hora_parsed and timezone.is_naive(fecha_hora_parsed):
            # El <input type="datetime-local"> manda un valor sin timezone,
            # que representa la hora local (America/Argentina/Buenos_Aires).
            fecha_hora_parsed = timezone.make_aware(fecha_hora_parsed)
        ticket.fecha_hora_ticket = fecha_hora_parsed

        ticket.monto_ticket = monto_ticket
        if imagen is not None:
            ticket.imagen = imagen

        ticket.cargado_por = request.user
        ticket.save()

        return JsonResponse({
            'success':     True,
            'deposito_id': deposito.pk,
            'tipo':        tipo,
            'imagen_url':  ticket.imagen.url if ticket.imagen else '',
        })


class EliminarDepositosAjax(LoginRequiredMixin, View):
    """Elimina uno o varios DepositoBancario por ID. Solo staff/superuser."""
    def post(self, request):
        if not (request.user.is_staff or request.user.is_superuser):
            return JsonResponse({'error': 'Solo administradores pueden eliminar depósitos.'}, status=403)
        data, error_json = cargar_json(request)
        if error_json:
            return error_json
 
        ids = data.get('ids', [])
        if not ids:
            return JsonResponse({'error': 'No se recibieron IDs.'}, status=400)
        ids = lista_ids(ids)
        if not ids:
            return JsonResponse({'error': 'IDs inválidos.'}, status=400)
 
        # Cada depósito arrastra el saldo del anterior (saldo_anterior_momento /
        # diferencia). Borrar uno del medio deja mal calculados todos los que
        # vinieron después, así que solo se puede borrar desde el último.
        for d in DepositoBancario.objects.filter(pk__in=ids):
            posterior = (
                DepositoBancario.objects
                .filter(entidad=d.entidad)
                .exclude(pk__in=ids)
                .filter(Q(fecha__gt=d.fecha) |
                        Q(fecha=d.fecha, fecha_registro__gt=d.fecha_registro))
                .order_by('fecha', 'fecha_registro')
                .first()
            )
            if posterior:
                return JsonResponse({
                    'error': f'El depósito #{d.pk} ({d.get_entidad_display()}) tiene depósitos '
                             f'posteriores (#{posterior.pk}). Solo se puede eliminar el último '
                             f'depósito de cada entidad: eliminá primero los posteriores.'
                }, status=400)

        with transaction.atomic():
            eliminados, _ = DepositoBancario.objects.filter(pk__in=ids).delete()

        return JsonResponse({'success': True, 'eliminados': eliminados})


class UsarSaldoFavorAjax(LoginRequiredMixin, View):
    """
    Registra un uso del saldo a favor (ej: carga de SUBE con el crédito de
    la plataforma) que no pasa por un depósito real. Resta del saldo a
    favor vigente vía AjusteSaldoFavor — ver _ultima_diferencia().
    """
    def post(self, request):
        denegado = sin_permiso(request.user, PERM_REGISTRAR_DEPOSITOS)
        if denegado:
            return denegado
        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        entidad = texto(data.get('entidad'))
        if entidad not in ENTIDADES_VALIDAS:
            return JsonResponse({'error': 'Entidad inválida.'}, status=400)

        fecha_raw = texto(data.get('fecha'))
        if not fecha_raw:
            return JsonResponse({'error': 'La fecha es obligatoria.'}, status=400)
        fecha = fecha_segura(fecha_raw)
        if fecha is None:
            return JsonResponse({'error': 'Fecha inválida. Usá el formato AAAA-MM-DD.'}, status=400)
        if fecha > timezone.localdate():
            return JsonResponse({'error': 'La fecha no puede ser futura.'}, status=400)
        error_fecha = _error_fecha_anterior_al_ultimo(entidad, fecha, 'El uso de saldo a favor')
        if error_fecha:
            return error_fecha

        try:
            monto = parse_monto(data.get('monto'), 'Monto', estricto_positivo=True)
        except DatoInvalido as e:
            return error_400(e)

        motivo = texto(data.get('motivo'))
        if not motivo:
            return JsonResponse({'error': 'Indicá para qué se usó el saldo (ej: carga SUBE).'}, status=400)

        observaciones = texto(data.get('observaciones'))
        try:
            controlar_largo(AjusteSaldoFavor, 'motivo', motivo, 'El motivo')
        except DatoInvalido as e:
            return error_400(e)

        with transaction.atomic():
            # Bloquea el último depósito de la entidad: dos usos simultáneos no
            # pueden gastar el mismo saldo a favor.
            ultimo = (DepositoBancario.objects.select_for_update()
                      .filter(entidad=entidad).order_by('-fecha', '-fecha_registro').first())
            disponible = _ultima_diferencia(entidad) if ultimo else None
            if disponible is None or disponible <= 0:
                return JsonResponse({'error': 'Esta entidad no tiene saldo a favor para usar.'},
                                    status=400)
            if monto > disponible:
                return JsonResponse({
                    'error': f'El monto (${monto:,.2f}) supera el saldo a favor disponible '
                             f'(${disponible:,.2f}).'
                }, status=400)
            uso = AjusteSaldoFavor.objects.create(
                entidad=entidad,
                fecha=fecha,
                monto=monto,
                motivo=motivo,
                observaciones=observaciones,
                registrado_por=request.user,
            )

        saldo_anterior = _ultima_diferencia(entidad)
        totales = _totales_por_entidad(entidad)

        try:
            realizado_por_str = request.user.get_full_name() or request.user.username
        except Exception:
            realizado_por_str = str(request.user.pk)

        return JsonResponse({
            'success':            True,
            'uso_id':             uso.pk,
            'fecha':              uso.fecha.strftime('%d/%m/%Y'),
            'monto':              float(uso.monto),
            'motivo':             uso.motivo,
            'observaciones':      uso.observaciones or '',
            'realizado_por':      realizado_por_str,
            'saldo_anterior':     float(saldo_anterior) if saldo_anterior is not None else None,
            'neto_a_depositar':   float(totales['pendiente_mostrar']),
            'a_favor':            float(totales['a_favor']),
        })


class EliminarUsoSaldoFavorAjax(LoginRequiredMixin, View):
    """Elimina un AjusteSaldoFavor. Solo staff/superuser."""
    def post(self, request):
        if not (request.user.is_staff or request.user.is_superuser):
            return JsonResponse({'error': 'Solo administradores pueden eliminar usos de saldo a favor.'}, status=403)

        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        uso_id = entero(data.get('id'))
        if not uso_id:
            return JsonResponse({'error': 'No se recibió el ID.'}, status=400)

        uso = get_object_or_404(AjusteSaldoFavor, pk=uso_id)
        entidad = uso.entidad

        with transaction.atomic():
            uso.delete()

        saldo_anterior = _ultima_diferencia(entidad)
        totales = _totales_por_entidad(entidad)

        return JsonResponse({
            'success':          True,
            'entidad':          entidad,
            'saldo_anterior':   float(saldo_anterior) if saldo_anterior is not None else None,
            'neto_a_depositar': float(totales['pendiente_mostrar']),
            'a_favor':          float(totales['a_favor']),
        })