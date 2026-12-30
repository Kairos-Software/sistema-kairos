"""
views_recaudaciones.py
Vistas para el módulo de Recaudaciones Diarias (PagoFácil / RapiPago).

Lógica de negocio:
  - Cada día se registra UNA recaudación por entidad (unique_together).
  - Si ya existe para esa entidad+fecha se puede modificar (PUT-like via POST con pk).
  - El balance pendiente de depositar se calcula en tiempo real:
      pendiente = SUM(RecaudacionDiaria.monto) - SUM(DepositoBancario.monto)
    (filtrado por entidad en ambos lados)
"""
import json
from decimal import Decimal, InvalidOperation

from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import IntegrityError, transaction
from django.db.models import Sum, Q
from django.http import JsonResponse
from django.shortcuts import render, get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views import View

from decimal import Decimal

from core.paginacion import paginar
from core.resumen import armar_resumen, pesos, serie_diaria
from .validacion import (error_400, cargar_json, texto, entero, fecha_filtro, fecha_segura, parse_monto, DatoInvalido, lista_ids)
from .models import (
    RecaudacionDiaria, DepositoBancario, AjusteSaldoFavor, ItemCobro, Cobro, PagoCobro,
    ComisionEntidad, CierreDiario,
)


# Entidades válidas de recaudación/depósito (mismas 3 en todo el módulo).
ENTIDADES_VALIDAS = {e for e, _ in RecaudacionDiaria.ENTIDADES}

# Canal de ItemCobro que corresponde a cada entidad de recaudación.
CANAL_POR_ENTIDAD = {
    RecaudacionDiaria.ENTIDAD_PAGOFACIL:     ItemCobro.CANAL_PAGOFACIL,
    RecaudacionDiaria.ENTIDAD_RAPIPAGO:      ItemCobro.CANAL_RAPIPAGO,
    RecaudacionDiaria.ENTIDAD_WESTERN_UNION: ItemCobro.CANAL_WESTERN_UNION,
}


# Qué NO se declara en la recaudación de cada entidad (regla del negocio):
#   - PagoFácil: su ticket de cierre separa "Efectivo" de "Pago Electrónico".
#     Pago Electrónico es la TARJETA pasada por la terminal de PagoFácil (esa
#     plata ya la tiene PagoFácil): no se declara. Todo lo demás figura como
#     "Efectivo" en el ticket y SÍ se declara, incluidas las transferencias
#     que el cliente le hizo al negocio (para PagoFácil, lo cobró el negocio).
#     Verificado con el historial de producción (25/11/2026): con esta regla
#     13 de 26 días cierran exacto (la diferencia es solo redondeo), contra 4
#     con "solo efectivo"; el resto son días cargados acumulando varios.
#   - RapiPago / Western Union: todo junto, sin separar.
METODOS_NO_DECLARADOS = {
    RecaudacionDiaria.ENTIDAD_PAGOFACIL: {PagoCobro.METODO_DEBITO, PagoCobro.METODO_CREDITO},
}

CENT = Decimal('0.01')

# Corrección manual boleta por boleta: una diferencia mayor entre lo cargado y
# la boleta real ya no parece un redondeo sino un error de carga.
MAX_REDONDEO_FACTURA = Decimal('1000')

# Redondeo deducido del ticket: se redondea hacia arriba al próximo $100
# (18.246,86 -> 18.300; 295.485,48 -> 295.500), así que cada boleta puede
# tener menos de $100 adentro. Más que eso ya no es redondeo: es algo para revisar.
MAX_REDONDEO_AUTO_POR_BOLETA = Decimal('100')


def _no_declarado_por_cobro(entidad: str, cobro_ids) -> dict:
    """
    {cobro_id: fracción (0 a 1) de sus facturas que NO se declara a la entidad}.
    La tarjeta paga la factura primero: en el caso común "factura 31.200 con
    débito + adicional 1.500 en efectivo", la factura entera fue Pago
    Electrónico (fracción 1). Si un cobro mezcla canales, la parte con tarjeta
    se reparte en proporción a las facturas de cada canal.
    """
    excluidos = METODOS_NO_DECLARADOS.get(entidad)
    if not excluidos or not cobro_ids:
        return {}
    tarjeta = {
        r['cobro_id']: r['s'] for r in
        PagoCobro.objects.filter(cobro_id__in=cobro_ids, metodo__in=excluidos)
        .order_by().values('cobro_id').annotate(s=Sum('monto'))
    }
    if not tarjeta:
        return {}
    fac_total = {
        r['cobro_id']: r['s'] for r in
        ItemCobro.objects.filter(cobro_id__in=tarjeta.keys())
        .order_by().values('cobro_id').annotate(s=Sum('monto_servicio'))
    }
    out = {}
    for cid, t in tarjeta.items():
        ft = fac_total.get(cid) or Decimal('0')
        if t > 0 and ft > 0:
            out[cid] = min(t, ft) / ft
    return out


def _pesos(valor) -> str:
    """Formato argentino para mensajes: Decimal('18246.86') -> '$18.246,86'."""
    v = Decimal(valor or 0).quantize(CENT)
    entero, dec = f'{abs(v):,.2f}'.split('.')
    return f"{'-' if v < 0 else ''}${entero.replace(',', '.')},{dec}"


