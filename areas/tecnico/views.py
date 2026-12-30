"""Panel y órdenes de servicio."""
from datetime import timedelta

from django.db.models import Count, F, Q, Sum
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date

from core.models import Cliente, Usuario

from . import servicios as sv
from .forms import EquipoForm, OrdenRecepcionForm, OrdenTrabajoForm
from .models import (Articulo, Equipo, EventoOrden, ItemOrden, MovimientoCuenta, OrdenServicio,
                     PlanMantenimiento)
from .models import OrdenServicio as _Orden
from .permisos_tecnico import (PERM_CREDENCIALES, PERM_CUENTA, PERM_ELIMINAR, PERM_ORDENES, tiene_permiso)
from .views_base import (AjaxTecnico, LecturaTecnico, VistaTecnico, datos, datos_form, entero, error,
                         error_form, ok, paginar)

ACCESORIOS_SUGERIDOS = ['Cargador', 'Cable USB', 'Funda', 'Chip', 'Tarjeta de memoria', 'Batería',
                        'Caja', 'Mouse', 'Teclado', 'Cartuchos / tóner', 'Cable de alimentación', 'Bolso']

# Columnas del tablero del panel.
TABLERO = [
    ('ingresado', 'Ingresados', ['ingresado']),
    ('diagnostico', 'Diagnóstico', ['diagnostico']),
    ('presupuesto', 'Presupuesto', ['presupuestado', 'aprobado', 'rechazado']),
    ('reparacion', 'En reparación', ['reparacion', 'espera_repuesto']),
    ('listo', 'Para retirar', ['listo']),
]


def _ordenes_base():
    return OrdenServicio.objects.select_related('cliente', 'cliente__ficha_tecnica', 'equipo', 'tecnico')


def _tecnicos():
    return Usuario.objects.filter(is_active=True).order_by('username')


def _etapas(orden):
    actual = orden.etapa_actual
    nombres = {'ingresado': 'Ingreso', 'diagnostico': 'Diagnóstico', 'presupuestado': 'Presupuesto',
               'reparacion': 'Reparación', 'listo': 'Listo', 'entregado': 'Entregado'}
    salida = []
    for i, clave in enumerate(OrdenServicio.ETAPAS):
        if orden.estado == 'cancelado':
            estado = 'cancelado'
        else:
            estado = 'hecho' if i < actual else 'actual' if i == actual else 'pendiente'
        salida.append({'clave': clave, 'nombre': nombres[clave], 'estado': estado})
    return salida


def orden_json(orden, ver_clave=False):
    """Datos de la orden para precargar el formulario de edición."""
    return {
        'id': orden.pk, 'numero': orden.numero, 'estado': orden.estado,
        'tipo_servicio': orden.tipo_servicio, 'prioridad': orden.prioridad,
        'tecnico': orden.tecnico_id or '', 'fecha_prometida': orden.fecha_prometida.isoformat() if orden.fecha_prometida else '',
        'garantia_dias': orden.garantia_dias, 'diagnostico': orden.diagnostico,
        'trabajo_realizado': orden.trabajo_realizado, 'observaciones_cliente': orden.observaciones_cliente,
        'notas_internas': orden.notas_internas, 'accesorios': orden.accesorios, 'estado_fisico': orden.estado_fisico,
        'clave_desbloqueo': orden.clave_desbloqueo if ver_clave else '',
        'tiene_clave': bool(orden.clave_desbloqueo),
    }


# ══════════════════════════════════════════════════════════════════
#  PANEL
# ══════════════════════════════════════════════════════════════════

