from django.contrib import admin

from .models import Abonado, Cargo, Equipo, Nodo, OrdenTrabajo, Pago, Plan, Ticket


@admin.register(Plan)
class PlanAdmin(admin.ModelAdmin):
    list_display = ('nombre', 'tecnologia', 'bajada_mbps', 'subida_mbps', 'precio_mensual', 'activo')
    list_filter = ('tecnologia', 'activo')


@admin.register(Abonado)
class AbonadoAdmin(admin.ModelAdmin):
    list_display = ('numero', 'cliente', 'plan', 'estado', 'localidad', 'fecha_alta')
    list_filter = ('estado', 'plan')
    search_fields = ('numero', 'cliente__apellido', 'cliente__nombre', 'usuario_pppoe', 'calle')
    raw_id_fields = ('cliente',)


admin.site.register([Nodo, Equipo, Ticket, OrdenTrabajo, Cargo, Pago])
