"""
Catálogos del área Internet: planes, nodos e inventario de equipos.
Mismo patrón que Software: listado + modal + endpoints AJAX acciones/eliminar.
"""
from django.db import transaction
from django.db.models import Count, ProtectedError, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone

from . import servicios
from .forms import EquipoForm, NodoForm, PlanForm
from .models import Abonado, Equipo, Nodo, Plan
from .permisos_internet import PERM_EQUIPOS, PERM_PLANES
from .validacion import entero, errores_form, opcion, texto
from .views_base import AjaxInternet, VistaInternet, error, ok, paginar


# ══════════════════════════════════════════════════════════════════
#  PLANES
# ══════════════════════════════════════════════════════════════════

class PlanesView(VistaInternet):
    def get(self, request):
        planes = Plan.objects.annotate(
            activos=Count('abonados', filter=Q(abonados__estado__in=Abonado.ESTADOS_FACTURABLES))
        ).order_by('-activo', 'tecnologia', 'bajada_mbps')
        tecnologia = texto(request.GET.get('tecnologia'))
        if tecnologia in dict(Plan.TECNOLOGIAS):
            planes = planes.filter(tecnologia=tecnologia)
        else:
            tecnologia = ''
        maximo = max((p.bajada_mbps for p in planes), default=1) or 1
        lista = list(planes)
        for p in lista:
            p.pct_velocidad = max(round(p.bajada_mbps * 100 / maximo), 4)
        return self.pagina(request, 'internet/planes.html', {
            'planes': lista, 'form': PlanForm(), 'tecnologias': Plan.TECNOLOGIAS,
            'filtro_tecnologia': tecnologia,
        })


class PlanAccionesAjax(AjaxInternet):
    permiso = PERM_PLANES

    def post(self, request):
        pk = entero(request.POST.get('pk'))
        plan = get_object_or_404(Plan, pk=pk) if pk else None
        form = PlanForm(request.POST, instance=plan)
        if not form.is_valid():
            return errores_form(form)
        plan = form.save()
        return ok(id=plan.pk)


class PlanEliminarAjax(AjaxInternet):
    permiso = PERM_PLANES

    def post(self, request):
        plan = get_object_or_404(Plan, pk=entero(request.POST.get('pk')))
        try:
            plan.delete()
        except ProtectedError:
            return error(f'"{plan.nombre}" tiene abonados o historial de cambios. '
                         f'Desactivalo para que no se ofrezca más.')
        return ok()


# ══════════════════════════════════════════════════════════════════
#  NODOS
# ══════════════════════════════════════════════════════════════════

class NodosView(VistaInternet):
    def get(self, request):
        nodos = list(Nodo.objects.annotate(
            total=Count('abonados', filter=Q(abonados__estado__in=Abonado.ESTADOS_FACTURABLES))))
        for n in nodos:
            n.uso = round(n.total * 100 / n.capacidad) if n.capacidad else None
            n.pct = min(n.uso or 0, 100)
        return self.pagina(request, 'internet/nodos.html', {'nodos': nodos, 'form': NodoForm()})


class NodoAccionesAjax(AjaxInternet):
    permiso = PERM_PLANES

    def post(self, request):
        pk = entero(request.POST.get('pk'))
        nodo = get_object_or_404(Nodo, pk=pk) if pk else None
        form = NodoForm(request.POST, instance=nodo)
        if not form.is_valid():
            return errores_form(form)
        nodo = form.save()
        return ok(id=nodo.pk)


class NodoEliminarAjax(AjaxInternet):
    permiso = PERM_PLANES

    def post(self, request):
        nodo = get_object_or_404(Nodo, pk=entero(request.POST.get('pk')))
        if nodo.abonados.exists():
            return error(f'"{nodo.nombre}" tiene abonados conectados. Reasignalos o desactivá el nodo.')
        nodo.delete()
        return ok()


# ══════════════════════════════════════════════════════════════════
#  EQUIPOS (inventario y comodatos)
# ══════════════════════════════════════════════════════════════════

