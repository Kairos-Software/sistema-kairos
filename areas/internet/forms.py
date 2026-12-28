import re

from django import forms
from django.db.models import Q

from core.forms_clientes import FormularioClienteBase
from core.models import Cliente, Usuario
from .models import Abonado, Cargo, Equipo, Nodo, OrdenTrabajo, Plan, Ticket

FORMATO_FECHA_HORA = '%Y-%m-%dT%H:%M'


class EstiloMixin:
    """Clases de Bootstrap y atributos táctiles para todos los campos."""

    def aplicar_estilo(self):
        for nombre, campo in self.fields.items():
            w = campo.widget
            if isinstance(w, forms.CheckboxInput):
                w.attrs.setdefault('class', 'form-check-input')
                continue
            clase = 'form-select' if isinstance(w, forms.Select) else 'form-control'
            w.attrs['class'] = (w.attrs.get('class', '') + ' ' + clase).strip()
            if isinstance(w, forms.Textarea):
                w.attrs.setdefault('rows', 3)


def _fecha(**attrs):
    return forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date', **attrs})


def tecnicos_qs():
    return Usuario.objects.filter(is_active=True).order_by('first_name', 'last_name', 'username')


class TecnicoChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        nombre = f'{obj.first_name or ""} {obj.last_name or ""}'.strip()
        return nombre or obj.username


# ── Catálogos ────────────────────────────────────────────────────

class PlanForm(EstiloMixin, forms.ModelForm):
    class Meta:
        model = Plan
        fields = ['nombre', 'tecnologia', 'bajada_mbps', 'subida_mbps', 'precio_mensual',
                  'costo_instalacion', 'perfil_router', 'descripcion', 'activo']
        widgets = {
            'bajada_mbps': forms.NumberInput(attrs={'inputmode': 'numeric', 'min': 1}),
            'subida_mbps': forms.NumberInput(attrs={'inputmode': 'numeric', 'min': 1}),
            'precio_mensual': forms.NumberInput(attrs={'inputmode': 'decimal', 'step': '0.01', 'min': 0}),
            'costo_instalacion': forms.NumberInput(attrs={'inputmode': 'decimal', 'step': '0.01', 'min': 0}),
        }

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.aplicar_estilo()


class NodoForm(EstiloMixin, forms.ModelForm):
    class Meta:
        model = Nodo
        fields = ['nombre', 'tipo', 'direccion', 'equipo', 'ip_gestion', 'capacidad',
                  'latitud', 'longitud', 'descripcion', 'activo']
        widgets = {
            'latitud': forms.NumberInput(attrs={'step': 'any', 'inputmode': 'decimal'}),
            'longitud': forms.NumberInput(attrs={'step': 'any', 'inputmode': 'decimal'}),
        }

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.aplicar_estilo()


# ── Abonado ──────────────────────────────────────────────────────

