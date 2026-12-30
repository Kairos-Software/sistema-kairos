"""
Área INTERNET — gestión de un proveedor de internet (ISP).

Los datos personales y fiscales del titular viven en core.Cliente (la misma
ficha que usan las demás áreas). Acá se guarda lo propio del servicio:

  Plan ............ catálogo de planes (velocidades, precio, tecnología)
  Nodo ............ torres, nodos de fibra, POPs (dónde se conecta el abonado)
  Abonado ......... la conexión contratada: domicilio de instalación,
                    credenciales PPPoE/hotspot, datos técnicos, facturación
  CambioPlan ...... historial de cambios de plan (con precio anterior/nuevo)
  EventoAbonado ... bitácora: altas, suspensiones, bajas, pagos, notas
  Equipo .......... inventario (ONU, routers, antenas) y comodatos
  Ticket/NotaTicket asistencia técnica con prioridad, SLA y notas
  OrdenTrabajo .... instalaciones, visitas técnicas, retiros, mudanzas
  Cargo / Pago .... estado de cuenta: abonos mensuales y pagos (FIFO)
"""
from datetime import date, timedelta
from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

from core.models import Cliente, Usuario

CERO = Decimal('0.00')

validar_mac = RegexValidator(
    r'^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$',
    'La MAC tiene que tener el formato AA:BB:CC:DD:EE:FF.',
)


# N.º de cliente de Internet: CRKI-000123 (el cliente lo usa para consultar su cuenta).
PREFIJO_ABONADO = 'CRKI'


def _numerar(instancia, prefijo):
    """Número legible a partir del id (sin carreras: el id ya es único)."""
    if not instancia.numero and instancia.pk:
        instancia.numero = f'{prefijo}-{instancia.pk:06d}'
        type(instancia).objects.filter(pk=instancia.pk).update(numero=instancia.numero)


# ══════════════════════════════════════════════════════════════════
#  PLANES
# ══════════════════════════════════════════════════════════════════

class Plan(models.Model):
    TECNOLOGIAS = [
        ('fibra',       'Fibra óptica (FTTH)'),
        ('inalambrico', 'Inalámbrico'),
        ('cable',       'Cable / HFC'),
        ('satelital',   'Satelital'),
        ('dedicado',    'Enlace dedicado'),
    ]

    nombre            = models.CharField(max_length=100, unique=True)
    tecnologia        = models.CharField('Tecnología', max_length=15, choices=TECNOLOGIAS, default='fibra')
    bajada_mbps       = models.PositiveIntegerField('Bajada (Mbps)', validators=[MinValueValidator(1), MaxValueValidator(100000)])
    subida_mbps       = models.PositiveIntegerField('Subida (Mbps)', validators=[MinValueValidator(1), MaxValueValidator(100000)])
    precio_mensual    = models.DecimalField('Precio mensual', max_digits=12, decimal_places=2,
                                            validators=[MinValueValidator(CERO)])
    costo_instalacion = models.DecimalField('Costo de instalación', max_digits=12, decimal_places=2,
                                            default=CERO, validators=[MinValueValidator(CERO)])
    perfil_router     = models.CharField('Perfil en el router', max_length=60, blank=True,
                                         help_text='Nombre del perfil PPPoE / cola en el MikroTik u OLT.')
    descripcion       = models.TextField('Descripción', blank=True)
    activo            = models.BooleanField(default=True,
                                            help_text='Los planes inactivos no se ofrecen a abonados nuevos.')
    fecha_creacion    = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-activo', 'tecnologia', 'bajada_mbps']
        verbose_name = 'Plan'
        verbose_name_plural = 'Planes'

    def __str__(self):
        return f'{self.nombre} ({self.velocidad_display})'

    @property
    def velocidad_display(self):
        return f'{self.bajada_mbps}/{self.subida_mbps} Mbps'


# ══════════════════════════════════════════════════════════════════
#  NODOS / TORRES
# ══════════════════════════════════════════════════════════════════

