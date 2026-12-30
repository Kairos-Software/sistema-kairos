"""
Panel del área Internet y gestión de abonados.
"""
from datetime import timedelta
from decimal import Decimal

from django.contrib import messages
from django.db import transaction
from django.db.models import Count, DecimalField, Exists, F, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce, TruncMonth
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone

from core.models import Cliente, ClienteTelefono
from core.permisos import chequear_permiso
from . import servicios
from .forms import AbonadoForm, CargoForm, ClienteRapidoForm, OrdenTrabajoForm, TicketForm
from .models import Abonado, Cargo, Equipo, EventoAbonado, Nodo, OrdenTrabajo, Pago, Plan, Ticket
from .permisos_internet import (PERM_ABONADOS, PERM_CREDENCIALES, PERM_ELIMINAR, PERM_ESTADO,
                                tiene_permiso)
from .validacion import controlar_largo, DatoInvalido, entero, error_400, errores_form, opcion, texto
from .views_base import AjaxInternet, BusquedaInternet, VistaInternet, error, ok, paginar

CERO = Decimal('0.00')
DEC = DecimalField(max_digits=14, decimal_places=2)


def _deuda_subquery():
    return Coalesce(
        Subquery(
            Cargo.objects.filter(abonado=OuterRef('pk'), anulado=False)
            .values('abonado').annotate(t=Sum(F('monto') - F('pagado'))).values('t'),
            output_field=DEC),
        Value(CERO, output_field=DEC))


def _con_deuda_vencida(hoy):
    return Exists(Cargo.objects.filter(abonado=OuterRef('pk'), anulado=False,
                                       fecha_vencimiento__lt=hoy, monto__gt=F('pagado')))


def _barras(filas, clave_total='total'):
    """Agrega 'pct' (0-100) a cada fila respecto del máximo, para barras CSS."""
    maximo = max((f[clave_total] for f in filas), default=0) or 1
    for f in filas:
        f['pct'] = round(f[clave_total] * 100 / maximo)
    return filas


# ══════════════════════════════════════════════════════════════════
#  PANEL
# ══════════════════════════════════════════════════════════════════

