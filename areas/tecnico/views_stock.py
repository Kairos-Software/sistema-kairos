"""Repuestos e insumos (stock) y cuenta corriente."""
from decimal import Decimal

from django.db.models import DecimalField, ExpressionWrapper, F, Q, Sum
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_date

from core.models import Cliente

from . import servicios as sv
from .forms import ArticuloForm
from .models import Articulo, MovimientoCuenta, MovimientoStock, OrdenServicio
from .permisos_tecnico import PERM_CUENTA, PERM_ELIMINAR, PERM_STOCK
from .views_base import (AjaxTecnico, LecturaTecnico, VistaTecnico, datos, datos_form, entero, error,
                         error_form, ok, paginar)
from .views_clientes import fichas_con_saldo


def articulo_json(a):
    return {
        'id': a.pk, 'codigo': a.codigo or '', 'nombre': a.nombre, 'tipo': a.tipo, 'categoria': a.categoria,
        'marca': a.marca, 'compatible_con': a.compatible_con, 'stock': float(a.stock),
        'stock_minimo': float(a.stock_minimo), 'costo': float(a.costo), 'precio_venta': float(a.precio_venta),
        'precio_display': sv.pesos(a.precio_venta), 'ubicacion': a.ubicacion, 'proveedor': a.proveedor,
        'activo': a.activo, 'bajo_stock': a.bajo_stock,
    }


class StockView(VistaTecnico):
    def get(self, request):
        g = request.GET
        q = g.get('q', '').strip()
        qs = Articulo.objects.all()
        inactivos = g.get('inactivos') == '1'
        if not inactivos:
            qs = qs.filter(activo=True)
        if q:
            qs = qs.filter(Q(nombre__icontains=q) | Q(codigo__icontains=q) | Q(categoria__icontains=q) |
                           Q(marca__icontains=q) | Q(compatible_con__icontains=q) | Q(proveedor__icontains=q))
        tipo = g.get('tipo', '')
        if tipo in dict(Articulo.TIPOS):
            qs = qs.filter(tipo=tipo)
        bajo = g.get('bajo') == '1'
        if bajo:
            qs = qs.filter(stock__lte=F('stock_minimo'))
        activos = Articulo.objects.filter(activo=True)
        valor = activos.aggregate(t=Sum(ExpressionWrapper(F('stock') * F('costo'),
                                                          output_field=DecimalField(max_digits=16, decimal_places=2))))['t']
        pagina = paginar(request, qs.order_by('nombre'))
        return self.pagina(request, 'tecnico/stock.html', {
            'pagina': pagina, 'tipos': Articulo.TIPOS,
            'filtros': {'q': q, 'tipo': tipo, 'bajo': bajo, 'inactivos': inactivos},
            'kpis': {
                'articulos': activos.count(),
                'repuestos': activos.filter(tipo='repuesto').count(),
                'insumos': activos.filter(tipo='insumo').count(),
                'bajo_stock': activos.filter(stock__lte=F('stock_minimo')).count(),
                'valor': sv.pesos(valor or 0),
            },
            'categorias': sorted(set(Articulo.objects.exclude(categoria='').values_list('categoria', flat=True))),
        })


class ArticuloDetalleView(VistaTecnico):
    def get(self, request, pk):
        articulo = get_object_or_404(Articulo, pk=pk)
        movs = articulo.movimientos.select_related('orden', 'usuario', 'venta')
        return self.pagina(request, 'tecnico/articulo.html', {
            'articulo': articulo, 'articulo_json': articulo_json(articulo),
            'movimientos': paginar(request, movs), 'tipos': Articulo.TIPOS,
            'usado_en': (OrdenServicio.objects.filter(items__articulo=articulo).distinct()
                         .select_related('equipo', 'cliente').order_by('-fecha_ingreso')[:10]),
        })


class ArticuloGuardarAjax(AjaxTecnico):
    permiso = PERM_STOCK

    def post(self, request):
        d = datos(request)
        articulo = get_object_or_404(Articulo, pk=entero(d.get('id')) or 0) if d.get('id') else None
        form = ArticuloForm(datos_form(articulo or Articulo(), ArticuloForm.Meta.fields, d), instance=articulo)
        if not form.is_valid():
            return error_form(form)
        nuevo = form.save()
        inicial = d.get('stock_inicial')
        if articulo is None and inicial not in (None, '', 0, '0'):
            cantidad = sv.decimal_de(inicial, 'El stock inicial')
            if cantidad < 0:
                return error('El stock inicial no puede ser negativo.')
            if cantidad > 0:
                sv.mover_stock(nuevo, cantidad, 'compra', request.user, 'Stock inicial', costo=nuevo.costo)
        return ok(articulo=articulo_json(Articulo.objects.get(pk=nuevo.pk)))


class ArticuloMovimientoAjax(AjaxTecnico):
    """Compra / entrada de mercadería o ajuste por conteo."""
    permiso = PERM_STOCK

    def post(self, request):
        d = datos(request)
        articulo = get_object_or_404(Articulo, pk=entero(d.get('id')) or 0)
        if d.get('tipo') == 'ajuste':
            sv.ajustar_stock(articulo, d.get('stock_real'), request.user, d.get('motivo', ''))
        else:
            cantidad = sv.decimal_de(d.get('cantidad'), 'La cantidad')
            if cantidad <= 0:
                return error('La cantidad tiene que ser mayor a cero.')
            costo = sv.decimal_de(d.get('costo'), 'El costo', permitir_vacio=True)
            if costo is not None and costo < 0:
                return error('El costo no puede ser negativo.')
            sv.mover_stock(articulo, cantidad, 'compra', request.user, d.get('motivo') or 'Compra', costo=costo)
        return ok(articulo=articulo_json(Articulo.objects.get(pk=articulo.pk)))


