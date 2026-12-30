from django import template

from ..servicios import pesos as _pesos

register = template.Library()


@register.filter
def pesos(valor):
    """1234.5 → "$ 1.234,50" (vacío si no hay valor)."""
    if valor in (None, ''):
        return ''
    try:
        return _pesos(valor)
    except Exception:
        return ''


@register.filter
def cantidad(valor):
    """Decimal(2.00) → "2"; Decimal(1.50) → "1,5"."""
    if valor in (None, ''):
        return ''
    try:
        from decimal import Decimal
        texto = format(Decimal(valor).normalize(), 'f')
    except Exception:
        return str(valor)
    if '.' in texto:
        texto = texto.rstrip('0').rstrip('.')
    return texto.replace('.', ',')


@register.filter
def solo_digitos(valor):
    """Para armar enlaces wa.me / tel: con el número."""
    return ''.join(c for c in str(valor or '') if c.isdigit())


DIAS = ['lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado', 'domingo']
MESES = ['enero', 'febrero', 'marzo', 'abril', 'mayo', 'junio', 'julio', 'agosto', 'septiembre',
         'octubre', 'noviembre', 'diciembre']


@register.filter
def fecha_larga(fecha):
    """"miércoles 30 de diciembre" (el sistema corre en inglés: el filtro date diría Wednesday)."""
    if not fecha:
        return ''
    return f'{DIAS[fecha.weekday()]} {fecha.day} de {MESES[fecha.month - 1]}'
