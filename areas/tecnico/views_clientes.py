"""Fichas (familias), contactos, equipos y mantenimiento."""
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import Count, DecimalField, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone

from core.models import Cliente, ClienteTelefono

from . import kairosremote as kr
from . import servicios as sv
from .forms import EquipoForm, PlanForm
from .models import (Equipo, FichaTecnica, MovimientoCuenta, OrdenServicio, PlanMantenimiento)
from .permisos_tecnico import PERM_CREDENCIALES, PERM_ELIMINAR, PERM_EQUIPOS, PERM_ORDENES, tiene_permiso
from .views import cliente_json
from .views_base import (AjaxTecnico, LecturaTecnico, VistaTecnico, datos, datos_form, entero, error,
                         error_form, ok, paginar)

DEC = DecimalField(max_digits=14, decimal_places=2)


def _suma_movs(tipo):
    return Coalesce(Subquery(
        MovimientoCuenta.objects.filter(cliente=OuterRef('cliente'), tipo=tipo, anulado=False)
        .values('cliente').annotate(t=Sum('monto')).values('t')[:1], output_field=DEC), Value(Decimal('0')), output_field=DEC)


def fichas_con_saldo():
    """Fichas con el saldo de la cuenta corriente y los conteos (sin consultas por fila)."""
    return (FichaTecnica.objects.select_related('cliente')
            .annotate(cargos=_suma_movs('cargo'), pagos=_suma_movs('pago'))
            .annotate(equipos_n=Coalesce(Subquery(
                Equipo.objects.filter(cliente=OuterRef('cliente'), activo=True).values('cliente')
                .annotate(n=Count('id')).values('n')[:1]), Value(0)),
                abiertas_n=Coalesce(Subquery(
                    OrdenServicio.objects.filter(cliente=OuterRef('cliente'))
                    .exclude(estado__in=OrdenServicio.ESTADOS_CERRADOS).values('cliente')
                    .annotate(n=Count('id')).values('n')[:1]), Value(0))))


# ══════════════════════════════════════════════════════════════════
#  FICHAS (FAMILIAS)
# ══════════════════════════════════════════════════════════════════

class ClientesView(VistaTecnico):
    def get(self, request):
        q = request.GET.get('q', '').strip()
        qs = fichas_con_saldo()
        if q:
            limpio = q.replace('.', '').replace(' ', '')
            filtro = (Q(familia__icontains=limpio) | Q(cliente__dni__icontains=limpio) |
                      Q(cliente__codigo__icontains=q) | Q(cliente__razon_social__icontains=q) |
                      Q(cliente__telefonos__numero__icontains=q))
            palabras = q.split()
            todas = Q()
            for p in palabras:
                todas &= Q(cliente__nombre__icontains=p) | Q(cliente__apellido__icontains=p)
            qs = qs.filter(filtro | todas).distinct()
        filtro_saldo = request.GET.get('saldo', '')
        filas = qs.order_by('familia')
        pagina = paginar(request, filas)
        filas_pagina = list(pagina.object_list)
        tels = {}
        for t in ClienteTelefono.objects.filter(cliente_id__in=[f.cliente_id for f in filas_pagina],
                                                es_titular=True, uso='personal'):
            tels.setdefault(t.cliente_id, t)
        for f in filas_pagina:
            f.saldo = f.cargos - f.pagos
            f.saldo_display = sv.saldo_texto(f.saldo)
            f.telefono_titular = tels.get(f.cliente_id)
        pagina.object_list = filas_pagina
        return self.pagina(request, 'tecnico/clientes.html', {
            'pagina': pagina, 'filas': filas_pagina, 'q': q, 'filtro_saldo': filtro_saldo,
            'total_fichas': FichaTecnica.objects.count(),
        })


class ClienteBuscarView(LecturaTecnico):
    """Buscador de clientes (los de todas las áreas) para recepción y altas."""
    def get(self, request):
        clientes = sv.buscar_clientes(request.GET.get('q', ''))
        return ok(resultados=[cliente_json(c) for c in clientes])


class FichaCrearAjax(AjaxTecnico):
    """Da de alta en Servicio técnico a un cliente que ya existe en el sistema."""
    permiso = PERM_EQUIPOS

    def post(self, request):
        cliente = get_object_or_404(Cliente, pk=entero(datos(request).get('cliente_id')) or 0)
        ficha = sv.ficha_de(cliente, request.user)
        return ok(familia=ficha.familia, url=reverse('tecnico:cliente', args=[cliente.pk]))


