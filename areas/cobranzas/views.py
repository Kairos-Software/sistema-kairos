from django.http import JsonResponse
from django.shortcuts import render, get_object_or_404
from django.contrib.auth.mixins import LoginRequiredMixin
from django.views import View
from django.db.models.functions import Length, Lower
from django.db import transaction
from django.db import IntegrityError
from django.db.models import Q, ProtectedError
from decimal import Decimal, ROUND_HALF_UP
import re

from core.paginacion import paginar
from core.permisos import chequear_permiso
from .models import Servicio, PrefijoServicio, familia_desde_codigo, normalizar_descripcion, sincronizar_rango_en_descripcion  # noqa: F401
from .forms import ServicioForm
from .validacion import (MONTO_MAXIMO, DatoInvalido, cargar_json, entero, error_400,
                         lista_ids, numero_filtro, parse_monto, texto)

# ─────────────────────────────────────────────
# Prefijos ("familia") de servicios.
# CAMBIO: antes se guardaban en una lista en memoria de proceso
# (PREFIJOS_DEFAULT + _prefijos_extra), que se perdía en cada
# reinicio del server y era inconsistente entre workers en
# producción. Ahora se derivan de los valores distintos de
# Servicio.familia ya persistidos en la DB, más los prefijos
# reservados sin servicios todavía (modelo PrefijoServicio).
# ─────────────────────────────────────────────
PREFIJOS_DEFAULT = ['EX', 'TR']


def get_todos_prefijos() -> list[str]:
    """Prefijos default + familias en uso + prefijos reservados sin servicios aún."""
    en_uso = Servicio.objects.exclude(familia='').values_list('familia', flat=True).distinct()
    reservados = PrefijoServicio.objects.values_list('codigo', flat=True)
    todos = set(PREFIJOS_DEFAULT) | set(en_uso) | set(reservados)
    return sorted(todos)


# familia_desde_codigo vive en models.py (la usan también el formulario y el
# CSV); se re-exporta acá porque otros módulos la importan desde views.


def get_siguiente_codigo(prefijo: str) -> str:
    """
    Busca el último número usado para ese prefijo en la DB
    y retorna el siguiente código. Ej: si existe EX3, retorna EX4.
    """
    prefijo_upper = prefijo.upper().strip()
    # Busca todos los códigos que empiecen con ese prefijo seguido de dígitos
    existentes = (
        Servicio.objects
        .filter(codigo__istartswith=prefijo_upper)
        .values_list('codigo', flat=True)
    )
    max_num = 0
    patron = re.compile(rf'^{re.escape(prefijo_upper)}(\d+)$', re.IGNORECASE)
    for cod in existentes:
        m = patron.match(cod)
        if m:
            max_num = max(max_num, int(m.group(1)))
    return f"{prefijo_upper}{max_num + 1}"


def _indice_descripciones(excluir_pk=None):
    """{descripción normalizada: [servicios]} de todo lo cargado."""
    indice = {}
    qs = Servicio.objects.only('pk', 'codigo', 'descripcion', 'activo')
    if excluir_pk:
        qs = qs.exclude(pk=excluir_pk)
    for s in qs:
        indice.setdefault(normalizar_descripcion(s.descripcion), []).append(s)
    return indice


def _ref_servicio(s):
    return {'codigo': s.codigo, 'descripcion': s.descripcion, 'activo': s.activo}


def _dato_servicio(s):
    return {
        'id': s.pk,
        'codigo': s.codigo,
        'descripcion': s.descripcion,
        'monto': str(s.monto),
        'adicional_fijo': str(s.adicional_fijo),
        'activo': s.activo,
        'proveedor': s.proveedor,
        'tipo_precio': s.tipo_precio,
        'rango_desde': str(s.rango_desde) if s.rango_desde is not None else None,
        'rango_hasta': str(s.rango_hasta) if s.rango_hasta is not None else None,
    }


def _errores_form(form):
    """Errores de un ServicioForm en una sola línea legible."""
    partes = []
    for campo, errores in form.errors.items():
        nombre = '' if campo == '__all__' else f'{form.fields[campo].label or campo}: '
        partes.append(nombre + ' '.join(errores))
    return ' · '.join(partes)


# ─────────────────────────────────────────────
# Vistas
# ─────────────────────────────────────────────

class InicioCobranzasView(LoginRequiredMixin, View):
    def get(self, request):
        return render(request, 'cobranzas/inicio_cobranzas.html')