class PanelView(VistaTecnico):
    def get(self, request):
        hoy = timezone.localdate()
        inicio_mes = hoy.replace(day=1)
        abiertas = OrdenServicio.objects.exclude(estado__in=OrdenServicio.ESTADOS_CERRADOS)
        movs_mes = MovimientoCuenta.objects.filter(anulado=False, fecha__gte=inicio_mes, fecha__lte=hoy)
        facturado = movs_mes.filter(tipo='cargo').aggregate(t=Sum('monto'))['t'] or sv.CERO
        cobrado = movs_mes.filter(tipo='pago').aggregate(t=Sum('monto'))['t'] or sv.CERO
        todos = MovimientoCuenta.objects.filter(anulado=False)
        cargos = todos.filter(tipo='cargo').aggregate(t=Sum('monto'))['t'] or sv.CERO
        pagos = todos.filter(tipo='pago').aggregate(t=Sum('monto'))['t'] or sv.CERO
        planes_vencidos = PlanMantenimiento.objects.filter(activo=True, proxima_fecha__lte=hoy)
        bajo_stock = Articulo.objects.filter(activo=True, stock__lte=F('stock_minimo'))

        tablero = []
        for clave, nombre, estados in TABLERO:
            qs = _ordenes_base().filter(estado__in=estados).order_by('-prioridad', 'fecha_ingreso')
            tablero.append({'clave': clave, 'nombre': nombre, 'total': qs.count(), 'ordenes': list(qs[:8])})

        kpis = {
            'abiertas': abiertas.count(),
            'listas': abiertas.filter(estado='listo').count(),
            'atrasadas': abiertas.exclude(estado='listo').filter(fecha_prometida__lt=hoy).count(),
            'esperando_aprobacion': abiertas.filter(estado='presupuestado').count(),
            'esperando_repuesto': abiertas.filter(estado='espera_repuesto').count(),
            'ingresos_hoy': OrdenServicio.objects.filter(fecha_ingreso__date=hoy).count(),
            'entregadas_mes': OrdenServicio.objects.filter(estado='entregado', fecha_entrega__date__gte=inicio_mes).count(),
            'facturado_mes': sv.pesos(facturado),
            'cobrado_mes': sv.pesos(cobrado),
            'a_cobrar': sv.pesos(max(cargos - pagos, sv.CERO)),
            'bajo_stock': bajo_stock.count(),
            'mantenimientos_vencidos': planes_vencidos.count(),
        }
        return self.pagina(request, 'tecnico/panel.html', {
            'kpis': kpis,
            'tablero': tablero,
            'actividad': EventoOrden.objects.select_related('orden', 'usuario').order_by('-fecha')[:10],
            'proximos_mantenimientos': (PlanMantenimiento.objects.filter(activo=True, proxima_fecha__lte=hoy + timedelta(days=15))
                                        .select_related('equipo', 'equipo__cliente', 'equipo__cliente__ficha_tecnica')[:6]),
            'stock_bajo': bajo_stock.order_by('stock')[:6],
            'hoy': hoy,
        })


# ══════════════════════════════════════════════════════════════════
#  LISTADO DE ÓRDENES
# ══════════════════════════════════════════════════════════════════

class OrdenesView(VistaTecnico):
    def get(self, request):
        g = request.GET
        q = g.get('q', '').strip()
        estado = g.get('estado', 'abiertas')
        qs = _ordenes_base()
        if estado == 'abiertas':
            qs = qs.exclude(estado__in=OrdenServicio.ESTADOS_CERRADOS)
        elif estado == 'atrasadas':
            qs = qs.exclude(estado__in=('listo', 'entregado', 'cancelado')).filter(fecha_prometida__lt=timezone.localdate())
        elif estado in dict(OrdenServicio.ESTADOS):
            qs = qs.filter(estado=estado)
        else:
            estado = 'todas'
        if q:
            limpio = q.replace('.', '').replace(' ', '')
            qs = qs.filter(Q(numero__icontains=q) | Q(cliente__ficha_tecnica__familia__icontains=limpio) |
                           Q(cliente__dni__icontains=limpio) | Q(cliente__codigo__icontains=q) |
                           Q(cliente__nombre__icontains=q) | Q(cliente__apellido__icontains=q) |
                           Q(cliente__razon_social__icontains=q) | Q(equipo__marca__icontains=q) |
                           Q(equipo__modelo__icontains=q) | Q(equipo__numero_serie__icontains=q) |
                           Q(equipo__imei__icontains=limpio) | Q(falla_reportada__icontains=q))
        tecnico = entero(g.get('tecnico'))
        if tecnico:
            qs = qs.filter(tecnico_id=tecnico)
        tipo_equipo = g.get('tipo_equipo', '')
        if tipo_equipo in dict(Equipo.TIPOS):
            qs = qs.filter(equipo__tipo=tipo_equipo)
        desde, hasta = parse_date(g.get('desde') or ''), parse_date(g.get('hasta') or '')
        if desde:
            qs = qs.filter(fecha_ingreso__date__gte=desde)
        if hasta:
            qs = qs.filter(fecha_ingreso__date__lte=hasta)

        conteos = dict(OrdenServicio.objects.values_list('estado').annotate(n=Count('id')))
        pagina = paginar(request, qs.order_by('-prioridad', '-fecha_ingreso', '-id') if estado == 'abiertas'
                         else qs.order_by('-fecha_ingreso', '-id'))
        return self.pagina(request, 'tecnico/ordenes.html', {
            'pagina': pagina,
            'estados': [(e, n, conteos.get(e, 0)) for e, n in OrdenServicio.ESTADOS],
            'abiertas_total': sum(v for k, v in conteos.items() if k not in OrdenServicio.ESTADOS_CERRADOS),
            'tecnicos': _tecnicos(),
            'tipos_equipo': Equipo.TIPOS,
            'filtros': {'q': q, 'estado': estado, 'tecnico': tecnico or '', 'tipo_equipo': tipo_equipo,
                        'desde': desde.isoformat() if desde else '', 'hasta': hasta.isoformat() if hasta else ''},
        })