def _rango_dia(campo, fecha):
    """Filtro de un día local como rango de fecha-hora: equivale a campo__date=fecha
    pero no convierte la fecha de cada fila de la tabla (es mucho más rápido)."""
    from datetime import datetime, time, timedelta
    tz = timezone.get_current_timezone()
    inicio = timezone.make_aware(datetime.combine(fecha, time.min), tz)
    fin = timezone.make_aware(datetime.combine(fecha + timedelta(days=1), time.min), tz)
    return {f'{campo}__gte': inicio, f'{campo}__lt': fin}


def _sistema_por_canal(entidad: str, fecha) -> dict:
    """
    Lo que el SISTEMA registró en cobros por el canal de esa entidad, para
    una fecha dada (según fecha_cierre del cobro). Sirve para contrastar
    contra la recaudación que el cajero carga a mano leyéndola de la
    plataforma: si no coinciden, hay algo mal cargado de un lado o del otro.

    'valor_facial' es la suma de facturas (monto_servicio, plata de terceros)
    que corresponde declarar: todas, menos en PagoFácil lo cobrado con tarjeta
    en su terminal ('boletas_tarjeta', ver METODOS_NO_DECLARADOS y
    _no_declarado_por_cobro). 'cant_tarjeta' = cobros con algo de tarjeta;
    'cant_tarjeta_parcial' = de esos, los que también tienen parte declarada.
    'comision' = comisión por boleta de la entidad (ComisionEntidad vigente en
    esa fecha) × cantidad de boletas declaradas. Ej. RapiPago: 4 × $55 = $220.
    'boletas' = valor_facial − comision → el número que se compara con lo que
    carga el cajero (en RapiPago, la columna "Débito" de su resumen).
    'adicionales' = SUM(monto_adicional) de todos los medios (ganancia, no se
    declara), que incluye 'redondeos'; 'adicionales_propios' = sin redondeos.
    'tope_redondeo' = hasta cuánto de diferencia a favor del sistema se
    puede tomar como redondeo cargado dentro de las facturas: $100 por cada
    boleta declarada con factura "redonda" (sin centavos, múltiplo de $50),
    que son las únicas que pueden tener un redondeo adentro.
    """
    com = ComisionEntidad.vigente(entidad, fecha)
    comision_unit = com.monto_por_boleta if com else Decimal('0')
    vacio = {
        'boletas': Decimal('0'), 'valor_facial': Decimal('0'), 'boletas_todos': Decimal('0'),
        'boletas_tarjeta': Decimal('0'), 'cant_tarjeta': 0, 'cant_tarjeta_parcial': 0,
        'comision': Decimal('0'), 'comision_unit': comision_unit, 'comision_cant': 0,
        'comision_desde': str(com.vigente_desde) if com else None,
        'adicionales': Decimal('0'), 'redondeos': Decimal('0'),
        'adicionales_propios': Decimal('0'), 'total': Decimal('0'),
        'cant': 0, 'cant_redondas': 0, 'tope_redondeo': Decimal('0'),
        'sin_tarjeta': entidad in METODOS_NO_DECLARADOS,
    }
    canal = CANAL_POR_ENTIDAD.get(entidad)
    if canal is None or fecha is None:
        return vacio

    items = list(
        ItemCobro.objects
        .filter(cobro__estado=Cobro.ESTADO_CERRADO, canal=canal,
                **_rango_dia('cobro__fecha_cierre', fecha))
        .values('cobro_id', 'monto_servicio', 'monto_adicional', 'monto_redondeo', 'cantidad')
    )
    if not items:
        return vacio

    boletas_cobro = {}
    unidades_cobro = {}   # boletas (unidades) de este canal por cobro, para la comisión
    redondas_cobro = {}   # boletas con factura "redonda" (pueden tener un redondeo adentro)
    adicionales = Decimal('0')
    redondeos = Decimal('0')
    for it in items:
        cid = it['cobro_id']
        boletas_cobro[cid] = boletas_cobro.get(cid, Decimal('0')) + it['monto_servicio']
        unidades_cobro[cid] = unidades_cobro.get(cid, 0) + (it['cantidad'] or 1)
        fac = it['monto_servicio']
        if fac > 0 and fac == fac.to_integral_value() and int(fac) % 50 == 0:
            redondas_cobro[cid] = redondas_cobro.get(cid, 0) + 1
        adicionales += it['monto_adicional']
        redondeos += it['monto_redondeo']

    frac = _no_declarado_por_cobro(entidad, list(boletas_cobro))

    r = dict(vacio)
    unidades_declaradas = 0
    redondas_declaradas = 0
    for cid, bol in boletas_cobro.items():
        r['boletas_todos'] += bol
        no_decl = (bol * frac.get(cid, Decimal('0'))).quantize(CENT)
        decl = bol - no_decl
        if no_decl > 0:
            r['boletas_tarjeta'] += no_decl
            r['cant_tarjeta'] += 1
            if decl > 0:
                r['cant_tarjeta_parcial'] += 1
        if decl > 0:
            r['valor_facial'] += decl
            unidades_declaradas += unidades_cobro[cid]
            redondas_declaradas += redondas_cobro.get(cid, 0)

    r['adicionales'] = adicionales
    r['redondeos'] = redondeos
    r['adicionales_propios'] = adicionales - redondeos
    r['total'] = r['boletas_todos'] + adicionales
    r['cant'] = len(boletas_cobro)
    r['comision_cant'] = unidades_declaradas
    r['comision'] = (comision_unit * unidades_declaradas).quantize(CENT)
    r['boletas'] = r['valor_facial'] - r['comision']
    r['cant_redondas'] = redondas_declaradas
    r['tope_redondeo'] = MAX_REDONDEO_AUTO_POR_BOLETA * redondas_declaradas
    return r


