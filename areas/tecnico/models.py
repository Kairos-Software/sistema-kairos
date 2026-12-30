"""
Servicio técnico: reparación y mantenimiento de celulares, computadoras,
impresoras y otros equipos de los clientes.

Usa el mismo Cliente que el resto de las áreas. Dentro del área, cada cliente
es una "familia" con un código propio (FAMILIALOPEZ, FAMILIALOPEZ2, …) que se
usa para identificarlo junto con el DNI del titular o el N.º de cliente.

    FichaTecnica ........ el cliente dentro del área (código de familia)
    Equipo .............. cada equipo del cliente (con datos de KairosRemote)
    OrdenServicio ....... ingreso al taller: falla, diagnóstico, presupuesto,
                          reparación, entrega y garantía
    ItemOrden ........... mano de obra, repuestos e insumos de la orden
    EventoOrden ......... historial (cambios de estado, notas, pagos)
    Articulo ............ repuestos e insumos con stock
    MovimientoStock ..... entradas, salidas y ajustes de stock
    MovimientoCuenta .... cuenta corriente del cliente (cargos y pagos)
    PlanMantenimiento ... mantenimiento preventivo periódico de un equipo
"""
import re
import unicodedata
from datetime import timedelta
from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import IntegrityError, models, transaction
from django.db.models import Q, Sum
from django.utils import timezone

from core.models import Cliente, Usuario

CERO = Decimal('0.00')


def _numerar(instancia, prefijo):
    """Número legible a partir del id (sin carreras: el id ya es único)."""
    if not instancia.numero and instancia.pk:
        instancia.numero = f'{prefijo}-{instancia.pk:06d}'
        type(instancia).objects.filter(pk=instancia.pk).update(numero=instancia.numero)


# ══════════════════════════════════════════════════════════════════
#  FAMILIA (el cliente dentro de Servicio técnico)
# ══════════════════════════════════════════════════════════════════

def base_familia(cliente):
    """FAMILIA + apellido en mayúsculas, sin espacios, acentos ni signos."""
    origen = cliente.apellido or cliente.razon_social or cliente.nombre_comercial or cliente.nombre or ''
    texto = unicodedata.normalize('NFKD', origen)
    texto = ''.join(c for c in texto if not unicodedata.combining(c)).upper()
    texto = re.sub(r'[^A-Z]', '', texto)
    return 'FAMILIA' + (texto or 'SINAPELLIDO')


def siguiente_familia(base, excluir_pk=None):
    """FAMILIALOPEZ si está libre; si no, FAMILIALOPEZ2, FAMILIALOPEZ3, …"""
    usados = set(FichaTecnica.objects.filter(familia__regex=rf'^{base}[0-9]*$')
                 .exclude(pk=excluir_pk).values_list('familia', flat=True))
    if base not in usados:
        return base
    n = 2
    while f'{base}{n}' in usados:
        n += 1
    return f'{base}{n}'


class FichaTecnica(models.Model):
    cliente = models.OneToOneField(Cliente, on_delete=models.PROTECT, related_name='ficha_tecnica')
    familia = models.CharField('Familia', max_length=60, unique=True, editable=False,
                               help_text='Generada automáticamente: FAMILIALOPEZ, FAMILIALOPEZ2…')
    observaciones = models.TextField('Observaciones internas', blank=True)
    creado_por = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    fecha_alta = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['familia']
        verbose_name = 'Ficha de servicio técnico'
        verbose_name_plural = 'Fichas de servicio técnico'

    def __str__(self):
        return f'{self.familia} — {self.cliente.get_nombre_display()}'

    def save(self, *args, **kwargs):
        if self.familia:
            return super().save(*args, **kwargs)
        base = base_familia(self.cliente)
        for _ in range(5):        # dos altas a la vez con el mismo apellido: reintenta
            self.familia = siguiente_familia(base, self.pk)
            try:
                with transaction.atomic():
                    return super().save(*args, **kwargs)
            except IntegrityError:
                if FichaTecnica.objects.filter(cliente=self.cliente).exclude(pk=self.pk).exists():
                    raise
                self.familia = ''
        raise IntegrityError('No se pudo asignar un código de familia.')