class Nodo(models.Model):
    TIPOS = [
        ('nodo_fibra', 'Nodo de fibra / OLT'),
        ('torre',      'Torre / sitio inalámbrico'),
        ('pop',        'POP / datacenter'),
        ('gabinete',   'Gabinete / caja de distribución'),
    ]

    nombre      = models.CharField(max_length=100, unique=True)
    tipo        = models.CharField(max_length=15, choices=TIPOS, default='nodo_fibra')
    direccion   = models.CharField('Dirección', max_length=200, blank=True)
    latitud     = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True,
                                      validators=[MinValueValidator(-90), MaxValueValidator(90)])
    longitud    = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True,
                                      validators=[MinValueValidator(-180), MaxValueValidator(180)])
    ip_gestion  = models.GenericIPAddressField('IP de gestión', null=True, blank=True)
    equipo      = models.CharField('Equipo principal', max_length=100, blank=True,
                                   help_text='Ej: OLT Huawei MA5608T, AP Ubiquiti Rocket 5AC')
    capacidad   = models.PositiveIntegerField('Capacidad (abonados)', null=True, blank=True)
    descripcion = models.TextField('Descripción', blank=True)
    activo      = models.BooleanField(default=True)

    class Meta:
        ordering = ['nombre']
        verbose_name = 'Nodo'
        verbose_name_plural = 'Nodos'

    def __str__(self):
        return self.nombre


# ══════════════════════════════════════════════════════════════════
#  ABONADO (la conexión contratada)
# ══════════════════════════════════════════════════════════════════