# ══════════════════════════════════════════════════════════════════
#  RECEPCIÓN (nueva orden)
# ══════════════════════════════════════════════════════════════════

class OrdenNuevaView(VistaTecnico):
    permiso = PERM_ORDENES

    def get(self, request):
        cliente = equipo = None
        cid, eid = entero(request.GET.get('cliente')), entero(request.GET.get('equipo'))
        if eid:
            equipo = Equipo.objects.filter(pk=eid, activo=True).select_related('cliente').first()
            cliente = equipo.cliente if equipo else None
        if cliente is None and cid:
            cliente = Cliente.objects.filter(pk=cid).first()
        origen = OrdenServicio.objects.filter(pk=entero(request.GET.get('garantia'))).first()
        if origen:
            cliente, equipo = origen.cliente, origen.equipo
        return self.pagina(request, 'tecnico/orden_nueva.html', {
            'cliente': cliente,
            'cliente_json': cliente_json(cliente) if cliente else None,
            'equipo_inicial': equipo.pk if equipo else '',
            'orden_origen': origen,
            'tipos_servicio': OrdenServicio.TIPOS_SERVICIO,
            'prioridades': OrdenServicio.PRIORIDADES,
            'tecnicos': _tecnicos(),
            'tipos_equipo': Equipo.TIPOS,
            'tecnologias_impresion': Equipo.TECNOLOGIAS_IMPRESION,
            'medios': MovimientoCuenta.MEDIOS,
            'accesorios_sugeridos': ACCESORIOS_SUGERIDOS,
            'hoy': timezone.localdate(),
            'puede_cuenta': tiene_permiso(request.user, PERM_CUENTA),
        })


def cliente_json(cliente):
    """Cliente para el buscador y la recepción: datos, familia, teléfonos y equipos."""
    from .models import FichaTecnica
    ficha = FichaTecnica.objects.filter(cliente=cliente).first()
    personales, laborales = sv.contactos_de(cliente)
    return {
        'id': cliente.pk,
        'nombre': cliente.get_nombre_display(),
        'dni': cliente.dni,
        'codigo': cliente.codigo,
        'familia': ficha.familia if ficha else '',
        'tiene_ficha': bool(ficha),
        'url': reverse('tecnico:cliente', args=[cliente.pk]) if ficha else '',
        'telefonos': [{'numero': t.numero, 'descripcion': t.descripcion, 'uso': t.uso, 'titular': t.es_titular,
                       'whatsapp': t.tiene_whatsapp} for t in personales + laborales],
        'equipos': [{'id': e.pk, 'texto': str(e), 'identificacion': e.identificacion, 'tipo': e.tipo,
                     'es_impresora': e.es_impresora, 'remoto': e.remoto_habilitado,
                     'numero_parte': e.numero_parte, 'cartuchos': e.cartuchos,
                     'accesos': [a['nombre'] for a in e.accesos_remotos]}
                    for e in cliente.equipos_tecnico.filter(activo=True)],
    }


class OrdenCrearAjax(AjaxTecnico):
    permiso = PERM_ORDENES

    def post(self, request):
        d = datos(request)
        cliente = get_object_or_404(Cliente, pk=entero(d.get('cliente_id')) or 0)
        nuevo_equipo = d.get('equipo') if isinstance(d.get('equipo'), dict) else None
        equipo = None
        if nuevo_equipo is None:
            equipo = get_object_or_404(Equipo, pk=entero(d.get('equipo_id')) or 0, cliente=cliente)

        # Al recibir el equipo cualquiera con permiso de órdenes carga la clave;
        # después solo la ve quien tiene permiso de credenciales.
        form = OrdenRecepcionForm(datos_form(_Orden(), OrdenRecepcionForm.Meta.fields, d))
        if not form.is_valid():
            return error_form(form)

        sena = d.get('sena')
        if sena not in (None, '') and not tiene_permiso(request.user, PERM_CUENTA):
            return error('No tenés permiso para registrar la seña.', status=403)
        sena = sv.decimal_de(sena, 'La seña', permitir_vacio=True)
        if sena is not None and sena <= 0:
            sena = None

        from django.db import transaction
        equipo_es_nuevo = nuevo_equipo is not None
        with transaction.atomic():
            if nuevo_equipo is not None:
                eform = EquipoForm(datos_form(Equipo(), EquipoForm.Meta.fields, nuevo_equipo))
                if not eform.is_valid():
                    transaction.set_rollback(True)
                    errores = {f'equipo_{k}': v for k, v in eform.errors.items()}
                    primero = next(iter(eform.errors.values()))[0]
                    return error(f'Equipo: {primero}', errors=errores)
                equipo = eform.save(commit=False)
                equipo.cliente = cliente
                equipo.creado_por = request.user
                equipo.save()
            orden_origen = OrdenServicio.objects.filter(pk=entero(d.get('orden_origen')) or 0, cliente=cliente).first()
            orden = sv.crear_orden(cliente, equipo, request.user, sena=sena, medio_sena=d.get('medio_sena') or 'efectivo',
                                   orden_origen=orden_origen, **form.cleaned_data)
        if equipo_es_nuevo:
            from . import kairosremote as kr
            kr.vincular(equipo, usar_cache=False)
        return ok(id=orden.pk, numero=orden.numero, url=reverse('tecnico:orden_detalle', args=[orden.pk]),
                  url_imprimir=reverse('tecnico:orden_imprimir', args=[orden.pk]))


