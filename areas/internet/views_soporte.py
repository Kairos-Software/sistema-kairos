"""
Asistencia técnica: tickets (con notas y SLA) y órdenes de trabajo
(instalaciones, visitas, retiros…).
"""
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone

from core.models import Usuario
from . import servicios
from .forms import OrdenTrabajoForm, TicketForm, tecnicos_qs
from .models import Abonado, NotaTicket, OrdenTrabajo, Ticket
from .permisos_internet import PERM_SOPORTE
from .validacion import entero, error_400, errores_form, fecha_filtro, fecha_segura, opcion, texto, DatoInvalido
from .views_base import AjaxInternet, VistaInternet, error, ok, paginar


def _nombre(u):
    if not u:
        return 'Sistema'
    return f'{u.first_name or ""} {u.last_name or ""}'.strip() or u.username


# ══════════════════════════════════════════════════════════════════
#  TICKETS
# ══════════════════════════════════════════════════════════════════

class TicketsView(VistaInternet):
    def get(self, request):
        qs = Ticket.objects.select_related('abonado__cliente', 'tecnico')
        q = texto(request.GET.get('q'))[:100]
        if q:
            qs = qs.filter(Q(numero__icontains=q) | Q(asunto__icontains=q) | Q(abonado__numero__icontains=q)
                           | Q(abonado__cliente__apellido__icontains=q) | Q(abonado__cliente__nombre__icontains=q)
                           | Q(abonado__cliente__razon_social__icontains=q))
        estado = texto(request.GET.get('estado')) or 'abiertos'
        if estado == 'abiertos':
            qs = qs.filter(estado__in=Ticket.ESTADOS_ABIERTOS)
        elif estado in dict(Ticket.ESTADOS):
            qs = qs.filter(estado=estado)
        else:
            estado = 'todos'
        prioridad = texto(request.GET.get('prioridad'))
        if prioridad in dict(Ticket.PRIORIDADES):
            qs = qs.filter(prioridad=prioridad)
        else:
            prioridad = ''
        tecnico = request.GET.get('tecnico') or ''
        if tecnico == 'mios':
            qs = qs.filter(tecnico=request.user)
        elif tecnico == 'sin':
            qs = qs.filter(tecnico__isnull=True)
        elif entero(tecnico):
            qs = qs.filter(tecnico_id=entero(tecnico))
        else:
            tecnico = ''
        pagina, params = paginar(request, qs)
        abiertos = Ticket.objects.filter(estado__in=Ticket.ESTADOS_ABIERTOS)
        return self.pagina(request, 'internet/tickets.html', {
            'tickets': pagina, 'params': params, 'q': q, 'filtro_estado': estado,
            'filtro_prioridad': prioridad, 'filtro_tecnico': tecnico,
            'hay_filtros': bool(q or estado != 'abiertos' or prioridad or tecnico),
            'estados': Ticket.ESTADOS, 'prioridades': Ticket.PRIORIDADES, 'tecnicos': tecnicos_qs(),
            'por_prioridad': dict(abiertos.values_list('prioridad').annotate(n=Count('id'))),
            'total_abiertos': abiertos.count(),
            'form': TicketForm(),
        })


class TicketCrearAjax(AjaxInternet):
    permiso = PERM_SOPORTE

    def post(self, request):
        form = TicketForm(request.POST)
        if not form.is_valid():
            return errores_form(form)
        if form.cleaned_data['abonado'].estado == Abonado.ESTADO_BAJA:
            return error('El abonado está dado de baja.')
        with transaction.atomic():
            ticket = form.save(commit=False)
            ticket.creado_por = request.user
            if ticket.tecnico_id:
                ticket.estado = 'en_curso'
            ticket.save()
            NotaTicket.objects.create(ticket=ticket, autor=request.user, sistema=True,
                                      texto=f'Ticket abierto con prioridad {ticket.get_prioridad_display().lower()}.')
        return ok(redirect=reverse('internet:ticket_detalle', args=[ticket.pk]))