class ClienteRapidoAjax(AjaxTecnico):
    """Cliente nuevo (queda en la base común de clientes) + su ficha + contactos."""
    permiso = PERM_EQUIPOS

    def post(self, request):
        d = datos(request)
        tipo = 'empresa' if d.get('tipo') == 'empresa' else 'persona'
        nombre = str(d.get('nombre') or '').strip()[:150]
        apellido = str(d.get('apellido') or '').strip()[:150]
        razon = str(d.get('razon_social') or '').strip()[:200]
        dni = str(d.get('dni') or '').replace('.', '').replace(' ', '').strip()[:20]
        if tipo == 'persona' and (not nombre or not apellido):
            return error('Cargá el nombre y el apellido del titular.', errors={'nombre': ['Obligatorio'], 'apellido': ['Obligatorio']})
        if tipo == 'empresa' and not razon:
            return error('Cargá la razón social.', errors={'razon_social': ['Obligatorio']})
        if dni and (not dni.isdigit() or not 6 <= len(dni) <= 9):
            return error('El DNI tiene que tener entre 6 y 9 números.', errors={'dni': ['DNI inválido']})
        if dni:
            existente = Cliente.objects.filter(dni=dni).first()
            if existente:
                return error(f'Ya existe un cliente con ese DNI: {existente.get_nombre_display()} ({existente.codigo}).',
                             errors={'dni': ['Ya existe']})
        with transaction.atomic():
            cliente = Cliente.objects.create(
                tipo=tipo, nombre=nombre, apellido=apellido, razon_social=razon, dni=dni,
                email_principal=str(d.get('email') or '').strip()[:254],
                calle=str(d.get('calle') or '').strip()[:200], numero=str(d.get('numero') or '').strip()[:20],
                localidad=str(d.get('localidad') or '').strip()[:100], creado_por=request.user)
            if d.get('personales') or d.get('laborales'):
                sv.guardar_contactos(cliente, d.get('personales') or [], d.get('laborales') or [])
            ficha = sv.ficha_de(cliente, request.user)
        return ok(cliente=cliente_json(cliente), familia=ficha.familia,
                  url=reverse('tecnico:cliente', args=[cliente.pk]))


class ClienteFichaView(VistaTecnico):
    def get(self, request, pk):
        ficha = get_object_or_404(FichaTecnica.objects.select_related('cliente', 'cliente__grupo_familiar'), cliente_id=pk)
        cliente = ficha.cliente
        personales, laborales = sv.contactos_de(cliente)
        movimientos = (MovimientoCuenta.objects.filter(cliente=cliente)
                       .select_related('orden', 'registrado_por').order_by('-fecha', '-id'))
        saldo = sv.saldo_cliente(cliente)
        equipos = (cliente.equipos_tecnico.annotate(
            ordenes_n=Count('ordenes'),
            abiertas_n=Count('ordenes', filter=~Q(ordenes__estado__in=OrdenServicio.ESTADOS_CERRADOS)))
            .order_by('-activo', 'tipo', 'marca'))
        return self.pagina(request, 'tecnico/cliente.html', {
            'ficha': ficha, 'cliente': cliente,
            'personales': personales, 'laborales': laborales,
            'personales_json': [{'numero': t.numero, 'tipo': t.tipo, 'descripcion': t.descripcion,
                                 'tiene_whatsapp': t.tiene_whatsapp} for t in personales],
            'laborales_json': [{'numero': t.numero, 'tipo': t.tipo, 'descripcion': t.descripcion,
                                'tiene_whatsapp': t.tiene_whatsapp} for t in laborales],
            'equipos': equipos,
            'ordenes': (cliente.ordenes_tecnico.select_related('equipo', 'tecnico').order_by('-fecha_ingreso')[:30]),
            'movimientos': paginar(request, movimientos),
            'saldo': saldo, 'saldo_display': sv.saldo_texto(saldo),
            'planes': PlanMantenimiento.objects.filter(equipo__cliente=cliente).select_related('equipo'),
            'ordenes_para_pago': cliente.ordenes_tecnico.exclude(estado='cancelado').order_by('-fecha_ingreso')[:20],
            'tipos_equipo': Equipo.TIPOS, 'tecnologias_impresion': Equipo.TECNOLOGIAS_IMPRESION,
            'frecuencias': PlanMantenimiento.FRECUENCIAS, 'medios': MovimientoCuenta.MEDIOS,
            'hoy': timezone.localdate(),
        })