class AbonadoForm(EstiloMixin, forms.ModelForm):
    """
    Alta y edición. En la edición, el plan y el estado NO se cambian desde
    acá: van por "Cambiar plan" (deja historial) y por las acciones de
    suspender / reactivar / baja (dejan registro en la bitácora).
    """

    SECCIONES = [
        ('titular', 'Titular y plan', ['cliente', 'plan', 'estado', 'fecha_alta',
                                       'fecha_instalacion', 'fecha_inicio_servicio']),
        ('domicilio', 'Domicilio de instalación', ['calle', 'altura', 'piso_depto', 'barrio', 'localidad',
                                                   'partido', 'provincia', 'codigo_postal', 'referencia',
                                                   'latitud', 'longitud', 'telefono_contacto', 'email_contacto']),
        ('usuario', 'Usuario de servicio', ['tipo_acceso', 'usuario_pppoe', 'clave_pppoe',
                                            'usuario_portal', 'portal_habilitado']),
        ('tecnico', 'Datos técnicos', ['nodo', 'tipo_ip', 'ip', 'mac', 'olt', 'puerto_pon', 'onu_id',
                                       'vlan', 'sector_ap', 'senal_dbm']),
        ('facturacion', 'Facturación', ['dia_vencimiento', 'dias_gracia', 'precio_especial',
                                        'bonificacion_pct', 'suspension_automatica', 'observaciones']),
    ]

    class Meta:
        model = Abonado
        fields = ['cliente', 'plan', 'estado', 'fecha_alta', 'fecha_instalacion', 'fecha_inicio_servicio',
                  'calle', 'altura', 'piso_depto', 'barrio', 'localidad', 'partido', 'provincia',
                  'codigo_postal', 'referencia', 'latitud', 'longitud', 'telefono_contacto', 'email_contacto',
                  'tipo_acceso', 'usuario_pppoe', 'clave_pppoe', 'usuario_portal', 'portal_habilitado',
                  'nodo', 'tipo_ip', 'ip', 'mac', 'olt', 'puerto_pon', 'onu_id', 'vlan', 'sector_ap',
                  'senal_dbm', 'dia_vencimiento', 'dias_gracia', 'precio_especial', 'bonificacion_pct',
                  'suspension_automatica', 'observaciones']
        widgets = {
            'cliente': forms.HiddenInput(),
            'fecha_alta': _fecha(),
            'fecha_instalacion': _fecha(),
            'fecha_inicio_servicio': _fecha(),
            'latitud': forms.NumberInput(attrs={'step': 'any', 'inputmode': 'decimal', 'placeholder': '-34.6037'}),
            'longitud': forms.NumberInput(attrs={'step': 'any', 'inputmode': 'decimal', 'placeholder': '-58.3816'}),
            'telefono_contacto': forms.TextInput(attrs={'inputmode': 'tel', 'autocomplete': 'tel'}),
            'email_contacto': forms.EmailInput(attrs={'autocomplete': 'email'}),
            'clave_pppoe': forms.TextInput(attrs={'autocomplete': 'off', 'class': 'campo-secreto'}),
            'usuario_pppoe': forms.TextInput(attrs={'autocomplete': 'off', 'autocapitalize': 'none'}),
            'usuario_portal': forms.TextInput(attrs={'autocomplete': 'off', 'autocapitalize': 'none'}),
            'mac': forms.TextInput(attrs={'placeholder': 'AA:BB:CC:DD:EE:FF', 'autocapitalize': 'characters'}),
            'ip': forms.TextInput(attrs={'placeholder': '10.0.0.10', 'inputmode': 'decimal'}),
            'vlan': forms.NumberInput(attrs={'inputmode': 'numeric', 'min': 1, 'max': 4094}),
            'senal_dbm': forms.NumberInput(attrs={'step': '0.01', 'inputmode': 'decimal', 'placeholder': '-21.50'}),
            'dia_vencimiento': forms.NumberInput(attrs={'inputmode': 'numeric', 'min': 1, 'max': 28}),
            'dias_gracia': forms.NumberInput(attrs={'inputmode': 'numeric', 'min': 0, 'max': 60}),
            'precio_especial': forms.NumberInput(attrs={'step': '0.01', 'inputmode': 'decimal', 'min': 0}),
            'bonificacion_pct': forms.NumberInput(attrs={'step': '0.01', 'inputmode': 'decimal', 'min': 0, 'max': 100}),
            'observaciones': forms.Textarea(attrs={'rows': 3}),
        }

    def __init__(self, *a, puede_credenciales=True, **kw):
        super().__init__(*a, **kw)
        self.es_edicion = bool(self.instance and self.instance.pk)
        self.fields['cliente'].error_messages['required'] = 'Elegí el cliente titular.'
        planes = Plan.objects.filter(activo=True)
        if self.es_edicion:
            planes = Plan.objects.filter(pk=self.instance.plan_id) | planes
            # Plan y estado se cambian con sus acciones propias (dejan historial).
            for nombre in ('plan', 'estado'):
                self.fields[nombre].disabled = True
                self.fields[nombre].required = False
        self.fields['plan'].queryset = planes.distinct()
        self.fields['nodo'].queryset = Nodo.objects.filter(activo=True) | (
            Nodo.objects.filter(pk=self.instance.nodo_id) if self.es_edicion and self.instance.nodo_id
            else Nodo.objects.none())
        self.fields['nodo'].queryset = self.fields['nodo'].queryset.distinct()
        if not puede_credenciales:
            # Quien no puede ver claves tampoco las recibe en el HTML ni las pisa.
            self.fields.pop('clave_pppoe')
        self.aplicar_estilo()

    def secciones(self):
        """[(id, título, [BoundField, ...]), ...] para dibujar el formulario por bloques."""
        out = []
        for sid, titulo, nombres in self.SECCIONES:
            campos = [self[n] for n in nombres if n in self.fields and n != 'cliente']
            out.append((sid, titulo, campos))
        return out

    def clean_usuario_pppoe(self):
        return (self.cleaned_data.get('usuario_pppoe') or '').strip()

    def clean_usuario_portal(self):
        return (self.cleaned_data.get('usuario_portal') or '').strip()

    def _repetido(self, campo, valor):
        qs = Abonado.objects.filter(**{campo: valor})
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        return qs.values_list('numero', flat=True).first()

    def validate_constraints(self, exclude=None):
        # Las restricciones únicas condicionales se validan en clean() con un
        # mensaje por campo; acá se omiten para no duplicar el error general.
        pass

    def clean(self):
        data = super().clean()
        for campo, etiqueta in (('usuario_pppoe', 'usuario PPPoE'), ('usuario_portal', 'usuario del portal'), ('ip', 'IP')):
            valor = data.get(campo)
            if valor:
                otro = self._repetido(campo, valor)
                if otro:
                    self.add_error(campo, f'Ese {etiqueta} ya lo usa el abonado {otro}.')
        if data.get('tipo_ip') in ('fija', 'publica') and not data.get('ip'):
            self.add_error('ip', 'Con IP fija o pública, cargá la dirección IP.')
        if data.get('tipo_acceso') in ('pppoe', 'hotspot') and data.get('clave_pppoe') and not data.get('usuario_pppoe'):
            self.add_error('usuario_pppoe', 'Cargá el usuario para esa clave.')
        alta, inicio = data.get('fecha_alta'), data.get('fecha_inicio_servicio')
        if alta and inicio and inicio < alta:
            self.add_error('fecha_inicio_servicio', 'No puede ser anterior a la fecha de alta.')
        if not self.es_edicion and data.get('estado') == Abonado.ESTADO_BAJA:
            self.add_error('estado', 'Un abonado nuevo no puede empezar dado de baja.')
        return data


