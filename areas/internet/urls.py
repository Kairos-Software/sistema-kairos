from django.urls import path

from . import views, views_catalogos, views_facturacion, views_soporte

app_name = 'internet'

urlpatterns = [
    # ── Panel ───────────────────────────────────────────────
    path('', views.PanelView.as_view(), name='index'),

    # ── Abonados ────────────────────────────────────────────
    path('abonados/', views.AbonadosView.as_view(), name='abonados'),
    path('abonados/nuevo/', views.AbonadoFormView.as_view(), name='abonado_nuevo'),
    path('abonados/buscar/', views.AbonadoBuscarAjax.as_view(), name='abonado_buscar'),
    path('abonados/<int:pk>/', views.AbonadoDetalleView.as_view(), name='abonado_detalle'),
    path('abonados/<int:pk>/editar/', views.AbonadoFormView.as_view(), name='abonado_editar'),
    path('abonados/<int:pk>/eliminar/', views.AbonadoEliminarAjax.as_view(), name='abonado_eliminar'),
    path('abonados/<int:pk>/estado/', views.AbonadoEstadoAjax.as_view(), name='abonado_estado'),
    path('abonados/<int:pk>/plan/', views.AbonadoPlanAjax.as_view(), name='abonado_plan'),
    path('abonados/<int:pk>/nota/', views.AbonadoNotaAjax.as_view(), name='abonado_nota'),
    path('abonados/<int:pk>/pagos/', views_facturacion.PagoRegistrarAjax.as_view(), name='abonado_pago'),
    path('abonados/<int:pk>/cargos/', views_facturacion.CargoCrearAjax.as_view(), name='abonado_cargo'),
    path('clientes/buscar/', views.ClienteBuscarAjax.as_view(), name='cliente_buscar'),
    path('clientes/nuevo/', views.ClienteRapidoAjax.as_view(), name='cliente_nuevo'),

    # ── Planes y nodos ──────────────────────────────────────
    path('planes/', views_catalogos.PlanesView.as_view(), name='planes'),
    path('planes/acciones/', views_catalogos.PlanAccionesAjax.as_view(), name='plan_acciones'),
    path('planes/eliminar/', views_catalogos.PlanEliminarAjax.as_view(), name='plan_eliminar'),
    path('nodos/', views_catalogos.NodosView.as_view(), name='nodos'),
    path('nodos/acciones/', views_catalogos.NodoAccionesAjax.as_view(), name='nodo_acciones'),
    path('nodos/eliminar/', views_catalogos.NodoEliminarAjax.as_view(), name='nodo_eliminar'),

    # ── Equipos ─────────────────────────────────────────────
    path('equipos/', views_catalogos.EquiposView.as_view(), name='equipos'),
    path('equipos/acciones/', views_catalogos.EquipoAccionesAjax.as_view(), name='equipo_acciones'),
    path('equipos/eliminar/', views_catalogos.EquipoEliminarAjax.as_view(), name='equipo_eliminar'),
    path('equipos/asignar/', views_catalogos.EquipoAsignarAjax.as_view(), name='equipo_asignar'),
    path('equipos/devolver/', views_catalogos.EquipoDevolverAjax.as_view(), name='equipo_devolver'),

    # ── Asistencia técnica ──────────────────────────────────
    path('tickets/', views_soporte.TicketsView.as_view(), name='tickets'),
    path('tickets/nuevo/', views_soporte.TicketCrearAjax.as_view(), name='ticket_crear'),
    path('tickets/<int:pk>/', views_soporte.TicketDetalleView.as_view(), name='ticket_detalle'),
    path('tickets/<int:pk>/actualizar/', views_soporte.TicketActualizarAjax.as_view(), name='ticket_actualizar'),
    path('tickets/<int:pk>/nota/', views_soporte.TicketNotaAjax.as_view(), name='ticket_nota'),
    path('ordenes/', views_soporte.OrdenesView.as_view(), name='ordenes'),
    path('ordenes/acciones/', views_soporte.OrdenAccionesAjax.as_view(), name='orden_acciones'),
    path('ordenes/<int:pk>/estado/', views_soporte.OrdenEstadoAjax.as_view(), name='orden_estado'),

    # ── Facturación ─────────────────────────────────────────
    path('facturacion/', views_facturacion.FacturacionView.as_view(), name='facturacion'),
    path('facturacion/generar/', views_facturacion.GenerarAbonosAjax.as_view(), name='generar_abonos'),
    path('facturacion/mora/', views_facturacion.ProcesarMoraAjax.as_view(), name='procesar_mora'),
    path('pagos/<int:pk>/eliminar/', views_facturacion.PagoEliminarAjax.as_view(), name='pago_eliminar'),
    path('cargos/<int:pk>/anular/', views_facturacion.CargoAnularAjax.as_view(), name='cargo_anular'),
]
