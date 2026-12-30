import re
import unicodedata
from decimal import Decimal

from django.db import models
from django.utils import timezone
from core.models import Usuario


# ─────────────────────────────────────────────────────────────
# SINCRONIZACIÓN descripcion <-> rango_desde/rango_hasta
#
# La descripcion de los servicios "por rango" suele traer el rango
# escrito en prosa (ej: "Extracciones/Retiro de Efectivo Desde
# $600.001/Hasta $700.000"), heredado del Excel de origen. Si alguien
# edita rango_desde/rango_hasta a mano (formulario o CSV) sin tocar
# ese texto, quedan desincronizados y el usuario ve un número en la
# descripción que ya no es el que usa el sistema para cobrar — muy
# confuso. Server.save() reescribe automáticamente los números
# encontrados en la descripción para que siempre coincidan.
# ─────────────────────────────────────────────────────────────

_PATRON_DESDE_HASTA_ABIERTO = re.compile(
    r'desde\s*\$?\s*([\d.,]+)\s*/\s*en\s*adelante', re.IGNORECASE)
_PATRON_DESDE_HASTA = re.compile(
    r'desde\s*\$?\s*([\d.,]+)\s*/\s*hasta\s*\$?\s*([\d.,]+)', re.IGNORECASE)
_PATRON_DE_A_ABIERTO = re.compile(
    r'\bde\s*\$?\s*([\d.,]+)\s*en\s*adelante', re.IGNORECASE)
_PATRON_DE_A = re.compile(
    r'\bde\s*\$?\s*([\d.,]+)\s*a\s*\$?\s*([\d.,]+)', re.IGNORECASE)


def _formato_monto_ar(valor: Decimal) -> str:
    """2400 -> '2.400' ; 600001 -> '600.001' (formato de miles con punto, sin decimales)."""
    return f"{int(valor):,}".replace(',', '.')


def sincronizar_rango_en_descripcion(descripcion: str, rango_desde, rango_hasta) -> str:
    """
    Reescribe los números de rango dentro de descripcion para que
    coincidan con rango_desde/rango_hasta, preservando el resto del
    texto (prefijo, "$", "/", etc). Si no reconoce ningún patrón de
    rango en el texto, lo deja intacto (no fuerza nada).
    """
    if descripcion is None or rango_desde is None or rango_hasta is None:
        return descripcion

    desde_fmt = _formato_monto_ar(rango_desde)
    hasta_fmt = _formato_monto_ar(rango_hasta)

    for patron, con_hasta in (
        (_PATRON_DESDE_HASTA_ABIERTO, False),
        (_PATRON_DESDE_HASTA,         True),
        (_PATRON_DE_A_ABIERTO,        False),
        (_PATRON_DE_A,                True),
    ):
        m = patron.search(descripcion)
        if not m:
            continue
        if con_hasta:
            return (
                descripcion[:m.start(1)] + desde_fmt +
                descripcion[m.end(1):m.start(2)] + hasta_fmt +
                descripcion[m.end(2):]
            )
        return descripcion[:m.start(1)] + desde_fmt + descripcion[m.end(1):]

    return descripcion


# ─────────────────────────────────────────────────────────────
# SERVICIO
# ─────────────────────────────────────────────────────────────

class Servicio(models.Model):
    TIPO_FIJO  = 'fijo'
    TIPO_RANGO = 'rango'
    TIPOS_PRECIO = [
        (TIPO_FIJO,  'Fijo'),
        (TIPO_RANGO, 'Por rango'),
    ]

    codigo      = models.CharField(max_length=20, unique=True)
    descripcion = models.CharField(max_length=300)
    monto       = models.DecimalField(max_digits=12, decimal_places=2,
                                       help_text="tipo_precio='fijo': precio base del servicio (lo que cuesta). "
                                                 "tipo_precio='rango': adicional a cobrar en ese tramo.")
    adicional_fijo = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0'),
                                       help_text="Solo tipo_precio='fijo': nuestra ganancia por operación. "
                                                 "Se cobra ADEMÁS del monto (el cliente paga monto + adicional_fijo). "
                                                 "En tipo_precio='rango' no se usa (la ganancia es el campo 'monto').")
    activo      = models.BooleanField(default=True)
    proveedor   = models.CharField(max_length=100, blank=True)

    familia     = models.CharField(max_length=20, blank=True, db_index=True,
                                    help_text="Agrupa los tramos de un mismo servicio escalonado (ej: CF, EX, TNBV)")
    tipo_precio = models.CharField(max_length=10, choices=TIPOS_PRECIO, default=TIPO_FIJO)
    rango_desde = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True,
                                       help_text="Solo si tipo_precio='rango': monto mínimo de boleta cubierto por este tramo")
    rango_hasta = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True,
                                       help_text="Solo si tipo_precio='rango': monto máximo de boleta cubierto por este tramo")

    creado_por       = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True,
                                         related_name='servicios_creados')
    fecha_creacion   = models.DateTimeField(auto_now_add=True)
    modificado_por   = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True,
                                         related_name='servicios_modificados')
    fecha_modificacion = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['codigo']

    def __str__(self):
        return f"{self.codigo} - {self.descripcion[:40]}"

    def save(self, *args, **kwargs):
        if self.tipo_precio == self.TIPO_RANGO:
            self.descripcion = sincronizar_rango_en_descripcion(
                self.descripcion, self.rango_desde, self.rango_hasta
            )
        super().save(*args, **kwargs)

    # ── Reglas compartidas por el formulario, la importación CSV y activar ──

    @classmethod
    def tramos_superpuestos(cls, familia, desde, hasta, excluir_pk=None):
        """Tramos activos de la familia que se pisan con [desde, hasta]."""
        if not familia or desde is None or hasta is None:
            return cls.objects.none()
        qs = cls.objects.filter(
            activo=True, tipo_precio=cls.TIPO_RANGO, familia__iexact=familia,
            rango_desde__lte=hasta, rango_hasta__gte=desde,
        )
        if excluir_pk:
            qs = qs.exclude(pk=excluir_pk)
        return qs.order_by('rango_desde')

    def error_cambio_familia_ex(self, familia_nueva):
        """
        Las extracciones (familia EX) se calculan leyendo la familia ACTUAL
        del servicio, también para turnos viejos. Si un servicio que ya tiene
        cobros entra o sale de EX, cambia el efectivo esperado de turnos ya
        cerrados. En ese caso devuelve un mensaje de error; si no, None.
        """
        if not self.pk:
            return None
        era_ex = (self.familia or '').strip().upper() == 'EX'
        sera_ex = (familia_nueva or '').strip().upper() == 'EX'
        if era_ex != sera_ex and self.cobros.exists():
            return (f'El servicio {self.codigo} ya tiene cobros registrados y este cambio lo '
                    f'{"saca de" if era_ex else "pasa a"} la familia EX (extracciones), lo que '
                    f'cambiaría la caja de turnos ya cerrados. Creá un servicio nuevo con el '
                    f'código que querés y desactivá este.')
        return None