# ══════════════════════════════════════════════════════════════════
#  DETALLE DE LA ORDEN
# ══════════════════════════════════════════════════════════════════

class OrdenDetalleView(VistaTecnico):
    def get(self, request, pk):
        orden = get_object_or_404(_ordenes_base().select_related('orden_origen', 'plan_mantenimiento',
                                                                'recibido_por', 'entregado_por'), pk=pk)
        ficha = sv.ficha_de(orden.cliente, request.user)
        personales, laborales = sv.contactos_de(orden.cliente)
        ver_clave = tiene_permiso(request.user, PERM_CREDENCIALES)
        return self.pagina(request, 'tecnico/orden_detalle.html', {
            'orden': orden,
            'ficha': ficha,
            'personales': personales,
            'laborales': laborales,
            'items': orden.items.select_related('articulo'),
            'eventos': orden.eventos.select_related('usuario'),
            'pagos': orden.movimientos.filter(tipo='pago').select_related('registrado_por'),
            'cargo': orden.movimientos.filter(tipo='cargo', anulado=False).first(),
            'saldo_cliente': sv.saldo_cliente(orden.cliente),
            'saldo_cliente_display': sv.saldo_texto(sv.saldo_cliente(orden.cliente)),
            'total_display': sv.pesos(orden.total),
            'pagado_display': sv.pesos(orden.pagado),
            'saldo_display': sv.pesos(orden.saldo),
            'mano_obra_display': sv.pesos(orden.total_mano_obra),
            'materiales_display': sv.pesos(orden.total_materiales),
            'etapas': _etapas(orden),
            'siguientes': orden.siguientes,
            'tecnicos': _tecnicos(),
            'tipos_servicio': OrdenServicio.TIPOS_SERVICIO,
            'prioridades': OrdenServicio.PRIORIDADES,
            'tipos_item': ItemOrden.TIPOS,
            'medios': MovimientoCuenta.MEDIOS,
            'medios_aprobacion': OrdenServicio.MEDIOS_APROBACION,
            'resultados': OrdenServicio.RESULTADOS,
            'orden_json': orden_json(orden, ver_clave),
            'reclamos': orden.reclamos_garantia.all(),
        })


class OrdenActualizarAjax(AjaxTecnico):
    """Datos del trabajo (diagnóstico, técnico, observaciones…)."""
    permiso = PERM_ORDENES

    def post(self, request, pk):
        orden = get_object_or_404(OrdenServicio, pk=pk)
        if not orden.editable:
            return error('La orden está cerrada: ya no se puede modificar.')
        d = datos(request)
        protegidos = () if tiene_permiso(request.user, PERM_CREDENCIALES) else ('clave_desbloqueo',)
        form = OrdenTrabajoForm(datos_form(orden, OrdenTrabajoForm.Meta.fields, d, protegidos), instance=orden)
        if not form.is_valid():
            return error_form(form)
        cambios = [form.fields[c].label or c for c in form.changed_data]
        form.save()
        if cambios:
            sv.registrar_evento(orden, 'sistema', 'Se actualizó: ' + ', '.join(str(c).lower() for c in cambios) + '.',
                                request.user)
        return ok()