def redondeo_detectado(sist: dict, monto) -> Decimal:
    """
    Redondeo que quedó cargado DENTRO de las facturas, deducido del ticket:
    si el sistema tiene un poco más que lo que se declara (el ticket de la
    plataforma), esa diferencia es lo que se cobró de más al redondear, y es
    ganancia. Ej. PagoFácil 24/11/2026: sistema $248.200 en efectivo, ticket
    $248.065,60 -> $134,40 de redondeo.

    Solo se toma como redondeo si la diferencia es a favor del sistema y no
    pasa el tope (ver 'tope_redondeo'). Si el ticket tiene MÁS que el sistema,
    o la diferencia es demasiado grande, no es redondeo: es algo para revisar.
    """
    if monto is None:
        return Decimal('0')
    dif = (sist['boletas'] - Decimal(monto)).quantize(CENT)
    if dif > 0 and dif <= sist['tope_redondeo']:
        return dif
    return Decimal('0')


def recalcular_redondeo_recaudaciones(fechas=None) -> int:
    """
    Vuelve a calcular RecaudacionDiaria.redondeo (todas, o las de esas fechas).
    Se llama al registrar una recaudación y cada vez que cambian los cobros de
    un día que ya tiene recaudación, para que el redondeo nunca se cuente dos
    veces (si después se corrigen las boletas una por una, la diferencia con
    el ticket baja y este redondeo baja en lo mismo). Devuelve cuántas cambió.
    """
    qs = RecaudacionDiaria.objects.all()
    if fechas is not None:
        fechas = {f for f in fechas if f}
        if not fechas:
            return 0
        qs = qs.filter(fecha__in=fechas)
    cambiadas = 0
    for rec in qs:
        nuevo = redondeo_detectado(_sistema_por_canal(rec.entidad, rec.fecha), rec.monto)
        if nuevo != rec.redondeo:
            RecaudacionDiaria.objects.filter(pk=rec.pk).update(redondeo=nuevo)
            cambiadas += 1
    return cambiadas


def _sistema_json(s: dict) -> dict:
    """Versión serializable (Decimal → float) de _sistema_por_canal()."""
    return {k: (float(v) if isinstance(v, Decimal) else v) for k, v in s.items()}


# ─────────────────────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────────────────────

def _ultima_diferencia(entidad: str):
    """
    Saldo a favor/en contra vigente para esa entidad: la diferencia del
    último depósito, descontando cualquier uso posterior del saldo a favor
    (AjusteSaldoFavor — ej. cargas de SUBE hechas directo con el saldo de
    la plataforma, sin pasar por un depósito real). None si todavía no
    hubo ningún depósito para esta entidad.
    """
    ultimo = (
        DepositoBancario.objects
        .filter(entidad=entidad)
        .order_by('-fecha', '-fecha_registro')
        .first()
    )
    if ultimo is None:
        return None

    usos = (
        AjusteSaldoFavor.objects
        .filter(entidad=entidad)
        .filter(
            Q(fecha__gt=ultimo.fecha) |
            Q(fecha=ultimo.fecha, fecha_registro__gt=ultimo.fecha_registro)
        )
        .aggregate(t=Sum('monto'))['t'] or Decimal('0')
    )
    return (ultimo.diferencia or Decimal('0')) - usos


def _recaudado_pendiente(entidad: str) -> Decimal:
    """
    Suma exacta de RecaudacionDiaria todavía no cubierta por ningún depósito
    (cubierta_por__isnull=True). Reemplaza la vieja aproximación por rango de
    fechas: cada recaudación queda marcada por el depósito que la cubrió al
    registrarse (ver RegistrarDepositoAjax en views_depositos.py), así que
    esto es exacto sin importar si depósito y recaudación caen el mismo día.
    """
    return (
        RecaudacionDiaria.objects
        .filter(entidad=entidad, cubierta_por__isnull=True)
        .aggregate(t=Sum('monto'))['t'] or Decimal('0')
    )


def _totales_por_entidad(entidad: str) -> dict:
    """
    Devuelve recaudado/depositado (totales informativos, todo el historial)
    y pendiente (el número accionable) para una entidad.

    'pendiente' = Recaudado pendiente (exacto, día por día) − Saldo anterior
    (diferencia del último depósito). Es la misma fórmula que usa
    FrmDeposito en el Excel de referencia para "Neto a depositar" — ya no es
    recaudado_total − depositado_total acumulado, porque con selección
    exacta de días esas dos cuentas pueden divergir (ej. si un depósito no
    cubre absolutamente todo lo pendiente).
    """
    recaudado  = (
        RecaudacionDiaria.objects
        .filter(entidad=entidad)
        .aggregate(t=Sum('monto'))['t'] or Decimal('0')
    )
    depositado = (
        DepositoBancario.objects
        .filter(entidad=entidad)
        .aggregate(t=Sum('monto'))['t'] or Decimal('0')
    )
    recaudado_pendiente = _recaudado_pendiente(entidad)
    saldo_anterior = _ultima_diferencia(entidad) or Decimal('0')
    pendiente = recaudado_pendiente - saldo_anterior
    return {
        # 'recaudado' es un acumulado de TODO el historial (crece para
        # siempre, incluso después de depositado) — no se muestra en
        # pantalla porque no aporta información accionable, ver
        # 'recaudado_pendiente' para el número que sí importa día a día.
        'recaudado':            recaudado,
        'recaudado_pendiente':  recaudado_pendiente,
        'depositado':           depositado,
        'pendiente':            pendiente,
        # 'pendiente' se mantiene con signo (lo usa el cálculo de 'diferencia'
        # en views_depositos.py). Para mostrar en pantalla conviene separarlo
        # en dos valores siempre positivos: lo que falta depositar, o —si se
        # depositó de más— el saldo a favor.
        'pendiente_mostrar': max(pendiente, Decimal('0')),
        'a_favor':           max(-pendiente, Decimal('0')),
    }