class TicketDetalleView(VistaInternet):
    def get(self, request, pk):
        t = get_object_or_404(Ticket.objects.select_related('abonado__cliente', 'abonado__plan',
                                                            'abonado__nodo', 'tecnico', 'creado_por'), pk=pk)
        return self.pagina(request, 'internet/ticket_detalle.html', {
            't': t, 'ab': t.abonado,
            'notas': t.notas.select_related('autor'),
            'ordenes': t.ordenes.select_related('tecnico'),
            'estados': Ticket.ESTADOS, 'prioridades': Ticket.PRIORIDADES, 'tecnicos': tecnicos_qs(),
            'orden_form': OrdenTrabajoForm(initial={'abonado': t.abonado_id, 'tipo': 'visita',
                                                    'tecnico': t.tecnico_id,
                                                    'descripcion': f'{t.numero}: {t.asunto}'}),
        })


class TicketActualizarAjax(AjaxInternet):
    """Cambia estado / prioridad / técnico / solución y deja nota automática."""
    permiso = PERM_SOPORTE

    def post(self, request, pk):
        with transaction.atomic():
            t = get_object_or_404(Ticket.objects.select_for_update(), pk=pk)
            try:
                estado = opcion(request.POST.get('estado') or t.estado, Ticket.ESTADOS, 'Estado')
                prioridad = opcion(request.POST.get('prioridad') or t.prioridad, Ticket.PRIORIDADES, 'Prioridad')
            except DatoInvalido as e:
                return error_400(e)
            tecnico_id = entero(request.POST.get('tecnico'))
            tecnico = Usuario.objects.filter(pk=tecnico_id, is_active=True).first() if tecnico_id else None
            if tecnico_id and not tecnico:
                return error('Técnico inválido.')
            solucion = texto(request.POST.get('solucion'))
            if estado in ('resuelto', 'cerrado') and not (solucion or t.solucion):
                return error('Contá cómo se resolvió antes de cerrarlo.')

            cambios = []
            if estado != t.estado:
                cambios.append(f'Estado: {t.get_estado_display()} → {dict(Ticket.ESTADOS)[estado]}')
                t.estado = estado
                t.fecha_cierre = timezone.now() if estado in ('resuelto', 'cerrado') else None
            if prioridad != t.prioridad:
                cambios.append(f'Prioridad: {t.get_prioridad_display()} → {dict(Ticket.PRIORIDADES)[prioridad]}')
                t.prioridad = prioridad
            if (tecnico.pk if tecnico else None) != t.tecnico_id:
                cambios.append(f'Técnico: {_nombre(tecnico) if tecnico else "sin asignar"}')
                t.tecnico = tecnico
            if solucion and solucion != t.solucion:
                cambios.append('Solución actualizada')
                t.solucion = solucion
            if not cambios:
                return error('No hay cambios para guardar.')
            t.save()
            NotaTicket.objects.create(ticket=t, autor=request.user, sistema=True, texto='. '.join(cambios) + '.')
        return ok()


class TicketNotaAjax(AjaxInternet):
    permiso = PERM_SOPORTE

    def post(self, request, pk):
        t = get_object_or_404(Ticket, pk=pk)
        nota = texto(request.POST.get('texto'))
        if not nota:
            return error('Escribí la nota.')
        if len(nota) > 5000:
            return error('La nota es demasiado larga (máximo 5000 caracteres).')
        NotaTicket.objects.create(ticket=t, autor=request.user, texto=nota)
        if t.estado == 'esperando':
            t.estado = 'en_curso'
            t.save(update_fields=['estado'])
        return ok()


# ══════════════════════════════════════════════════════════════════
#  ÓRDENES DE TRABAJO
# ══════════════════════════════════════════════════════════════════