class ContactosGuardarAjax(AjaxTecnico):
    permiso = PERM_EQUIPOS

    def post(self, request, pk):
        cliente = get_object_or_404(Cliente, pk=pk)
        d = datos(request)
        sv.guardar_contactos(cliente, d.get('personales') or [], d.get('laborales') or [])
        sv.ficha_de(cliente, request.user)
        return ok()


class FichaObservacionesAjax(AjaxTecnico):
    permiso = PERM_EQUIPOS

    def post(self, request, pk):
        ficha = get_object_or_404(FichaTecnica, cliente_id=pk)
        ficha.observaciones = str(datos(request).get('observaciones') or '')[:5000]
        ficha.save(update_fields=['observaciones'])
        return ok()


# ══════════════════════════════════════════════════════════════════
#  EQUIPOS
# ══════════════════════════════════════════════════════════════════

def equipo_json(e, ver_clave=False):
    return {
        'id': e.pk, 'cliente_id': e.cliente_id, 'tipo': e.tipo, 'marca': e.marca, 'modelo': e.modelo,
        'numero_serie': e.numero_serie, 'numero_parte': e.numero_parte, 'imei': e.imei, 'color': e.color,
        'sistema_operativo': e.sistema_operativo, 'especificaciones': e.especificaciones,
        'tecnologia_impresion': e.tecnologia_impresion, 'cartuchos': e.cartuchos,
        'contador_paginas': e.contador_paginas or '',
        'teamviewer_id': e.teamviewer_id, 'anydesk_id': e.anydesk_id, 'rustdesk_id': e.rustdesk_id,
        'fecha_compra': e.fecha_compra.isoformat() if e.fecha_compra else '',
        'garantia_fabrica_hasta': e.garantia_fabrica_hasta.isoformat() if e.garantia_fabrica_hasta else '',
        'remoto_habilitado': e.remoto_habilitado, 'remoto_id': e.remoto_id,
        'remoto_clave': e.remoto_clave if ver_clave else '', 'tiene_remoto_clave': bool(e.remoto_clave),
        'notas': e.notas, 'activo': e.activo,
    }


class EquiposView(VistaTecnico):
    def get(self, request):
        g = request.GET
        q = g.get('q', '').strip()
        qs = Equipo.objects.select_related('cliente', 'cliente__ficha_tecnica').annotate(
            ordenes_n=Count('ordenes'),
            abiertas_n=Count('ordenes', filter=~Q(ordenes__estado__in=OrdenServicio.ESTADOS_CERRADOS)))
        if q:
            limpio = q.replace('.', '').replace(' ', '')
            qs = qs.filter(Q(marca__icontains=q) | Q(modelo__icontains=q) | Q(numero_serie__icontains=q) |
                           Q(numero_parte__icontains=q) | Q(cartuchos__icontains=q) |
                           Q(imei__icontains=limpio) | Q(remoto_id__icontains=q) | Q(remoto_id__icontains=limpio) |
                           Q(teamviewer_id__icontains=q) | Q(anydesk_id__icontains=q) | Q(rustdesk_id__icontains=q) |
                           Q(cliente__ficha_tecnica__familia__icontains=limpio) | Q(cliente__dni__icontains=limpio) |
                           Q(cliente__apellido__icontains=q) | Q(cliente__nombre__icontains=q) |
                           Q(cliente__codigo__icontains=q))
        tipo = g.get('tipo', '')
        if tipo in dict(Equipo.TIPOS):
            qs = qs.filter(tipo=tipo)
        remoto = g.get('remoto') == '1'
        if remoto:
            qs = qs.filter(remoto_habilitado=True)
        inactivos = g.get('inactivos') == '1'
        if not inactivos:
            qs = qs.filter(activo=True)
        pagina = paginar(request, qs.order_by('cliente__apellido', 'tipo', 'marca'))
        return self.pagina(request, 'tecnico/equipos.html', {
            'pagina': pagina, 'tipos_equipo': Equipo.TIPOS,
            'filtros': {'q': q, 'tipo': tipo, 'remoto': remoto, 'inactivos': inactivos},
            'conteo_tipos': dict(Equipo.objects.filter(activo=True).values_list('tipo').annotate(n=Count('id'))),
        })


