from django import forms
from django.utils import timezone

from core.models import Usuario

from .models import Articulo, Equipo, OrdenServicio, PlanMantenimiento


class EquipoForm(forms.ModelForm):
    class Meta:
        model = Equipo
        fields = ['tipo', 'marca', 'modelo', 'numero_serie', 'numero_parte', 'imei', 'color', 'sistema_operativo',
                  'especificaciones', 'tecnologia_impresion', 'cartuchos', 'contador_paginas', 'fecha_compra',
                  'garantia_fabrica_hasta', 'remoto_id', 'remoto_clave', 'teamviewer_id', 'anydesk_id',
                  'rustdesk_id', 'notas']

    def clean_imei(self):
        imei = (self.cleaned_data.get('imei') or '').replace(' ', '').replace('-', '')
        if imei and (not imei.isdigit() or len(imei) not in (14, 15, 16)):
            raise forms.ValidationError('El IMEI tiene 15 números (marcá *#06# en el celular).')
        return imei

    @staticmethod
    def _id_remoto(valor, nombre, solo_numeros=True):
        valor = ' '.join((valor or '').split())
        if not valor:
            return ''
        limpio = valor.replace(' ', '').replace('-', '')
        if solo_numeros and not (limpio.isdigit() and 6 <= len(limpio) <= 12):
            raise forms.ValidationError(f'El ID de {nombre} son entre 6 y 12 números.')
        if not solo_numeros and not all(c.isalnum() or c in '@._- ' for c in valor):
            raise forms.ValidationError(f'El ID de {nombre} tiene caracteres no válidos.')
        return valor

    def clean_remoto_id(self):
        return self._id_remoto(self.cleaned_data.get('remoto_id'), 'KairosRemote')

    def clean_teamviewer_id(self):
        return self._id_remoto(self.cleaned_data.get('teamviewer_id'), 'TeamViewer')

    def clean_anydesk_id(self):
        # AnyDesk acepta el número o un alias (nombre@ad).
        return self._id_remoto(self.cleaned_data.get('anydesk_id'), 'AnyDesk', solo_numeros=False)

    def clean_rustdesk_id(self):
        return self._id_remoto(self.cleaned_data.get('rustdesk_id'), 'RustDesk')

    def clean(self):
        datos = super().clean()
        if datos.get('tipo') not in Equipo.TIPOS_IMPRESORA:
            datos['tecnologia_impresion'] = ''
            datos['contador_paginas'] = None
            datos['cartuchos'] = ''
        return datos


class ArticuloForm(forms.ModelForm):
    class Meta:
        model = Articulo
        fields = ['codigo', 'nombre', 'tipo', 'categoria', 'marca', 'compatible_con', 'stock_minimo',
                  'costo', 'precio_venta', 'ubicacion', 'proveedor', 'activo']

    def clean_codigo(self):
        return (self.cleaned_data.get('codigo') or '').strip() or None


class PlanForm(forms.ModelForm):
    class Meta:
        model = PlanMantenimiento
        fields = ['nombre', 'tareas', 'frecuencia_dias', 'proxima_fecha', 'remoto', 'precio', 'activo']


class OrdenRecepcionForm(forms.ModelForm):
    """Datos que se cargan al recibir el equipo."""
    class Meta:
        model = OrdenServicio
        fields = ['tipo_servicio', 'prioridad', 'falla_reportada', 'accesorios', 'estado_fisico',
                  'clave_desbloqueo', 'contador_ingreso', 'remoto', 'fecha_prometida', 'garantia_dias',
                  'tecnico', 'observaciones_cliente']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['tecnico'].queryset = Usuario.objects.filter(is_active=True).order_by('username')

    def clean_fecha_prometida(self):
        fecha = self.cleaned_data.get('fecha_prometida')
        if fecha and self.instance.pk is None and fecha < timezone.localdate():
            raise forms.ValidationError('La fecha prometida no puede ser anterior a hoy.')
        return fecha

    def clean_falla_reportada(self):
        falla = (self.cleaned_data.get('falla_reportada') or '').strip()
        if len(falla) < 3:
            raise forms.ValidationError('Describí la falla que reporta el cliente.')
        return falla


class OrdenTrabajoForm(forms.ModelForm):
    """Lo que el técnico completa mientras trabaja (se puede editar hasta la entrega)."""
    class Meta:
        model = OrdenServicio
        fields = ['tipo_servicio', 'prioridad', 'tecnico', 'fecha_prometida', 'garantia_dias', 'diagnostico',
                  'trabajo_realizado', 'observaciones_cliente', 'notas_internas', 'accesorios',
                  'estado_fisico', 'clave_desbloqueo']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['tecnico'].queryset = Usuario.objects.filter(is_active=True).order_by('username')
