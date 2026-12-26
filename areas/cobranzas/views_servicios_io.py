"""
views_servicios_io.py
Import / export reutilizable del catálogo de Servicio, en CSV.

Diseñado para que una carga con errores no deje la tabla a medio
importar: se valida el archivo completo antes de escribir nada, y
todo el upsert corre dentro de una única transacción atómica.
"""
import csv
import io
import re
from decimal import Decimal, InvalidOperation

from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.views import View

from core.permisos import chequear_permiso
from .models import Servicio
from .views import familia_desde_codigo

COLUMNAS_CSV = [
    'codigo', 'descripcion', 'monto', 'adicional_fijo', 'activo', 'proveedor',
    'familia', 'tipo_precio', 'rango_desde', 'rango_hasta',
]

_PATRON_CODIGO_NATURAL = re.compile(r'^([A-Za-zÁ-Úá-ú]*)(\d*)$')


def _clave_orden_natural(codigo: str):
    """
    Orden natural por prefijo alfabético + número (EX1, EX2, ..., EX10),
    en vez del orden alfabético puro de la DB (EX1, EX10, EX2, ...).
    Mismo criterio que cmpAlfaNum en gestion_servicios.js.
    """
    m = _PATRON_CODIGO_NATURAL.match(codigo or '')
    if not m:
        return (codigo or '', 0)
    letras, numero = m.groups()
    return (letras.upper(), int(numero) if numero else -1)


class ExportarServiciosCsvAjax(LoginRequiredMixin, View):
    def get(self, request):
        if not chequear_permiso(request.user, 'ver_servicios'):
            return JsonResponse({'error': 'Sin permiso'}, status=403)

        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = 'attachment; filename="servicios.csv"'
        # BOM + "sep=," → Excel (incluso en configuración regional es-AR/es-ES,
        # donde el separador de listas por defecto es ";") abre el archivo
        # respetando la coma como delimitador y separa bien las columnas.
        response.write('﻿sep=,\r\n')

        writer = csv.writer(response)
        writer.writerow(COLUMNAS_CSV)

        servicios = sorted(Servicio.objects.all(), key=lambda s: _clave_orden_natural(s.codigo))
        for s in servicios:
            writer.writerow([
                s.codigo, s.descripcion, s.monto, s.adicional_fijo,
                'SI' if s.activo else 'NO',
                s.proveedor, s.familia, s.tipo_precio,
                s.rango_desde if s.rango_desde is not None else '',
                s.rango_hasta if s.rango_hasta is not None else '',
            ])
        return response


class _ImportacionInvalida(Exception):
    def __init__(self, errores):
        super().__init__('importación inválida')
        self.errores = errores


def _tramos_superpuestos(familias) -> list:
    """Mensajes por cada par de tramos activos que se pisan, en esas familias."""
    errores = []
    for familia in sorted(f for f in familias if f):
        tramos = list(Servicio.objects.filter(
            activo=True, tipo_precio=Servicio.TIPO_RANGO, familia__iexact=familia,
        ).order_by('rango_desde', 'rango_hasta'))
        for a, b in zip(tramos, tramos[1:]):
            if b.rango_desde <= a.rango_hasta:
                errores.append(
                    f'{a.codigo} (${a.rango_desde:,.2f} a ${a.rango_hasta:,.2f}) se superpone con '
                    f'{b.codigo} (${b.rango_desde:,.2f} a ${b.rango_hasta:,.2f}).')
    return errores


def _parse_bool(valor: str) -> bool:
    return str(valor).strip().upper() in ('SI', 'TRUE', '1', 'YES', 'X')


def _parse_decimal(valor: str, campo: str, fila_num: int, errores: list):
    valor = (valor or '').strip().replace(',', '.')
    if valor == '':
        return None
    try:
        return Decimal(valor)
    except InvalidOperation:
        errores.append(f'Fila {fila_num}: "{campo}" no es un número válido ("{valor}").')
        return None