def normalizar_descripcion(descripcion: str) -> str:
    """Para comparar descripciones: sin mayúsculas, tildes ni espacios de más."""
    sin_tildes = unicodedata.normalize('NFD', descripcion or '')
    sin_tildes = ''.join(c for c in sin_tildes if not unicodedata.combining(c))
    return ' '.join(sin_tildes.casefold().split())


def familia_desde_codigo(codigo: str) -> str:
    """Prefijo alfabético de un código (ej: 'EX12' → 'EX', 'CVDTV3' → 'CVDTV')."""
    m = re.match(r'^([A-Za-zÁ-Úá-ú]+)', (codigo or '').strip())
    return m.group(1).upper() if m else ''


# ─────────────────────────────────────────────────────────────
# PREFIJO SERVICIO
# Prefijos ("familia") reservados desde la UI de Servicios antes de
# tener ningún Servicio cargado todavía con ese código (ej: se crea
# el prefijo "TR" para empezar a cargar trámites). Persistido en DB
# para sobrevivir reinicios y ser consistente entre todos los
# workers en producción (antes era una lista en memoria de proceso).
# ─────────────────────────────────────────────────────────────

class PrefijoServicio(models.Model):
    codigo = models.CharField(max_length=10, unique=True)

    class Meta:
        ordering = ['codigo']
        verbose_name        = 'Prefijo de servicio'
        verbose_name_plural = 'Prefijos de servicio'

    def __str__(self):
        return self.codigo


# ─────────────────────────────────────────────────────────────
# TURNO
# Representa una sesión de caja abierta por un cajero.
# Puede haber varios turnos por día.
# Un cobro siempre pertenece a un turno abierto.
# ─────────────────────────────────────────────────────────────

class Turno(models.Model):
    ESTADO_ABIERTO = 'abierto'
    ESTADO_CERRADO = 'cerrado'
    ESTADOS = [
        (ESTADO_ABIERTO, 'Abierto'),
        (ESTADO_CERRADO, 'Cerrado'),
    ]

    TIPO_DIF_SOBRANTE    = 'sobrante'
    TIPO_DIF_FALTANTE    = 'faltante'
    TIPO_DIF_SIN_DIF     = 'sin_diferencia'
    TIPOS_DIF = [
        (TIPO_DIF_SOBRANTE, 'Sobrante'),
        (TIPO_DIF_FALTANTE, 'Faltante'),
        (TIPO_DIF_SIN_DIF,  'Sin diferencia'),
    ]

    numero          = models.PositiveIntegerField(unique=True, editable=False)
    estado          = models.CharField(max_length=10, choices=ESTADOS, default=ESTADO_ABIERTO)
    monto_inicial   = models.DecimalField(max_digits=12, decimal_places=2, default=0,
                                          help_text="Efectivo con que abre la caja (fondo para vueltos)")
    fecha_apertura  = models.DateTimeField(auto_now_add=True)
    fecha_cierre    = models.DateTimeField(null=True, blank=True)
    cajero          = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True,
                                        related_name='turnos')

    # Campos que se completan al cerrar el turno
    efectivo_declarado  = models.DecimalField(max_digits=12, decimal_places=2,
                                               null=True, blank=True,
                                               help_text="Efectivo físico contado al cierre")
    total_efectivo_sistema = models.DecimalField(max_digits=12, decimal_places=2,
                                                  null=True, blank=True,
                                                  help_text="Efectivo cobrado según el sistema")
    diferencia      = models.DecimalField(max_digits=12, decimal_places=2,
                                          null=True, blank=True,
                                          help_text="efectivo_declarado − efectivo_esperado")
    tipo_diferencia = models.CharField(max_length=20, choices=TIPOS_DIF,
                                       null=True, blank=True)

    # FK al cierre diario que incluye este turno (null = aún no cerrado)
    cierre_diario   = models.ForeignKey('CierreDiario', on_delete=models.SET_NULL,
                                         null=True, blank=True,
                                         related_name='turnos')

    class Meta:
        ordering = ['-fecha_apertura']
        constraints = [
            # Nunca puede haber dos turnos abiertos a la vez (antes dos personas
            # abriendo la caja al mismo tiempo podían crear dos).
            models.UniqueConstraint(
                fields=['estado'], condition=models.Q(estado='abierto'),
                name='cobranzas_un_solo_turno_abierto',
            ),
        ]

    def __str__(self):
        return f"Turno #{self.numero} — {self.get_estado_display()} — {self.cajero}"

    def save(self, *args, **kwargs):
        if not self.pk:
            from django.db import transaction
            with transaction.atomic():
                # Bloquea el último turno: dos aperturas simultáneas no pueden
                # tomar el mismo número (el segundo espera al primero).
                ultimo = (Turno.objects.select_for_update()
                          .order_by('-numero').values_list('numero', flat=True).first())
                self.numero = (ultimo or 0) + 1
                super().save(*args, **kwargs)
            return
        super().save(*args, **kwargs)

    # ── helpers ──────────────────────────────────────────────

    def total_por_metodo(self, metodo):
        from django.db.models import Sum
        return (
            PagoCobro.objects
            .filter(cobro__turno=self, cobro__estado=Cobro.ESTADO_CERRADO, metodo=metodo)
            .aggregate(t=Sum('monto'))['t'] or 0
        )

    def total_efectivo(self):
        return self.total_por_metodo(PagoCobro.METODO_EFECTIVO)

    def total_transferencia(self):
        return self.total_por_metodo(PagoCobro.METODO_TRANSFERENCIA)

    def total_debito(self):
        return self.total_por_metodo(PagoCobro.METODO_DEBITO)

    def total_credito(self):
        return self.total_por_metodo(PagoCobro.METODO_CREDITO)

    def total_qr(self):
        return self.total_por_metodo(PagoCobro.METODO_QR)

    def total_cuenta_operador(self):
        """Boletas personales de operarios pagadas a cuenta del sueldo (no entran al cajón)."""
        return self.total_por_metodo(PagoCobro.METODO_CUENTA_OPERADOR)

    def total_retiros(self):
        from django.db.models import Sum
        return self.retiros.filter(
            activo=True, tipo=RetiroCaja.TIPO_RETIRO
        ).aggregate(t=Sum('monto'))['t'] or 0

    def total_retiros_deposito(self, destino):
        """Parte de total_retiros() que se sacó para un depósito (PF o RP)."""
        from django.db.models import Sum
        return self.retiros.filter(
            activo=True, tipo=RetiroCaja.TIPO_RETIRO, destino=destino
        ).aggregate(t=Sum('monto'))['t'] or 0

    def total_ingresos(self):
        from django.db.models import Sum
        return self.retiros.filter(
            activo=True, tipo=RetiroCaja.TIPO_INGRESO
        ).aggregate(t=Sum('monto'))['t'] or 0

    def total_general(self):
        """Suma de todos los cobros sin importar el método."""
        from django.db.models import Sum
        return (
            PagoCobro.objects
            .filter(cobro__turno=self, cobro__estado=Cobro.ESTADO_CERRADO)
            .aggregate(t=Sum('monto'))['t'] or 0
        )

    def total_extracciones(self):
        """
        Efectivo entregado al cliente por servicios de familia EX
        (Extracciones/Retiro de Efectivo): el cliente transfiere el importe
        de la boleta y recibe ese mismo monto en efectivo desde la caja.
        Ese efectivo sale físicamente sin importar el método de pago
        elegido para el cobro, así que se descuenta siempre del esperado.
        No incluye el adicional (eso se lo queda el negocio).
        """
        from django.db.models import Sum
        return (
            ItemCobro.objects
            .filter(cobro__turno=self, cobro__estado=Cobro.ESTADO_CERRADO,
                    servicio__familia__iexact='EX')
            .aggregate(t=Sum('monto_servicio'))['t'] or 0
        )

    def efectivo_esperado(self):
        """Cuánto efectivo debería haber en caja al cierre."""
        return (self.monto_inicial + self.total_efectivo()
                + self.total_ingresos() - self.total_retiros()
                - self.total_extracciones())

    def total_adicionales(self):
        from django.db.models import Sum
        return (
            ItemCobro.objects
            .filter(cobro__turno=self, cobro__estado=Cobro.ESTADO_CERRADO)
            .aggregate(t=Sum('monto_adicional'))['t'] or 0
        )

    def total_redondeos(self):
        """Parte de total_adicionales() que vino de redondear totales cobrados."""
        from django.db.models import Sum
        return (
            ItemCobro.objects
            .filter(cobro__turno=self, cobro__estado=Cobro.ESTADO_CERRADO)
            .aggregate(t=Sum('monto_redondeo'))['t'] or 0
        )

    def total_boletas(self):
        """
        Suma de las boletas/servicios cobrados (sin el adicional propio).
        Es la plata de terceros: lo que hay que depositar a PagoFácil/RapiPago.
        total_boletas() + total_adicionales() = facturación total del turno.
        """
        from django.db.models import Sum
        return (
            ItemCobro.objects
            .filter(cobro__turno=self, cobro__estado=Cobro.ESTADO_CERRADO)
            .aggregate(t=Sum('monto_servicio'))['t'] or 0
        )