class PanelView(VistaInternet):
    def get(self, request):
        hoy = timezone.localdate()
        inicio_mes = hoy.replace(day=1)
        ahora = timezone.now()

        por_estado = dict(Abonado.objects.values_list('estado').annotate(n=Count('id')))
        activos = Abonado.objects.filter(estado=Abonado.ESTADO_ACTIVO).select_related('plan')
        mrr = sum((a.precio_mensual for a in activos), CERO)

        deuda_vencida = (Cargo.objects.filter(anulado=False, fecha_vencimiento__lt=hoy, monto__gt=F('pagado'))
                         .aggregate(t=Sum(F('monto') - F('pagado')))['t'] or CERO)
        facturado_mes = (Cargo.objects.filter(anulado=False, fecha_emision__gte=inicio_mes)
                         .aggregate(t=Sum('monto'))['t'] or CERO)
        cobrado_mes = Pago.objects.filter(fecha__gte=inicio_mes).aggregate(t=Sum('monto'))['t'] or CERO
        morosos = Abonado.objects.filter(estado__in=Abonado.ESTADOS_FACTURABLES) \
            .filter(_con_deuda_vencida(hoy)).count()

        tickets_abiertos = list(Ticket.objects.filter(estado__in=Ticket.ESTADOS_ABIERTOS)
                                .select_related('abonado__cliente', 'tecnico'))
        sla_vencidos = sum(1 for t in tickets_abiertos if t.sla_vencido)
        criticos = sum(1 for t in tickets_abiertos if t.prioridad in ('alta', 'critica'))

        ordenes_abiertas = OrdenTrabajo.objects.filter(estado__in=OrdenTrabajo.ESTADOS_ABIERTOS)
        ordenes_hoy = ordenes_abiertas.filter(fecha_programada__date=hoy).count()

        # Distribuciones (solo abonados activos)
        por_plan = _barras([
            {'nombre': p['plan__nombre'], 'detalle': f"{p['plan__bajada_mbps']}/{p['plan__subida_mbps']} Mbps",
             'total': p['total']}
            for p in activos.values('plan__nombre', 'plan__bajada_mbps', 'plan__subida_mbps')
            .annotate(total=Count('id')).order_by('-total')[:8]
        ])
        tecnologias = dict(Plan.TECNOLOGIAS)
        por_tecnologia = _barras([
            {'nombre': tecnologias.get(t['plan__tecnologia'], t['plan__tecnologia']),
             'clave': t['plan__tecnologia'], 'total': t['total']}
            for t in activos.values('plan__tecnologia').annotate(total=Count('id')).order_by('-total')
        ])
        nodos = []
        for n in Nodo.objects.filter(activo=True).annotate(
                total=Count('abonados', filter=Q(abonados__estado__in=Abonado.ESTADOS_FACTURABLES))).order_by('-total')[:6]:
            uso = round(n.total * 100 / n.capacidad) if n.capacidad else None
            nodos.append({'nombre': n.nombre, 'tipo': n.get_tipo_display(), 'total': n.total,
                          'capacidad': n.capacidad, 'uso': uso, 'pct': min(uso or 0, 100)})

        # Altas de los últimos 6 meses
        meses = []
        m = inicio_mes
        for _ in range(6):
            meses.insert(0, m)
            m = (m - timedelta(days=1)).replace(day=1)
        fin = (inicio_mes + timedelta(days=31)).replace(day=1)
        por_mes = dict(
            Abonado.objects.filter(fecha_alta__gte=meses[0], fecha_alta__lt=fin)
            .values_list(TruncMonth('fecha_alta')).annotate(total=Count('pk'))
        )
        altas = [
            {'nombre': servicios.MESES[mes.month - 1][:3], 'total': por_mes.get(mes, 0)}
            for mes in meses
        ]
        _barras(altas)

        ctx = {
            'activos': por_estado.get(Abonado.ESTADO_ACTIVO, 0),
            'suspendidos': por_estado.get(Abonado.ESTADO_SUSPENDIDO, 0),
            'pendientes': por_estado.get(Abonado.ESTADO_PENDIENTE, 0),
            'bajas': por_estado.get(Abonado.ESTADO_BAJA, 0),
            'altas_mes': por_mes.get(inicio_mes, 0),
            'bajas_mes': Abonado.objects.filter(fecha_baja__gte=inicio_mes).count(),
            'mrr': mrr,
            'deuda_vencida': deuda_vencida,
            'facturado_mes': facturado_mes,
            'cobrado_mes': cobrado_mes,
            'cobranza_pct': round(cobrado_mes * 100 / facturado_mes) if facturado_mes else None,
            'morosos': morosos,
            'tickets_abiertos': len(tickets_abiertos),
            'tickets_criticos': criticos,
            'sla_vencidos': sla_vencidos,
            'ordenes_abiertas': ordenes_abiertas.count(),
            'ordenes_hoy': ordenes_hoy,
            'equipos_stock': Equipo.objects.filter(estado=Equipo.ESTADO_STOCK).count(),
            'equipos_comodato': Equipo.objects.filter(estado=Equipo.ESTADO_COMODATO).count(),
            'planes_activos': Plan.objects.filter(activo=True).count(),
            'por_plan': por_plan,
            'por_tecnologia': por_tecnologia,
            'nodos': nodos,
            'altas_meses': altas,
            'ultimos_tickets': sorted(tickets_abiertos, key=lambda t: (not t.sla_vencido, t.fecha_apertura))[:6],
            'proximas_ordenes': ordenes_abiertas.select_related('abonado__cliente', 'tecnico')[:6],
            'hoy': hoy,
            'ahora': ahora,
        }
        return self.pagina(request, 'internet/panel.html', ctx)


# ══════════════════════════════════════════════════════════════════
#  ABONADOS — listado
# ══════════════════════════════════════════════════════════════════

