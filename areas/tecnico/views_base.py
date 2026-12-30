"""
Piezas comunes de las vistas de Servicio técnico: permisos, render con los
flags de permisos, lectura del cuerpo JSON y respuestas.

Todos los endpoints AJAX reciben JSON (fetch con Content-Type
application/json y el header X-CSRFToken) y responden
{success: true, ...} o {success: false, error: '...', errors: {campo: [..]}}.
"""
import json

from django.contrib.auth.mixins import LoginRequiredMixin
from django.forms.models import model_to_dict
from django.http import JsonResponse
from django.shortcuts import render
from django.views import View

from core.paginacion import paginar as paginar_core

from .permisos_tecnico import MENSAJES, PERM_VER, permisos_contexto, sin_permiso, tiene_permiso
from .servicios import ErrorTecnico

POR_PAGINA = 20


class VistaTecnico(LoginRequiredMixin, View):
    """Página del área. Sin permiso → pantalla de aviso con 403."""
    permiso = PERM_VER

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not tiene_permiso(request.user, PERM_VER) or not tiene_permiso(request.user, self.permiso):
            return self.denegar(request)
        try:
            return super().dispatch(request, *args, **kwargs)
        except ErrorTecnico as e:
            return error(str(e))

    def denegar(self, request):
        codigo = self.permiso if tiene_permiso(request.user, PERM_VER) else PERM_VER
        return render(request, 'tecnico/sin_permiso.html',
                      {'mensaje': MENSAJES.get(codigo, 'Sin permiso.')}, status=403)

    def pagina(self, request, template, ctx=None, status=200):
        from .models import OrdenServicio   # import local: evita ciclos al cargar la app
        ctx = dict(ctx or {})
        ctx.update(permisos_contexto(request.user))
        ctx['nav_listas'] = OrdenServicio.objects.filter(estado='listo').count()
        ctx['nav_abiertas'] = OrdenServicio.objects.exclude(estado__in=OrdenServicio.ESTADOS_CERRADOS).count()
        return render(request, template, ctx, status=status)


class AjaxTecnico(VistaTecnico):
    """Endpoint AJAX (POST con JSON). Sin permiso → JSON 403."""
    http_method_names = ['post']

    def denegar(self, request):
        codigo = self.permiso if tiene_permiso(request.user, PERM_VER) else PERM_VER
        return sin_permiso(request.user, codigo)


class LecturaTecnico(VistaTecnico):
    """Endpoint AJAX de solo lectura (GET)."""
    http_method_names = ['get']

    def denegar(self, request):
        codigo = self.permiso if tiene_permiso(request.user, PERM_VER) else PERM_VER
        return sin_permiso(request.user, codigo)


def datos(request) -> dict:
    """Cuerpo JSON del pedido ({} si viene vacío o mal formado)."""
    try:
        valor = json.loads(request.body or b'{}')
    except (ValueError, UnicodeDecodeError):
        raise ErrorTecnico('No se pudieron leer los datos enviados.')
    if not isinstance(valor, dict):
        raise ErrorTecnico('No se pudieron leer los datos enviados.')
    return valor


def datos_form(instancia, campos, enviados, protegidos=()):
    """
    Datos para un ModelForm: lo que ya tiene la instancia (o los valores por
    defecto del modelo, si es una instancia nueva sin guardar) + lo que llegó.
    Así un pedido que manda solo algunos campos no borra ni deja vacío el resto.
    `protegidos`: campos que no se toman del pedido (el usuario no puede verlos).
    """
    base = model_to_dict(instancia, fields=campos) if instancia is not None else {}
    for campo in campos:
        if campo in enviados and campo not in protegidos:
            valor = enviados[campo]
            base[campo] = '' if valor is None else valor
    # Los booleanos que no llegaron quedan como estaban; los False explícitos
    # se mandan como '' para que el BooleanField los lea como False.
    for k, v in list(base.items()):
        if v is False:
            base[k] = ''
        elif v is True:
            base[k] = 'on'
    return base


def paginar(request, qs, por_pagina=POR_PAGINA):
    return paginar_core(request, qs, por_pagina, opciones=(20, 50, 100))


def ok(**extra):
    return JsonResponse({'success': True, **extra})


def error(mensaje, status=400, errors=None):
    cuerpo = {'success': False, 'error': mensaje}
    if errors:
        cuerpo['errors'] = errors
    return JsonResponse(cuerpo, status=status)


def error_form(form):
    errores = {campo: [str(m) for m in msgs] for campo, msgs in form.errors.items()}
    primero = next(iter(errores.values()), ['Revisá los datos.'])[0]
    return error(primero, errors=errores)


def entero(valor):
    try:
        return int(valor)
    except (TypeError, ValueError):
        return None
