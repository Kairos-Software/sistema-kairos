"""
validacion.py
Lectura segura de lo que llega del navegador en las vistas de Internet
(mismo criterio que areas/cobranzas/validacion.py en la rama de correcciones
de cobranzas: nunca un error 500 por un dato mal cargado).

Un campo en null, una fecha imposible (2026-02-30), un monto "Infinity" o
"1e20", un id con letras: estas funciones devuelven None / '' o lanzan
DatoInvalido con un mensaje listo para mostrarle al usuario.
"""
import json
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

CENT = Decimal('0.01')
# DecimalField(max_digits=12, decimal_places=2) → hasta 9.999.999.999,99
MONTO_MAXIMO = Decimal('9999999999.99')


class DatoInvalido(ValueError):
    """Dato mal cargado, con un mensaje listo para mostrarle al usuario."""


def cargar_json(request):
    """(data, None) si el cuerpo es un objeto JSON; si no, (None, respuesta 400)."""
    try:
        data = json.loads(request.body)
    except ValueError:
        return None, JsonResponse({'error': 'JSON inválido.'}, status=400)
    if not isinstance(data, dict):
        return None, JsonResponse({'error': 'JSON inválido.'}, status=400)
    return data, None


def texto(valor) -> str:
    """Texto sin espacios de los costados. None → ''."""
    if valor is None:
        return ''
    return str(valor).strip()


def entero(valor):
    """int, o None si no es un número entero."""
    if isinstance(valor, bool):
        return None
    try:
        return int(str(valor).strip())
    except (TypeError, ValueError):
        return None


def controlar_largo(modelo, campo: str, valor: str, nombre: str = None) -> str:
    """Lanza DatoInvalido si el texto no entra en la columna."""
    max_len = modelo._meta.get_field(campo).max_length
    if max_len and len(valor) > max_len:
        raise DatoInvalido(f'{nombre or campo.capitalize()}: es demasiado largo '
                           f'(máximo {max_len} caracteres).')
    return valor


def opcion(valor, choices, nombre: str) -> str:
    """Valor de una lista de opciones (choices de Django) o DatoInvalido."""
    valor = texto(valor)
    if valor not in {c for c, _ in choices}:
        raise DatoInvalido(f'{nombre}: opción inválida.')
    return valor


def fecha_segura(valor):
    """date, o None si está vacía, mal escrita o es imposible (2026-02-30)."""
    valor = texto(valor)
    if not valor:
        return None
    try:
        return parse_date(valor)
    except ValueError:
        return None


def fecha_hora_segura(valor):
    """datetime con zona horaria, o None si está vacía o es inválida."""
    valor = texto(valor)
    if not valor:
        return None
    try:
        dt = parse_datetime(valor)
    except ValueError:
        return None
    if dt is None:
        return None
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt)
    return dt


def fecha_filtro(valor) -> str:
    """Para filtros GET: 'AAAA-MM-DD' si es válida, '' si no (el filtro se ignora)."""
    f = fecha_segura(valor)
    return f.isoformat() if f else ''


def mes_filtro(valor):
    """'AAAA-MM' → date del primer día, o None."""
    valor = texto(valor)
    try:
        return datetime.strptime(valor, '%Y-%m').date()
    except ValueError:
        return None


def parse_monto(valor, nombre: str, *, estricto_positivo=False) -> Decimal:
    """Monto con 2 decimales que entra en la columna. Vacío/None = 0."""
    if valor in (None, ''):
        valor = 0
    if isinstance(valor, bool):
        raise DatoInvalido(f'{nombre}: no es un número válido.')
    try:
        d = Decimal(str(valor).strip().replace(',', '.'))
    except (InvalidOperation, ValueError, TypeError):
        raise DatoInvalido(f'{nombre}: no es un número válido.')
    if not d.is_finite():
        raise DatoInvalido(f'{nombre}: no es un número válido.')
    if d < 0:
        raise DatoInvalido(f'{nombre}: no puede ser negativo.')
    if d > MONTO_MAXIMO:
        raise DatoInvalido(f'{nombre}: el monto es demasiado grande.')
    d = d.quantize(CENT, rounding=ROUND_HALF_UP)
    if estricto_positivo and d <= 0:
        raise DatoInvalido(f'{nombre}: tiene que ser mayor a cero.')
    return d


def error_400(e) -> JsonResponse:
    return JsonResponse({'error': str(e)}, status=400)


def errores_form(form) -> JsonResponse:
    """Errores de un ModelForm en el formato que espera internet.js."""
    return JsonResponse({'success': False, 'errors': form.errors}, status=400)