ORDENES_ABONADOS = {
    'recientes':  ('-fecha_alta', '-id'),
    'numero':     ('numero',),
    'cliente':    ('cliente__apellido', 'cliente__nombre', 'cliente__razon_social'),
    'deuda':      ('-deuda', 'numero'),
    'localidad':  ('localidad', 'calle'),
}


class AbonadosView(VistaInternet):
    def get(self, request):
        hoy = timezone.localdate()
        qs = (Abonado.objects.select_related('cliente', 'plan', 'nodo')
              .annotate(deuda=_deuda_subquery(), en_mora=_con_deuda_vencida(hoy)))

        q = texto(request.GET.get('q'))[:100]
        if q:
            qs = qs.filter(
                Q(numero__icontains=q) | Q(cliente__nombre__icontains=q) | Q(cliente__apellido__icontains=q)
                | Q(cliente__razon_social__icontains=q) | Q(cliente__nombre_comercial__icontains=q)
                | Q(cliente__dni__icontains=q) | Q(cliente__codigo__icontains=q)
                | Q(usuario_pppoe__icontains=q) | Q(ip__icontains=q) | Q(mac__icontains=q)
                | Q(calle__icontains=q) | Q(localidad__icontains=q))

        estado = texto(request.GET.get('estado'))
        if estado in dict(Abonado.ESTADOS):
            qs = qs.filter(estado=estado)
        else:
            estado = ''
        plan = entero(request.GET.get('plan'))
        if plan:
            qs = qs.filter(plan_id=plan)
        nodo = entero(request.GET.get('nodo'))
        if nodo:
            qs = qs.filter(nodo_id=nodo)
        tecnologia = texto(request.GET.get('tecnologia'))
        if tecnologia in dict(Plan.TECNOLOGIAS):
            qs = qs.filter(plan__tecnologia=tecnologia)
        else:
            tecnologia = ''
        mora = request.GET.get('mora') == '1'
        if mora:
            qs = qs.filter(en_mora=True)

        orden = request.GET.get('orden') or 'recientes'
        if orden not in ORDENES_ABONADOS:
            orden = 'recientes'
        qs = qs.order_by(*ORDENES_ABONADOS[orden])

        pagina, params = paginar(request, qs)
        conteo = dict(Abonado.objects.values_list('estado').annotate(n=Count('id')))
        return self.pagina(request, 'internet/abonados.html', {
            'abonados': pagina, 'params': params, 'q': q, 'filtro_estado': estado,
            'filtro_plan': plan, 'filtro_nodo': nodo, 'filtro_tecnologia': tecnologia,
            'filtro_mora': mora, 'orden': orden,
            'hay_filtros': bool(q or estado or plan or nodo or tecnologia or mora),
            'planes': Plan.objects.all(), 'nodos_lista': Nodo.objects.all(),
            'estados': Abonado.ESTADOS, 'tecnologias': Plan.TECNOLOGIAS,
            'estados_conteo': [(v, n, conteo.get(v, 0)) for v, n in Abonado.ESTADOS],
            'total_abonados': sum(conteo.values()),
        })


# ══════════════════════════════════════════════════════════════════
#  ABONADOS — alta / edición (página con formulario por secciones)
# ══════════════════════════════════════════════════════════════════