def _recaudacion_as_dict(r: RecaudacionDiaria) -> dict:
    try:
        fecha_display = r.fecha.strftime('%d/%m/%Y')
    except AttributeError:
        from datetime import datetime
        fecha_display = datetime.strptime(str(r.fecha), '%Y-%m-%d').strftime('%d/%m/%Y')

    return {
        'id':            r.pk,
        'entidad':       r.entidad,
        'entidad_label': r.get_entidad_display(),
        'fecha':         fecha_display,
        'fecha_iso':     str(r.fecha),
        'monto':         float(r.monto),
        'observaciones': r.observaciones or '',
        'cubierta_por_id': r.cubierta_por_id,
        'registrado_por': (
            r.registrado_por.get_full_name() or r.registrado_por.username
            if r.registrado_por else '—'
        ),
    }


# ─────────────────────────────────────────────────────────────
# VISTA PRINCIPAL
# ─────────────────────────────────────────────────────────────

class RecaudacionesView(LoginRequiredMixin, View):
    def get(self, request):
        entidad = request.GET.get('entidad', RecaudacionDiaria.ENTIDAD_PAGOFACIL)
        if entidad not in ENTIDADES_VALIDAS:
            entidad = RecaudacionDiaria.ENTIDAD_PAGOFACIL

        PF = RecaudacionDiaria.ENTIDAD_PAGOFACIL
        RP = RecaudacionDiaria.ENTIDAD_RAPIPAGO
        WU = RecaudacionDiaria.ENTIDAD_WESTERN_UNION

        # Totales para los botones de entidad
        tot_pf = _totales_por_entidad(PF)
        tot_rp = _totales_por_entidad(RP)
        tot_wu = _totales_por_entidad(WU)

        # Cuenta solo días PENDIENTES (no cubiertos por un depósito) — una vez
        # depositada, esa recaudación ya cumplió su función y no aporta nada
        # seguir contándola acá; para verla queda el historial completo.
        def _cant_pendientes(ent):
            return RecaudacionDiaria.objects.filter(
                entidad=ent, cubierta_por__isnull=True).count()
        cant_pf = _cant_pendientes(PF)
        cant_rp = _cant_pendientes(RP)
        cant_wu = _cant_pendientes(WU)

        # Recaudaciones pendientes de la entidad activa — las ya cubiertas por
        # un depósito "desaparecen" de este listado (son historia vieja, se
        # consultan en el historial completo, no acá donde se opera el día a día).
        ultimas = (
            RecaudacionDiaria.objects
            .filter(entidad=entidad, cubierta_por__isnull=True)
            .select_related('registrado_por')[:15]
        )

        # ¿Ya existe recaudación hoy para esta entidad? (para precargar el form)
        hoy = timezone.localdate()
        recaudacion_hoy = RecaudacionDiaria.objects.filter(entidad=entidad, fecha=hoy).first()

        tot_por_entidad = {PF: tot_pf, RP: tot_rp, WU: tot_wu}
        tot_activo = tot_por_entidad[entidad]

        # CAMBIO: los totales se pasan como JSON (via json_script) en vez de
        # interpolar {{ valor|floatformat:2 }} directo en un <script>. Con
        # LANGUAGE_CODE=es-es, floatformat usa coma decimal ("50000,00"),
        # lo que generaba un literal numérico JS inválido y rompía TODO el
        # script de la página (incluido el botón "Registrar recaudación").
        totales_json = {
            PF: {k: float(v) for k, v in tot_pf.items()},
            RP: {k: float(v) for k, v in tot_rp.items()},
            WU: {k: float(v) for k, v in tot_wu.items()},
        }

        # Contraste sistema vs. carga manual, para la fecha del formulario
        # (por defecto hoy, o la de la recaudación que ya exista para hoy).
        fecha_form = recaudacion_hoy.fecha if recaudacion_hoy else hoy

        sistema_json = {
            'fecha':  str(fecha_form),
            PF: _sistema_json(_sistema_por_canal(PF, fecha_form)),
            RP: _sistema_json(_sistema_por_canal(RP, fecha_form)),
            WU: _sistema_json(_sistema_por_canal(WU, fecha_form)),
        }

        return render(request, 'cobranzas/recaudaciones.html', {
            'entidad':          entidad,
            'entidad_label':    dict(RecaudacionDiaria.ENTIDADES).get(entidad, entidad),
            'ultimas':          ultimas,
            'tot_pf':           tot_pf,
            'tot_rp':           tot_rp,
            'tot_wu':           tot_wu,
            'tot_activo':       tot_activo,
            'totales_json':     totales_json,
            'sistema_json':     sistema_json,
            'cant_pf':          cant_pf,
            'cant_rp':          cant_rp,
            'cant_wu':          cant_wu,
            'recaudacion_hoy':  recaudacion_hoy,
            'sin_tarjeta':      entidad in METODOS_NO_DECLARADOS,
            'comision_actual':  ComisionEntidad.vigente(entidad, hoy),
            'comisiones_hist':  ComisionEntidad.objects.filter(entidad=entidad)
                                .select_related('registrado_por')[:6],
            'ENTIDAD_PF':       PF,
            'ENTIDAD_RP':       RP,
            'ENTIDAD_WU':       WU,
            'hoy':              hoy,
        })