ORDENES_SERVICIOS = {
    'codigo_asc':       (Lower('familia'), Length('codigo'), Lower('codigo')),
    'codigo_desc':      (Lower('familia').desc(), Length('codigo').desc(), Lower('codigo').desc()),
    'monto_asc':        ('monto',),
    'monto_desc':       ('-monto',),
    'descripcion_asc':  (Lower('descripcion'),),
    'descripcion_desc': (Lower('descripcion').desc(),),
    'activo_desc':      ('-activo', Lower('familia'), Length('codigo'), Lower('codigo')),
    'activo_asc':       ('activo', Lower('familia'), Length('codigo'), Lower('codigo')),
}


class GestionServiciosView(LoginRequiredMixin, View):
    def get(self, request):
        if not chequear_permiso(request.user, 'ver_servicios'):
            return render(request, 'cobranzas/gestion_servicios.html', {
                'sin_permiso': True,
            }, status=403)

        qs = Servicio.objects.all()
        q = request.GET.get('q', '').strip()
        if q:
            qs = qs.filter(
                Q(codigo__icontains=q) |
                Q(descripcion__icontains=q) |
                Q(proveedor__icontains=q)
            )

        monto = request.GET.get('monto', '').strip()
        if numero_filtro(monto) is not None:
            qs = qs.filter(monto=numero_filtro(monto))

        activo = request.GET.get('activo')
        if activo in ('true', 'false'):
            qs = qs.filter(activo=(activo == 'true'))

        # El orden lo hace el servidor sobre TODOS los servicios (antes el JS
        # ordenaba solo las filas de la página visible). Código en orden
        # "natural": por prefijo, después por largo y después alfabético, así
        # S9 queda antes que S10. Siempre se desempata por pk para que las
        # páginas no se mezclen.
        orden = request.GET.get('orden', '').strip()
        if orden not in ORDENES_SERVICIOS:
            orden = 'codigo_asc'
        qs = qs.order_by(*ORDENES_SERVICIOS[orden], 'pk')

        servicios = paginar(request, qs)

        context = {
            'servicios': servicios,
            'orden': orden,
            'q': q,
            'filtro_activo': activo,
            'puede_crear': chequear_permiso(request.user, 'crear_servicios'),
            'puede_editar': chequear_permiso(request.user, 'editar_servicios'),
            'puede_eliminar': chequear_permiso(request.user, 'eliminar_servicios'),
            'sin_permiso': False,
            'prefijos': get_todos_prefijos(),
        }
        return render(request, 'cobranzas/gestion_servicios.html', context)


class ServicioCrearEditarAjax(LoginRequiredMixin, View):
    def post(self, request):
        pk = request.POST.get('pk')
        if pk:
            if not chequear_permiso(request.user, 'editar_servicios'):
                return JsonResponse({'error': 'Sin permiso'}, status=403)
            servicio = get_object_or_404(Servicio, pk=entero(pk) or 0)
            form = ServicioForm(request.POST, instance=servicio)
        else:
            if not chequear_permiso(request.user, 'crear_servicios'):
                return JsonResponse({'error': 'Sin permiso'}, status=403)
            form = ServicioForm(request.POST)

        if form.is_valid():
            servicio = form.save(commit=False)
            servicio.familia = familia_desde_codigo(servicio.codigo)
            if not pk:
                servicio.creado_por = request.user
            else:
                servicio.modificado_por = request.user

            # Misma descripción que otro servicio: se avisa y solo se guarda si
            # el usuario lo confirma (así no se cargan servicios repetidos).
            if request.POST.get('confirmar_duplicado') != '1':
                descripcion_final = servicio.descripcion
                if servicio.tipo_precio == Servicio.TIPO_RANGO:
                    descripcion_final = sincronizar_rango_en_descripcion(
                        descripcion_final, servicio.rango_desde, servicio.rango_hasta)
                iguales = _indice_descripciones(excluir_pk=servicio.pk).get(
                    normalizar_descripcion(descripcion_final), [])
                if iguales:
                    return JsonResponse({
                        'success': False, 'requiere_confirmacion': True,
                        'duplicados': [_ref_servicio(s) for s in iguales],
                    }, status=409)

            servicio.save()
            return JsonResponse({'success': True, 'servicio': _dato_servicio(servicio)})
        return JsonResponse({'success': False, 'errors': form.errors}, status=400)


SERIE_MAX_FILAS = 100