class AbonadoFormView(VistaInternet):
    permiso = PERM_ABONADOS
    template = 'internet/abonado_form.html'

    def _form(self, request, instancia=None, data=None):
        return AbonadoForm(data, instance=instancia,
                           puede_credenciales=tiene_permiso(request.user, PERM_CREDENCIALES))

    def _ctx(self, form, abonado=None):
        cliente = None
        if form['cliente'].value():
            cliente = Cliente.objects.filter(pk=entero(form['cliente'].value())).first()
        return {'form': form, 'abonado': abonado, 'cliente_sel': cliente,
                'planes_json': {p.pk: {'instalacion': str(p.costo_instalacion), 'precio': str(p.precio_mensual)}
                                for p in Plan.objects.filter(activo=True)}}

    def get(self, request, pk=None):
        abonado = get_object_or_404(Abonado, pk=pk) if pk else None
        initial = {}
        if not abonado:
            cid = entero(request.GET.get('cliente'))
            c = Cliente.objects.filter(pk=cid).first() if cid else None
            if c:
                # Se precarga el domicilio y el contacto de la ficha del cliente.
                initial = {'cliente': c.pk, 'calle': c.calle, 'altura': c.numero, 'piso_depto': c.piso_depto,
                           'barrio': c.barrio, 'localidad': c.localidad, 'partido': c.partido,
                           'provincia': c.provincia or 'Buenos Aires', 'codigo_postal': c.codigo_postal,
                           'latitud': c.latitud, 'longitud': c.longitud, 'email_contacto': c.email_principal,
                           'telefono_contacto': cliente_item(c)['datos']['telefono_contacto']}
        form = AbonadoForm(instance=abonado, initial=initial,
                           puede_credenciales=tiene_permiso(request.user, PERM_CREDENCIALES))
        return self.pagina(request, self.template, self._ctx(form, abonado))

    def post(self, request, pk=None):
        abonado = get_object_or_404(Abonado, pk=pk) if pk else None
        form = self._form(request, abonado, request.POST)
        if not form.is_valid():
            return self.pagina(request, self.template, self._ctx(form, abonado), status=400)

        with transaction.atomic():
            obj = form.save(commit=False)
            if not abonado:
                obj.creado_por = request.user
            obj.save()
            if abonado:
                cambios = [str(form.fields[c].label) for c in form.changed_data if c in form.fields]
                if cambios:
                    servicios.registrar_evento(obj, 'edicion', 'Datos actualizados: ' + ', '.join(cambios), request.user)
                messages.success(request, 'Abonado actualizado.')
            else:
                servicios.registrar_evento(obj, 'alta', f'Alta con el plan {obj.plan.nombre}.', request.user)
                if obj.estado == Abonado.ESTADO_ACTIVO:
                    obj.fecha_instalacion = obj.fecha_instalacion or obj.fecha_alta
                    obj.fecha_inicio_servicio = obj.fecha_inicio_servicio or obj.fecha_instalacion
                    obj.save(update_fields=['fecha_instalacion', 'fecha_inicio_servicio'])
                if request.POST.get('cobrar_instalacion') and obj.plan.costo_instalacion > 0:
                    Cargo.objects.create(
                        abonado=obj, tipo='instalacion', concepto=f'Instalación — {obj.plan.nombre}',
                        monto=obj.plan.costo_instalacion, fecha_vencimiento=timezone.localdate() + timedelta(days=10),
                        creado_por=request.user)
                if request.POST.get('crear_orden') and obj.estado == Abonado.ESTADO_PENDIENTE:
                    OrdenTrabajo.objects.create(
                        abonado=obj, tipo='instalacion', creado_por=request.user,
                        descripcion=f'Instalación del plan {obj.plan.nombre} en {obj.domicilio()}.')
                messages.success(request, f'Abonado {obj.numero} creado.')
        return redirect('internet:abonado_detalle', pk=obj.pk)


# ══════════════════════════════════════════════════════════════════
#  ABONADOS — ficha
# ══════════════════════════════════════════════════════════════════