class EquipoDetalleView(VistaTecnico):
    def get(self, request, pk):
        equipo = get_object_or_404(Equipo.objects.select_related('cliente'), pk=pk)
        ficha = sv.ficha_de(equipo.cliente, request.user)
        # KairosRemote en vivo (con 30 s de caché); si no responde, la última foto.
        kr_estado, kr_foto = kr.vincular(equipo)
        return self.pagina(request, 'tecnico/equipo.html', {
            'equipo': equipo, 'cliente': equipo.cliente, 'ficha': ficha,
            'kr_estado': kr_estado, 'kr_mensaje': kr.MENSAJES.get(kr_estado, ''), 'kr': kr_foto,
            'kr_en_linea': kr.en_linea(kr_foto),
            'kr_mismo_titular': kr.mismo_titular(equipo, kr_foto) if kr_foto else None,
            'insumos_compatibles': insumos_compatibles(equipo),
            'ordenes': equipo.ordenes.select_related('tecnico').order_by('-fecha_ingreso'),
            'planes': equipo.planes.all(),
            'frecuencias': PlanMantenimiento.FRECUENCIAS,
            'tipos_equipo': Equipo.TIPOS, 'tecnologias_impresion': Equipo.TECNOLOGIAS_IMPRESION,
            'equipo_json': equipo_json(equipo),
            'hoy': timezone.localdate(),
        })


class EquipoGuardarAjax(AjaxTecnico):
    permiso = PERM_EQUIPOS

    def post(self, request):
        d = datos(request)
        equipo = None
        if d.get('id'):
            equipo = get_object_or_404(Equipo, pk=entero(d.get('id')) or 0)
            cliente = equipo.cliente
        else:
            cliente = get_object_or_404(Cliente, pk=entero(d.get('cliente_id')) or 0)
        protegidos = () if tiene_permiso(request.user, PERM_CREDENCIALES) else ('remoto_clave',)
        if equipo is None:
            protegidos = ()        # al dar de alta, quien lo carga puede poner la contraseña
        form = EquipoForm(datos_form(equipo or Equipo(), EquipoForm.Meta.fields, d, protegidos), instance=equipo)
        if not form.is_valid():
            return error_form(form)
        with transaction.atomic():
            nuevo = form.save(commit=False)
            nuevo.cliente = cliente
            if equipo is None:
                nuevo.creado_por = request.user
            nuevo.save()
            sv.ficha_de(cliente, request.user)
        estado, _ = kr.vincular(nuevo, usar_cache=False)
        return ok(id=nuevo.pk, texto=str(nuevo), url=reverse('tecnico:equipo', args=[nuevo.pk]),
                  kairosremote=estado, mensaje=kr.MENSAJES.get(estado, ''))


class EquipoActivoAjax(AjaxTecnico):
    """Dar de baja / reactivar un equipo (no se borra: tiene historial)."""
    permiso = PERM_ELIMINAR

    def post(self, request):
        d = datos(request)
        equipo = get_object_or_404(Equipo, pk=entero(d.get('id')) or 0)
        activo = bool(d.get('activo'))
        if not activo and equipo.ordenes.exclude(estado__in=OrdenServicio.ESTADOS_CERRADOS).exists():
            return error('El equipo tiene órdenes abiertas: entregalas o cancelalas antes de darlo de baja.')
        equipo.activo = activo
        equipo.save(update_fields=['activo', 'fecha_modificacion'])
        if not activo:
            equipo.planes.update(activo=False)
        return ok(activo=equipo.activo)


def insumos_compatibles(equipo):
    """Cartuchos / tóner del stock que coinciden con los que usa la impresora."""
    from .models import Articulo
    if not equipo.es_impresora or not equipo.cartuchos:
        return []
    numeros = [n for n in equipo.cartuchos.replace(',', ' ').replace('·', ' ').replace('/', ' ').split() if len(n) >= 2]
    filtro = Q()
    for n in numeros[:8]:
        filtro |= Q(nombre__icontains=n) | Q(codigo__icontains=n) | Q(compatible_con__icontains=n)
    return list(Articulo.objects.filter(filtro, activo=True).order_by('nombre')[:10]) if numeros else []