# ─────────────────────────────────────────────────────────────
# AJAX: registrar / modificar recaudación
# ─────────────────────────────────────────────────────────────

class RegistrarRecaudacionAjax(LoginRequiredMixin, View):
    """
    POST con JSON:
      { entidad, fecha, monto, observaciones, id (opcional), modo (opcional) }

    Comportamiento:
      - Con 'id' → modo edición explícita: actualiza esa RecaudacionDiaria
        puntual por PK (puede incluso cambiarle la fecha). No aplica si ya
        fue cubierta por un depósito.
      - Sin 'id' → comportamiento de siempre, upsert por (entidad, fecha):
        si ya existe una recaudación para ese día se actualiza (sumando o
        reemplazando según 'modo'), si no existe se crea.

    Parámetro opcional 'modo' (solo aplica al upsert sin 'id'):
      - 'reemplazar' (default): el monto enviado reemplaza al existente.
      - 'sumar': el monto se suma al existente.
    """
    def post(self, request):
        from .permisos_cobranzas import PERM_REGISTRAR_DEPOSITOS, sin_permiso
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

        try:
            monto = parse_monto(data.get('monto'), 'Monto', estricto_positivo=True)
        except DatoInvalido as e:
            return error_400(e)

        observaciones = texto(data.get('observaciones'))
        id_editar     = entero(data.get('id'))
        if texto(data.get('id')) and id_editar is None:
            return JsonResponse({'error': 'No se encontró la recaudación a editar.'}, status=404)

        try:
            with transaction.atomic():
                if id_editar:
                    # ── Edición explícita de un registro puntual ──
                    rec = (RecaudacionDiaria.objects.select_for_update()
                           .filter(pk=id_editar, entidad=entidad).first())
                    if rec is None:
                        return JsonResponse({'error': 'No se encontró la recaudación a editar.'}, status=404)
                    if rec.cubierta_por_id:
                        return JsonResponse({
                            'error': f'Esta recaudación ya fue cubierta por el depósito '
                                     f'#{rec.cubierta_por_id}, no se puede editar.'
                        }, status=400)
                    conflicto = (
                        RecaudacionDiaria.objects
                        .filter(entidad=entidad, fecha=fecha)
                        .exclude(pk=rec.pk)
                        .first()
                    )
                    if conflicto:
                        return JsonResponse({
                            'error': f'Ya existe otra recaudación (#{conflicto.pk}) para esa fecha.'
                        }, status=400)
                    rec.fecha = fecha
                    rec.monto = monto
                    rec.observaciones = observaciones
                    rec.registrado_por = request.user
                    rec.save()
                    es_nueva = False
                else:
                    # ── Upsert por (entidad, fecha), comportamiento de siempre ──
                    modo = data.get('modo', 'reemplazar')  # 'reemplazar' | 'sumar'
                    existente = (RecaudacionDiaria.objects.select_for_update()  # dos "sumar" a la vez no pisan
                                 .filter(entidad=entidad, fecha=fecha).first())

                    if existente and existente.cubierta_por_id:
                        return JsonResponse({
                            'error': f'Esta recaudación ya fue cubierta por el depósito '
                                     f'#{existente.cubierta_por_id}, no se puede modificar.'
                        }, status=400)

                    if existente:
                        if modo == 'sumar':
                            existente.monto += monto
                        else:
                            existente.monto = monto
                        if observaciones:
                            existente.observaciones = observaciones
                        existente.registrado_por = request.user
                        existente.save()
                        rec = existente
                    else:
                        rec = RecaudacionDiaria.objects.create(
                            entidad=entidad,
                            fecha=fecha,
                            monto=monto,
                            observaciones=observaciones,
                            registrado_por=request.user,
                        )
                    es_nueva = not bool(existente)
        except IntegrityError:
            # Otra persona cargó la recaudación de esa entidad y ese día en el
            # mismo momento (hay una sola por día): antes esto daba error 500.
            return JsonResponse({
                'error': 'Otra persona acaba de cargar la recaudación de ese día. '
                         'Recargá la página y revisala.'
            }, status=409)

        totales = _totales_por_entidad(entidad)
        sist = _sistema_por_canal(entidad, rec.fecha)
        rec.redondeo = redondeo_detectado(sist, rec.monto)
        rec.save(update_fields=['redondeo'])

        return JsonResponse({
            'success':              True,
            'recaudacion':          _recaudacion_as_dict(rec),
            'redondeo':             float(rec.redondeo),
            'es_nueva':             es_nueva,
            'total_recaudado':      float(totales['recaudado']),
            'recaudado_pendiente':  float(totales['recaudado_pendiente']),
            'total_depositado':     float(totales['depositado']),
            'pendiente':            float(totales['pendiente']),
            'sistema':              _sistema_json(sist),
            # Claves sueltas que ya usaba el front (se mantienen por compatibilidad).
            'sistema_boletas':      float(sist['boletas']),
            'sistema_adicionales':  float(sist['adicionales']),
            'sistema_total':        float(sist['total']),
            'sistema_cant':         sist['cant'],
        })


# ─────────────────────────────────────────────────────────────
# AJAX: eliminar recaudación (solo staff/superuser)
# ─────────────────────────────────────────────────────────────

