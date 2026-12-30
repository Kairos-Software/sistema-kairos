"""Resumen gráfico de los historiales (core/templates/core/_resumen_periodo.html)."""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Max, Sum
from django.db.models.functions import TruncDate

MAX_BARRAS = 60


def pesos(valor):
    """$ 1.234.567,89 (formato argentino)."""
    valor = Decimal(valor or 0)
    entero, _, dec = f'{abs(valor):,.2f}'.partition('.')
    return f"{'-' if valor < 0 else ''}$ {entero.replace(',', '.')},{dec}"


def serie_diaria(qs, campo_fecha, campo_monto, es_fecha_hora=True):
    """[(fecha, total)] de los últimos MAX_BARRAS días con movimiento, con los días vacíos en 0."""
    base = qs.order_by()
    # Solo los últimos MAX_BARRAS días (desde la última fecha con datos): no se
    # agrupa todo el historial para dibujar el gráfico.
    ultima = base.aggregate(_u=Max(campo_fecha))['_u']
    if ultima is None:
        return []
    base = base.filter(**{f'{campo_fecha}__gte': ultima - timedelta(days=MAX_BARRAS)})
    expr = TruncDate(campo_fecha) if es_fecha_hora else None
    if expr is not None:
        filas = base.annotate(_dia=expr).values('_dia').annotate(_t=Sum(campo_monto)).values_list('_dia', '_t')
    else:
        filas = base.values(campo_fecha).annotate(_t=Sum(campo_monto)).values_list(campo_fecha, '_t')
    totales = {}
    for dia, total in filas:
        if dia is not None:
            totales[dia] = totales.get(dia, Decimal(0)) + (total or 0)
    if not totales:
        return []
    fin = max(totales)
    inicio = max(min(totales), fin - timedelta(days=MAX_BARRAS - 1))
    dias = []
    d = inicio
    while d <= fin:
        dias.append((d, totales.get(d, Decimal(0))))
        d += timedelta(days=1)
    return dias


def armar_resumen(tarjetas, serie=None, titulo_grafico='Total por día'):
    """tarjetas: [(etiqueta, texto)]; serie: [(fecha, total)]."""
    barras = []
    if serie:
        maximo = max((t for _, t in serie), default=0) or 1
        barras = [{'etiqueta': f'{d:%d/%m}', 'texto': pesos(t), 'alto': round(float(t) / float(maximo) * 100, 1)}
                  for d, t in serie]
    if len(serie or []) >= MAX_BARRAS:
        titulo_grafico = f'{titulo_grafico} (últimos {MAX_BARRAS} días)'
    return {'tarjetas': tarjetas, 'barras': barras, 'titulo_grafico': titulo_grafico}