class AbonadoDetalleView(VistaInternet):
    def get(self, request, pk):
        ab = get_object_or_404(Abonado.objects.select_related('cliente', 'plan', 'nodo', 'creado_por'), pk=pk)
        hoy = timezone.localdate()
        cargos = list(ab.cargos.select_related('creado_por')[:36])
        ticket_form = TicketForm(initial={'abonado': ab.pk})
        orden_form = OrdenTrabajoForm(initial={'abonado': ab.pk})
        orden = [Abonado.ESTADO_ACTIVO, Abonado.ESTADO_SUSPENDIDO, Abonado.ESTADO_BAJA]
        transiciones = [e for e in orden if e in servicios.TRANSICIONES.get(ab.estado, set())]
        return self.pagina(request, 'internet/abonado_detalle.html', {
            'ab': ab,
            'saldo': servicios.saldo(ab),
            'deuda_vencida': servicios.deuda_vencida(ab, hoy),
            'cargos': cargos,
            'pagos': ab.pagos.select_related('registrado_por')[:36],
            'eventos': ab.eventos.select_related('usuario')[:40],
            'cambios_plan': ab.cambios_plan.select_related('plan_anterior', 'plan_nuevo', 'usuario'),
            'tickets': ab.tickets.select_related('tecnico')[:20],
            'ordenes': ab.ordenes.select_related('tecnico')[:20],
            'equipos': ab.equipos.all(),
            'equipos_stock': Equipo.objects.filter(estado=Equipo.ESTADO_STOCK, abonado__isnull=True),
            'planes_disponibles': Plan.objects.filter(activo=True).exclude(pk=ab.plan_id),
            'transiciones': [(e, dict(Abonado.ESTADOS)[e]) for e in transiciones],
            'cargo_form': CargoForm(initial={'fecha_vencimiento': hoy + timedelta(days=10)}),
            'ticket_form': ticket_form,
            'orden_form': orden_form,
            'medios_pago': Pago.MEDIOS,
            'hoy': hoy,
        })


class AbonadoEliminarAjax(AjaxInternet):
    permiso = PERM_ELIMINAR

    def post(self, request, pk):
        ab = get_object_or_404(Abonado, pk=pk)
        if ab.pagos.exists() or ab.cargos.filter(anulado=False).exists():
            return error('Tiene movimientos en su estado de cuenta: en lugar de eliminarlo, dalo de baja.')
        if ab.equipos.exists():
            return error('Tiene equipos en comodato: registrá la devolución antes de eliminarlo.')
        ab.delete()
        return ok(redirect=reverse('internet:abonados'))


class AbonadoEstadoAjax(AjaxInternet):
    """Suspender / reactivar / dar de baja / activar (instalado)."""
    permiso = PERM_ESTADO

    def post(self, request, pk):
        ab = get_object_or_404(Abonado, pk=pk)
        try:
            nuevo = opcion(request.POST.get('estado'), Abonado.ESTADOS, 'Estado')
            motivo = controlar_largo(Abonado, 'motivo_baja', texto(request.POST.get('motivo')), 'Motivo')
            if nuevo == Abonado.ESTADO_BAJA and not motivo:
                raise DatoInvalido('Indicá el motivo de la baja.')
            with transaction.atomic():
                ab = Abonado.objects.select_for_update().get(pk=ab.pk)
                servicios.cambiar_estado(ab, nuevo, request.user, motivo)
        except (DatoInvalido, servicios.TransicionInvalida) as e:
            return error_400(e)
        return ok(estado=ab.estado)


class AbonadoPlanAjax(AjaxInternet):
    permiso = PERM_ABONADOS

    def post(self, request, pk):
        ab = get_object_or_404(Abonado, pk=pk)
        plan = Plan.objects.filter(pk=entero(request.POST.get('plan'))).first()
        if not plan:
            return error('Elegí el plan nuevo.')
        try:
            motivo = texto(request.POST.get('motivo'))[:200]
            servicios.cambiar_plan(ab, plan, request.user, motivo)
        except servicios.TransicionInvalida as e:
            return error_400(e)
        return ok()


class AbonadoNotaAjax(AjaxInternet):
    permiso = PERM_ABONADOS

    def post(self, request, pk):
        ab = get_object_or_404(Abonado, pk=pk)
        nota = texto(request.POST.get('texto'))
        if not nota:
            return error('Escribí la nota.')
        try:
            controlar_largo(EventoAbonado, 'descripcion', nota, 'Nota')
        except DatoInvalido as e:
            return error_400(e)
        servicios.registrar_evento(ab, 'nota', nota, request.user)
        return ok()