# ══════════════════════════════════════════════════════════════════
#  EQUIPOS DEL CLIENTE
# ══════════════════════════════════════════════════════════════════

class Equipo(models.Model):
    TIPOS = [
        ('celular',      'Celular'),
        ('tablet',       'Tablet'),
        ('notebook',     'Notebook'),
        ('pc',           'PC de escritorio'),
        ('all_in_one',   'All in one'),
        ('impresora',    'Impresora'),
        ('multifuncion', 'Multifunción'),
        ('monitor',      'Monitor'),
        ('consola',      'Consola de juegos'),
        ('smartwatch',   'Reloj inteligente'),
        ('red',          'Router / red'),
        ('tv',           'Smart TV'),
        ('otro',         'Otro'),
    ]
    TIPOS_IMPRESORA = ('impresora', 'multifuncion')
    TIPOS_MOVIL = ('celular', 'tablet', 'smartwatch')
    TECNOLOGIAS_IMPRESION = [
        ('tinta',     'Tinta (cartuchos)'),
        ('continuo',  'Sistema continuo'),
        ('laser',     'Láser (tóner)'),
        ('termica',   'Térmica'),
        ('matriz',    'Matriz de puntos'),
    ]

    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, related_name='equipos_tecnico')
    tipo = models.CharField(max_length=15, choices=TIPOS, default='celular')
    marca = models.CharField(max_length=60)
    modelo = models.CharField(max_length=80, blank=True)
    numero_serie = models.CharField('N.º de serie', max_length=80, blank=True, db_index=True)
    numero_parte = models.CharField('N.º de parte / identificación', max_length=80, blank=True, db_index=True,
                                    help_text='Part number (P/N), código de producto o N.º de identificación.')
    imei = models.CharField('IMEI', max_length=20, blank=True, db_index=True)
    color = models.CharField(max_length=40, blank=True)
    sistema_operativo = models.CharField('Sistema operativo', max_length=60, blank=True)
    especificaciones = models.TextField('Especificaciones', blank=True,
                                        help_text='Procesador, RAM, disco, etc.')
    tecnologia_impresion = models.CharField('Tecnología de impresión', max_length=10,
                                            choices=TECNOLOGIAS_IMPRESION, blank=True)
    cartuchos = models.CharField('Cartuchos / tóner', max_length=150, blank=True,
                                 help_text='Números de cartucho o tóner que usa. Ej: 664 · 85A · T544')
    contador_paginas = models.PositiveIntegerField('Contador de páginas', null=True, blank=True)
    fecha_compra = models.DateField('Fecha de compra', null=True, blank=True)
    garantia_fabrica_hasta = models.DateField('Garantía de fábrica hasta', null=True, blank=True)

    # Acceso remoto para asistencia y mantenimiento. remoto_habilitado se
    # calcula solo: hay acceso si el equipo tiene al menos un ID cargado.
    remoto_habilitado = models.BooleanField('Acceso remoto', default=False, editable=False)
    remoto_id = models.CharField('ID de KairosRemote', max_length=60, blank=True)
    remoto_clave = models.CharField('Contraseña de KairosRemote', max_length=120, blank=True)
    teamviewer_id = models.CharField('ID de TeamViewer', max_length=40, blank=True)
    anydesk_id = models.CharField('ID de AnyDesk', max_length=60, blank=True)
    rustdesk_id = models.CharField('ID de RustDesk', max_length=40, blank=True)
    # Vínculo con el equipo del mismo ID en kairosremote.grupokairosarg.com y
    # la última foto de sus datos (para mostrarla aunque KairosRemote no responda).
    kr_vinculado_en = models.DateTimeField('Vinculado con KairosRemote', null=True, blank=True, editable=False)
    kr_sincronizado = models.DateTimeField('Datos de KairosRemote al', null=True, blank=True, editable=False)
    kr_datos = models.JSONField('Datos de KairosRemote', null=True, blank=True, editable=False)

    notas = models.TextField(blank=True)
    activo = models.BooleanField(default=True)
    creado_por = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    fecha_alta = models.DateTimeField(auto_now_add=True)
    fecha_modificacion = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-activo', 'tipo', 'marca', 'modelo']
        verbose_name = 'Equipo'
        verbose_name_plural = 'Equipos'
        indexes = [models.Index(fields=['remoto_id'])]

    def __str__(self):
        return f'{self.get_tipo_display()} {self.marca} {self.modelo}'.strip()

    def save(self, *args, **kwargs):
        self.remoto_habilitado = bool(self.remoto_id or self.teamviewer_id or self.anydesk_id or self.rustdesk_id)
        if not self.remoto_id.strip():
            self.kr_vinculado_en = None
            self.kr_datos = None
            self.kr_sincronizado = None
        super().save(*args, **kwargs)

    @property
    def accesos_remotos(self):
        """[{clave, nombre, id, abrir}] de los IDs cargados (abrir: enlace que abre la app instalada)."""
        def solo(v):
            return ''.join(c for c in v if c.isalnum() or c in '@._-')
        salida = []
        if self.remoto_id:
            salida.append({'clave': 'kairosremote', 'nombre': 'KairosRemote', 'id': self.remoto_id, 'abrir': ''})
        if self.teamviewer_id:
            salida.append({'clave': 'teamviewer', 'nombre': 'TeamViewer', 'id': self.teamviewer_id,
                           'abrir': f'teamviewer10://control?device={solo(self.teamviewer_id)}'})
        if self.anydesk_id:
            salida.append({'clave': 'anydesk', 'nombre': 'AnyDesk', 'id': self.anydesk_id,
                           'abrir': f'anydesk:{solo(self.anydesk_id)}'})
        if self.rustdesk_id:
            salida.append({'clave': 'rustdesk', 'nombre': 'RustDesk', 'id': self.rustdesk_id,
                           'abrir': f'rustdesk://{solo(self.rustdesk_id)}'})
        return salida

    @property
    def kr(self):
        """La última foto de KairosRemote (si está vinculado)."""
        return self.kr_datos if self.kr_vinculado_en and self.kr_datos else None

    @property
    def kr_en_linea(self):
        from .kairosremote import en_linea
        return en_linea(self.kr)

    @property
    def kr_ultima_senal(self):
        from django.utils.dateparse import parse_datetime
        valor = (self.kr or {}).get('ultima_senal')
        return parse_datetime(valor) if valor else None

    @property
    def es_impresora(self):
        return self.tipo in self.TIPOS_IMPRESORA

    @property
    def identificacion(self):
        """IMEI o N.º de serie, lo que tenga."""
        if self.imei:
            return f'IMEI {self.imei}'
        if self.numero_serie:
            return f'S/N {self.numero_serie}'
        return f'P/N {self.numero_parte}' if self.numero_parte else ''