class OrdenEstadoAjax(AjaxTecnico):
    permiso = PERM_ORDENES

    def post(self, request, pk):
        orden = get_object_or_404(OrdenServicio, pk=pk)
        d = datos(request)
        nuevo = str(d.get('estado') or '')
        if nuevo == 'cancelado' and not tiene_permiso(request.user, PERM_ELIMINAR):
            return error('No tenés permiso para cancelar órdenes.', status=403)
        pago = d.get('pago')
        if pago not in (None, '') and not tiene_permiso(request.user, PERM_CUENTA):
            return error('No tenés permiso para registrar pagos.', status=403)
        pago = sv.decimal_de(pago, 'El pago', permitir_vacio=True)
        if pago is not None and pago <= 0:
            pago = None
        orden = sv.cambiar_estado(orden, nuevo, request.user, nota=d.get('nota', ''),
                                  visible=bool(d.get('visible', True)), resultado=d.get('resultado', ''),
                                  medio_aprobacion=d.get('medio_aprobacion', ''),
                                  entregado_a=d.get('entregado_a', ''), pago=pago,
                                  medio_pago=d.get('medio_pago') or 'efectivo')
        return ok(estado=orden.estado, estado_display=orden.get_estado_display())


class OrdenItemAjax(AjaxTecnico):
    permiso = PERM_ORDENES

    def post(self, request, pk):
        orden = get_object_or_404(OrdenServicio, pk=pk)
        d = datos(request)
        if d.get('accion') == 'quitar':
            item = get_object_or_404(ItemOrden, pk=entero(d.get('item_id')) or 0, orden=orden)
            sv.quitar_item(item, request.user)
        else:
            articulo = None
            if d.get('articulo_id'):
                articulo = get_object_or_404(Articulo, pk=entero(d.get('articulo_id')) or 0)
            sv.agregar_item(orden, d.get('tipo') or 'mano_obra', d.get('descripcion', ''), d.get('cantidad') or 1,
                            d.get('precio_unitario'), articulo, request.user)
        orden.refresh_from_db()
        return ok(total=sv.pesos(orden.total), saldo=sv.pesos(orden.saldo))


class OrdenNotaAjax(AjaxTecnico):
    permiso = PERM_ORDENES

    def post(self, request, pk):
        orden = get_object_or_404(OrdenServicio, pk=pk)
        d = datos(request)
        texto = str(d.get('texto') or '').strip()
        if not texto:
            return error('Escribí la nota.')
        sv.registrar_evento(orden, 'nota', texto, request.user, visible=bool(d.get('visible')))
        return ok()


class OrdenPagoAjax(AjaxTecnico):
    permiso = PERM_CUENTA

    def post(self, request, pk):
        orden = get_object_or_404(OrdenServicio, pk=pk)
        if orden.estado == 'cancelado':
            return error('La orden está cancelada.')
        d = datos(request)
        sv.registrar_pago(orden.cliente, d.get('monto'), d.get('medio') or '', request.user, orden=orden,
                          referencia=d.get('referencia', ''))
        return ok(pagado=sv.pesos(orden.pagado), saldo=sv.pesos(orden.saldo))


class OrdenClaveView(LecturaTecnico):
    permiso = PERM_CREDENCIALES

    def get(self, request, pk):
        orden = get_object_or_404(OrdenServicio, pk=pk)
        return ok(clave=orden.clave_desbloqueo)


class OrdenImprimirView(VistaTecnico):
    def get(self, request, pk):
        from core.views_publico import CONTACTO
        orden = get_object_or_404(_ordenes_base(), pk=pk)
        personales, laborales = sv.contactos_de(orden.cliente)
        return render(request, 'tecnico/orden_imprimir.html', {
            'orden': orden,
            'ficha': sv.ficha_de(orden.cliente, request.user),
            'titular': personales[0] if personales else None,
            'personales': personales,
            'laborales': laborales,
            'items': orden.items.all(),
            'total_display': sv.pesos(orden.total),
            'pagado_display': sv.pesos(orden.pagado),
            'saldo_display': sv.pesos(orden.saldo),
            'contacto': CONTACTO,
            'condiciones': CONDICIONES,
            'impreso': timezone.localtime(),
        })


CONDICIONES = [
    'El presupuesto se informa antes de reparar; sin su aprobación no se realiza ningún trabajo con costo.',
    'El cliente declara que el equipo es de su propiedad o que está autorizado a dejarlo en reparación.',
    'No nos hacemos responsables por la información guardada en el equipo: le recomendamos hacer una copia de seguridad.',
    'La garantía cubre solo el trabajo realizado y los repuestos colocados, por el plazo indicado, y no cubre golpes, humedad ni intervenciones de terceros.',
    'Los equipos no retirados dentro de los 90 días de avisado que están listos podrán considerarse abandonados.',
    'Para retirar el equipo es necesario presentar este comprobante o el DNI del titular.',
]