class Abonado(models.Model):
    ESTADO_PENDIENTE  = 'pendiente'
    ESTADO_ACTIVO     = 'activo'
    ESTADO_SUSPENDIDO = 'suspendido'
    ESTADO_BAJA       = 'baja'
    ESTADOS = [
        (ESTADO_PENDIENTE,  'Pendiente de instalación'),
        (ESTADO_ACTIVO,     'Activo'),
        (ESTADO_SUSPENDIDO, 'Suspendido'),
        (ESTADO_BAJA,       'Baja'),
    ]
    # Estados que generan abono mensual.
    ESTADOS_FACTURABLES = (ESTADO_ACTIVO, ESTADO_SUSPENDIDO)

    TIPOS_ACCESO = [
        ('pppoe',   'PPPoE'),
        ('hotspot', 'Hotspot'),
        ('dhcp',    'DHCP (por MAC)'),
        ('ip_fija', 'IP fija'),
    ]
    TIPOS_IP = [
        ('dinamica', 'Dinámica'),
        ('fija',     'Fija privada'),
        ('publica',  'Pública'),
        ('cgnat',    'CGNAT'),
    ]

    # ── Titular y plan ───────────────────────────────────────────
    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, related_name='abonados_internet')
    numero  = models.CharField('N.º de abonado', max_length=20, unique=True, blank=True, null=True)
    plan    = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name='abonados')
    estado  = models.CharField(max_length=15, choices=ESTADOS, default=ESTADO_PENDIENTE)
    suspendido_por_mora = models.BooleanField(default=False, editable=False)

    # ── Fechas ───────────────────────────────────────────────────
    fecha_alta            = models.DateField('Fecha de alta (contrato)', default=date.today)
    fecha_instalacion     = models.DateField('Fecha de instalación', null=True, blank=True)
    fecha_inicio_servicio = models.DateField('Inicio del servicio', null=True, blank=True,
                                             help_text='Desde esta fecha se factura el abono.')
    fecha_baja            = models.DateField('Fecha de baja', null=True, blank=True)
    motivo_baja           = models.CharField('Motivo de la baja', max_length=200, blank=True)

    # ── Domicilio de instalación ─────────────────────────────────
    calle         = models.CharField(max_length=200)
    altura        = models.CharField('Número', max_length=20, blank=True)
    piso_depto    = models.CharField('Piso / Depto', max_length=50, blank=True)
    barrio        = models.CharField(max_length=100, blank=True)
    localidad     = models.CharField(max_length=100)
    partido       = models.CharField('Partido', max_length=100, blank=True)
    provincia     = models.CharField(max_length=100, blank=True, default='Buenos Aires')
    codigo_postal = models.CharField('Código postal', max_length=20, blank=True)
    referencia    = models.CharField('Referencias', max_length=200, blank=True,
                                     help_text='Entre calles, color de la casa, portón…')
    latitud       = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True,
                                        validators=[MinValueValidator(-90), MaxValueValidator(90)])
    longitud      = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True,
                                        validators=[MinValueValidator(-180), MaxValueValidator(180)])

    # ── Contacto del servicio ────────────────────────────────────
    telefono_contacto = models.CharField('Teléfono de contacto', max_length=30, blank=True)
    email_contacto    = models.EmailField('Email de contacto', blank=True)

    # ── Usuario de servicio ──────────────────────────────────────
    tipo_acceso       = models.CharField('Tipo de acceso', max_length=10, choices=TIPOS_ACCESO, default='pppoe')
    usuario_pppoe     = models.CharField('Usuario PPPoE / hotspot', max_length=64, blank=True)
    clave_pppoe       = models.CharField('Clave PPPoE / hotspot', max_length=64, blank=True)
    usuario_portal    = models.CharField('Usuario del portal', max_length=64, blank=True,
                                         help_text='Usuario de autogestión del cliente.')
    portal_habilitado = models.BooleanField('Portal habilitado', default=True)

    # ── Datos técnicos ───────────────────────────────────────────
    nodo       = models.ForeignKey(Nodo, on_delete=models.SET_NULL, null=True, blank=True, related_name='abonados')
    tipo_ip    = models.CharField('Tipo de IP', max_length=10, choices=TIPOS_IP, default='dinamica')
    ip         = models.GenericIPAddressField('Dirección IP', null=True, blank=True)
    mac        = models.CharField('MAC', max_length=17, blank=True, validators=[validar_mac])
    olt        = models.CharField('OLT', max_length=60, blank=True)
    puerto_pon = models.CharField('Puerto PON', max_length=30, blank=True, help_text='Ej: 0/1/3')
    onu_id     = models.CharField('ID de ONU', max_length=30, blank=True)
    vlan       = models.PositiveSmallIntegerField('VLAN', null=True, blank=True,
                                                  validators=[MinValueValidator(1), MaxValueValidator(4094)])
    sector_ap  = models.CharField('AP / sector', max_length=60, blank=True,
                                  help_text='Para enlaces inalámbricos.')
    senal_dbm  = models.DecimalField('Señal / potencia Rx (dBm)', max_digits=5, decimal_places=2,
                                     null=True, blank=True,
                                     validators=[MinValueValidator(Decimal('-100')), MaxValueValidator(Decimal('20'))])

    # ── Facturación ──────────────────────────────────────────────
    dia_vencimiento       = models.PositiveSmallIntegerField('Día de vencimiento', default=10,
                                                             validators=[MinValueValidator(1), MaxValueValidator(28)])
    dias_gracia           = models.PositiveSmallIntegerField('Días de gracia', default=5,
                                                             validators=[MaxValueValidator(60)])
    suspension_automatica = models.BooleanField('Suspender automáticamente por mora', default=True)
    precio_especial       = models.DecimalField('Precio especial', max_digits=12, decimal_places=2,
                                                null=True, blank=True, validators=[MinValueValidator(CERO)],
                                                help_text='Si se completa, reemplaza el precio del plan.')
    bonificacion_pct      = models.DecimalField('Bonificación (%)', max_digits=5, decimal_places=2, default=CERO,
                                                validators=[MinValueValidator(CERO), MaxValueValidator(Decimal('100'))])

    observaciones      = models.TextField('Observaciones internas', blank=True)
    creado_por         = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True,
                                           related_name='abonados_internet_creados')
    fecha_creacion     = models.DateTimeField(auto_now_add=True)
    fecha_modificacion = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-fecha_alta', '-id']
        verbose_name = 'Abonado'
        verbose_name_plural = 'Abonados'
        constraints = [
            models.UniqueConstraint(fields=['usuario_pppoe'], condition=~Q(usuario_pppoe=''),
                                    name='internet_usuario_pppoe_unico'),
            models.UniqueConstraint(fields=['usuario_portal'], condition=~Q(usuario_portal=''),
                                    name='internet_usuario_portal_unico'),
            models.UniqueConstraint(fields=['ip'], condition=Q(ip__isnull=False),
                                    name='internet_ip_unica'),
        ]
        indexes = [models.Index(fields=['estado'])]

    def __str__(self):
        return f'{self.numero or "Abonado nuevo"} — {self.cliente}'

    def save(self, *args, **kwargs):
        if self.mac:
            self.mac = self.mac.upper().replace('-', ':')
        super().save(*args, **kwargs)
        _numerar(self, PREFIJO_ABONADO)

    # ── Helpers ──────────────────────────────────────────────────
    @property
    def precio_mensual(self) -> Decimal:
        if self.precio_especial is not None:
            return self.precio_especial
        precio = self.plan.precio_mensual * (Decimal('100') - self.bonificacion_pct) / Decimal('100')
        return precio.quantize(Decimal('0.01'))

    def domicilio(self):
        partes = [f'{self.calle} {self.altura}'.strip(), self.piso_depto, self.barrio, self.localidad]
        return ', '.join(p for p in partes if p)

    def tiene_coordenadas(self):
        return self.latitud is not None and self.longitud is not None

    def nivel_senal(self):
        """'buena' / 'regular' / 'mala' según la potencia (fibra) o la señal (inalámbrico)."""
        if self.senal_dbm is None:
            return ''
        v = self.senal_dbm
        if self.plan.tecnologia == 'fibra':      # potencia óptica Rx de la ONU
            return 'buena' if v >= -25 else 'regular' if v >= -28 else 'mala'
        return 'buena' if v >= -65 else 'regular' if v >= -75 else 'mala'