class ServiciosSerieAjax(LoginRequiredMixin, View):
    """
    Alta de varios servicios del mismo prefijo, numerados en serie (S5, S6…).
    POST JSON {prefijo, tipo_precio, proveedor, activo, filas:[{descripcion,
    monto, adicional_fijo, rango_desde, rango_hasta}], previsualizar,
    confirmar_duplicados}.
    Todo o nada: si una fila tiene un error no se guarda ninguna. Las
    descripciones repetidas (entre sí o con servicios existentes) se informan
    y solo se guardan con confirmar_duplicados.
    """

    def post(self, request):
        if not chequear_permiso(request.user, 'crear_servicios'):
            return JsonResponse({'error': 'Sin permiso'}, status=403)
        data, error = cargar_json(request)
        if error:
            return error

        prefijo = texto(data.get('prefijo')).upper()
        if not re.match(r'^[A-Z]{1,10}$', prefijo):
            return JsonResponse({'error': 'Elegí un prefijo válido (solo letras).'}, status=400)
        tipo = texto(data.get('tipo_precio')) or Servicio.TIPO_FIJO
        if tipo not in (Servicio.TIPO_FIJO, Servicio.TIPO_RANGO):
            return JsonResponse({'error': 'Tipo de precio inválido.'}, status=400)
        filas = data.get('filas')
        if not isinstance(filas, list) or not filas:
            return JsonResponse({'error': 'Generá al menos un servicio.'}, status=400)
        if len(filas) > SERIE_MAX_FILAS:
            return JsonResponse({'error': f'Máximo {SERIE_MAX_FILAS} servicios por vez.'}, status=400)
        if not all(isinstance(f, dict) for f in filas):
            return JsonResponse({'error': 'Filas inválidas.'}, status=400)

        previsualizar = data.get('previsualizar') is not False
        confirmar = data.get('confirmar_duplicados') is True
        proveedor = texto(data.get('proveedor'))
        activo = data.get('activo') is not False

        inicio = int(get_siguiente_codigo(prefijo)[len(prefijo):])
        codigos = [f'{prefijo}{inicio + i}' for i in range(len(filas))]
        errores, duplicados, creados = [], [], []
        existentes = _indice_descripciones()
        vistas = {}   # descripción normalizada → primera fila de la serie que la usa

        try:
            with transaction.atomic():
                for i, fila in enumerate(filas):
                    datos = {
                        'codigo': codigos[i],
                        'descripcion': texto(fila.get('descripcion')),
                        'monto': texto(fila.get('monto')),
                        'adicional_fijo': texto(fila.get('adicional_fijo')) or '0',
                        'proveedor': proveedor,
                        'tipo_precio': tipo,
                        'rango_desde': texto(fila.get('rango_desde')),
                        'rango_hasta': texto(fila.get('rango_hasta')),
                    }
                    if activo:
                        datos['activo'] = 'on'
                    form = ServicioForm(datos)
                    if not form.is_valid():
                        errores.append({'fila': i, 'error': _errores_form(form)})
                        continue
                    servicio = form.save(commit=False)
                    servicio.familia = familia_desde_codigo(servicio.codigo)
                    servicio.creado_por = request.user
                    # Se guarda dentro de la transacción para que las filas
                    # siguientes vean los tramos de esta (superposición).
                    servicio.save()
                    creados.append(servicio)

                    clave = normalizar_descripcion(servicio.descripcion)
                    if clave in existentes:
                        duplicados.append({'fila': i, 'tipo': 'existente',
                                           'con': [_ref_servicio(s) for s in existentes[clave]]})
                    if clave in vistas:
                        duplicados.append({'fila': i, 'tipo': 'serie', 'con_fila': vistas[clave]})
                    else:
                        vistas[clave] = i

                requiere_confirmacion = bool(duplicados) and not confirmar and not errores
                guardado = not previsualizar and not errores and (not duplicados or confirmar)
                if not guardado:
                    transaction.set_rollback(True)
        except IntegrityError:
            return JsonResponse({'error': 'Otro usuario cargó servicios con ese prefijo recién. '
                                          'Volvé a revisar la lista.'}, status=409)

        return JsonResponse({
            'ok': not errores and (not duplicados or confirmar),
            'guardado': guardado,
            'previsualizar': previsualizar,
            'codigos': codigos,
            'errores': errores,
            'duplicados': duplicados,
            'requiere_confirmacion': requiere_confirmacion,
            'creados': [_dato_servicio(s) for s in creados] if guardado else [],
        })


