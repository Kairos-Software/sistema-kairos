"""Paginación común para los listados (core/templates/core/_paginacion.html).

Uso en una vista:
    pagina = paginar(request, qs)            # 25 por página (?por=50|100)
    contexto = {'pagina': pagina, ...}
y en la plantilla:
    {% include 'core/_paginacion.html' with pagina=pagina etiqueta='cobros' %}
"""
from django.core.paginator import Paginator

POR_PAGINA = 25
OPCIONES_POR_PAGINA = (25, 50, 100)


def _por_pagina(request, por_defecto, opciones):
    try:
        valor = int(request.GET.get('por') or 0)
    except (TypeError, ValueError):
        valor = 0
    return valor if valor in opciones else por_defecto


def numeros_visibles(actual, total, alrededor=2):
    """[1, None, 4, 5, 6, 7, 8, None, 20]: None es un "…"."""
    if total <= 1:
        return [1] if total else []
    paginas = {1, total, *range(max(1, actual - alrededor), min(total, actual + alrededor) + 1)}
    salida, anterior = [], 0
    for n in sorted(paginas):
        if n - anterior == 2:
            salida.append(n - 1)          # un solo número salteado: se muestra
        elif n - anterior > 2:
            salida.append(None)
        salida.append(n)
        anterior = n
    return salida


def paginar(request, qs, por_pagina=POR_PAGINA, opciones=OPCIONES_POR_PAGINA):
    """Devuelve la página pedida (?page=) con lo que necesita la plantilla.

    Atributos agregados a la página:
      qs           querystring actual sin 'page' (mantiene filtros y ?por=)
      qs_sin_por   querystring sin 'page' ni 'por' (para elegir cuántos ver)
      numeros      números a mostrar (None = "…")
      por_pagina, opciones_por
    """
    opciones = tuple(opciones) if opciones else ()
    por = _por_pagina(request, por_pagina, opciones) if opciones else por_pagina
    pagina = Paginator(qs, por).get_page(request.GET.get('page') or 1)

    params = request.GET.copy()
    params.pop('page', None)
    pagina.qs = params.urlencode()
    params.pop('por', None)
    pagina.qs_sin_por = params.urlencode()
    total = pagina.paginator.num_pages
    # 'lejos': números a 2 de la actual, que en el celular se ocultan para que
    # la barra entre en un renglón.
    pagina.numeros = [
        {'n': n, 'lejos': n is not None and n not in (1, total) and abs(n - pagina.number) > 1}
        for n in numeros_visibles(pagina.number, total)
    ]
    pagina.por_pagina = por
    pagina.opciones_por = opciones if opciones and pagina.paginator.count > min(opciones) else ()
    return pagina