class OrdenesView(VistaInternet):
    def get(self, request):
        qs = OrdenTrabajo.objects.select_related('abonado__cliente', 'tecnico', 'ticket')
        estado = texto(request.GET.get('estado')) or 'abiertas'
        if estado == 'abiertas':
            qs = qs.filter(estado__in=OrdenTrabajo.ESTADOS_ABIERTOS)
        elif estado in dict(OrdenTrabajo.ESTADOS):
            qs = qs.filter(estado=estado)
        else:
            estado = 'todas'
        tipo = texto(request.GET.get('tipo'))
        if tipo in dict(OrdenTrabajo.TIPOS):
            qs = qs.filter(tipo=tipo)
        else:
            tipo = ''
        tecnico = request.GET.get('tecnico') or ''
        if tecnico == 'mios':
            qs = qs.filter(tecnico=request.user)
        elif entero(tecnico):
            qs = qs.filter(tecnico_id=entero(tecnico))
        else:
            tecnico = ''
        fecha = fecha_filtro(request.GET.get('fecha'))
        if fecha:
            qs = qs.filter(fecha_programada__date=fecha_segura(fecha))
        q = texto(request.GET.get('q'))[:100]
        if q:
            qs = qs.filter(Q(numero__icontains=q) | Q(abonado__numero__icontains=q)
                           | Q(abonado__cliente__apellido__icontains=q) | Q(abonado__calle__icontains=q))
        pagina, params = paginar(request, qs)
        hoy = timezone.localdate()
        abiertas = OrdenTrabajo.objects.filter(estado__in=OrdenTrabajo.ESTADOS_ABIERTOS)
        return self.pagina(request, 'internet/ordenes.html', {
            'ordenes': pagina, 'params': params, 'q': q, 'filtro_estado': estado, 'filtro_tipo': tipo,
            'filtro_tecnico': tecnico, 'filtro_fecha': fecha,
            'hay_filtros': bool(q or estado != 'abiertas' or tipo or tecnico or fecha),
            'estados': OrdenTrabajo.ESTADOS, 'tipos': OrdenTrabajo.TIPOS, 'tecnicos': tecnicos_qs(),
            'form': OrdenTrabajoForm(), 'hoy': hoy,
            'n_hoy': abiertas.filter(fecha_programada__date=hoy).count(),
            'n_sin_fecha': abiertas.filter(fecha_programada__isnull=True).count(),
            'n_atrasadas': abiertas.filter(fecha_programada__date__lt=hoy).count(),
        })


class OrdenAccionesAjax(AjaxInternet):
    permiso = PERM_SOPORTE

    def post(self, request):
        pk = entero(request.POST.get('pk'))
        orden = get_object_or_404(OrdenTrabajo, pk=pk) if pk else None
        if orden and orden.estado not in OrdenTrabajo.ESTADOS_ABIERTOS:
            return error('La orden ya está cerrada.')
        form = OrdenTrabajoForm(request.POST, instance=orden)
        if not form.is_valid():
            return errores_form(form)
        obj = form.save(commit=False)
        if not orden:
            obj.creado_por = request.user
            ticket = Ticket.objects.filter(pk=entero(request.POST.get('ticket')), abonado=obj.abonado).first()
            obj.ticket = ticket
        obj.save()
        if not orden and obj.ticket:
            NotaTicket.objects.create(ticket=obj.ticket, autor=request.user, sistema=True,
                                      texto=f'Se generó la orden {obj.numero} ({obj.get_tipo_display().lower()}).')
        return ok(id=obj.pk)


class OrdenEstadoAjax(AjaxInternet):
    """
    Avanza la orden. Al completar una instalación, el abonado pendiente pasa
    a activo (se registran fecha de instalación e inicio del servicio).
    """
    permiso = PERM_SOPORTE

    def post(self, request, pk):
        with transaction.atomic():
            orden = get_object_or_404(OrdenTrabajo.objects.select_for_update(), pk=pk)
            try:
                estado = opcion(request.POST.get('estado'), OrdenTrabajo.ESTADOS, 'Estado')
            except DatoInvalido as e:
                return error_400(e)
            if orden.estado not in OrdenTrabajo.ESTADOS_ABIERTOS:
                return error('La orden ya está cerrada.')
            if estado == orden.estado:
                return error('La orden ya está en ese estado.')
            informe = texto(request.POST.get('informe'))
            if estado == 'completada' and not informe:
                return error('Cargá el informe del trabajo realizado.')
            orden.estado = estado
            if informe:
                orden.informe = informe
            if estado == 'completada':
                orden.fecha_completada = timezone.now()
            orden.save()

            ab = Abonado.objects.select_for_update().get(pk=orden.abonado_id)
            if estado == 'completada' and orden.tipo == 'instalacion' and ab.estado == Abonado.ESTADO_PENDIENTE:
                servicios.cambiar_estado(ab, Abonado.ESTADO_ACTIVO, request.user,
                                         f'Instalación completada (orden {orden.numero}).')
            elif estado in ('completada', 'cancelada'):
                servicios.registrar_evento(ab, 'nota',
                                           f'Orden {orden.numero} ({orden.get_tipo_display().lower()}) '
                                           f'{orden.get_estado_display().lower()}.', request.user)
            if orden.ticket_id and estado == 'completada':
                NotaTicket.objects.create(ticket_id=orden.ticket_id, autor=request.user, sistema=True,
                                          texto=f'Orden {orden.numero} completada: {informe}')
        return ok()