class ServicioEliminarAjax(LoginRequiredMixin, View):
    def post(self, request):
        if not chequear_permiso(request.user, 'eliminar_servicios'):
            return JsonResponse({'error': 'Sin permiso'}, status=403)
        pk = request.POST.get('pk')
        servicio = get_object_or_404(Servicio, pk=entero(pk) or 0)
        try:
            servicio.delete()
            return JsonResponse({'success': True})
        except ProtectedError:
            return JsonResponse({
                'success': False,
                'error': (
                    f'No se puede eliminar "{servicio.codigo}" porque tiene cobros registrados. '
                    f'Podés desactivarlo en su lugar para que no aparezca en nuevos cobros.'
                )
            }, status=400)


class ServicioActivarAjax(LoginRequiredMixin, View):
    def post(self, request):
        if not chequear_permiso(request.user, 'editar_servicios'):
            return JsonResponse({'error': 'Sin permiso'}, status=403)
        pk = request.POST.get('pk')
        activo = request.POST.get('activo') == 'true'
        servicio = get_object_or_404(Servicio, pk=entero(pk) or 0)
        if activo and not servicio.activo and servicio.tipo_precio == Servicio.TIPO_RANGO:
            # Reactivar un tramo no puede dejarlo pisado con otro tramo activo.
            choques = Servicio.tramos_superpuestos(servicio.familia, servicio.rango_desde,
                                                   servicio.rango_hasta, excluir_pk=servicio.pk)
            if choques.exists():
                return JsonResponse({
                    'error': f'No se puede activar {servicio.codigo}: su tramo se superpone con '
                             f'{", ".join(c.codigo for c in choques)}.'
                }, status=400)
        servicio.activo = activo
        servicio.modificado_por = request.user
        servicio.save()
        return JsonResponse({'success': True, 'activo': servicio.activo})


class ServicioSiguienteCodigoAjax(LoginRequiredMixin, View):
    """Devuelve el siguiente código disponible para un prefijo dado."""
    def get(self, request):
        prefijo = request.GET.get('prefijo', '').strip().upper()
        if not prefijo:
            return JsonResponse({'error': 'Prefijo requerido'}, status=400)
        siguiente = get_siguiente_codigo(prefijo)
        return JsonResponse({'codigo': siguiente})


class PrefijosAjax(LoginRequiredMixin, View):
    """GET → lista de prefijos. POST → agrega un prefijo nuevo."""
    def get(self, request):
        return JsonResponse({'prefijos': get_todos_prefijos()})

    def post(self, request):
        if not chequear_permiso(request.user, 'crear_servicios'):
            return JsonResponse({'error': 'Sin permiso'}, status=403)

        accion = request.POST.get('accion', 'agregar')

        if accion == 'eliminar':
            prefijo = request.POST.get('prefijo', '').strip().upper()
            if not prefijo:
                return JsonResponse({'error': 'Prefijo vacío'}, status=400)
            if prefijo in PREFIJOS_DEFAULT:
                return JsonResponse({'error': f'El prefijo {prefijo} es predeterminado y no se puede eliminar.'}, status=400)
            if Servicio.objects.filter(familia=prefijo).exists():
                return JsonResponse({
                    'error': f'El prefijo {prefijo} tiene servicios cargados y no se puede eliminar.'
                }, status=400)
            PrefijoServicio.objects.filter(codigo=prefijo).delete()
            return JsonResponse({'prefijos': get_todos_prefijos()})

        # accion == 'agregar' (default)
        nuevo = request.POST.get('prefijo', '').strip().upper()
        if not nuevo:
            return JsonResponse({'error': 'Prefijo vacío'}, status=400)
        if not re.match(r'^[A-Z]{1,10}$', nuevo):
            return JsonResponse({'error': 'El prefijo solo puede contener letras (máx. 10)'}, status=400)
        if nuevo not in PREFIJOS_DEFAULT:
            PrefijoServicio.objects.get_or_create(codigo=nuevo)
        return JsonResponse({'prefijos': get_todos_prefijos()})


# ─────────────────────────────────────────────
# Edición masiva: varios servicios de una sola vez (todo un prefijo o solo
# algunos códigos). Precio (sumar / restar / porcentaje / fijar), activar,
# desactivar o eliminar. Siempre se puede pedir una vista previa
# ("previsualizar": true) que calcula el antes → después sin guardar.
# ─────────────────────────────────────────────

