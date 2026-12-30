from django.urls import path
from . import views
from . import views_cobros
from . import views_caja
from . import views_caja_grande
from . import views_depositos
from . import views_servicios_io
from . import views_ganancias
from . import views_gastos
from .views_recaudaciones import (
    RecaudacionesView,
    RegistrarRecaudacionAjax,
    EliminarRecaudacionAjax,
    EstadoRecaudacionAjax,
    SistemaPorCanalAjax,
    ComisionEntidadAjax,
    BoletasCanalAjax,
    HistorialRecaudacionesView,
)

app_name = 'cobranzas'

urlpatterns = [
    # ── Inicio ──────────────────────────────────────────────
    path('', views.InicioCobranzasView.as_view(), name='index'),

    # ── Servicios ───────────────────────────────────────────
    path('servicios/', views.GestionServiciosView.as_view(), name='gestion_servicios'),
    path('servicios/acciones/', views.ServicioCrearEditarAjax.as_view(), name='servicio_acciones'),
    path('servicios/eliminar/', views.ServicioEliminarAjax.as_view(), name='servicio_eliminar'),
    path('servicios/activar/', views.ServicioActivarAjax.as_view(), name='servicio_activar'),
    path('servicios/siguiente-codigo/', views.ServicioSiguienteCodigoAjax.as_view(), name='servicio_siguiente_codigo'),
    path('servicios/prefijos/', views.PrefijosAjax.as_view(), name='servicio_prefijos'),
    path('servicios/masivo/', views.ServiciosMasivoAjax.as_view(), name='servicio_masivo'),
    path('servicios/serie/', views.ServiciosSerieAjax.as_view(), name='servicio_serie'),
    path('servicios/exportar/', views_servicios_io.ExportarServiciosCsvAjax.as_view(), name='servicio_exportar'),
    path('servicios/importar/', views_servicios_io.ImportarServiciosCsvAjax.as_view(), name='servicio_importar'),

    # ── Cobros ──────────────────────────────────────────────
    path('cobros/', views_cobros.GestionCobrosView.as_view(), name='gestion_cobros'),
    path('cobros/buscar-servicio/', views_cobros.BuscarServicioAjax.as_view(), name='cobro_buscar_servicio'),
    path('cobros/confirmar/', views_cobros.ConfirmarCobroAjax.as_view(), name='cobro_confirmar'),
    path('cobros/historial/', views_cobros.HistorialCobrosView.as_view(), name='historial_cobros'),
    path('cobros/eliminar/', views_cobros.EliminarCobrosAjax.as_view(), name='cobros_eliminar'),
    path('cobros/previsualizar-filtro/', views_cobros.PrevisualizarElimFiltroAjax.as_view(), name='cobros_previsualizar_filtro'),
    path('cobros/limpieza-automatica/', views_cobros.LimpiezaAutomaticaAjax.as_view(), name='cobros_limpieza_automatica'),
    path('cobros/<int:cobro_id>/editar/', views_cobros.EditarCobroAjax.as_view(), name='cobro_editar'),  # ← NUEVA

    # ── Caja / Turnos ────────────────────────────────────────
    path('caja/', views_caja.CajaView.as_view(), name='caja'),
    path('caja/estado/', views_caja.EstadoCajaAjax.as_view(), name='caja_estado'),
    path('caja/abrir/', views_caja.AbrirCajaAjax.as_view(), name='caja_abrir'),
    path('caja/cerrar-turno/', views_caja.CerrarTurnoAjax.as_view(), name='caja_cerrar_turno'),
    path('caja/retiro/', views_caja.RetiroCajaAjax.as_view(), name='caja_retiro'),
    path('caja/reabrir-turno/', views_caja.ReabrirTurnoAjax.as_view(), name='caja_reabrir_turno'),
    path('caja/turnos-pendientes/', views_caja.TurnosPendientesAjax.as_view(), name='caja_turnos_pendientes'),
    path('caja/turnos/', views_caja.HistorialTurnosView.as_view(), name='historial_turnos'),
    path('caja/turnos/eliminar/', views_caja.EliminarTurnosAjax.as_view(), name='turnos_eliminar'),
    path('caja/movimientos/', views_caja.HistorialMovimientosView.as_view(), name='historial_movimientos'),
    path('caja/movimientos/exportar/', views_caja.export_movimientos_csv, name='exportar_movimientos_csv'),

    # ── Cierre diario ────────────────────────────────────────
    path('cierre-diario/previsualizar/', views_caja.PrevisualizarCierreDiarioAjax.as_view(), name='cierre_previsualizar'),
    path('cierre-diario/ejecutar/', views_caja.EjecutarCierreDiarioAjax.as_view(), name='cierre_ejecutar'),
    path('cierre-diario/historial/', views_caja.HistorialCierresDiariosView.as_view(), name='historial_cierres'),
    path('cierre-diario/eliminar/', views_caja.EliminarCierresAjax.as_view(), name='cierres_eliminar'),

    # ── Caja Grande ──────────────────────────────────────────
    path('caja-grande/', views_caja_grande.CajaGrandeView.as_view(), name='caja_grande'),
    path('caja-grande/estado/', views_caja_grande.EstadoCajaGrandeAjax.as_view(), name='caja_grande_estado'),

    # ── Depósitos bancarios ──────────────────────────────────
    path('depositos/', views_depositos.DepositosView.as_view(), name='depositos'),
    path('depositos/registrar/', views_depositos.RegistrarDepositoAjax.as_view(), name='depositos_registrar'),
    path('depositos/historial/', views_depositos.HistorialDepositosView.as_view(), name='depositos_historial'),
    path('depositos/eliminar/', views_depositos.EliminarDepositosAjax.as_view(), name='depositos_eliminar'),
    path('depositos/ticket/', views_depositos.TicketDepositoAjax.as_view(), name='depositos_ticket'),
    path('depositos/pendientes/', views_depositos.PendientesRecaudacionAjax.as_view(), name='depositos_pendientes'),
    path('depositos/saldo-favor/usar/', views_depositos.UsarSaldoFavorAjax.as_view(), name='depositos_saldo_favor_usar'),
    path('depositos/saldo-favor/eliminar/', views_depositos.EliminarUsoSaldoFavorAjax.as_view(), name='depositos_saldo_favor_eliminar'),

    path('recaudaciones/',           RecaudacionesView.as_view(),        name='recaudaciones'),
    path('recaudaciones/registrar/', RegistrarRecaudacionAjax.as_view(), name='recaudaciones_registrar'),
    path('recaudaciones/eliminar/',  EliminarRecaudacionAjax.as_view(),  name='recaudaciones_eliminar'),
    path('recaudaciones/estado/',    EstadoRecaudacionAjax.as_view(),    name='recaudaciones_estado'),
    path('recaudaciones/sistema/',   SistemaPorCanalAjax.as_view(),      name='recaudaciones_sistema'),
    path('recaudaciones/comision/',  ComisionEntidadAjax.as_view(),      name='recaudaciones_comision'),
    path('recaudaciones/boletas/',   BoletasCanalAjax.as_view(),         name='recaudaciones_boletas'),
    path('recaudaciones/historial/', HistorialRecaudacionesView.as_view(), name='recaudaciones_historial'),

    # ── Ganancias (adicionales) ─────────────────────────────
    path('ganancias/',           views_ganancias.GananciasView.as_view(),     name='ganancias'),
    path('ganancias/registrar/', views_ganancias.RegistrarGastoAjax.as_view(), name='ganancias_registrar'),
    path('ganancias/listar/',    views_ganancias.ListarGastosAjax.as_view(),  name='ganancias_listar'),
    path('ganancias/eliminar/',  views_ganancias.EliminarGastoAjax.as_view(), name='ganancias_eliminar'),

    # ── Gastos del negocio y balance del mes ────────────────
    path('gastos/',          views_gastos.GastosNegocioView.as_view(),       name='gastos_negocio'),
    path('gastos/guardar/',  views_gastos.GuardarGastoNegocioAjax.as_view(), name='gastos_negocio_guardar'),
    path('gastos/eliminar/', views_gastos.EliminarGastoNegocioAjax.as_view(), name='gastos_negocio_eliminar'),

    # Dentro de urlpatterns
    path('historial/turnos/exportar/', views_caja.export_turnos_csv, name='exportar_turnos_csv'),
]