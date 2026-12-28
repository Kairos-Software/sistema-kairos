import json
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django import template
from django.utils import timezone

register = template.Library()


def _formatear(valor, decimales):
    try:
        d = Decimal(str(valor if valor is not None else 0))
    except (InvalidOperation, ValueError):
        return str(valor)
    negativo = d < 0
    texto = f'{abs(d):,.{decimales}f}'                         # 1,234.56
    texto = texto.replace(',', 'X').replace('.', ',').replace('X', '.')   # 1.234,56
    return ('-' if negativo else '') + texto


@register.filter
def pesos(valor):
    """$ 12.345,67 (formato argentino, sin depender del idioma activo)."""
    return '$ ' + _formatear(valor, 2)


@register.filter
def pesos0(valor):
    """$ 12.346 — para indicadores."""
    return '$ ' + _formatear(valor, 0)


@register.filter
def numero(valor):
    return _formatear(valor, 0)


@register.filter
def json_campos(obj, campos):
    """
    JSON con los campos pedidos de un objeto, para precargar un modal de
    edición: data-json="{{ plan|json_campos:'pk,nombre,precio_mensual' }}".
    Decimales y fechas van en formato de input (punto decimal, AAAA-MM-DD).
    """
    datos = {}
    for campo in campos.split(','):
        campo = campo.strip()
        if not campo:
            continue
        clave = campo
        if campo.endswith('_id') or campo == 'pk':
            valor = getattr(obj, campo, None)
        else:
            valor = getattr(obj, campo, None)
            if hasattr(valor, 'pk'):
                valor = valor.pk
        if isinstance(valor, Decimal):
            valor = format(valor, 'f')
        elif isinstance(valor, datetime):
            valor = timezone.localtime(valor).strftime('%Y-%m-%dT%H:%M') if timezone.is_aware(valor) else valor.strftime('%Y-%m-%dT%H:%M')
        elif isinstance(valor, date):
            valor = valor.isoformat()
        datos['tecnico' if clave == 'tecnico_id' else clave] = valor
    return json.dumps(datos, ensure_ascii=False)


@register.filter
def absoluto(valor):
    try:
        return abs(valor)
    except TypeError:
        return valor


@register.filter
def nombre_usuario(usuario, vacio='Sin asignar'):
    """Nombre y apellido del usuario, su username, o 'Sin asignar' si es None."""
    if not usuario:
        return vacio
    nombre = f'{usuario.first_name or ""} {usuario.last_name or ""}'.strip()
    return nombre or usuario.username


@register.filter
def hace(fecha):
    """'hace 5 min', 'hace 3 h', 'hace 2 días' (en español, sin depender del idioma activo)."""
    if not fecha:
        return ''
    seg = int((timezone.now() - fecha).total_seconds())
    if seg < 60:
        return 'recién'
    if seg < 3600:
        return f'hace {seg // 60} min'
    if seg < 86400:
        return f'hace {seg // 3600} h'
    dias = seg // 86400
    return f'hace {dias} día{"s" if dias != 1 else ""}'


@register.inclusion_tag('internet/_modal_cliente_rapido.html', takes_context=True)
def modal_cliente_rapido(context):
    """Ventana flotante de alta de cliente (solo si el usuario puede crear clientes)."""
    from ..forms import CONDICIONES_IVA, ClienteRapidoForm   # import local: evita ciclos al cargar la app
    return {'form': ClienteRapidoForm(auto_id='cr_%s', initial={'tipo': 'persona'}),
            'condiciones_iva': CONDICIONES_IVA, 'request': context.get('request')}
