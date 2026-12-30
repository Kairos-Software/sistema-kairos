"""
consulta_publica.py
"Consultá tu cuenta" del sitio público: el cliente se identifica con lo que
tenga a mano y ve, de todas las áreas, lo que tiene contratado y su estado.

Todas las áreas comparten el mismo Cliente, pero cada una le da su propio
número al cliente:

    DNI del titular ............ 30111222 / 30.111.222       (todas las áreas)
    N.º de cliente ............. GK-000123-AA                (ficha general)
    N.º de cliente de Internet . CRKI-000045 / CRKI45        (Internet)
    Familia (Servicio técnico) . FAMILIALOPEZ / FAMILIALOPEZ2 / Familia López
    N.º de grupo familiar ...... FAM-000012 / FAM12          (varios clientes en un mismo terreno)
    Apellido y nombre completo . Pérez Juan / Juan Pérez
    Apellido de la familia ..... Familia López / López

Seguridad
─────────
El DNI alcanza por sí solo (es lo que el titular sabe). Los números son
correlativos y un nombre lo puede saber cualquiera, así que con ellos se pide
además verificar con los últimos 3 números del DNI del titular (o de algún
integrante, si es una familia). Nunca se dice cuál de los dos datos falló, y
cada IP tiene un tope de consultas fallidas.

Agregar un área nueva es sumar una
función a `SECCIONES` que reciba el cliente y devuelva su bloque.
"""
import re
import unicodedata
from decimal import Decimal

from django.core.cache import cache
from django.db.models import Value
from django.db.models.functions import Replace

from .models import Cliente, GrupoFamiliar, ServicioContratado

CERO = Decimal('0.00')

# ── Tope de intentos fallidos por IP ─────────────────────────────
MAX_FALLIDOS = 8
VENTANA_SEG = 15 * 60

VERIFICACION_LARGO = 3

TIPO_DNI, TIPO_CLIENTE, TIPO_INTERNET, TIPO_FAMILIA, TIPO_NOMBRE = (
    'dni', 'cliente', 'internet', 'familia', 'nombre')

TIPOS_NOMBRE = {
    TIPO_DNI: 'DNI',
    TIPO_CLIENTE: 'N.º de cliente',
    TIPO_INTERNET: 'N.º de cliente de Internet',
    TIPO_FAMILIA: 'Familia',
    TIPO_NOMBRE: 'Apellido y nombre o familia',
}

# Lo que se puede ingresar, para mostrarlo en el sitio.
IDENTIFICADORES = [
    {'clave': TIPO_DNI, 'nombre': 'DNI del titular', 'ejemplo': '30111222', 'areas': 'Todas las áreas'},
    {'clave': TIPO_INTERNET, 'nombre': 'N.º de cliente de Internet', 'ejemplo': 'CRKI-000045',
     'areas': 'Internet'},
    {'clave': TIPO_FAMILIA, 'nombre': 'Familia', 'ejemplo': 'FAMILIALOPEZ · FAMILIALOPEZ2',
     'areas': 'Servicio técnico'},
    {'clave': TIPO_NOMBRE, 'nombre': 'Apellido y nombre completo', 'ejemplo': 'Pérez Juan Carlos',
     'areas': 'Todas las áreas'},
    {'clave': TIPO_CLIENTE, 'nombre': 'N.º de cliente Kairos', 'ejemplo': 'GK-000123-AA',
     'areas': 'Todas las áreas'},
]

_RE_DNI = re.compile(r'^\d{6,9}$')
_RE_GK = re.compile(r'^GK-?(\d{1,6})-?([A-Z]{2})$')
_RE_CRKI = re.compile(r'^(?:CRKI|INT)-?(\d{1,9})$')
_RE_FAM = re.compile(r'^FAM(?:ILIA)?-?(\d{1,9})$')
# Familia de Servicio técnico: FAMILIA + apellido (+ número si hay más de una).
_RE_FAMILIA = re.compile(r'^FAMILIA([A-Z]+)(\d*)$')


class ConsultaBloqueada(Exception):
    """Demasiados intentos fallidos desde esta IP."""