# ══════════════════════════════════════════════════════════════════
#  REPUESTOS E INSUMOS
# ══════════════════════════════════════════════════════════════════

class Articulo(models.Model):
    TIPO_REPUESTO, TIPO_INSUMO = 'repuesto', 'insumo'
    TIPOS = [(TIPO_REPUESTO, 'Repuesto'), (TIPO_INSUMO, 'Insumo')]

    codigo = models.CharField('Código / SKU', max_length=40, unique=True, null=True, blank=True)
    nombre = models.CharField(max_length=150)
    tipo = models.CharField(max_length=10, choices=TIPOS, default=TIPO_REPUESTO)
    categoria = models.CharField('Categoría', max_length=60, blank=True,
                                 help_text='Pantalla, batería, tóner, cartucho, cable…')
    marca = models.CharField(max_length=60, blank=True)
    compatible_con = models.CharField('Compatible con', max_length=200, blank=True)
    stock = models.DecimalField(max_digits=10, decimal_places=2, default=CERO, editable=False)
    stock_minimo = models.DecimalField('Stock mínimo', max_digits=10, decimal_places=2, default=CERO,
                                       validators=[MinValueValidator(CERO)])
    costo = models.DecimalField(max_digits=12, decimal_places=2, default=CERO, validators=[MinValueValidator(CERO)])
    precio_venta = models.DecimalField('Precio de venta', max_digits=12, decimal_places=2, default=CERO,
                                       validators=[MinValueValidator(CERO)])
    ubicacion = models.CharField('Ubicación', max_length=60, blank=True, help_text='Estante, cajón…')
    proveedor = models.CharField(max_length=100, blank=True)
    activo = models.BooleanField(default=True)
    fecha_alta = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['nombre']
        verbose_name = 'Repuesto / insumo'
        verbose_name_plural = 'Repuestos e insumos'

    def __str__(self):
        return f'{self.nombre}' + (f' ({self.codigo})' if self.codigo else '')

    def save(self, *args, **kwargs):
        if self.codigo == '':
            self.codigo = None
        super().save(*args, **kwargs)

    @property
    def bajo_stock(self):
        return self.activo and self.stock <= self.stock_minimo


