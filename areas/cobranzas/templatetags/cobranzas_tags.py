from django import template

from core.resumen import pesos as _pesos

register = template.Library()


@register.filter
def pesos(valor):
    """$ 1.234.567,89 (formato argentino)."""
    return _pesos(valor)