# ─────────────────────────────────────────────────────────────
# MOVIMIENTO DE CAJA (retiro o ingreso)
# Salidas y entradas de efectivo durante un turno, fuera de los
# cobros normales (depósitos al banco, gastos, un aporte extra de
# efectivo, etc.). Los retiros reducen el efectivo esperado al
# cierre; los ingresos lo aumentan — ver Turno.efectivo_esperado().
# ─────────────────────────────────────────────────────────────

class RetiroCaja(models.Model):
    TIPO_RETIRO  = 'retiro'
    TIPO_INGRESO = 'ingreso'
    TIPOS = [
        (TIPO_RETIRO,  'Retiro'),
        (TIPO_INGRESO, 'Ingreso'),
    ]
    # Retiro anticipado para completar un depósito: el efectivo guardado no
    # alcanza y se saca de la caja del día. El turno lo descuenta al cerrar
    # (como cualquier retiro) y queda separado por entidad.
    DESTINO_COMUN      = ''
    DESTINO_DEP_PF     = 'deposito_pagofacil'
    DESTINO_DEP_RP     = 'deposito_rapipago'
    DESTINOS = [
        (DESTINO_COMUN,  'Retiro común'),
        (DESTINO_DEP_PF, 'Para depósito PagoFácil'),
        (DESTINO_DEP_RP, 'Para depósito RapiPago'),
    ]
    DESTINO_ENTIDAD = {DESTINO_DEP_PF: 'pagofacil', DESTINO_DEP_RP: 'rapipago'}
    DESTINO_ENTIDAD_NOMBRE = {DESTINO_DEP_PF: 'PagoFácil', DESTINO_DEP_RP: 'RapiPago'}

    turno       = models.ForeignKey(Turno, on_delete=models.CASCADE, related_name='retiros')
    tipo        = models.CharField(max_length=10, choices=TIPOS, default=TIPO_RETIRO)
    motivo      = models.CharField(max_length=200)
    monto       = models.DecimalField(max_digits=12, decimal_places=2)
    fecha       = models.DateTimeField(auto_now_add=True)
    registrado_por = models.ForeignKey(Usuario, on_delete=models.SET_NULL,
                                        null=True, related_name='retiros_registrados')
    # Quién hizo el movimiento (sacó o puso la plata). Puede no ser el que lo
    # cargó en el sistema: por ejemplo el encargado retira para un depósito y
    # el cajero lo anota. Si no se elige, es el usuario que lo registra.
    operador    = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name='movimientos_caja_operados',
                                    verbose_name='Usuario / operador')
    # El operador se llevó esa plata (adelanto): se le descuenta del sueldo.
    descontar_sueldo = models.BooleanField(default=False, verbose_name='Se descuenta del sueldo')
    destino     = models.CharField(max_length=20, choices=DESTINOS, default=DESTINO_COMUN, blank=True,
                                   verbose_name='Para qué es el retiro')
    activo      = models.BooleanField(default=True,
                                      help_text="False = anulado, no cuenta en el balance")

    class Meta:
        ordering = ['-fecha']

    @property
    def operador_efectivo(self):
        """El operador elegido o, en movimientos viejos, quien lo registró."""
        return self.operador or self.registrado_por

    @property
    def operador_nombre(self):
        u = self.operador_efectivo
        return (u.get_full_name() or u.username) if u else ''

    @property
    def es_para_deposito(self):
        return self.destino in self.DESTINO_ENTIDAD

    def __str__(self):
        return f"{self.get_tipo_display()} ${self.monto} — {self.motivo[:40]} (Turno #{self.turno.numero})"