class MovimientoStock(models.Model):
    TIPOS = [
        ('compra',     'Compra / entrada'),
        ('uso_orden',  'Usado en una orden'),
        ('devolucion', 'Devuelto de una orden'),
        ('venta',      'Venta'),
        ('ajuste',     'Ajuste de inventario'),
    ]
    articulo = models.ForeignKey(Articulo, on_delete=models.PROTECT, related_name='movimientos')
    tipo = models.CharField(max_length=12, choices=TIPOS)
    cantidad = models.DecimalField(max_digits=10, decimal_places=2, help_text='Positivo entra, negativo sale.')
    stock_resultante = models.DecimalField(max_digits=10, decimal_places=2)
    costo_unitario = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    motivo = models.CharField(max_length=200, blank=True)
    orden = models.ForeignKey('OrdenServicio', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    venta = models.ForeignKey('MovimientoCuenta', on_delete=models.SET_NULL, null=True, blank=True,
                              related_name='movimientos_stock', help_text='Cargo de la cuenta corriente (venta).')
    usuario = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    fecha = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-fecha', '-id']
        verbose_name = 'Movimiento de stock'
        verbose_name_plural = 'Movimientos de stock'


# ══════════════════════════════════════════════════════════════════
#  MANTENIMIENTO PREVENTIVO
# ══════════════════════════════════════════════════════════════════

class PlanMantenimiento(models.Model):
    FRECUENCIAS = [(30, 'Mensual'), (60, 'Cada 2 meses'), (90, 'Trimestral'),
                   (180, 'Semestral'), (365, 'Anual')]

    equipo = models.ForeignKey(Equipo, on_delete=models.CASCADE, related_name='planes')
    nombre = models.CharField(max_length=120, default='Mantenimiento preventivo')
    tareas = models.TextField(blank=True, help_text='Limpieza, actualización, antivirus, cabezales…')
    frecuencia_dias = models.PositiveSmallIntegerField('Frecuencia (días)', default=180,
                                                       validators=[MinValueValidator(1)])
    ultima_fecha = models.DateField('Último mantenimiento', null=True, blank=True)
    proxima_fecha = models.DateField('Próximo mantenimiento')
    remoto = models.BooleanField('Se hace por KairosRemote', default=False)
    precio = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True,
                                 validators=[MinValueValidator(CERO)])
    activo = models.BooleanField(default=True)
    creado_por = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    fecha_alta = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['proxima_fecha']
        verbose_name = 'Plan de mantenimiento'
        verbose_name_plural = 'Planes de mantenimiento'

    def __str__(self):
        return f'{self.nombre} — {self.equipo}'

    @property
    def vencido(self):
        return self.activo and self.proxima_fecha <= timezone.localdate()

    @property
    def orden_abierta(self):
        return self.ordenes.exclude(estado__in=OrdenServicio.ESTADOS_CERRADOS).first()


# ══════════════════════════════════════════════════════════════════
#  ÓRDENES DE SERVICIO
# ══════════════════════════════════════════════════════════════════