class EliminarRecaudacionAjax(LoginRequiredMixin, View):
    def post(self, request):
        if not (request.user.is_staff or request.user.is_superuser):
            return JsonResponse(
                {'error': 'Solo administradores pueden eliminar recaudaciones.'},
                status=403
            )

        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        ids = data.get('ids', [])
        if not ids:
            return JsonResponse({'error': 'No se recibieron IDs.'}, status=400)
        ids = lista_ids(ids)
        if not ids:
            return JsonResponse({'error': 'IDs inválidos.'}, status=400)

        cubiertas = list(
            RecaudacionDiaria.objects
            .filter(pk__in=ids, cubierta_por__isnull=False)
            .values_list('pk', flat=True)
        )
        if cubiertas:
            return JsonResponse({
                'error': f'La(s) recaudación(es) #{", #".join(map(str, cubiertas))} '
                         f'ya fueron cubiertas por un depósito, no se pueden eliminar.'
            }, status=400)

        with transaction.atomic():
            eliminados, _ = RecaudacionDiaria.objects.filter(pk__in=ids).delete()

        return JsonResponse({'success': True, 'eliminados': eliminados})


# ─────────────────────────────────────────────────────────────
# AJAX: estado de recaudación por entidad (para polling/refresh)
# ─────────────────────────────────────────────────────────────

class EstadoRecaudacionAjax(LoginRequiredMixin, View):
    """
    GET ?entidad=pagofacil|rapipago|western_union
    Devuelve el balance actualizado de esa entidad.
    """
    def get(self, request):
        entidad = request.GET.get('entidad', '').strip()
        if entidad not in ENTIDADES_VALIDAS:
            return JsonResponse({'error': 'Entidad inválida.'}, status=400)

        totales = _totales_por_entidad(entidad)

        # Últimas 5 recaudaciones PENDIENTES para refresh rápido de la tabla
        ultimas = [
            _recaudacion_as_dict(r)
            for r in RecaudacionDiaria.objects.filter(entidad=entidad, cubierta_por__isnull=True)
                                               .select_related('registrado_por')[:5]
        ]

        return JsonResponse({
            'entidad':             entidad,
            'total_recaudado':     float(totales['recaudado']),
            'recaudado_pendiente': float(totales['recaudado_pendiente']),
            'total_depositado':    float(totales['depositado']),
            'pendiente':           float(totales['pendiente']),
            'ultimas':             ultimas,
        })


class SistemaPorCanalAjax(LoginRequiredMixin, View):
    """
    GET ?entidad=pagofacil|rapipago|western_union&fecha=YYYY-MM-DD
    Devuelve lo que el sistema registró en cobros por ese canal ese día,
    para contrastarlo con la recaudación que se carga a mano.
    """
    def get(self, request):
        entidad = request.GET.get('entidad', '').strip()
        if entidad not in ENTIDADES_VALIDAS:
            return JsonResponse({'error': 'Entidad inválida.'}, status=400)

        fecha = fecha_segura(request.GET.get('fecha', '').strip())
        if fecha is None:
            return JsonResponse({'error': 'Fecha inválida.'}, status=400)

        s = _sistema_json(_sistema_por_canal(entidad, fecha))
        s.update({'entidad': entidad, 'fecha': str(fecha)})
        return JsonResponse(s)


# ─────────────────────────────────────────────────────────────
# BOLETAS DEL DÍA + CORRECCIÓN DE FACTURAS REDONDEADAS
# ─────────────────────────────────────────────────────────────


def _boletas_del_dia(entidad: str, fecha) -> list:
    """
    Cada boleta (ItemCobro) del canal de la entidad en esa fecha, con cómo
    se pagó su cobro y cuánto pesa en el número que se declara:
      factor 1   → se declara completa
      factor 0   → no se declara (PagoFácil: la factura se pagó con tarjeta)
      factor 0-1 → PagoFácil: la tarjeta pagó solo parte de la factura
    Mismo criterio que _sistema_por_canal(), para que la vista previa de
    "cómo queda con las correcciones" coincida con lo que se va a comparar.
    """
    canal = CANAL_POR_ENTIDAD.get(entidad)
    if canal is None or fecha is None:
        return []
    items = list(
        ItemCobro.objects
        .filter(cobro__estado=Cobro.ESTADO_CERRADO, canal=canal,
                **_rango_dia('cobro__fecha_cierre', fecha))
        .select_related('servicio', 'cobro')
        .order_by('cobro__fecha_cierre', 'cobro_id', 'orden', 'pk')
    )
    frac = _no_declarado_por_cobro(entidad, list({i.cobro_id for i in items}))
    pagos = {}
    for p in (PagoCobro.objects.filter(cobro_id__in={i.cobro_id for i in items})
              .values('cobro_id', 'metodo').annotate(s=Sum('monto'))):
        pagos.setdefault(p['cobro_id'], {})
        pagos[p['cobro_id']][p['metodo']] = pagos[p['cobro_id']].get(p['metodo'], Decimal('0')) + p['s']
    nombres = dict(PagoCobro.METODOS)

    out = []
    for it in items:
        pg = {m: v for m, v in pagos.get(it.cobro_id, {}).items() if v > 0}
        f = frac.get(it.cobro_id, Decimal('0'))
        clase = 'efectivo' if f <= 0 else ('otros' if f >= 1 else 'mixto')
        factor = Decimal('1') - f
        out.append({
            'id':          it.pk,
            'cobro_id':    it.cobro_id,
            'hora':        timezone.localtime(it.cobro.fecha_cierre).strftime('%H:%M'),
            'codigo':      it.servicio.codigo,
            'descripcion': it.servicio.descripcion,
            'cantidad':    it.cantidad or 1,
            'factura':     float(it.monto_servicio),
            'adicional':   float(it.monto_adicional - it.monto_redondeo),
            'redondeo':    float(it.monto_redondeo),
            'pago':        ' + '.join(nombres.get(m, m) for m in sorted(pg)) or 'Sin pago',
            'clase':       clase,
            'factor':      float(factor),
        })
    return out