# ── Inventario ───────────────────────────────────────────────────

class EquipoForm(EstiloMixin, forms.ModelForm):
    class Meta:
        model = Equipo
        fields = ['tipo', 'marca', 'modelo', 'numero_serie', 'mac', 'estado', 'costo', 'notas']
        widgets = {
            'mac': forms.TextInput(attrs={'placeholder': 'AA:BB:CC:DD:EE:FF'}),
            'costo': forms.NumberInput(attrs={'step': '0.01', 'inputmode': 'decimal', 'min': 0}),
        }

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        # "En comodato" se asigna con la acción "Entregar a un abonado".
        self.fields['estado'].choices = [c for c in Equipo.ESTADOS if c[0] != Equipo.ESTADO_COMODATO] \
            if not (self.instance.pk and self.instance.estado == Equipo.ESTADO_COMODATO) else Equipo.ESTADOS
        self.aplicar_estilo()

    def clean_numero_serie(self):
        return (self.cleaned_data.get('numero_serie') or '').strip().upper()

    def clean(self):
        data = super().clean()
        if self.instance.pk and self.instance.abonado_id and data.get('estado') != Equipo.ESTADO_COMODATO:
            self.add_error('estado', 'El equipo está entregado a un abonado: primero registrá la devolución.')
        return data


# ── Soporte ──────────────────────────────────────────────────────

class TicketForm(EstiloMixin, forms.ModelForm):
    tecnico = TecnicoChoiceField(queryset=Usuario.objects.none(), required=False, label='Técnico asignado')

    class Meta:
        model = Ticket
        fields = ['abonado', 'categoria', 'prioridad', 'asunto', 'descripcion', 'tecnico']
        widgets = {'abonado': forms.HiddenInput()}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields['tecnico'].queryset = tecnicos_qs()
        self.fields['abonado'].error_messages['required'] = 'Elegí el abonado.'
        self.aplicar_estilo()


class OrdenTrabajoForm(EstiloMixin, forms.ModelForm):
    tecnico = TecnicoChoiceField(queryset=Usuario.objects.none(), required=False, label='Técnico')
    fecha_programada = forms.DateTimeField(
        required=False, label='Fecha y hora programada', input_formats=[FORMATO_FECHA_HORA, '%Y-%m-%d %H:%M'],
        widget=forms.DateTimeInput(format=FORMATO_FECHA_HORA, attrs={'type': 'datetime-local'}))

    class Meta:
        model = OrdenTrabajo
        fields = ['abonado', 'tipo', 'tecnico', 'fecha_programada', 'descripcion']
        widgets = {'abonado': forms.HiddenInput()}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields['tecnico'].queryset = tecnicos_qs()
        self.fields['abonado'].error_messages['required'] = 'Elegí el abonado.'
        self.aplicar_estilo()