class ArticuloBuscarView(LecturaTecnico):
    def get(self, request):
        q = request.GET.get('q', '').strip()
        qs = Articulo.objects.filter(activo=True)
        if q:
            qs = qs.filter(Q(nombre__icontains=q) | Q(codigo__icontains=q) | Q(categoria__icontains=q) |
                           Q(marca__icontains=q) | Q(compatible_con__icontains=q))
        return ok(resultados=[articulo_json(a) for a in qs.order_by('nombre')[:15]])


# ══════════════════════════════════════════════════════════════════
#  CUENTA CORRIENTE
# ══════════════════════════════════════════════════════════════════

class CuentasView(VistaTecnico):
    def get(self, request):
        ver = request.GET.get('ver', 'deudores')
        q = request.GET.get('q', '').strip()
        fichas = fichas_con_saldo().annotate(saldo_calc=F('cargos') - F('pagos'))
        if ver == 'favor':
            fichas = fichas.filter(saldo_calc__lt=0).order_by('saldo_calc')
        elif ver == 'todos':
            fichas = fichas.order_by('familia')
        else:
            ver = 'deudores'
            fichas = fichas.filter(saldo_calc__gt=0).order_by('-saldo_calc')
        if q:
            limpio = q.replace('.', '').replace(' ', '')
            fichas = fichas.filter(Q(familia__icontains=limpio) | Q(cliente__dni__icontains=limpio) |
                                   Q(cliente__apellido__icontains=q) | Q(cliente__nombre__icontains=q) |
                                   Q(cliente__codigo__icontains=q))
        pagina = paginar(request, fichas)
        for f in pagina.object_list:
            f.saldo_display = sv.saldo_texto(f.saldo_calc)
        hoy = timezone.localdate()
        movs = MovimientoCuenta.objects.filter(anulado=False)
        cargos = movs.filter(tipo='cargo').aggregate(t=Sum('monto'))['t'] or sv.CERO
        pagos = movs.filter(tipo='pago').aggregate(t=Sum('monto'))['t'] or sv.CERO
        mes = movs.filter(fecha__gte=hoy.replace(day=1), fecha__lte=hoy)
        return self.pagina(request, 'tecnico/cuentas.html', {
            'pagina': pagina, 'ver': ver, 'q': q,
            'recientes': (MovimientoCuenta.objects.select_related('cliente', 'cliente__ficha_tecnica', 'orden',
                                                                  'registrado_por').order_by('-fecha_registro')[:15]),
            'kpis': {
                'a_cobrar': sv.pesos(max(cargos - pagos, sv.CERO)),
                'deudores': fichas_con_saldo().annotate(s=F('cargos') - F('pagos')).filter(s__gt=0).count(),
                'cobrado_mes': sv.pesos(mes.filter(tipo='pago').aggregate(t=Sum('monto'))['t'] or 0),
                'facturado_mes': sv.pesos(mes.filter(tipo='cargo').aggregate(t=Sum('monto'))['t'] or 0),
            },
        })


class CuentaPagoAjax(AjaxTecnico):
    permiso = PERM_CUENTA

    def post(self, request, pk):
        cliente = get_object_or_404(Cliente, pk=pk)
        d = datos(request)
        orden = None
        if d.get('orden_id'):
            orden = get_object_or_404(OrdenServicio, pk=entero(d.get('orden_id')) or 0, cliente=cliente)
        fecha = parse_date(str(d.get('fecha') or '')) if d.get('fecha') else None
        mov = sv.registrar_pago(cliente, d.get('monto'), d.get('medio') or '', request.user, orden=orden,
                                concepto=d.get('concepto', ''), referencia=d.get('referencia', ''), fecha=fecha)
        return ok(id=mov.pk, saldo=sv.pesos(sv.saldo_cliente(cliente)))


class CuentaCargoAjax(AjaxTecnico):
    permiso = PERM_CUENTA

    def post(self, request, pk):
        cliente = get_object_or_404(Cliente, pk=pk)
        d = datos(request)
        articulo = None
        if d.get('articulo_id'):
            articulo = get_object_or_404(Articulo, pk=entero(d.get('articulo_id')) or 0, activo=True)
        fecha = parse_date(str(d.get('fecha') or '')) if d.get('fecha') else None
        mov = sv.registrar_cargo(cliente, d.get('concepto', ''), d.get('monto'), request.user,
                                 articulo=articulo, cantidad=d.get('cantidad'), fecha=fecha)
        return ok(id=mov.pk, saldo=sv.pesos(sv.saldo_cliente(cliente)))


class MovimientoAnularAjax(AjaxTecnico):
    permiso = PERM_ELIMINAR

    def post(self, request):
        d = datos(request)
        mov = get_object_or_404(MovimientoCuenta, pk=entero(d.get('id')) or 0)
        sv.anular_movimiento(mov, request.user, d.get('motivo', ''))
        return ok(saldo=sv.pesos(sv.saldo_cliente(mov.cliente)))