class EquiposView(VistaInternet):
    def get(self, request):
        qs = Equipo.objects.select_related('abonado__cliente')
        q = texto(request.GET.get('q'))[:100]
        if q:
            qs = qs.filter(Q(numero_serie__icontains=q) | Q(mac__icontains=q) | Q(marca__icontains=q)
                           | Q(modelo__icontains=q) | Q(abonado__numero__icontains=q)
                           | Q(abonado__cliente__apellido__icontains=q))
        estado = texto(request.GET.get('estado'))
        if estado in dict(Equipo.ESTADOS):
            qs = qs.filter(estado=estado)
        else:
            estado = ''
        tipo = texto(request.GET.get('tipo'))
        if tipo in dict(Equipo.TIPOS):
            qs = qs.filter(tipo=tipo)
        else:
            tipo = ''
        pagina, params = paginar(request, qs)
        conteo = dict(Equipo.objects.values_list('estado').annotate(n=Count('id')))
        return self.pagina(request, 'internet/equipos.html', {
            'equipos': pagina, 'params': params, 'q': q, 'filtro_estado': estado, 'filtro_tipo': tipo,
            'hay_filtros': bool(q or estado or tipo), 'form': EquipoForm(),
            'estados_conteo': [(v, n, conteo.get(v, 0)) for v, n in Equipo.ESTADOS], 'tipos': Equipo.TIPOS,
        })


class EquipoAccionesAjax(AjaxInternet):
    permiso = PERM_EQUIPOS

    def post(self, request):
        pk = entero(request.POST.get('pk'))
        equipo = get_object_or_404(Equipo, pk=pk) if pk else None
        form = EquipoForm(request.POST, instance=equipo)
        if not form.is_valid():
            return errores_form(form)
        equipo = form.save()
        return ok(id=equipo.pk)


class EquipoEliminarAjax(AjaxInternet):
    permiso = PERM_EQUIPOS

    def post(self, request):
        equipo = get_object_or_404(Equipo, pk=entero(request.POST.get('pk')))
        if equipo.abonado_id:
            return error('El equipo está entregado a un abonado: primero registrá la devolución.')
        equipo.delete()
        return ok()


class EquipoAsignarAjax(AjaxInternet):
    """Entrega en comodato a un abonado."""
    permiso = PERM_EQUIPOS

    def post(self, request):
        abonado = Abonado.objects.filter(pk=entero(request.POST.get('abonado'))).first()
        if not abonado:
            return error('Elegí el abonado.')
        if abonado.estado == Abonado.ESTADO_BAJA:
            return error('El abonado está dado de baja.')
        with transaction.atomic():
            equipo = Equipo.objects.select_for_update().filter(pk=entero(request.POST.get('pk'))).first()
            if not equipo:
                return error('Elegí el equipo.')
            if equipo.estado != Equipo.ESTADO_STOCK or equipo.abonado_id:
                return error('Ese equipo no está disponible en el depósito.')
            equipo.abonado = abonado
            equipo.estado = Equipo.ESTADO_COMODATO
            equipo.fecha_asignacion = timezone.localdate()
            equipo.save(update_fields=['abonado', 'estado', 'fecha_asignacion'])
            servicios.registrar_evento(abonado, 'equipo', f'Entrega en comodato: {equipo}.', request.user)
        return ok()


class EquipoDevolverAjax(AjaxInternet):
    """Devolución / retiro: vuelve al depósito, a reparación o se da de baja."""
    permiso = PERM_EQUIPOS
    DESTINOS = [c for c in Equipo.ESTADOS if c[0] != Equipo.ESTADO_COMODATO]

    def post(self, request):
        try:
            destino = opcion(request.POST.get('estado') or Equipo.ESTADO_STOCK, self.DESTINOS, 'Destino')
        except ValueError as e:
            return error(str(e))
        with transaction.atomic():
            equipo = Equipo.objects.select_for_update().filter(pk=entero(request.POST.get('pk'))).first()
            if not equipo or not equipo.abonado_id:
                return error('Ese equipo no está entregado a ningún abonado.')
            abonado = equipo.abonado
            equipo.abonado = None
            equipo.estado = destino
            equipo.fecha_asignacion = None
            equipo.save(update_fields=['abonado', 'estado', 'fecha_asignacion'])
            servicios.registrar_evento(abonado, 'equipo',
                                       f'Devolución: {equipo} → {equipo.get_estado_display()}.', request.user)
        return ok()