class OrdenServicio(models.Model):
    TIPOS_SERVICIO = [
        ('reparacion',    'Reparación'),
        ('diagnostico',   'Diagnóstico'),
        ('mantenimiento', 'Mantenimiento'),
        ('recarga',       'Recarga de cartuchos / tóner'),
        ('instalacion',   'Instalación / configuración'),
        ('recuperacion',  'Recuperación de datos'),
        ('garantia',      'Garantía'),
        ('otro',          'Otro'),
    ]
    PRIORIDADES = [('normal', 'Normal'), ('urgente', 'Urgente')]

    ESTADOS = [
        ('ingresado',       'Ingresado'),
        ('diagnostico',     'En diagnóstico'),
        ('presupuestado',   'Presupuesto enviado'),
        ('aprobado',        'Presupuesto aprobado'),
        ('reparacion',      'En reparación'),
        ('espera_repuesto', 'Esperando repuesto'),
        ('rechazado',       'Presupuesto rechazado'),
        ('listo',           'Listo para retirar'),
        ('entregado',       'Entregado'),
        ('cancelado',       'Cancelado'),
    ]
    ESTADOS_CERRADOS = ('entregado', 'cancelado')
    ESTADOS_EN_TALLER = ('ingresado', 'diagnostico', 'presupuestado', 'aprobado', 'reparacion',
                         'espera_repuesto', 'rechazado', 'listo')
    # Recorrido normal (para la barra de progreso).
    ETAPAS = ['ingresado', 'diagnostico', 'presupuestado', 'reparacion', 'listo', 'entregado']
    TRANSICIONES = {
        'ingresado':       ['diagnostico', 'reparacion', 'cancelado'],
        'diagnostico':     ['presupuestado', 'reparacion', 'espera_repuesto', 'listo', 'cancelado'],
        'presupuestado':   ['aprobado', 'rechazado', 'cancelado'],
        'aprobado':        ['reparacion', 'espera_repuesto', 'listo', 'cancelado'],
        'reparacion':      ['espera_repuesto', 'presupuestado', 'listo', 'cancelado'],
        'espera_repuesto': ['reparacion', 'listo', 'cancelado'],
        'rechazado':       ['listo', 'presupuestado'],
        'listo':           ['entregado', 'reparacion'],
        'entregado':       [],
        'cancelado':       [],
    }
    RESULTADOS = [
        ('reparado',       'Reparado'),
        ('sin_reparacion', 'Sin reparación posible'),
        ('rechazado',      'Devuelto sin reparar (presupuesto rechazado)'),
    ]
    MEDIOS_APROBACION = [('presencial', 'En el local'), ('telefono', 'Por teléfono'),
                         ('whatsapp', 'Por WhatsApp'), ('email', 'Por email')]

    numero = models.CharField(max_length=20, unique=True, blank=True, null=True)
    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, related_name='ordenes_tecnico')
    equipo = models.ForeignKey(Equipo, on_delete=models.PROTECT, related_name='ordenes')
    tipo_servicio = models.CharField('Tipo de servicio', max_length=15, choices=TIPOS_SERVICIO, default='reparacion')
    prioridad = models.CharField(max_length=10, choices=PRIORIDADES, default='normal')
    estado = models.CharField(max_length=16, choices=ESTADOS, default='ingresado')
    resultado = models.CharField(max_length=16, choices=RESULTADOS, blank=True)

    # ── Recepción ────────────────────────────────────────────────
    falla_reportada = models.TextField('Falla reportada por el cliente')
    accesorios = models.CharField('Accesorios que deja', max_length=300, blank=True)
    estado_fisico = models.TextField('Estado físico al ingresar', blank=True,
                                     help_text='Rayones, golpes, pantalla, tapa…')
    clave_desbloqueo = models.CharField('Clave / patrón de desbloqueo', max_length=100, blank=True)
    contador_ingreso = models.PositiveIntegerField('Contador de páginas al ingresar', null=True, blank=True)
    remoto = models.BooleanField('Atención remota (KairosRemote)', default=False)

    # ── Trabajo ──────────────────────────────────────────────────
    diagnostico = models.TextField('Diagnóstico', blank=True)
    trabajo_realizado = models.TextField('Trabajo realizado', blank=True)
    observaciones_cliente = models.TextField('Observaciones para el cliente', blank=True,
                                             help_text='Se ven en la consulta pública.')
    notas_internas = models.TextField('Notas internas', blank=True)
    tecnico = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='ordenes_tecnico_asignadas', verbose_name='Técnico')
    recibido_por = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='ordenes_tecnico_recibidas')

    # ── Fechas ───────────────────────────────────────────────────
    fecha_ingreso = models.DateTimeField(default=timezone.now)
    fecha_prometida = models.DateField('Fecha prometida', null=True, blank=True)
    fecha_presupuesto = models.DateTimeField(null=True, blank=True)
    fecha_aprobacion = models.DateTimeField(null=True, blank=True)
    medio_aprobacion = models.CharField(max_length=10, choices=MEDIOS_APROBACION, blank=True)
    fecha_listo = models.DateTimeField(null=True, blank=True)
    fecha_entrega = models.DateTimeField(null=True, blank=True)
    entregado_a = models.CharField('Retiró', max_length=150, blank=True)
    entregado_por = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    garantia_dias = models.PositiveSmallIntegerField('Garantía (días)', default=30)

    orden_origen = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='reclamos_garantia', verbose_name='Garantía de la orden')
    plan_mantenimiento = models.ForeignKey(PlanMantenimiento, on_delete=models.SET_NULL, null=True, blank=True,
                                           related_name='ordenes')
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_modificacion = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-fecha_ingreso', '-id']
        verbose_name = 'Orden de servicio'
        verbose_name_plural = 'Órdenes de servicio'
        indexes = [models.Index(fields=['estado']), models.Index(fields=['fecha_ingreso'])]

    def __str__(self):
        return f'{self.numero} · {self.equipo}'

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        _numerar(self, 'OS')

    # ── Importes ─────────────────────────────────────────────────
    def _suma(self, **filtro):
        return self.items.filter(**filtro).aggregate(t=Sum('subtotal'))['t'] or CERO

    @property
    def total(self):
        return self._suma()

    @property
    def total_mano_obra(self):
        return self._suma(tipo__in=('mano_obra', 'servicio'))

    @property
    def total_materiales(self):
        return self._suma(tipo__in=('repuesto', 'insumo'))

    @property
    def pagado(self):
        return (self.movimientos.filter(tipo=MovimientoCuenta.TIPO_PAGO, anulado=False)
                .aggregate(t=Sum('monto'))['t'] or CERO)

    @property
    def saldo(self):
        return self.total - self.pagado

    # ── Estado ───────────────────────────────────────────────────
    @property
    def abierta(self):
        return self.estado not in self.ESTADOS_CERRADOS

    @property
    def editable(self):
        """Ítems y datos del trabajo se pueden cambiar hasta la entrega."""
        return self.abierta

    @property
    def siguientes(self):
        return [(e, dict(self.ESTADOS)[e]) for e in self.TRANSICIONES.get(self.estado, [])]

    @property
    def atrasada(self):
        return (self.fecha_prometida is not None and self.estado not in ('listo', 'entregado', 'cancelado')
                and self.fecha_prometida < timezone.localdate())

    @property
    def dias_en_taller(self):
        fin = self.fecha_entrega or timezone.now()
        return max((fin - self.fecha_ingreso).days, 0)

    @property
    def garantia_hasta(self):
        if self.estado != 'entregado' or not self.fecha_entrega or not self.garantia_dias:
            return None
        if self.resultado and self.resultado != 'reparado':
            return None
        return timezone.localtime(self.fecha_entrega).date() + timedelta(days=self.garantia_dias)

    @property
    def en_garantia(self):
        hasta = self.garantia_hasta
        return bool(hasta and hasta >= timezone.localdate())

    @property
    def etapa_actual(self):
        """Índice en ETAPAS para la barra de progreso."""
        mapa = {'aprobado': 'presupuestado', 'espera_repuesto': 'reparacion', 'rechazado': 'presupuestado'}
        etapa = mapa.get(self.estado, self.estado)
        return self.ETAPAS.index(etapa) if etapa in self.ETAPAS else -1