def normalizar_texto(texto):
    """minúsculas, sin acentos ni signos, espacios simples."""
    texto = unicodedata.normalize('NFKD', texto or '')
    texto = ''.join(c for c in texto if not unicodedata.combining(c)).lower()
    return ' '.join(re.sub(r'[^a-z0-9ñ ]+', ' ', texto).split())


def solo_digitos(texto):
    return re.sub(r'\D', '', texto or '')


def identificar(dato):
    """
    (tipo, valor normalizado). `tipo` es None si el dato no sirve
    (vacío, muy corto, o un nombre de una sola palabra).
    """
    crudo = (dato or '').strip()
    compacto = re.sub(r'[\s.]+', '', crudo).upper()
    if not compacto:
        return None, ''
    if _RE_DNI.match(compacto):
        return TIPO_DNI, compacto
    m = _RE_GK.match(compacto)
    if m:
        return TIPO_CLIENTE, f'GK-{int(m.group(1)):06d}-{m.group(2)}'
    m = _RE_CRKI.match(compacto)
    if m:
        return TIPO_INTERNET, int(m.group(1))
    m = _RE_FAM.match(compacto)
    if m:
        return TIPO_FAMILIA, int(m.group(1))
    sin_signos = re.sub(r'[^A-Z0-9]', '', normalizar_texto(crudo).upper())
    if _RE_FAMILIA.match(sin_signos):
        return TIPO_FAMILIA, sin_signos
    texto = normalizar_texto(crudo)
    if texto.startswith('familia '):
        texto = texto[len('familia '):]
    if len(texto) >= 3 and not texto.isdigit():
        return TIPO_NOMBRE, texto
    return None, ''


def pide_verificacion(tipo):
    return tipo not in (None, TIPO_DNI)


# ── Búsqueda ─────────────────────────────────────────────────────

def _dni_limpio_qs():
    """Clientes con el DNI sin puntos ni espacios en `dni_limpio`."""
    return Cliente.objects.annotate(dni_limpio=Replace(Replace('dni', Value('.'), Value('')),
                                                       Value(' '), Value('')))


def _por_nombre(texto):
    """Personas cuyo nombre + apellido coincide completo (en cualquier orden),
    o empresas por razón social / nombre comercial."""
    palabras = texto.split()
    clave = sorted(palabras)
    ids = []
    filas = Cliente.objects.values_list('pk', 'tipo', 'nombre', 'apellido', 'razon_social', 'nombre_comercial')
    for pk, tipo, nombre, apellido, razon, comercial in filas:
        if tipo == 'empresa':
            if texto in (normalizar_texto(razon), normalizar_texto(comercial)):
                ids.append(pk)
        elif len(palabras) >= 2 and sorted(normalizar_texto(f'{nombre} {apellido}').split()) == clave:
            ids.append(pk)
    return ids


def _familias_por_apellido(texto):
    return [g.pk for g in GrupoFamiliar.objects.only('pk', 'apellido_referencia')
            if normalizar_texto(g.apellido_referencia) == texto]


def _dni_termina(cliente, verificacion):
    dni = solo_digitos(cliente.dni)
    return len(dni) >= VERIFICACION_LARGO and dni.endswith(verificacion)


def buscar(tipo, valor, verificacion=''):
    """
    Devuelve (clientes, familia). `familia` es el GrupoFamiliar cuando la
    consulta fue por familia. Lista vacía si no hay coincidencia o si la
    verificación no corresponde (sin decir cuál falló).
    """
    verificacion = solo_digitos(verificacion)
    if tipo == TIPO_DNI:
        return list(_dni_limpio_qs().filter(dni_limpio=valor).order_by('pk')), None

    if len(verificacion) != VERIFICACION_LARGO:
        return [], None

    if tipo == TIPO_CLIENTE:
        candidatos = list(Cliente.objects.filter(codigo__iexact=valor))
    elif tipo == TIPO_INTERNET:
        from areas.internet.models import PREFIJO_ABONADO
        numeros = [f'{PREFIJO_ABONADO}-{valor:06d}', f'INT-{valor:06d}']
        candidatos = list(Cliente.objects.filter(abonados_internet__numero__in=numeros).distinct())
    elif tipo == TIPO_FAMILIA and isinstance(valor, int):
        grupo = GrupoFamiliar.objects.filter(codigo=f'FAM-{valor:06d}').first()
        return _familia_verificada([grupo.pk] if grupo else [], verificacion)
    elif tipo == TIPO_FAMILIA:
        return _familia_tecnico(valor, verificacion)
    elif tipo == TIPO_NOMBRE:
        candidatos = list(Cliente.objects.filter(pk__in=_por_nombre(valor)))
        verificados = [c for c in candidatos if _dni_termina(c, verificacion)]
        if verificados:
            return verificados, None
        # Si no es una persona, puede ser el apellido de una familia.
        return _familia_verificada(_familias_por_apellido(valor), verificacion)
    else:
        return [], None

    return [c for c in candidatos if _dni_termina(c, verificacion)], None