# ─────────────────────────────────────────────────────────────
# COBRO
# ─────────────────────────────────────────────────────────────

class Cobro(models.Model):
    ESTADO_ABIERTO = 'abierto'
    ESTADO_CERRADO = 'cerrado'
    ESTADO_ANULADO = 'anulado'
    ESTADOS = [
        (ESTADO_ABIERTO, 'Abierto'),
        (ESTADO_CERRADO, 'Cerrado'),
        (ESTADO_ANULADO, 'Anulado'),
    ]

    turno           = models.ForeignKey(Turno, on_delete=models.PROTECT,
                                         null=True, blank=True, related_name='cobros',
                                         help_text="Turno en que se realizó el cobro")
    estado          = models.CharField(max_length=10, choices=ESTADOS, default=ESTADO_ABIERTO)
    fecha_creacion  = models.DateTimeField(auto_now_add=True)
    fecha_cierre    = models.DateTimeField(null=True, blank=True)
    creado_por      = models.ForeignKey(Usuario, on_delete=models.SET_NULL,
                                         null=True, blank=True, related_name='cobros_creados')
    observaciones   = models.TextField(blank=True)
    # La genera el navegador para cada cobro. Si se corta la red justo después
    # de guardar y el cajero vuelve a confirmar, el servidor reconoce la misma
    # clave y devuelve el cobro ya guardado en vez de duplicarlo.
    clave_idempotencia = models.CharField(max_length=64, null=True, blank=True, unique=True,
                                          editable=False)

    class Meta:
        ordering = ['-fecha_creacion']

    def __str__(self):
        return f"Cobro #{self.pk} — {self.get_estado_display()} — {self.fecha_creacion:%d/%m/%Y %H:%M}"

    # Los totales usan los ítems / pagos ya traídos con prefetch_related (el
    # historial muestra cientos de cobros: sin esto eran ~7 consultas por fila).
    def _precargado(self, relacion):
        return relacion in getattr(self, '_prefetched_objects_cache', {})

    def total_adicionales(self):
        if self._precargado('items'):
            return sum((i.monto_adicional for i in self.items.all()), Decimal('0'))
        from django.db.models import Sum
        return self.items.aggregate(t=Sum('monto_adicional'))['t'] or 0

    def total_boletas(self):
        if self._precargado('items'):
            return sum((i.monto_servicio for i in self.items.all()), Decimal('0'))
        from django.db.models import Sum
        return self.items.aggregate(t=Sum('monto_servicio'))['t'] or 0

    def total_general(self):
        return self.total_boletas() + self.total_adicionales()

    def total_redondeo(self):
        """Parte de total_adicionales() que vino de redondear el total cobrado."""
        # items.all() aprovecha el prefetch del historial (sin una consulta por fila).
        return sum((i.monto_redondeo for i in self.items.all()), Decimal('0'))

    def total_adicionales_propios(self):
        """Adicionales sin los redondeos."""
        return sum((i.monto_adicional - i.monto_redondeo for i in self.items.all()), Decimal('0'))

    def total_pagado(self):
        if self._precargado('pagos'):
            return sum((p.monto for p in self.pagos.all()), Decimal('0'))
        from django.db.models import Sum
        return self.pagos.aggregate(t=Sum('monto'))['t'] or 0


# ─────────────────────────────────────────────────────────────
# ITEM COBRO
# ─────────────────────────────────────────────────────────────

class ItemCobro(models.Model):
    CANAL_PAGOFACIL     = 'pagofacil'
    CANAL_RAPIPAGO      = 'rapipago'
    CANAL_WESTERN_UNION = 'western_union'
    CANAL_OTRO          = 'otro'
    CANALES = [
        (CANAL_PAGOFACIL,     'Pago Fácil'),
        (CANAL_RAPIPAGO,      'Rapipago'),
        (CANAL_WESTERN_UNION, 'Western Union'),
        (CANAL_OTRO,          'Otro'),
    ]

    cobro           = models.ForeignKey(Cobro, on_delete=models.CASCADE, related_name='items')
    servicio        = models.ForeignKey(Servicio, on_delete=models.PROTECT, related_name='cobros')
    monto_servicio  = models.DecimalField(max_digits=12, decimal_places=2)
    monto_adicional = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    monto_redondeo  = models.DecimalField(
                          max_digits=12, decimal_places=2, default=Decimal('0'),
                          help_text="Parte de monto_adicional que vino de redondear el total cobrado "
                                    "(ej. 142 + 100 = 242, se cobran 300 → adicional 158, redondeo 58). "
                                    "YA está incluida en monto_adicional, así que las sumas de "
                                    "adicionales/ganancias/caja no deben sumarla de nuevo: "
                                    "adicional propio = monto_adicional − monto_redondeo. La factura "
                                    "(monto_servicio) nunca absorbe el redondeo.")
    cantidad        = models.PositiveIntegerField(
                          default=1,
                          help_text="Unidades de este servicio en la línea (ej: 10 certificados iguales). "
                                    "Solo se usa en servicios de precio fijo. IMPORTANTE: monto_servicio y "
                                    "monto_adicional YA son el total de la línea (unitario × cantidad), así "
                                    "que las sumas de caja / ganancias / recaudaciones no cambian por este campo.")
    canal           = models.CharField(max_length=20, choices=CANALES, default=CANAL_PAGOFACIL)
    orden           = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['orden', 'pk']

    def __str__(self):
        base = f"{self.servicio.codigo} — ${self.monto_servicio} + ${self.monto_adicional}"
        return f"{base} (×{self.cantidad})" if self.cantidad and self.cantidad > 1 else base

    def subtotal(self):
        # monto_servicio / monto_adicional ya vienen multiplicados por la cantidad.
        return self.monto_servicio + self.monto_adicional

    def _unit(self, valor):
        cant = self.cantidad or 1
        return (valor / cant) if cant else valor

    def precio_unit_servicio(self):
        return self._unit(self.monto_servicio)

    def precio_unit_adicional(self):
        return self._unit(self.monto_adicional)


# ─────────────────────────────────────────────────────────────
# PAGO COBRO
# ─────────────────────────────────────────────────────────────