class BoletasCanalAjax(LoginRequiredMixin, View):
    """
    GET  ?entidad=&fecha=  → las boletas del canal ese día (para revisarlas
         contra el listado de la plataforma).
    POST JSON { entidad, fecha, correcciones: [{item_id, factura_real}] }
         → corrige boletas que se cargaron con el redondeo ADENTRO de la
         factura (ej. boleta real $18.246,86 cargada como $18.300): la
         factura baja al importe real y la diferencia pasa a redondeo,
         que es parte del adicional (ganancia).

    Qué NO cambia: el total del cobro ni sus pagos → la caja, los cierres
    de turno y el efectivo esperado quedan igual. Qué SÍ cambia: baja lo
    que hay que declarar a la entidad y sube la ganancia en lo mismo. Si
    el turno ya tiene cierre diario, su total de adicionales/redondeos
    guardado sube en lo mismo (su total general no cambia).
    """
    def get(self, request):
        from .views_cobros import puede_editar_cobros
        entidad = request.GET.get('entidad', '').strip()
        if entidad not in ENTIDADES_VALIDAS:
            return JsonResponse({'error': 'Entidad inválida.'}, status=400)
        fecha = fecha_segura(request.GET.get('fecha', '').strip())
        if fecha is None:
            return JsonResponse({'error': 'Fecha inválida.'}, status=400)
        return JsonResponse({
            'boletas':        _boletas_del_dia(entidad, fecha),
            'puede_corregir': puede_editar_cobros(request.user),
        })

    def post(self, request):
        from .views_cobros import puede_editar_cobros
        if not puede_editar_cobros(request.user):
            return JsonResponse({'error': 'No tenés permiso para corregir cobros.'}, status=403)
        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        entidad = texto(data.get('entidad'))
        if entidad not in ENTIDADES_VALIDAS:
            return JsonResponse({'error': 'Entidad inválida.'}, status=400)
        fecha = fecha_segura(texto(data.get('fecha')))
        if fecha is None:
            return JsonResponse({'error': 'Fecha inválida.'}, status=400)

        pedidas = {}
        for c in data.get('correcciones') or []:
            try:
                item_id = int(c.get('item_id'))
                real = Decimal(str(c.get('factura_real'))).quantize(CENT)
            except (TypeError, ValueError, InvalidOperation, AttributeError):
                return JsonResponse({'error': 'Hay un importe inválido.'}, status=400)
            pedidas[item_id] = real
        if not pedidas:
            return JsonResponse({'error': 'No hay correcciones para guardar.'}, status=400)

        canal = CANAL_POR_ENTIDAD[entidad]
        autor = request.user.get_full_name() or request.user.username
        hoy = timezone.localtime().strftime('%d/%m/%Y')
        with transaction.atomic():
            items = {
                i.pk: i for i in
                ItemCobro.objects.select_for_update(of=('self',))
                .select_related('servicio', 'cobro')
                .filter(pk__in=pedidas.keys(), canal=canal,
                        cobro__estado=Cobro.ESTADO_CERRADO, **_rango_dia('cobro__fecha_cierre', fecha))
            }
            errores = []
            cambios = []
            for item_id, real in pedidas.items():
                it = items.get(item_id)
                if it is None:
                    errores.append(f'La boleta #{item_id} no es de este canal y fecha.')
                    continue
                cod = it.servicio.codigo
                if real <= 0:
                    errores.append(f'{cod}: el importe real tiene que ser mayor a cero.')
                    continue
                dif = it.monto_servicio - real
                if dif < 0:
                    errores.append(
                        f'{cod}: el importe real ({_pesos(real)}) es mayor que la factura cargada '
                        f'({_pesos(it.monto_servicio)}). Acá solo se saca el redondeo de la factura; '
                        f'para subirla, usá Editar en el historial de cobros.')
                    continue
                if dif > MAX_REDONDEO_FACTURA:
                    errores.append(
                        f'{cod}: la diferencia ({_pesos(dif)}) es demasiado grande para un redondeo '
                        f'(máximo {_pesos(MAX_REDONDEO_FACTURA)}). Revisá el número o corregilo desde '
                        f'el historial de cobros.')
                    continue
                if dif:
                    cambios.append((it, real, dif))
            if errores:
                return JsonResponse({'error': ' '.join(errores)}, status=400)

            total = Decimal('0')
            for it, real, dif in cambios:
                anterior = it.monto_servicio
                it.monto_servicio = real
                it.monto_adicional += dif
                it.monto_redondeo += dif
                it.save(update_fields=['monto_servicio', 'monto_adicional', 'monto_redondeo'])

                # Queda anotado en el cobro (se ve en el detalle del historial).
                cobro = Cobro.objects.select_for_update().get(pk=it.cobro_id)
                nota = (f'[{hoy} {autor}] Redondeo sacado de la factura {it.servicio.codigo}: '
                        f'{_pesos(anterior)} → {_pesos(real)} ({_pesos(dif)} pasan a redondeo).')
                cobro.observaciones = f'{cobro.observaciones}\n{nota}'.strip()
                cobro.save(update_fields=['observaciones'])

                cierre_id = (Cobro.objects.filter(pk=it.cobro_id)
                             .values_list('turno__cierre_diario_id', flat=True).first())
                if cierre_id:
                    cierre = CierreDiario.objects.select_for_update().get(pk=cierre_id)
                    cierre.total_adicionales += dif
                    cierre.total_redondeos += dif
                    cierre.save(update_fields=['total_adicionales', 'total_redondeos'])
                total += dif

        recalcular_redondeo_recaudaciones([fecha])
        s = _sistema_json(_sistema_por_canal(entidad, fecha))
        s.update({'entidad': entidad, 'fecha': str(fecha)})
        return JsonResponse({
            'success':        True,
            'corregidas':     len(cambios),
            'total_redondeo': float(total),
            'sistema':        s,
            'boletas':        _boletas_del_dia(entidad, fecha),
        })