class CambioPlan(models.Model):
    abonado         = models.ForeignKey(Abonado, on_delete=models.CASCADE, related_name='cambios_plan')
    plan_anterior   = models.ForeignKey(Plan, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    plan_nuevo      = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name='+')
    precio_anterior = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    precio_nuevo    = models.DecimalField(max_digits=12, decimal_places=2)
    fecha           = models.DateField(default=date.today)
    motivo          = models.CharField(max_length=200, blank=True)
    usuario         = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    fecha_registro  = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-id']
        verbose_name = 'Cambio de plan'
        verbose_name_plural = 'Cambios de plan'


class EventoAbonado(models.Model):
    TIPOS = [
        ('alta',         'Alta'),
        ('edicion',      'Edición'),
        ('cambio_plan',  'Cambio de plan'),
        ('instalacion',  'Instalación'),
        ('suspension',   'Suspensión'),
        ('reactivacion', 'Reactivación'),
        ('baja',         'Baja'),
        ('pago',         'Pago'),
        ('equipo',       'Equipo'),
        ('nota',         'Nota'),
    ]
    abonado     = models.ForeignKey(Abonado, on_delete=models.CASCADE, related_name='eventos')
    tipo        = models.CharField(max_length=15, choices=TIPOS)
    descripcion = models.CharField(max_length=300)
    usuario     = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    fecha       = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-fecha', '-id']


# ══════════════════════════════════════════════════════════════════
#  INVENTARIO DE EQUIPOS
# ══════════════════════════════════════════════════════════════════

class Equipo(models.Model):
    TIPOS = [
        ('onu',    'ONU / ONT'),
        ('router', 'Router WiFi'),
        ('antena', 'Antena / CPE'),
        ('mesh',   'Nodo mesh'),
        ('switch', 'Switch'),
        ('fuente', 'Fuente / PoE'),
        ('otro',   'Otro'),
    ]
    ESTADO_STOCK      = 'stock'
    ESTADO_COMODATO   = 'comodato'
    ESTADO_REPARACION = 'reparacion'
    ESTADO_BAJA       = 'baja'
    ESTADOS = [
        (ESTADO_STOCK,      'En depósito'),
        (ESTADO_COMODATO,   'En comodato'),
        (ESTADO_REPARACION, 'En reparación'),
        (ESTADO_BAJA,       'Dado de baja'),
    ]

    tipo             = models.CharField(max_length=10, choices=TIPOS, default='onu')
    marca            = models.CharField(max_length=60)
    modelo           = models.CharField(max_length=80)
    numero_serie     = models.CharField('N.º de serie', max_length=80, unique=True)
    mac              = models.CharField('MAC', max_length=17, blank=True, validators=[validar_mac])
    estado           = models.CharField(max_length=12, choices=ESTADOS, default=ESTADO_STOCK)
    abonado          = models.ForeignKey(Abonado, on_delete=models.SET_NULL, null=True, blank=True,
                                         related_name='equipos')
    fecha_asignacion = models.DateField('Fecha de entrega', null=True, blank=True)
    costo            = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True,
                                           validators=[MinValueValidator(CERO)])
    notas            = models.TextField(blank=True)
    fecha_creacion   = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['tipo', 'marca', 'modelo', 'numero_serie']
        verbose_name = 'Equipo'
        verbose_name_plural = 'Equipos'

    def __str__(self):
        return f'{self.get_tipo_display()} {self.marca} {self.modelo} · S/N {self.numero_serie}'

    def save(self, *args, **kwargs):
        if self.mac:
            self.mac = self.mac.upper().replace('-', ':')
        super().save(*args, **kwargs)