class PagoCobro(models.Model):
    METODO_EFECTIVO      = 'efectivo'
    METODO_TRANSFERENCIA = 'transferencia'
    METODO_DEBITO        = 'debito'
    METODO_CREDITO       = 'credito'
    METODO_QR            = 'qr'
    # Boleta PERSONAL de un operario que se pagó por la plataforma (PagoFácil,
    # RapiPago, Western Union) sin poner la plata en la caja: se le descuenta
    # del sueldo. La boleta se declara a la entidad como cualquier otra, pero
    # no suma al efectivo del cajón.
    METODO_CUENTA_OPERADOR = 'cuenta_operador'
    METODOS = [
        (METODO_EFECTIVO,      'Efectivo'),
        (METODO_TRANSFERENCIA, 'Transferencia'),
        (METODO_DEBITO,        'Débito'),
        (METODO_CREDITO,       'Crédito'),
        (METODO_QR,            'QR'),
        (METODO_CUENTA_OPERADOR, 'A cuenta del operador'),
    ]

    cobro   = models.ForeignKey(Cobro, on_delete=models.CASCADE, related_name='pagos')
    metodo  = models.CharField(max_length=20, choices=METODOS)
    monto   = models.DecimalField(max_digits=12, decimal_places=2)
    # Solo para "A cuenta del operador": a quién se le descuenta del sueldo.
    operador = models.ForeignKey(Usuario, on_delete=models.PROTECT, null=True, blank=True,
                                 related_name='pagos_a_cuenta',
                                 verbose_name='Operador (se descuenta del sueldo)')

    class Meta:
        ordering = ['pk']

    def __str__(self):
        extra = f' ({self.operador_nombre})' if self.operador_id else ''
        return f"{self.get_metodo_display()}{extra} — ${self.monto}"

    @property
    def operador_nombre(self):
        u = self.operador
        return (u.get_full_name() or u.username) if u else ''


# ─────────────────────────────────────────────────────────────
# CIERRE DIARIO
# Agrupa uno o más turnos cerrados y hace el balance final.
# Los turnos incluidos quedan marcados con FK a este cierre
# para que no se cuenten dos veces.
# ─────────────────────────────────────────────────────────────

class CierreDiario(models.Model):
    fecha           = models.DateTimeField(default=timezone.now)
    fecha_desde     = models.DateField(help_text="Primer día del rango de turnos incluidos")
    fecha_hasta     = models.DateField(help_text="Último día del rango de turnos incluidos")
    realizado_por   = models.ForeignKey(Usuario, on_delete=models.SET_NULL,
                                         null=True, related_name='cierres_diarios')

    # Totales del sistema (calculados de los cobros)
    cant_turnos         = models.PositiveSmallIntegerField(default=0)
    total_efectivo      = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_transferencia = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_debito        = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_credito       = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_qr            = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_cuenta_operador = models.DecimalField(max_digits=12, decimal_places=2, default=0,
                                                help_text="Boletas personales de operarios pagadas a cuenta del sueldo")
    total_retiros       = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_ingresos      = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    total_extracciones  = models.DecimalField(max_digits=12, decimal_places=2, default=0,
                                               help_text="Efectivo entregado por servicios de extracción (familia EX)")
    total_general       = models.DecimalField(max_digits=12, decimal_places=2, default=0,
                                               help_text="Suma de todos los métodos de pago")
    total_adicionales   = models.DecimalField(max_digits=12, decimal_places=2, default=0,
                                               help_text="Nuestra ganancia del día (incluye total_redondeos)")
    total_redondeos     = models.DecimalField(max_digits=12, decimal_places=2, default=0,
                                               help_text="Parte de total_adicionales que vino de redondeos")

    # Total físico declarado al cierre
    efectivo_fisico     = models.DecimalField(max_digits=12, decimal_places=2, default=0,
                                               help_text="Efectivo contado físicamente al cierre")
    diferencia_caja     = models.DecimalField(max_digits=12, decimal_places=2, default=0,
                                               help_text="efectivo_fisico − efectivo esperado")

    class Meta:
        ordering = ['-fecha']

    def __str__(self):
        return f"Cierre #{self.pk} — {self.fecha:%d/%m/%Y %H:%M} — {self.cant_turnos} turno(s)"

    @property
    def adicionales_propios(self):
        """Adicionales sin los redondeos (total_adicionales los incluye)."""
        return self.total_adicionales - self.total_redondeos


# ─────────────────────────────────────────────────────────────
# DEPÓSITO BANCARIO
#
# Registra cada depósito bancario realizado, separado por
# entidad (PagoFácil / RapiPago).
#
# El acumulado por entidad se calcula en tiempo real:
#   SUM(CierreDiario.total_general) no aplica aquí —
#   el monto a depositar lo ingresa el usuario manualmente.
#   El historial de depósitos permite ver lo ya depositado.
# ─────────────────────────────────────────────────────────────