def _familia_tecnico(codigo, verificacion):
    """
    FAMILIALOPEZ2 → ese cliente. Si escribió FAMILIALOPEZ y hay varias
    (FAMILIALOPEZ, FAMILIALOPEZ2…), el DNI del titular dice cuál es. Si no hay
    ninguna ficha, se prueba con el apellido de un grupo familiar.
    """
    from areas.tecnico.models import FichaTecnica
    m = _RE_FAMILIA.match(codigo)
    base = f'FAMILIA{m.group(1)}'
    if m.group(2):          # con número: esa familia y ninguna otra
        candidatas = FichaTecnica.objects.filter(familia=codigo)
    else:                   # sin número: cualquiera de las FAMILIALOPEZ, FAMILIALOPEZ2…
        candidatas = FichaTecnica.objects.filter(familia__regex=rf'^{base}[0-9]*$')
    clientes = [f.cliente for f in candidatas.select_related('cliente').order_by('familia')
                if _dni_termina(f.cliente, verificacion)]
    if clientes:
        return clientes, None
    apellido = m.group(1).lower()
    grupos = [g.pk for g in GrupoFamiliar.objects.only('pk', 'apellido_referencia')
              if normalizar_texto(g.apellido_referencia).replace(' ', '') == apellido]
    return _familia_verificada(grupos, verificacion)


def _familia_verificada(grupo_ids, verificacion):
    """La primera familia en la que algún integrante tiene un DNI que termina así."""
    for grupo in GrupoFamiliar.objects.filter(pk__in=grupo_ids).order_by('pk'):
        miembros = list(grupo.clientes.order_by('unidad_habitacional', 'apellido', 'nombre'))
        if any(_dni_termina(c, verificacion) for c in miembros):
            return miembros, grupo
    return [], None


# ── Tope por IP ──────────────────────────────────────────────────

def ip_de(request):
    """IP del visitante. Detrás de nginx, REMOTE_ADDR es 127.0.0.1 y la real
    viene en X-Real-IP / X-Forwarded-For (las pone nuestro propio proxy)."""
    remota = request.META.get('REMOTE_ADDR', '')
    if remota in ('127.0.0.1', '::1', ''):
        real = (request.META.get('HTTP_X_REAL_IP') or
                request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0]).strip()
        if real:
            return real
    return remota or 'desconocida'


def _clave_ip(ip):
    return f'consulta_publica:fallidos:{ip}'


def controlar_tope(ip):
    if (cache.get(_clave_ip(ip)) or 0) >= MAX_FALLIDOS:
        raise ConsultaBloqueada()


def registrar_fallido(ip):
    clave = _clave_ip(ip)
    if not cache.add(clave, 1, VENTANA_SEG):
        try:
            cache.incr(clave)
        except ValueError:
            cache.set(clave, 1, VENTANA_SEG)


def limpiar_fallidos(ip):
    cache.delete(_clave_ip(ip))


# ── Ficha que ve el cliente ──────────────────────────────────────

def _pesos(valor):
    texto = f'{valor:,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')
    return f'$ {texto}'


def _seccion_internet(cliente):
    from areas.internet.servicios import portal_cliente
    abonados = portal_cliente(cliente)
    if not abonados:
        return None
    return {'clave': 'internet', 'nombre': 'Internet', 'abonados': abonados}


def _seccion_software(cliente):
    from areas.software.models import Instalacion
    items = [{'nombre': i.servicio.nombre, 'descripcion': i.descripcion, 'identificador': i.dominio,
              'estado': i.estado, 'estado_display': i.get_estado_display(), 'monto': ''}
             for i in Instalacion.objects.filter(cliente=cliente).select_related('servicio')]
    return items