# ══════════════════════════════════════════════════════════════════
#  ASISTENCIA TÉCNICA
# ══════════════════════════════════════════════════════════════════

class Ticket(models.Model):
    CATEGORIAS = [
        ('sin_servicio',  'Sin servicio'),
        ('lentitud',      'Lentitud'),
        ('intermitencia', 'Cortes / intermitencia'),
        ('wifi',          'WiFi / cobertura'),
        ('configuracion', 'Configuración'),
        ('equipo',        'Falla de equipo'),
        ('facturacion',   'Facturación'),
        ('otro',          'Otro'),
    ]
    PRIORIDADES = [
        ('baja',    'Baja'),
        ('media',   'Media'),
        ('alta',    'Alta'),
        ('critica', 'Crítica'),
    ]
    # Horas para resolver según la prioridad.
    SLA_HORAS = {'baja': 72, 'media': 48, 'alta': 24, 'critica': 4}

    ESTADOS = [
        ('abierto',   'Abierto'),
        ('en_curso',  'En curso'),
        ('esperando', 'Esperando al cliente'),
        ('resuelto',  'Resuelto'),
        ('cerrado',   'Cerrado'),
    ]
    ESTADOS_ABIERTOS = ('abierto', 'en_curso', 'esperando')

    numero         = models.CharField(max_length=20, unique=True, blank=True, null=True)
    abonado        = models.ForeignKey(Abonado, on_delete=models.CASCADE, related_name='tickets')
    categoria      = models.CharField('Categoría', max_length=15, choices=CATEGORIAS, default='sin_servicio')
    asunto         = models.CharField(max_length=150)
    descripcion    = models.TextField('Descripción', blank=True)
    prioridad      = models.CharField(max_length=10, choices=PRIORIDADES, default='media')
    estado         = models.CharField(max_length=10, choices=ESTADOS, default='abierto')
    tecnico        = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True,
                                       related_name='tickets_internet_asignados', verbose_name='Técnico asignado')
    solucion       = models.TextField('Solución', blank=True)
    creado_por     = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True,
                                       related_name='tickets_internet_creados')
    fecha_apertura = models.DateTimeField(default=timezone.now)
    fecha_cierre   = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-fecha_apertura', '-id']
        verbose_name = 'Ticket'
        verbose_name_plural = 'Tickets'
        indexes = [models.Index(fields=['estado', 'prioridad'])]

    def __str__(self):
        return f'{self.numero} · {self.asunto}'

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        _numerar(self, 'TK')

    @property
    def abierto(self):
        return self.estado in self.ESTADOS_ABIERTOS

    @property
    def vence_sla(self):
        return self.fecha_apertura + timedelta(hours=self.SLA_HORAS.get(self.prioridad, 48))

    @property
    def sla_vencido(self):
        return self.abierto and timezone.now() > self.vence_sla


class NotaTicket(models.Model):
    ticket  = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name='notas')
    autor   = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    texto   = models.TextField()
    sistema = models.BooleanField(default=False, help_text='Nota generada automáticamente (cambio de estado, etc).')
    fecha   = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['fecha', 'id']