class DepositoBancario(models.Model):
    ENTIDAD_PAGOFACIL     = 'pagofacil'
    ENTIDAD_RAPIPAGO      = 'rapipago'
    ENTIDAD_WESTERN_UNION = 'western_union'
    ENTIDADES = [
        (ENTIDAD_PAGOFACIL,     'PagoFácil'),
        (ENTIDAD_RAPIPAGO,      'RapiPago'),
        (ENTIDAD_WESTERN_UNION, 'Western Union'),
    ]

    entidad            = models.CharField(max_length=20, choices=ENTIDADES)
    fecha              = models.DateField(help_text="Fecha en que se realizó el depósito")

    # ── Composición del depósito (un cierre real suele mezclar efectivo y
    # transferencia directa al banco) ──
    monto_efectivo_fisico  = models.DecimalField(
                                 max_digits=12, decimal_places=2, default=Decimal('0'),
                                 help_text="Efectivo físico depositado en este registro")
    monto_ya_en_banco      = models.DecimalField(
                                 max_digits=12, decimal_places=2, default=Decimal('0'),
                                 help_text="Dinero que ya estaba en el banco (transferencias directas)")
    monto_saldo_plataforma = models.DecimalField(
                                 max_digits=12, decimal_places=2, default=Decimal('0'),
                                 help_text="SOLO depósitos viejos: la corrección se SUMABA al monto "
                                           "(y al saldo a favor). Los nuevos guardan 0 y corrigen "
                                           "con 'diferencia_calculada'.")
    monto              = models.DecimalField(
                             max_digits=12, decimal_places=2,
                             help_text="Monto total depositado (efectivo + banco; en depósitos "
                                       "viejos también la corrección)")
    numero_comprobante = models.CharField(
                             max_length=100, blank=True,
                             help_text="Número de boleta o comprobante bancario")
    diferencia         = models.DecimalField(
                             max_digits=12, decimal_places=2, null=True, blank=True,
                             help_text="monto − pendiente de depositar en ese momento. "
                                       "Positivo = sobrante, negativo = faltante. Si se corrigió "
                                       "el saldo a favor, es el saldo real de la plataforma.")
    # Corrección del saldo a favor: la plataforma a veces descuenta cosas que
    # el sistema no ve (ej. el uso de la plataforma para cargas virtuales), así
    # que al depositar se puede escribir el saldo REAL que muestra. Entonces
    # 'diferencia' pasa a ser ese saldo real y acá queda lo que calculaba el
    # sistema; diferencia − diferencia_calculada = lo que se ajustó. Vacío =
    # no se corrigió.
    diferencia_calculada = models.DecimalField(
                             max_digits=12, decimal_places=2, null=True, blank=True,
                             help_text="Saldo que calculaba el sistema antes de corregirlo con "
                                       "el de la plataforma. Vacío = no se corrigió.")

    # ── Snapshot del cálculo al momento de este depósito (auditoría) ──
    # Se guardan además de 'diferencia' para que el historial muestre el
    # cálculo completo de cada depósito, no solo el resultado final.
    recaudado_pendiente_momento = models.DecimalField(
                             max_digits=12, decimal_places=2, null=True, blank=True,
                             help_text="Suma de recaudación del período cubierto, antes de "
                                       "descontar el saldo anterior.")
    saldo_anterior_momento      = models.DecimalField(
                             max_digits=12, decimal_places=2, null=True, blank=True,
                             help_text="Diferencia del depósito anterior (con signo) vigente "
                                       "al momento de registrar este depósito.")
    neto_a_depositar_momento    = models.DecimalField(
                             max_digits=12, decimal_places=2, null=True, blank=True,
                             help_text="Recaudado pendiente − saldo anterior: lo que había que "
                                       "depositar en este ciclo, antes de este depósito.")
    periodo_desde_momento       = models.DateField(null=True, blank=True)
    periodo_hasta_momento       = models.DateField(null=True, blank=True)

    observaciones      = models.TextField(blank=True)
    realizado_por      = models.ForeignKey(
                             Usuario, on_delete=models.SET_NULL,
                             null=True, related_name='depositos_bancarios')
    fecha_registro     = models.DateTimeField(auto_now_add=True,
                             help_text="Momento en que se cargó en el sistema")

    class Meta:
        ordering = ['-fecha', '-fecha_registro']
        verbose_name        = 'Depósito bancario'
        verbose_name_plural = 'Depósitos bancarios'

    def get_entidad_display_label(self):
        return dict(self.ENTIDADES).get(self.entidad, self.entidad)

    @property
    def ajuste_saldo(self):
        """Cuánto se corrigió el saldo (negativo = la plataforma tenía menos). None = sin corregir."""
        if self.diferencia_calculada is None or self.diferencia is None:
            return None
        return self.diferencia - self.diferencia_calculada

    @property
    def ajuste_saldo_abs(self):
        a = self.ajuste_saldo
        return None if a is None else abs(a)

    def __str__(self):
        return (
            f"Depósito {self.get_entidad_display()} "
            f"${self.monto} — {self.fecha:%d/%m/%Y}"
        )


# ─────────────────────────────────────────────────────────────
# USO DEL SALDO A FAVOR
#
# El saldo a favor (diferencia positiva del último depósito) no
# siempre se "cobra" depositando de menos la próxima vez: a veces se
# usa directo desde la plataforma para cargar crédito (SUBE, celular,
# etc.), sin que pase dinero físico por caja. Cada fila acá resta del
# saldo a favor vigente de esa entidad — ver _ultima_diferencia() en
# views_recaudaciones.py, que descuenta estos usos posteriores al
# último depósito antes de mostrar "A favor".
# ─────────────────────────────────────────────────────────────

class AjusteSaldoFavor(models.Model):
    entidad = models.CharField(max_length=20, choices=DepositoBancario.ENTIDADES)
    fecha   = models.DateField(default=timezone.localdate,
                                help_text="Fecha en que se usó el saldo a favor")
    monto   = models.DecimalField(max_digits=12, decimal_places=2,
                                help_text="Cuánto se descontó del saldo a favor")
    motivo  = models.CharField(max_length=200,
                                help_text="Ej: Carga SUBE, recarga celular...")
    observaciones  = models.TextField(blank=True)
    registrado_por = models.ForeignKey(
                        Usuario, on_delete=models.SET_NULL,
                        null=True, related_name='ajustes_saldo_favor')
    fecha_registro = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-fecha_registro']
        verbose_name        = 'Uso de saldo a favor'
        verbose_name_plural = 'Usos de saldo a favor'

    def __str__(self):
        return f"Uso saldo a favor {self.get_entidad_display()} -${self.monto} — {self.motivo}"


def _ticket_deposito_path(instance, filename):
    return f'cobranzas/tickets_depositos/{instance.deposito_id}/{instance.tipo}/{filename}'