class ImportarServiciosCsvAjax(LoginRequiredMixin, View):
    def post(self, request):
        if not chequear_permiso(request.user, 'crear_servicios'):
            return JsonResponse({'error': 'Sin permiso'}, status=403)

        archivo = request.FILES.get('archivo')
        if not archivo:
            return JsonResponse({'error': 'No se recibió ningún archivo.'}, status=400)

        contenido = archivo.read()
        texto = None
        # Excel en configuración regional es-AR/es-ES guarda "CSV" por defecto
        # en Windows-1252 (ANSI), no UTF-8, salvo que el usuario elija
        # explícitamente "CSV UTF-8". Probamos los encodings más comunes.
        for encoding in ('utf-8-sig', 'cp1252', 'latin-1'):
            try:
                texto = contenido.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if texto is None:
            return JsonResponse({
                'error': 'No se pudo leer el archivo. Probá exportarlo de nuevo o guardarlo como "CSV UTF-8" desde Excel.'
            }, status=400)

        # Tolerar el "sep=," que agrega nuestro propio export (hint para Excel)
        # si el usuario reimporta el archivo tal cual lo exportó.
        if texto.lstrip().startswith('sep='):
            texto = texto.lstrip().split('\n', 1)[1] if '\n' in texto else ''

        # Detectar delimitador: Excel en configuración regional es-AR/es-ES
        # guarda CSV con ";" cuando el usuario edita y vuelve a guardar el
        # archivo, aunque nosotros exportemos con ",". Probamos ambos.
        try:
            delimitador = csv.Sniffer().sniff(texto.splitlines()[0], delimiters=',;').delimiter
        except (csv.Error, IndexError):
            delimitador = ','

        reader = csv.DictReader(io.StringIO(texto), delimiter=delimitador)
        columnas_faltantes = {'codigo', 'descripcion', 'monto'} - set(
            (reader.fieldnames or [])
        )
        if columnas_faltantes:
            return JsonResponse({
                'error': f'Faltan columnas obligatorias en el CSV: {", ".join(sorted(columnas_faltantes))}.'
            }, status=400)

        errores = []
        filas_validas = []
        codigos_vistos = set()

        for i, fila in enumerate(reader, start=2):  # fila 1 = encabezado
            codigo = (fila.get('codigo') or '').strip().upper()
            descripcion = (fila.get('descripcion') or '').strip()

            if not codigo:
                errores.append(f'Fila {i}: falta el código.')
                continue
            if codigo in codigos_vistos:
                errores.append(f'Fila {i}: código "{codigo}" repetido dentro del mismo archivo.')
                continue
            codigos_vistos.add(codigo)

            if not descripcion:
                errores.append(f'Fila {i}: falta la descripción ({codigo}).')
                continue

            monto = _parse_decimal(fila.get('monto', ''), 'monto', i, errores)
            if monto is None:
                errores.append(f'Fila {i}: falta el monto ({codigo}).')
                continue

            tipo_precio = (fila.get('tipo_precio') or Servicio.TIPO_FIJO).strip().lower()
            if tipo_precio not in (Servicio.TIPO_FIJO, Servicio.TIPO_RANGO):
                errores.append(
                    f'Fila {i}: tipo_precio inválido "{tipo_precio}" ({codigo}). '
                    f'Debe ser "fijo" o "rango".'
                )
                continue

            # Columna opcional (los CSV viejos no la traen) → 0 por defecto.
            adicional_fijo = _parse_decimal(fila.get('adicional_fijo', ''), 'adicional_fijo', i, errores)
            if adicional_fijo is None:
                adicional_fijo = Decimal('0')

            rango_desde = _parse_decimal(fila.get('rango_desde', ''), 'rango_desde', i, errores)
            rango_hasta = _parse_decimal(fila.get('rango_hasta', ''), 'rango_hasta', i, errores)

            if tipo_precio == Servicio.TIPO_RANGO:
                if rango_desde is None or rango_hasta is None:
                    errores.append(
                        f'Fila {i}: "{codigo}" es tipo_precio=rango y necesita '
                        f'rango_desde y rango_hasta.'
                    )
                    continue
                if rango_desde > rango_hasta:
                    errores.append(
                        f'Fila {i}: "{codigo}" tiene rango_desde ({rango_desde}) '
                        f'mayor que rango_hasta ({rango_hasta}).'
                    )
                    continue

            familia = (fila.get('familia') or '').strip().upper() or familia_desde_codigo(codigo)

            filas_validas.append({
                'codigo': codigo,
                'descripcion': descripcion,
                'monto': monto,
                'adicional_fijo': Decimal('0') if tipo_precio == Servicio.TIPO_RANGO else adicional_fijo,
                'activo': _parse_bool(fila.get('activo', 'SI')),
                'proveedor': (fila.get('proveedor') or '').strip(),
                'familia': familia,
                'tipo_precio': tipo_precio,
                'rango_desde': rango_desde if tipo_precio == Servicio.TIPO_RANGO else None,
                'rango_hasta': rango_hasta if tipo_precio == Servicio.TIPO_RANGO else None,
            })

        # Un servicio con cobros no puede entrar o salir de la familia EX
        # (cambiaría la caja de turnos ya cerrados).
        existentes = {s.codigo.upper(): s for s in Servicio.objects.filter(
            codigo__in=[d['codigo'] for d in filas_validas]
        )}
        # Códigos viejos cargados en minúscula: se buscan sin distinguir mayúsculas.
        for s_ in Servicio.objects.exclude(codigo__in=list(existentes)).filter(
                codigo__regex=r'[a-z]'):
            existentes.setdefault(s_.codigo.upper(), s_)
        for datos in filas_validas:
            existente = existentes.get(datos['codigo'])
            if existente:
                error = existente.error_cambio_familia_ex(datos['familia'])
                if error:
                    errores.append(error)

        if errores:
            return JsonResponse({
                'success': False,
                'error': f'{len(errores)} error(es) en el archivo. No se importó nada.',
                'errores': errores,
            }, status=400)

        if not filas_validas:
            return JsonResponse({'error': 'El archivo no tiene filas para importar.'}, status=400)

        creados = 0
        actualizados = 0
        try:
            with transaction.atomic():
                for datos in filas_validas:
                    existente = existentes.get(datos['codigo'])
                    if existente:
                        for campo, valor in {**datos, 'modificado_por': request.user}.items():
                            setattr(existente, campo, valor)
                        existente.save()
                        actualizados += 1
                    else:
                        Servicio.objects.create(**datos, creado_por=request.user,
                                                modificado_por=request.user)
                        creados += 1

                # Con todo ya cargado, ningún tramo activo puede pisarse con otro.
                superpuestos = _tramos_superpuestos({d['familia'] for d in filas_validas})
                if superpuestos:
                    raise _ImportacionInvalida(superpuestos)
        except _ImportacionInvalida as e:
            return JsonResponse({
                'success': False,
                'error': f'{len(e.errores)} tramo(s) superpuesto(s). No se importó nada.',
                'errores': e.errores,
            }, status=400)

        return JsonResponse({
            'success': True,
            'creados': creados,
            'actualizados': actualizados,
            'total': len(filas_validas),
        })
