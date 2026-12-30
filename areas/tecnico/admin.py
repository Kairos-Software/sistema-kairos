from django.contrib import admin

from .models import (Articulo, Equipo, FichaTecnica, MovimientoCuenta, MovimientoStock, OrdenServicio,
                     PlanMantenimiento)


@admin.register(FichaTecnica)
class FichaAdmin(admin.ModelAdmin):
    list_display = ('familia', 'cliente', 'fecha_alta')
    search_fields = ('familia', 'cliente__apellido', 'cliente__nombre', 'cliente__dni')


@admin.register(Equipo)
class EquipoAdmin(admin.ModelAdmin):
    list_display = ('__str__', 'cliente', 'numero_serie', 'imei', 'activo')
    list_filter = ('tipo', 'activo')
    search_fields = ('marca', 'modelo', 'numero_serie', 'imei')
    exclude = ('remoto_clave',)


@admin.register(OrdenServicio)
class OrdenAdmin(admin.ModelAdmin):
    list_display = ('numero', 'cliente', 'equipo', 'estado', 'fecha_ingreso')
    list_filter = ('estado', 'tipo_servicio')
    search_fields = ('numero', 'cliente__apellido', 'equipo__numero_serie')
    exclude = ('clave_desbloqueo',)


admin.site.register([Articulo, MovimientoStock, MovimientoCuenta, PlanMantenimiento])