class DepositoTicket(models.Model):
    """
    Comprobante asociado a un DepositoBancario.

    Para RapiPago, un depósito puede tener hasta 3 tickets — uno por cada
    componente que lo forma (efectivo físico, transferencia al banco,
    corrección de saldo a favor) — ya que un cierre real suele traer un
    comprobante distinto por cada origen del dinero.

    Para PagoFácil el desglose por componente no aplica igual (los 2
    comprobantes reales no se corresponden claramente con esas categorías),
    así que se usan 2 tipos genéricos sin etiqueta específica (TIPO_TICKET_1/2)
    — simplemente 2 espacios para subir comprobantes sueltos por depósito.

    Se carga por separado, después de registrar el depósito, vía el botón
    "Ver/editar ticket" correspondiente.
    """
    TIPO_EFECTIVO_FISICO  = 'efectivo_fisico'
    TIPO_YA_EN_BANCO      = 'ya_en_banco'
    TIPO_SALDO_PLATAFORMA = 'saldo_plataforma'
    TIPO_TICKET_1         = 'ticket_1'
    TIPO_TICKET_2         = 'ticket_2'
    TIPOS = [
        (TIPO_EFECTIVO_FISICO,  'Efectivo físico'),
        (TIPO_YA_EN_BANCO,      'Transferencia al banco'),
        (TIPO_SALDO_PLATAFORMA, 'Corrección de saldo a favor'),
        (TIPO_TICKET_1,         'Ticket 1'),
        (TIPO_TICKET_2,         'Ticket 2'),
    ]

    deposito           = models.ForeignKey(
                             DepositoBancario, on_delete=models.CASCADE,
                             related_name='tickets')
    tipo               = models.CharField(max_length=20, choices=TIPOS,
                             default=TIPO_EFECTIVO_FISICO,
                             help_text="A qué componente del depósito corresponde este comprobante")
    imagen              = models.ImageField(
                             upload_to=_ticket_deposito_path, blank=True, null=True,
                             help_text="Foto o captura del comprobante")
    fecha_hora_ticket   = models.DateTimeField(
                             null=True, blank=True,
                             help_text="Fecha y hora que figura en el comprobante")
    monto_ticket        = models.DecimalField(
                             max_digits=12, decimal_places=2, null=True, blank=True,
                             help_text="Monto que figura en el comprobante (puede diferir del "
                                       "monto cargado en el depósito)")
    numero_operacion    = models.CharField(max_length=100, blank=True)
    banco               = models.CharField(max_length=100, blank=True)
    titular_nombre      = models.CharField(max_length=150, blank=True)
    titular_cuit        = models.CharField(max_length=30, blank=True)
    cuenta_origen       = models.CharField(
                             max_length=150, blank=True,
                             help_text="Ej: CA$ N° 4085782-3 071-4")
    destinatario        = models.CharField(
                             max_length=150, blank=True,
                             help_text="Solo transferencias: razón social/nombre del destinatario")
    cuenta_destino      = models.CharField(
                             max_length=150, blank=True,
                             help_text="Solo transferencias: CBU/cuenta destino")
    sucursal            = models.CharField(
                             max_length=150, blank=True,
                             help_text="Solo depósitos en efectivo: sucursal/terminal/dirección")
    concepto            = models.CharField(max_length=150, blank=True)
    estado              = models.CharField(
                             max_length=100, blank=True,
                             help_text="Ej: 'Depósito confirmado'")
    observaciones       = models.TextField(blank=True)
    cargado_por         = models.ForeignKey(
                             Usuario, on_delete=models.SET_NULL,
                             null=True, related_name='tickets_depositos')
    fecha_carga         = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [('deposito', 'tipo')]

    def __str__(self):
        return f"Ticket depósito #{self.deposito_id} — {self.get_tipo_display()}"


class RecaudacionDiaria(models.Model):
    ENTIDAD_PAGOFACIL     = 'pagofacil'
    ENTIDAD_RAPIPAGO      = 'rapipago'
    ENTIDAD_WESTERN_UNION = 'western_union'
    ENTIDADES = [
        (ENTIDAD_PAGOFACIL,     'PagoFácil'),
        (ENTIDAD_RAPIPAGO,      'RapiPago'),
        (ENTIDAD_WESTERN_UNION, 'Western Union'),
    ]
 
    entidad        = models.CharField(max_length=20, choices=ENTIDADES)
    fecha          = models.DateField(help_text="Fecha de la recaudación")
    monto          = models.DecimalField(
                         max_digits=12, decimal_places=2,
                         help_text="Monto recaudado en el día")
    # Se calcula solo (views_recaudaciones.recalcular_redondeo_recaudaciones):
    # si el sistema tiene un poco MÁS que lo declarado, es el redondeo que el
    # cajero cargó dentro de las facturas (ej. boleta de 18.246,86 cargada como
    # 18.300). Es ganancia, igual que ItemCobro.monto_redondeo.
    redondeo       = models.DecimalField(
                         max_digits=12, decimal_places=2, default=0,
                         help_text="Redondeo que quedó dentro de las facturas ese día "
                                   "(sistema − lo declarado). Se calcula solo.")
    cubierta_por   = models.ForeignKey(
                         'DepositoBancario', on_delete=models.SET_NULL,
                         null=True, blank=True, related_name='recaudaciones_cubiertas',
                         help_text="Depósito que saldó esta recaudación. "
                                   "NULL = todavía pendiente de depositar.")
    observaciones  = models.TextField(blank=True)
    registrado_por = models.ForeignKey(
                         'core.Usuario', on_delete=models.SET_NULL,
                         null=True, related_name='recaudaciones_registradas')
    fecha_registro = models.DateTimeField(
                         auto_now_add=True,
                         help_text="Momento en que se cargó en el sistema")
 
    class Meta:
        ordering = ['-fecha', '-fecha_registro']
        # Un registro por entidad por día (se puede modificar o eliminar si se
        # quiere permitir múltiples registros por día — ver nota en views_recaudaciones.py)
        unique_together = [('entidad', 'fecha')]
        verbose_name        = 'Recaudación diaria'
        verbose_name_plural = 'Recaudaciones diarias'
 
    def __str__(self):
        return (
            f"Recaudación {self.get_entidad_display()} "
            f"${self.monto} — {self.fecha:%d/%m/%Y}"
        )


# ─────────────────────────────────────────────────────────────
# COMISIÓN POR BOLETA DE CADA ENTIDAD
#
# Algunas entidades le pagan al negocio un monto fijo por cada boleta
# cobrada, y ese monto se descuenta de lo que hay que declarar/depositar.
# Ej. RapiPago: $55 por boleta → en su resumen "Valor facial" 414.387,72 −
# 4 boletas × 55 = "Débito" 414.167,72, que es lo que se declara.
#
# Se guarda con fecha de vigencia (cada cambio es una fila nueva) para que
# los días viejos se sigan calculando con la comisión que regía entonces.
# ─────────────────────────────────────────────────────────────

class ComisionEntidad(models.Model):
    entidad          = models.CharField(max_length=20, choices=DepositoBancario.ENTIDADES)
    monto_por_boleta = models.DecimalField(max_digits=12, decimal_places=2,
                                           help_text="Lo que la entidad nos paga por cada boleta cobrada "
                                                     "(se descuenta de lo que se declara). 0 = sin comisión.")
    vigente_desde    = models.DateField(help_text="Desde qué día rige este monto")
    registrado_por   = models.ForeignKey(Usuario, on_delete=models.SET_NULL, null=True, blank=True,
                                         related_name='comisiones_registradas')
    fecha_registro   = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['entidad', '-vigente_desde', '-fecha_registro']
        verbose_name        = 'Comisión por boleta'
        verbose_name_plural = 'Comisiones por boleta'

    def __str__(self):
        return f"{self.get_entidad_display()} ${self.monto_por_boleta}/boleta desde {self.vigente_desde:%d/%m/%Y}"

    @classmethod
    def vigente(cls, entidad, fecha):
        """La fila que rige para esa entidad en esa fecha, o None si no hay ninguna."""
        if fecha is None:
            return None
        return (cls.objects.filter(entidad=entidad, vigente_desde__lte=fecha)
                .order_by('-vigente_desde', '-fecha_registro').first())