MASIVO_ACCIONES = ('precio', 'activar', 'desactivar', 'eliminar')
MASIVO_CAMPOS = ('adicional', 'monto')
MASIVO_OPERACIONES = ('sumar', 'restar', 'porcentaje', 'fijar')
MASIVO_MAX_IDS = 1000


def _campo_masivo(servicio, campo):
    """
    Columna real que se toca. "adicional" es la ganancia: en los tramos por
    rango es el propio 'monto'; en los fijos es 'adicional_fijo'.
    """
    if campo == 'adicional' and servicio.tipo_precio == Servicio.TIPO_FIJO:
        return 'adicional_fijo'
    return 'monto'


def _dato_masivo(s):
    return {
        'id': s.pk,
        'codigo': s.codigo,
        'descripcion': s.descripcion,
        'familia': s.familia,
        'monto': str(s.monto),
        'adicional_fijo': str(s.adicional_fijo),
        'tipo_precio': s.tipo_precio,
        'rango_desde': str(s.rango_desde) if s.rango_desde is not None else None,
        'rango_hasta': str(s.rango_hasta) if s.rango_hasta is not None else None,
        'activo': s.activo,
    }


class ServiciosMasivoAjax(LoginRequiredMixin, View):
    """
    GET  ?prefijo=S  → servicios de esa familia (sin prefijo: todos).
    POST JSON {ids, accion, campo, operacion, valor, previsualizar}.
    """

    def get(self, request):
        if not chequear_permiso(request.user, 'ver_servicios'):
            return JsonResponse({'error': 'Sin permiso'}, status=403)
        qs = Servicio.objects.all()
        prefijo = request.GET.get('prefijo', '').strip()
        if prefijo:
            qs = qs.filter(familia__iexact=prefijo)
        servicios = sorted(qs, key=lambda s: _orden_codigo(s.codigo))
        return JsonResponse({'servicios': [_dato_masivo(s) for s in servicios]})

    def post(self, request):
        data, error = cargar_json(request)
        if error:
            return error

        accion = texto(data.get('accion'))
        if accion not in MASIVO_ACCIONES:
            return JsonResponse({'error': 'Acción inválida.'}, status=400)
        permiso = 'eliminar_servicios' if accion == 'eliminar' else 'editar_servicios'
        if not chequear_permiso(request.user, permiso):
            return JsonResponse({'error': 'Sin permiso'}, status=403)

        ids = lista_ids(data.get('ids'))
        if not ids:
            return JsonResponse({'error': 'Seleccioná al menos un servicio.'}, status=400)
        if len(ids) > MASIVO_MAX_IDS:
            return JsonResponse({'error': f'Máximo {MASIVO_MAX_IDS} servicios por vez.'}, status=400)
        previsualizar = data.get('previsualizar') is True

        try:
            with transaction.atomic():
                servicios = list(Servicio.objects.select_for_update().filter(pk__in=set(ids)))
                if len(servicios) != len(set(ids)):
                    return JsonResponse({'error': 'Algunos servicios ya no existen. Recargá la lista.'},
                                        status=404)
                servicios.sort(key=lambda s: _orden_codigo(s.codigo))

                if accion == 'precio':
                    resultado = self._precio(request, servicios, data, previsualizar)
                elif accion == 'eliminar':
                    resultado = self._eliminar(servicios, previsualizar)
                else:
                    resultado = self._activar(request, servicios, accion == 'activar', previsualizar)

                if previsualizar:
                    # Nada de lo calculado se guarda.
                    transaction.set_rollback(True)
        except DatoInvalido as e:
            return error_400(e)

        resultado['previsualizar'] = previsualizar
        return JsonResponse(resultado)

    # ── Precio ──
    def _precio(self, request, servicios, data, previsualizar):
        campo = texto(data.get('campo'))
        operacion = texto(data.get('operacion'))
        if campo not in MASIVO_CAMPOS:
            raise DatoInvalido('Elegí qué campo modificar.')
        if operacion not in MASIVO_OPERACIONES:
            raise DatoInvalido('Elegí la operación.')

        if operacion == 'porcentaje':
            # Puede ser negativo para bajar (-10 = 10 % menos).
            valor = parse_monto(data.get('valor'), 'Porcentaje', minimo=Decimal('-100'))
            if valor == 0:
                raise DatoInvalido('Porcentaje: tiene que ser distinto de cero.')
        else:
            valor = parse_monto(data.get('valor'), 'Valor', estricto_positivo=(operacion != 'fijar'))

        cambios, negativos, grandes = [], [], []
        for s in servicios:
            columna = _campo_masivo(s, campo)
            antes = getattr(s, columna)
            if operacion == 'sumar':
                despues = antes + valor
            elif operacion == 'restar':
                despues = antes - valor
            elif operacion == 'porcentaje':
                despues = antes * (Decimal('100') + valor) / Decimal('100')
            else:
                despues = valor
            despues = despues.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            if despues < 0:
                negativos.append(s.codigo)
            elif despues > MONTO_MAXIMO:
                grandes.append(s.codigo)
            # En los tramos el 'monto' ES el adicional; en los fijos depende de la columna.
            es_adicional = columna == 'adicional_fijo' or s.tipo_precio == Servicio.TIPO_RANGO
            cambios.append({
                'id': s.pk, 'codigo': s.codigo, 'descripcion': s.descripcion,
                'campo': 'Adicional' if es_adicional else 'Monto',
                'antes': str(antes), 'despues': str(despues),
            })
            if not previsualizar and despues != antes and despues >= 0:
                setattr(s, columna, despues)
                s.modificado_por = request.user
                s.save(update_fields=[columna, 'modificado_por', 'fecha_modificacion'])

        if negativos:
            raise DatoInvalido(f'Quedarían en negativo: {", ".join(negativos)}. '
                               f'Sacalos de la selección o usá un valor menor.')
        if grandes:
            raise DatoInvalido(f'El monto quedaría demasiado grande en: {", ".join(grandes)}.')

        sin_cambio = sum(1 for c in cambios if c['antes'] == c['despues'])
        return {'success': True, 'accion': 'precio', 'cambios': cambios,
                'modificados': len(cambios) - sin_cambio, 'sin_cambio': sin_cambio}

    # ── Activar / desactivar ──
    def _activar(self, request, servicios, activo, previsualizar):
        cambios, choques = [], []
        for s in servicios:
            if s.activo == activo:
                continue
            if activo and s.tipo_precio == Servicio.TIPO_RANGO:
                # Los que ya se activaron en esta misma tanda cuentan: se
                # guardan dentro de la transacción antes de chequear el siguiente.
                pisa = Servicio.tramos_superpuestos(s.familia, s.rango_desde, s.rango_hasta,
                                                    excluir_pk=s.pk)
                if pisa.exists():
                    choques.append(f'{s.codigo} (con {", ".join(c.codigo for c in pisa)})')
                    continue
            s.activo = activo
            s.modificado_por = request.user
            s.save(update_fields=['activo', 'modificado_por', 'fecha_modificacion'])
            cambios.append({'id': s.pk, 'codigo': s.codigo, 'descripcion': s.descripcion,
                            'antes': 'Inactivo' if activo else 'Activo',
                            'despues': 'Activo' if activo else 'Inactivo'})
        if choques:
            raise DatoInvalido('No se pueden activar porque su tramo se superpone con otro activo: '
                               + '; '.join(choques) + '.')
        return {'success': True, 'accion': 'activar' if activo else 'desactivar',
                'cambios': cambios, 'modificados': len(cambios),
                'sin_cambio': len(servicios) - len(cambios)}

    # ── Eliminar ──
    def _eliminar(self, servicios, previsualizar):
        # Los que tienen cobros no se pueden borrar (PROTECT): se informan y
        # se sugiere desactivarlos. El resto se elimina.
        con_cobros = set(
            Servicio.objects.filter(pk__in=[s.pk for s in servicios], cobros__isnull=False)
            .values_list('pk', flat=True)
        )
        eliminados, protegidos = [], []
        for s in servicios:
            if s.pk in con_cobros:
                protegidos.append(s.codigo)
                continue
            dato = {'id': s.pk, 'codigo': s.codigo, 'descripcion': s.descripcion,
                    'antes': 'Existe', 'despues': 'Eliminado'}
            if previsualizar:
                eliminados.append(dato)
                continue
            try:
                with transaction.atomic():
                    s.delete()
                eliminados.append(dato)
            except ProtectedError:
                protegidos.append(s.codigo)
        return {'success': True, 'accion': 'eliminar', 'cambios': eliminados,
                'modificados': len(eliminados), 'protegidos': protegidos,
                'sin_cambio': len(protegidos)}


def _orden_codigo(codigo):
    """S2 antes que S10: letras y después el número."""
    m = re.match(r'^([A-Za-z]*)(\d*)(.*)$', codigo or '')
    return (m.group(1).upper(), int(m.group(2) or 0), m.group(3))