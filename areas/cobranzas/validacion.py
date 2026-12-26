"""
validacion.py
Lectura segura de lo que llega del navegador en las vistas de cobranzas.

Antes cada vista parseaba a mano y muchos casos terminaban en error 500:
un JSON que no es un objeto, un campo en null (``.strip()`` sobre None),
una fecha con formato correcto pero imposible (2026-02-30), un monto
"Infinity" o "1e20" que no entra en la columna, un id con letras...
Estas funciones nunca lanzan excepciones inesperadas: devuelven None /
'' o lanzan DatoInvalido con un mensaje para mostrarle al usuario.
"""
import json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.http import JsonResponse
from django.utils.dateparse import parse_date

CENT = Decimal('0.01')
# DecimalField(max_digits=12, decimal_places=2) → hasta 9.999.999.999,99
MONTO_MAXIMO = Decimal('9999999999.99')


class DatoInvalido(ValueError):
    """Dato mal cargado, con un mensaje listo para mostrarle al usuario."""


def cargar_json(request):
    """
    (data, None) si el cuerpo es un objeto JSON; si no, (None, respuesta 400).
    Uso:
        data, error = cargar_json(request)
        if error:
            return error
    """
    try:
        data = json.loads(request.body)
    except ValueError:   # JSONDecodeError y UnicodeDecodeError
        return None, JsonResponse({'error': 'JSON inválido.'}, status=400)
    if not isinstance(data, dict):
        return None, JsonResponse({'error': 'JSON inválido.'}, status=400)
    return data, None


def texto(valor) -> str:
    """Texto sin espacios de los costados. None → ''. Números → su texto."""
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


def lista_ids(valor):
    """
    Lista de ids enteros, o None si no es una lista de números. (Antes un
    texto "123" se recorría letra por letra y borraba los ids 1, 2 y 3.)
    """
    if not isinstance(valor, list):
        return None
    ids = [entero(i) for i in valor]
    if any(i is None for i in ids):
        return None
    return ids


def controlar_largo(modelo, campo: str, valor: str, nombre: str = None) -> str:
    """Lanza DatoInvalido si el texto no entra en la columna (antes: error 500)."""
    max_len = modelo._meta.get_field(campo).max_length
    if max_len and len(valor) > max_len:
        raise DatoInvalido(f'{nombre or campo.capitalize()}: es demasiado largo '
                           f'(máximo {max_len} caracteres).')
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


def fecha_filtro(valor) -> str:
    """
    Para filtros GET: 'AAAA-MM-DD' si la fecha es válida, '' si no (el filtro
    se ignora en vez de romper la página).
    """
    f = fecha_segura(valor)
    return f.isoformat() if f else ''


def numero_filtro(valor):
    """Para filtros GET de montos: Decimal finito, o None si no es un número."""
    valor = texto(valor).replace(',', '.')
    if not valor:
        return None
    try:
        d = Decimal(valor)
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite() or abs(d) > MONTO_MAXIMO:
        return None
    return d


def parse_monto(valor, nombre: str, *, minimo=Decimal('0'), estricto_positivo=False) -> Decimal:
    """
    Monto con 2 decimales que entra en la columna. Vacío/None = 0.
    Lanza DatoInvalido si no es un número, es infinito, es negativo (o 0 con
    estricto_positivo) o es demasiado grande.
    """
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
    if d < minimo:
        raise DatoInvalido(f'{nombre}: no puede ser negativo.')
    if d > MONTO_MAXIMO:
        raise DatoInvalido(f'{nombre}: el monto es demasiado grande.')
    d = d.quantize(CENT, rounding=ROUND_HALF_UP)
    if estricto_positivo and d <= 0:
        raise DatoInvalido(f'{nombre}: tiene que ser mayor a cero.')
    return d


def error_400(e) -> JsonResponse:
    return JsonResponse({'error': str(e)}, status=400)