# ─────────────────────────────────────────────────────────────
# GANANCIAS (adicionales)
#
# El "adicional" cobrado en cada ItemCobro (monto_adicional) es la
# ganancia propia del negocio, separada de lo que hay que depositar
# a PagoFácil/RapiPago. Se va acumulando en un pozo único (no se
# reinicia por ciclo, a diferencia de los depósitos) del que se
# retira plata para gastos/adelantos a empleados. GastoGanancia
# registra cada retiro: quién lo usó y para qué, para poder
# descontarlo del total ganado.
# ─────────────────────────────────────────────────────────────

class GastoGanancia(models.Model):
    fecha          = models.DateField(default=timezone.localdate,
                         help_text="Fecha en que se entregó/usó el dinero")
    persona        = models.CharField(
                         max_length=150,
                         help_text="Quién lo usó. Texto libre: puede ser un usuario del "
                                   "sistema o simplemente el nombre de una persona.")
    motivo         = models.CharField(max_length=300, help_text="Para qué se usó")
    monto          = models.DecimalField(max_digits=12, decimal_places=2)
    observaciones  = models.TextField(blank=True)
    registrado_por = models.ForeignKey(
                         'core.Usuario', on_delete=models.SET_NULL,
                         null=True, related_name='gastos_ganancias_registrados')
    fecha_registro = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-fecha_registro']
        verbose_name        = 'Gasto de ganancias'
        verbose_name_plural = 'Gastos de ganancias'

    def __str__(self):
        return f"Gasto ${self.monto} — {self.persona} — {self.fecha:%d/%m/%Y}"


# ─────────────────────────────────────────────────────────────
# GASTOS DEL NEGOCIO
#
# Lo que se gasta para que el negocio funcione (rollos térmicos, resmas,
# impuestos municipales, luz, internet...). En el balance del mes se
# restan de la ganancia por adicionales. Si se pagó con el efectivo de la
# caja del turno abierto, el gasto crea su propio retiro de caja (campo
# 'retiro') para que el cierre del turno cuadre; ese retiro solo se
# modifica o elimina desde el gasto.
# ─────────────────────────────────────────────────────────────

class GastoNegocio(models.Model):
    CATEGORIAS = [
        ('insumos',       'Insumos (rollos térmicos, resmas, tinta)'),
        ('libreria',      'Librería y oficina'),
        ('impuestos',     'Impuestos y tasas (municipales, ARCA, IIBB)'),
        ('servicios',     'Servicios (luz, agua, internet, teléfono)'),
        ('alquiler',      'Alquiler y expensas'),
        ('mantenimiento', 'Mantenimiento y reparaciones'),
        ('limpieza',      'Limpieza'),
        ('comisiones',    'Comisiones y gastos bancarios'),
        ('otros',         'Otros'),
    ]
    MEDIO_CAJA          = 'caja'
    MEDIO_EFECTIVO      = 'efectivo'
    MEDIO_TRANSFERENCIA = 'transferencia'
    MEDIO_TARJETA       = 'tarjeta'
    MEDIOS = [
        (MEDIO_CAJA,          'Efectivo de la caja del turno'),
        (MEDIO_EFECTIVO,      'Efectivo de otro lado (ganancias guardadas, del dueño)'),
        (MEDIO_TRANSFERENCIA, 'Transferencia / débito automático'),
        (MEDIO_TARJETA,       'Tarjeta'),
    ]

    fecha          = models.DateField(default=timezone.localdate, help_text="Fecha del gasto")
    categoria      = models.CharField(max_length=20, choices=CATEGORIAS, default='otros')
    descripcion    = models.CharField(max_length=200, help_text="Qué se compró o pagó")
    monto          = models.DecimalField(max_digits=12, decimal_places=2)
    medio_pago     = models.CharField(max_length=20, choices=MEDIOS, default=MEDIO_EFECTIVO)
    proveedor      = models.CharField(max_length=150, blank=True)
    comprobante    = models.CharField(max_length=100, blank=True, help_text="N° de factura o ticket")
    observaciones  = models.TextField(blank=True)
    retiro         = models.OneToOneField(RetiroCaja, on_delete=models.SET_NULL, null=True, blank=True,
                                          related_name='gasto_negocio',
                                          help_text="Retiro de caja creado al pagarlo con la caja del turno")
    registrado_por = models.ForeignKey('core.Usuario', on_delete=models.SET_NULL, null=True,
                                       related_name='gastos_negocio_registrados')
    fecha_registro = models.DateTimeField(auto_now_add=True)
    modificado_por = models.ForeignKey('core.Usuario', on_delete=models.SET_NULL, null=True, blank=True,
                                       related_name='gastos_negocio_modificados')
    fecha_modificacion = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-fecha', '-fecha_registro']
        verbose_name        = 'Gasto del negocio'
        verbose_name_plural = 'Gastos del negocio'

    def __str__(self):
        return f"{self.get_categoria_display()} ${self.monto} — {self.descripcion[:40]} ({self.fecha:%d/%m/%Y})"


# ─────────────────────────────────────────────────────────────
# EXTRACCIÓN CUBIERTA CON CAJA GRANDE
#
# Cuando una extracción (ItemCobro de familia EX) es más grande que el
# efectivo disponible en la caja del turno en ese momento, el faltante se
# cubre con el efectivo de Caja Grande (ver views_cobros._verificar_
# extraccion_caja_grande). Cada vez que eso pasa queda un registro acá
# para poder auditar/rastrear cuánto y cuándo se usó Caja Grande para
# tapar un faltante de caja diaria.
# ─────────────────────────────────────────────────────────────

class ExtraccionCajaGrande(models.Model):
    cobro   = models.ForeignKey(Cobro, on_delete=models.CASCADE,
                                 related_name='extracciones_caja_grande')
    turno   = models.ForeignKey(Turno, on_delete=models.CASCADE,
                                 related_name='extracciones_caja_grande')
    monto   = models.DecimalField(max_digits=12, decimal_places=2,
                 help_text="Cuánto de la extracción se cubrió con el efectivo de Caja Grande "
                           "(no el total de la extracción, solo la parte que faltaba en la caja del turno)")
    efectivo_turno_antes = models.DecimalField(max_digits=12, decimal_places=2,
                 help_text="Efectivo esperado del turno justo antes de esta extracción")
    fecha   = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha']
        verbose_name        = 'Extracción cubierta con Caja Grande'
        verbose_name_plural = 'Extracciones cubiertas con Caja Grande'

    def __str__(self):
        return f"Caja Grande usada ${self.monto} — Cobro #{self.cobro_id} (Turno #{self.turno.numero})"