class ItemOrden(models.Model):
    TIPOS = [
        ('mano_obra', 'Mano de obra'),
        ('repuesto',  'Repuesto'),
        ('insumo',    'Insumo'),
        ('servicio',  'Servicio'),
    ]
    orden = models.ForeignKey(OrdenServicio, on_delete=models.CASCADE, related_name='items')
    tipo = models.CharField(max_length=10, choices=TIPOS, default='mano_obra')
    articulo = models.ForeignKey(Articulo, on_delete=models.PROTECT, null=True, blank=True, related_name='items_orden')
    descripcion = models.CharField(max_length=200)
    cantidad = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('1'),
                                   validators=[MinValueValidator(Decimal('0.01'))])
    precio_unitario = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(CERO)])
    costo_unitario = models.DecimalField(max_digits=12, decimal_places=2, default=CERO)
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=CERO, editable=False)
    stock_devuelto = models.BooleanField(default=False, editable=False)
    usuario = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    fecha = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['fecha', 'id']

    def save(self, *args, **kwargs):
        self.subtotal = (self.cantidad * self.precio_unitario).quantize(Decimal('0.01'))
        super().save(*args, **kwargs)


class EventoOrden(models.Model):
    TIPOS = [('estado', 'Cambio de estado'), ('nota', 'Nota'), ('item', 'Ítems'),
             ('pago', 'Pago'), ('sistema', 'Sistema')]
    orden = models.ForeignKey(OrdenServicio, on_delete=models.CASCADE, related_name='eventos')
    tipo = models.CharField(max_length=10, choices=TIPOS, default='nota')
    estado_anterior = models.CharField(max_length=16, blank=True)
    estado_nuevo = models.CharField(max_length=16, blank=True)
    texto = models.TextField(blank=True)
    visible_cliente = models.BooleanField('Visible para el cliente', default=False)
    usuario = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    fecha = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-fecha', '-id']


