from decimal import Decimal

from django import forms
from .models import Servicio, familia_desde_codigo

class ServicioForm(forms.ModelForm):
    class Meta:
        model = Servicio
        fields = ['codigo', 'descripcion', 'monto', 'adicional_fijo', 'activo', 'proveedor',
                  'tipo_precio', 'rango_desde', 'rango_hasta']
        widgets = {
            'codigo': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: EX1'}),
            'descripcion': forms.Textarea(attrs={'rows': 2, 'class': 'form-control'}),
            'monto': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'adicional_fijo': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'activo': forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'proveedor': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Ej: Rapipago, Pago Fácil, Western Union'}),
            'tipo_precio': forms.Select(attrs={'class': 'form-control'}),
            'rango_desde': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
            'rango_hasta': forms.NumberInput(attrs={'class': 'form-control', 'step': '0.01'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['codigo'].required = True
        self.fields['descripcion'].required = True
        self.fields['monto'].required = True
        self.fields['adicional_fijo'].required = False
        self.fields['rango_desde'].required = False
        self.fields['rango_hasta'].required = False

    def clean_codigo(self):
        # Siempre en mayúscula: al cobrar se busca en mayúscula, así que un
        # "ex5" nunca se encontraba. Tampoco puede repetirse con otra
        # combinación de mayúsculas/minúsculas ("EX5" y "ex5").
        codigo = (self.cleaned_data.get('codigo') or '').strip().upper()
        repetido = Servicio.objects.filter(codigo__iexact=codigo)
        if self.instance.pk:
            repetido = repetido.exclude(pk=self.instance.pk)
        if repetido.exists():
            raise forms.ValidationError(f'Ya existe un servicio con el código {codigo}.')
        return codigo

    def clean(self):
        cleaned = super().clean()

        # El adicional propio solo aplica a los servicios "Fijo". En "Por rango"
        # la ganancia ya es el campo 'monto' del tramo, así que se fuerza a 0.
        if cleaned.get('tipo_precio') == Servicio.TIPO_RANGO:
            cleaned['adicional_fijo'] = Decimal('0')
        elif cleaned.get('adicional_fijo') is None:
            cleaned['adicional_fijo'] = Decimal('0')

        if cleaned.get('tipo_precio') == Servicio.TIPO_RANGO:
            desde = cleaned.get('rango_desde')
            hasta = cleaned.get('rango_hasta')
            if desde is None or hasta is None:
                raise forms.ValidationError(
                    'Los servicios "Por rango" necesitan rango_desde y rango_hasta.'
                )
            if desde > hasta:
                raise forms.ValidationError('rango_desde no puede ser mayor que rango_hasta.')

        codigo = cleaned.get('codigo')
        familia = familia_desde_codigo(codigo) if codigo else ''

        # Un tramo activo no puede pisarse con otro de la misma familia (al
        # cobrar quedaba "conflicto" y no se podía cobrar ese importe).
        if (cleaned.get('tipo_precio') == Servicio.TIPO_RANGO and cleaned.get('activo')
                and familia):
            choques = Servicio.tramos_superpuestos(
                familia, cleaned.get('rango_desde'), cleaned.get('rango_hasta'),
                excluir_pk=self.instance.pk)
            if choques.exists():
                detalle = ', '.join(f'{c.codigo} (${c.rango_desde:,.2f} a ${c.rango_hasta:,.2f})'
                                    for c in choques)
                raise forms.ValidationError(f'El tramo se superpone con: {detalle}.')

        if codigo:
            error = self.instance.error_cambio_familia_ex(familia)
            if error:
                raise forms.ValidationError(error)
        return cleaned