# ══════════════════════════════════════════════════════════════════
#  BÚSQUEDAS (autocompletar)
# ══════════════════════════════════════════════════════════════════

class ClienteBuscarAjax(BusquedaInternet):
    def get(self, request):
        q = texto(request.GET.get('q'))[:100]
        if len(q) < 2:
            return JsonResponse({'resultados': []})
        qs = Cliente.objects.filter(
            Q(nombre__icontains=q) | Q(apellido__icontains=q) | Q(razon_social__icontains=q)
            | Q(nombre_comercial__icontains=q) | Q(codigo__icontains=q) | Q(dni__icontains=q)
            | Q(cuit__icontains=q)).prefetch_related('telefonos')[:15]
        return JsonResponse({'resultados': [cliente_item(c) for c in qs]})


def cliente_item(c, telefono=''):
    """Un cliente como lo usa el buscador: etiqueta, detalle y datos para precargar el abonado."""
    if not telefono:
        tels = sorted(c.telefonos.all(), key=lambda t: (not t.es_titular, t.tipo != 'movil', t.pk))
        telefono = tels[0].numero if tels else ''
    documento = f'DNI {c.dni}' if c.dni else (f'CUIT {c.cuit}' if c.cuit else '')
    return {'id': c.pk, 'label': c.get_nombre_display(),
            'detalle': ' · '.join(p for p in [c.codigo, documento, c.localidad] if p),
            'datos': {'calle': c.calle, 'altura': c.numero, 'piso_depto': c.piso_depto, 'barrio': c.barrio,
                      'localidad': c.localidad, 'partido': c.partido, 'provincia': c.provincia,
                      'codigo_postal': c.codigo_postal, 'email_contacto': c.email_principal,
                      'telefono_contacto': telefono}}


class ClienteRapidoAjax(AjaxInternet):
    """
    Alta de un cliente desde la ventana flotante del área: se crea en el
    maestro de clientes de core (lo ven todas las áreas) y vuelve listo para
    elegirlo como titular sin salir de Internet.
    """
    permiso = PERM_ABONADOS

    def post(self, request):
        if not chequear_permiso(request.user, 'crear_clientes'):
            return error('No tenés permiso para crear clientes.', status=403)
        form = ClienteRapidoForm(request.POST)
        if not form.is_valid():
            resp = {'success': False, 'errors': form.errors}
            if form.duplicado:
                resp['existente'] = cliente_item(form.duplicado)
            return JsonResponse(resp, status=400)
        with transaction.atomic():
            cliente = form.save(commit=False)
            cliente.creado_por = request.user
            cliente.save()
            numero = form.cleaned_data.get('telefono', '').strip()
            if numero:
                ClienteTelefono.objects.create(cliente=cliente, numero=numero, tipo='movil', es_titular=True,
                                               tiene_whatsapp=bool(form.cleaned_data.get('whatsapp')))
        return ok(mensaje=f'Cliente {cliente.get_nombre_display()} creado ({cliente.codigo}).',
                  cliente=cliente_item(cliente, telefono=numero))


class AbonadoBuscarAjax(BusquedaInternet):
    def get(self, request):
        q = texto(request.GET.get('q'))[:100]
        if len(q) < 2:
            return JsonResponse({'resultados': []})
        qs = (Abonado.objects.select_related('cliente', 'plan')
              .filter(Q(numero__icontains=q) | Q(cliente__nombre__icontains=q) | Q(cliente__apellido__icontains=q)
                      | Q(cliente__razon_social__icontains=q) | Q(cliente__dni__icontains=q)
                      | Q(usuario_pppoe__icontains=q) | Q(calle__icontains=q))[:15])
        return JsonResponse({'resultados': [
            {'id': a.pk, 'label': f'{a.numero} — {a.cliente.get_nombre_display()}',
             'detalle': f'{a.plan.nombre} · {a.domicilio()} · {a.get_estado_display()}'}
            for a in qs]})
