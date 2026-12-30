from django.urls import path

from . import views, views_clientes, views_stock

app_name = 'tecnico'

urlpatterns = [
    # ── Panel ───────────────────────────────────────────────
    path('', views.PanelView.as_view(), name='index'),

    # ── Órdenes de servicio ─────────────────────────────────
    path('ordenes/', views.OrdenesView.as_view(), name='ordenes'),
    path('ordenes/nueva/', views.OrdenNuevaView.as_view(), name='orden_nueva'),
    path('ordenes/crear/', views.OrdenCrearAjax.as_view(), name='orden_crear'),
    path('ordenes/<int:pk>/', views.OrdenDetalleView.as_view(), name='orden_detalle'),
    path('ordenes/<int:pk>/imprimir/', views.OrdenImprimirView.as_view(), name='orden_imprimir'),
    path('ordenes/<int:pk>/actualizar/', views.OrdenActualizarAjax.as_view(), name='orden_actualizar'),
    path('ordenes/<int:pk>/estado/', views.OrdenEstadoAjax.as_view(), name='orden_estado'),
    path('ordenes/<int:pk>/items/', views.OrdenItemAjax.as_view(), name='orden_item'),
    path('ordenes/<int:pk>/nota/', views.OrdenNotaAjax.as_view(), name='orden_nota'),
    path('ordenes/<int:pk>/pago/', views.OrdenPagoAjax.as_view(), name='orden_pago'),
    path('ordenes/<int:pk>/clave/', views.OrdenClaveView.as_view(), name='orden_clave'),

    # ── Clientes (familias) ─────────────────────────────────
    path('clientes/', views_clientes.ClientesView.as_view(), name='clientes'),
    path('clientes/buscar/', views_clientes.ClienteBuscarView.as_view(), name='cliente_buscar'),
    path('clientes/alta/', views_clientes.FichaCrearAjax.as_view(), name='ficha_crear'),
    path('clientes/nuevo/', views_clientes.ClienteRapidoAjax.as_view(), name='cliente_rapido'),
    path('clientes/<int:pk>/', views_clientes.ClienteFichaView.as_view(), name='cliente'),
    path('clientes/<int:pk>/contactos/', views_clientes.ContactosGuardarAjax.as_view(), name='contactos_guardar'),
    path('clientes/<int:pk>/observaciones/', views_clientes.FichaObservacionesAjax.as_view(), name='ficha_observaciones'),
    path('clientes/<int:pk>/pago/', views_stock.CuentaPagoAjax.as_view(), name='cuenta_pago'),
    path('clientes/<int:pk>/cargo/', views_stock.CuentaCargoAjax.as_view(), name='cuenta_cargo'),

    # ── Equipos ─────────────────────────────────────────────
    path('equipos/', views_clientes.EquiposView.as_view(), name='equipos'),
    path('equipos/guardar/', views_clientes.EquipoGuardarAjax.as_view(), name='equipo_guardar'),
    path('equipos/activo/', views_clientes.EquipoActivoAjax.as_view(), name='equipo_activo'),
    path('equipos/<int:pk>/', views_clientes.EquipoDetalleView.as_view(), name='equipo'),
    path('equipos/<int:pk>/credenciales/', views_clientes.EquipoCredencialesView.as_view(), name='equipo_credenciales'),
    path('equipos/<int:pk>/kairosremote/', views_clientes.EquipoKairosRemoteAjax.as_view(), name='equipo_kairosremote'),

    # ── Mantenimiento ───────────────────────────────────────
    path('mantenimiento/', views_clientes.MantenimientoView.as_view(), name='mantenimiento'),
    path('mantenimiento/guardar/', views_clientes.PlanGuardarAjax.as_view(), name='plan_guardar'),
    path('mantenimiento/generar/', views_clientes.PlanGenerarOrdenAjax.as_view(), name='plan_generar'),
    path('mantenimiento/eliminar/', views_clientes.PlanEliminarAjax.as_view(), name='plan_eliminar'),

    # ── Repuestos e insumos ─────────────────────────────────
    path('stock/', views_stock.StockView.as_view(), name='stock'),
    path('stock/buscar/', views_stock.ArticuloBuscarView.as_view(), name='articulo_buscar'),
    path('stock/guardar/', views_stock.ArticuloGuardarAjax.as_view(), name='articulo_guardar'),
    path('stock/movimiento/', views_stock.ArticuloMovimientoAjax.as_view(), name='articulo_movimiento'),
    path('stock/<int:pk>/', views_stock.ArticuloDetalleView.as_view(), name='articulo'),

    # ── Cuenta corriente ────────────────────────────────────
    path('cuentas/', views_stock.CuentasView.as_view(), name='cuentas'),
    path('cuentas/anular/', views_stock.MovimientoAnularAjax.as_view(), name='movimiento_anular'),
]