class EquipoKairosRemoteAjax(AjaxTecnico):
    """Vuelve a traer ahora los datos de KairosRemote (sin caché)."""
    permiso = PERM_EQUIPOS

    def post(self, request, pk):
        equipo = get_object_or_404(Equipo, pk=pk)
        estado, foto = kr.vincular(equipo, usar_cache=False)
        if estado in ('sin_id', 'no_configurado', 'no_encontrado') and not foto:
            return error(kr.MENSAJES.get(estado) or 'Cargá primero el ID de KairosRemote del equipo.')
        return ok(estado=estado, mensaje=kr.MENSAJES.get(estado, ''), en_linea=kr.en_linea(foto))


class EquipoCredencialesView(LecturaTecnico):
    permiso = PERM_CREDENCIALES

    def get(self, request, pk):
        equipo = get_object_or_404(Equipo, pk=pk)
        return ok(remoto_id=equipo.remoto_id, remoto_clave=equipo.remoto_clave)


# ══════════════════════════════════════════════════════════════════
#  MANTENIMIENTO PREVENTIVO
# ══════════════════════════════════════════════════════════════════

class MantenimientoView(VistaTecnico):
    def get(self, request):
        hoy = timezone.localdate()
        vista = request.GET.get('ver', 'proximos')
        qs = PlanMantenimiento.objects.select_related('equipo', 'equipo__cliente', 'equipo__cliente__ficha_tecnica')
        if vista == 'vencidos':
            qs = qs.filter(activo=True, proxima_fecha__lte=hoy)
        elif vista == 'proximos':
            qs = qs.filter(activo=True, proxima_fecha__lte=hoy + timedelta(days=30))
        elif vista == 'inactivos':
            qs = qs.filter(activo=False)
        else:
            vista = 'todos'
            qs = qs.filter(activo=True)
        activos = PlanMantenimiento.objects.filter(activo=True)
        pagina = paginar(request, qs.order_by('proxima_fecha'))
        for p in pagina.object_list:
            p.dias = (p.proxima_fecha - hoy).days
        return self.pagina(request, 'tecnico/mantenimiento.html', {
            'pagina': pagina, 'vista': vista, 'hoy': hoy,
            'kpis': {
                'activos': activos.count(),
                'vencidos': activos.filter(proxima_fecha__lte=hoy).count(),
                'semana': activos.filter(proxima_fecha__gt=hoy, proxima_fecha__lte=hoy + timedelta(days=7)).count(),
                'mes': activos.filter(proxima_fecha__gt=hoy, proxima_fecha__lte=hoy + timedelta(days=30)).count(),
                'remotos': activos.filter(remoto=True).count(),
            },
            'frecuencias': PlanMantenimiento.FRECUENCIAS,
        })


class PlanGuardarAjax(AjaxTecnico):
    permiso = PERM_EQUIPOS

    def post(self, request):
        d = datos(request)
        plan = None
        if d.get('id'):
            plan = get_object_or_404(PlanMantenimiento, pk=entero(d.get('id')) or 0)
            equipo = plan.equipo
        else:
            equipo = get_object_or_404(Equipo, pk=entero(d.get('equipo_id')) or 0, activo=True)
        form = PlanForm(datos_form(plan or PlanMantenimiento(), PlanForm.Meta.fields, d), instance=plan)
        if not form.is_valid():
            return error_form(form)
        if form.cleaned_data.get('remoto') and not equipo.remoto_habilitado:
            return error('Para hacerlo por KairosRemote, habilitá el acceso remoto en el equipo y cargá su ID.')
        nuevo = form.save(commit=False)
        nuevo.equipo = equipo
        if plan is None:
            nuevo.creado_por = request.user
        nuevo.save()
        return ok(id=nuevo.pk)


class PlanGenerarOrdenAjax(AjaxTecnico):
    permiso = PERM_ORDENES

    def post(self, request):
        plan = get_object_or_404(PlanMantenimiento, pk=entero(datos(request).get('id')) or 0)
        orden = sv.generar_orden_mantenimiento(plan, request.user)
        return ok(numero=orden.numero, url=reverse('tecnico:orden_detalle', args=[orden.pk]))


class PlanEliminarAjax(AjaxTecnico):
    permiso = PERM_EQUIPOS

    def post(self, request):
        plan = get_object_or_404(PlanMantenimiento, pk=entero(datos(request).get('id')) or 0)
        if plan.ordenes.exists():
            plan.activo = False          # tiene historial: se desactiva
            plan.save(update_fields=['activo'])
            return ok(desactivado=True)
        plan.delete()
        return ok(desactivado=False)