class ComisionEntidadAjax(LoginRequiredMixin, View):
    """
    POST JSON { entidad, monto, vigente_desde (AAAA-MM-DD) } — solo staff.
    Registra un nuevo monto de comisión por boleta para la entidad. No pisa
    los anteriores: cada cambio es una fila nueva con su fecha de vigencia,
    así los días viejos se siguen calculando con el monto de ese momento.
    """
    def post(self, request):
        if not (request.user.is_staff or request.user.is_superuser):
            return JsonResponse({'error': 'Solo administradores pueden cambiar la comisión.'}, status=403)
        data, error_json = cargar_json(request)
        if error_json:
            return error_json

        entidad = texto(data.get('entidad'))
        if entidad not in ENTIDADES_VALIDAS:
            return JsonResponse({'error': 'Entidad inválida.'}, status=400)
        try:
            if texto(data.get('monto')) == '':
                raise DatoInvalido('vacío')
            monto = parse_monto(data.get('monto'), 'Monto')
        except DatoInvalido:
            return JsonResponse({'error': 'El monto tiene que ser un número mayor o igual a 0.'}, status=400)
        desde = fecha_segura(texto(data.get('vigente_desde')))
        if desde is None:
            return JsonResponse({'error': 'Fecha "desde" inválida.'}, status=400)

        c = ComisionEntidad.objects.create(entidad=entidad, monto_por_boleta=monto,
                                           vigente_desde=desde, registrado_por=request.user)
        return JsonResponse({
            'success':       True,
            'id':            c.pk,
            'monto':         float(c.monto_por_boleta),
            'vigente_desde': str(c.vigente_desde),
        })


# ─────────────────────────────────────────────────────────────
# HISTORIAL COMPLETO (pendientes + cubiertas)
# ─────────────────────────────────────────────────────────────

class HistorialRecaudacionesView(LoginRequiredMixin, View):
    def get(self, request):
        desde   = fecha_filtro(request.GET.get('desde'))
        hasta   = fecha_filtro(request.GET.get('hasta'))
        entidad = request.GET.get('entidad', '').strip()
        estado  = request.GET.get('estado',  '').strip()  # '', 'pendiente', 'cubierta'

        qs = (
            RecaudacionDiaria.objects
            .select_related('registrado_por', 'cubierta_por')
            .all()
        )

        if desde:
            qs = qs.filter(fecha__gte=desde)
        if hasta:
            qs = qs.filter(fecha__lte=hasta)
        if entidad in ENTIDADES_VALIDAS:
            qs = qs.filter(entidad=entidad)
        if estado == 'pendiente':
            qs = qs.filter(cubierta_por__isnull=True)
        elif estado == 'cubierta':
            qs = qs.filter(cubierta_por__isnull=False)

        total_filtrado = qs.aggregate(t=Sum('monto'))['t'] or Decimal('0')

        def _total_ent(ent):
            return (qs.filter(entidad=ent).aggregate(t=Sum('monto'))['t']
                    or Decimal('0'))
        total_pf_filtrado = _total_ent(RecaudacionDiaria.ENTIDAD_PAGOFACIL)
        total_rp_filtrado = _total_ent(RecaudacionDiaria.ENTIDAD_RAPIPAGO)
        total_wu_filtrado = _total_ent(RecaudacionDiaria.ENTIDAD_WESTERN_UNION)

        pagina = paginar(request, qs)
        resumen = armar_resumen([], serie_diaria(qs, 'fecha', 'monto', es_fecha_hora=False),
                                'Recaudado por día')

        return render(request, 'cobranzas/historial_recaudaciones.html', {
            'recaudaciones':      pagina,
            'pagina':             pagina,
            'resumen':            resumen,
            'desde':              desde,
            'hasta':              hasta,
            'entidad':            entidad,
            'estado':             estado,
            'total_filtrado':     total_filtrado,
            'total_pf_filtrado':  total_pf_filtrado,
            'total_rp_filtrado':  total_rp_filtrado,
            'total_wu_filtrado':  total_wu_filtrado,
            'ENTIDAD_PF':         RecaudacionDiaria.ENTIDAD_PAGOFACIL,
            'ENTIDAD_RP':         RecaudacionDiaria.ENTIDAD_RAPIPAGO,
            'ENTIDAD_WU':         RecaudacionDiaria.ENTIDAD_WESTERN_UNION,
        })