# ── Facturación ──────────────────────────────────────────────────

class CargoForm(EstiloMixin, forms.ModelForm):
    class Meta:
        model = Cargo
        fields = ['tipo', 'concepto', 'monto', 'fecha_vencimiento']
        widgets = {
            'monto': forms.NumberInput(attrs={'step': '0.01', 'inputmode': 'decimal', 'min': '0.01'}),
            'fecha_vencimiento': _fecha(),
        }

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        # El abono mensual lo genera el proceso de facturación del período.
        self.fields['tipo'].choices = [c for c in Cargo.TIPOS if c[0] != 'abono']
        self.aplicar_estilo()


# ── Alta rápida de cliente (ventana flotante dentro del área) ────

CONDICIONES_IVA = ['Consumidor final', 'Responsable inscripto', 'Monotributista', 'Exento', 'No alcanzado']


def solo_digitos(valor):
    return re.sub(r'\D', '', valor or '')


class ClienteRapidoForm(EstiloMixin, FormularioClienteBase):
    """
    Los datos mínimos para dar de alta un cliente sin salir del área. Se guarda
    en el mismo modelo Cliente de core (sirve para todas las áreas) y usa sus
    mismas reglas; la ficha completa se sigue editando en Clientes.
    """
    telefono = forms.CharField(label='Teléfono móvil', max_length=30, required=False,
                               widget=forms.TextInput(attrs={'inputmode': 'tel', 'autocomplete': 'tel',
                                                             'placeholder': 'Ej: 11 5555-1234'}))
    whatsapp = forms.BooleanField(label='Tiene WhatsApp', required=False, initial=True)

    class Meta(FormularioClienteBase.Meta):
        fields = ['tipo', 'nombre', 'apellido', 'dni', 'cuil',
                  'razon_social', 'nombre_comercial', 'cuit', 'cond_iva',
                  'email_principal',
                  'calle', 'numero', 'piso_depto', 'barrio', 'localidad', 'partido', 'provincia', 'codigo_postal']
        widgets = {
            'tipo': forms.RadioSelect,
            'dni': forms.TextInput(attrs={'inputmode': 'numeric', 'autocomplete': 'off'}),
            'cuil': forms.TextInput(attrs={'inputmode': 'numeric', 'autocomplete': 'off', 'placeholder': '20-12345678-9'}),
            'cuit': forms.TextInput(attrs={'inputmode': 'numeric', 'autocomplete': 'off', 'placeholder': '30-12345678-9'}),
            'cond_iva': forms.TextInput(attrs={'list': 'netCondIva'}),
            'email_principal': forms.EmailInput(attrs={'autocomplete': 'email'}),
            'numero': forms.TextInput(attrs={'inputmode': 'numeric'}),
        }
        labels = {'email_principal': 'Email', 'numero': 'Altura', 'piso_depto': 'Piso / Depto'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['tipo'].choices = Cliente.TIPO_CHOICES   # sin la opción vacía del radio
        self.aplicar_estilo()
        self.fields['tipo'].widget.attrs['class'] = 'tipo-cliente'
        self.duplicado = None

    def clean(self):
        cleaned = super().clean()
        # Mismo documento ya cargado (en cualquier área) → no se duplica el cliente.
        filtros = Q()
        for campo in ('dni', 'cuil', 'cuit'):
            valor = (cleaned.get(campo) or '').strip()
            if len(solo_digitos(valor)) >= 6:
                filtros |= Q(**{campo: valor})
        if filtros:
            self.duplicado = Cliente.objects.filter(filtros).first()
            if self.duplicado:
                campo = next(c for c in ('dni', 'cuil', 'cuit')
                             if cleaned.get(c) and cleaned.get(c).strip() == getattr(self.duplicado, c))
                self.add_error(campo, f'Ya existe un cliente con este {campo.upper()}: '
                                      f'{self.duplicado.get_nombre_display()} ({self.duplicado.codigo}).')
        return cleaned