# ══════════════════════════════════════════════════════════════════
#  CUENTA CORRIENTE
# ══════════════════════════════════════════════════════════════════

class MovimientoCuenta(models.Model):
    TIPO_CARGO, TIPO_PAGO = 'cargo', 'pago'
    TIPOS = [(TIPO_CARGO, 'Cargo'), (TIPO_PAGO, 'Pago')]
    MEDIOS = [
        ('efectivo',      'Efectivo'),
        ('transferencia', 'Transferencia'),
        ('debito',        'Tarjeta de débito'),
        ('credito',       'Tarjeta de crédito'),
        ('mercadopago',   'Mercado Pago'),
        ('cobranzas',     'Caja de Cobranzas'),
        ('otro',          'Otro'),
    ]

    cliente = models.ForeignKey(Cliente, on_delete=models.PROTECT, related_name='cuenta_tecnico')
    tipo = models.CharField(max_length=6, choices=TIPOS)
    fecha = models.DateField(default=timezone.localdate)
    concepto = models.CharField(max_length=200)
    monto = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    medio = models.CharField(max_length=15, choices=MEDIOS, blank=True)
    referencia = models.CharField('Referencia / comprobante', max_length=100, blank=True)
    orden = models.ForeignKey(OrdenServicio, on_delete=models.SET_NULL, null=True, blank=True, related_name='movimientos')
    anulado = models.BooleanField(default=False)
    motivo_anulacion = models.CharField(max_length=200, blank=True)
    anulado_por = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    registrado_por = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    fecha_registro = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-id']
        verbose_name = 'Movimiento de cuenta corriente'
        verbose_name_plural = 'Movimientos de cuenta corriente'
        constraints = [
            # Una orden genera un solo cargo vigente.
            models.UniqueConstraint(fields=['orden'], condition=Q(tipo='cargo', anulado=False, orden__isnull=False),
                                    name='tecnico_un_cargo_por_orden'),
        ]

    def __str__(self):
        return f'{self.get_tipo_display()} ${self.monto} — {self.concepto}'