class OrdenTrabajo(models.Model):
    TIPOS = [
        ('instalacion', 'Instalación'),
        ('visita',      'Visita técnica'),
        ('mudanza',     'Mudanza'),
        ('cambio',      'Cambio de equipo'),
        ('retiro',      'Retiro de equipos'),
    ]
    ESTADOS = [
        ('pendiente',  'Pendiente'),
        ('en_curso',   'En curso'),
        ('completada', 'Completada'),
        ('cancelada',  'Cancelada'),
    ]
    ESTADOS_ABIERTOS = ('pendiente', 'en_curso')

    numero           = models.CharField(max_length=20, unique=True, blank=True, null=True)
    tipo             = models.CharField(max_length=12, choices=TIPOS, default='instalacion')
    abonado          = models.ForeignKey(Abonado, on_delete=models.CASCADE, related_name='ordenes')
    ticket           = models.ForeignKey(Ticket, on_delete=models.SET_NULL, null=True, blank=True,
                                         related_name='ordenes')
    tecnico          = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True,
                                         related_name='ordenes_internet', verbose_name='Técnico')
    estado           = models.CharField(max_length=12, choices=ESTADOS, default='pendiente')
    fecha_programada = models.DateTimeField('Fecha programada', null=True, blank=True)
    descripcion      = models.TextField('Tareas a realizar', blank=True)
    informe          = models.TextField('Informe del técnico', blank=True)
    fecha_completada = models.DateTimeField(null=True, blank=True)
    creado_por       = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    fecha_creacion   = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = [models.F('fecha_programada').asc(nulls_last=True), '-id']
        verbose_name = 'Orden de trabajo'
        verbose_name_plural = 'Órdenes de trabajo'

    def __str__(self):
        return f'{self.numero} · {self.get_tipo_display()}'

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        _numerar(self, 'OT')


# ══════════════════════════════════════════════════════════════════
#  ESTADO DE CUENTA
# ══════════════════════════════════════════════════════════════════

class Cargo(models.Model):
    TIPOS = [
        ('abono',       'Abono mensual'),
        ('instalacion', 'Instalación'),
        ('equipo',      'Equipo'),
        ('recargo',     'Recargo por mora'),
        ('reconexion',  'Reconexión'),
        ('otro',        'Otro'),
    ]

    abonado           = models.ForeignKey(Abonado, on_delete=models.CASCADE, related_name='cargos')
    tipo              = models.CharField(max_length=12, choices=TIPOS, default='abono')
    concepto          = models.CharField(max_length=200)
    periodo           = models.DateField(null=True, blank=True, help_text='Primer día del mes facturado.')
    monto             = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    pagado            = models.DecimalField(max_digits=12, decimal_places=2, default=CERO, editable=False)
    fecha_emision     = models.DateField(default=date.today)
    fecha_vencimiento = models.DateField()
    anulado           = models.BooleanField(default=False)
    creado_por        = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    fecha_creacion    = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha_vencimiento', '-id']
        constraints = [
            models.UniqueConstraint(fields=['abonado', 'periodo'],
                                    condition=Q(tipo='abono', anulado=False),
                                    name='internet_un_abono_por_periodo'),
        ]

    def __str__(self):
        return f'{self.concepto} — ${self.monto}'

    @property
    def pendiente(self) -> Decimal:
        return CERO if self.anulado else max(self.monto - self.pagado, CERO)

    @property
    def estado(self):
        if self.anulado:
            return 'anulado'
        if self.pagado >= self.monto:
            return 'pagado'
        if self.fecha_vencimiento < timezone.localdate():
            return 'vencido'
        return 'parcial' if self.pagado > 0 else 'pendiente'

    @property
    def estado_display(self):
        return {'anulado': 'Anulado', 'pagado': 'Pagado', 'vencido': 'Vencido',
                'parcial': 'Pago parcial', 'pendiente': 'Pendiente'}[self.estado]


class Pago(models.Model):
    MEDIOS = [
        ('efectivo',      'Efectivo'),
        ('transferencia', 'Transferencia'),
        ('debito',        'Tarjeta de débito'),
        ('credito',       'Tarjeta de crédito'),
        ('mercadopago',   'Mercado Pago'),
        ('cobranzas',     'Caja de Cobranzas'),
        ('otro',          'Otro'),
    ]

    abonado        = models.ForeignKey(Abonado, on_delete=models.CASCADE, related_name='pagos')
    fecha          = models.DateField(default=date.today)
    monto          = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    medio          = models.CharField(max_length=15, choices=MEDIOS, default='efectivo')
    referencia     = models.CharField('Referencia / comprobante', max_length=100, blank=True)
    registrado_por = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-id']

    def __str__(self):
        return f'Pago ${self.monto} — {self.fecha:%d/%m/%Y}'