def _servicios_contratados(cliente):
    """ServicioContratado cargado desde la ficha, agrupado por área."""
    grupos = {}
    for s in cliente.servicios_contratados.all():
        grupos.setdefault(s.area, []).append({
            'nombre': s.nombre, 'descripcion': s.descripcion, 'identificador': s.identificador,
            'estado': s.estado, 'estado_display': s.get_estado_display(),
            'monto': _pesos(s.monto_mensual) + ' / mes' if s.monto_mensual else '',
        })
    return grupos


def _seccion_asistencia(cliente):
    """Servicio técnico: equipos en el taller, saldo y último pago."""
    from areas.tecnico.servicios import resumen_publico
    return resumen_publico(cliente)


SECCIONES = [_seccion_internet, _seccion_asistencia]

ORDEN_AREAS = [ServicioContratado.AREA_COBRANZAS, ServicioContratado.AREA_INTERNET,
               ServicioContratado.AREA_SOFTWARE, ServicioContratado.AREA_OTRO]
NOMBRE_AREA = dict(ServicioContratado.AREAS)


def ficha_cliente(cliente):
    """Todo lo que el cliente ve de sí mismo, de todas las áreas."""
    secciones = {}
    for fn in SECCIONES:
        sec = fn(cliente)
        if sec:
            secciones[sec['clave']] = sec

    otros = _servicios_contratados(cliente)
    software = _seccion_software(cliente)
    if software:
        otros.setdefault(ServicioContratado.AREA_SOFTWARE, []).extend(software)
    servicios = [{'clave': a, 'nombre': NOMBRE_AREA[a], 'items': otros[a]} for a in ORDEN_AREAS if a in otros]

    internet = secciones.get('internet', {}).get('abonados', [])
    asistencia = secciones.get('asistencia')

    saldo = sum((a['saldo'] for a in internet if a['saldo'] > 0), CERO)
    if asistencia and asistencia['saldo'] > 0:
        saldo += asistencia['saldo']
    vencida = sum((a['deuda_vencida'] for a in internet), CERO)
    pagos = [a['ultimo_pago'] for a in internet if a['ultimo_pago']]
    if asistencia and asistencia['ultimo_pago']:
        pagos.append(asistencia['ultimo_pago'])
    ultimo_pago = max(pagos, key=lambda p: p['fecha']) if pagos else None
    vencimientos = [a['proximo_vencimiento'] for a in internet if a['proximo_vencimiento']]
    proximo = min(vencimientos, key=lambda v: v['fecha']) if vencimientos else None

    activos = (sum(1 for a in internet if a['estado'] == 'activo') +
               sum(1 for g in servicios for s in g['items'] if s['estado'] == 'activo'))

    identificaciones = [('N.º de cliente', cliente.codigo)]
    identificaciones += [('Internet', a['numero']) for a in internet if a['numero']]
    if asistencia and asistencia['familia']:
        identificaciones.append(('Familia', asistencia['familia']))
    if cliente.grupo_familiar_id and cliente.grupo_familiar.codigo:
        identificaciones.append(('Grupo familiar', cliente.grupo_familiar.codigo))

    return {
        'cliente': cliente,
        'nombre': cliente.get_nombre_display(),
        'codigo': cliente.codigo,
        'estado': cliente.estado,
        'estado_display': cliente.get_estado_display(),
        'familia': cliente.grupo_familiar.get_nombre_display() if cliente.grupo_familiar_id else '',
        'unidad': cliente.unidad_habitacional,
        'identificaciones': identificaciones,
        'resumen': {
            'saldo': saldo,
            'saldo_display': _pesos(saldo),
            'al_dia': saldo <= 0,
            'deuda_vencida': vencida,
            'deuda_vencida_display': _pesos(vencida),
            'ultimo_pago': ultimo_pago,
            'proximo_vencimiento': proximo,
            'servicios_activos': activos,
            'equipos_taller': asistencia['en_taller'] if asistencia else 0,
        },
        'internet': internet,
        'asistencia': asistencia,
        'servicios': servicios,
        'vacia': not (internet or servicios or (asistencia and asistencia['equipos'])),
    }
