"""
Piezas comunes de las vistas de Internet: control de permisos, render con
los flags de permisos, paginación y respuestas JSON.
"""
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.shortcuts import render
from django.views import View

from .permisos_internet import MENSAJES, PERM_VER, permisos_contexto, sin_permiso, tiene_permiso

POR_PAGINA = 15


class VistaInternet(LoginRequiredMixin, View):
    """Página del área. Sin permiso → pantalla de aviso con 403."""
    permiso = PERM_VER

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not tiene_permiso(request.user, PERM_VER) or not tiene_permiso(request.user, self.permiso):
            return self.denegar(request)
        return super().dispatch(request, *args, **kwargs)

    def denegar(self, request):
        codigo = self.permiso if tiene_permiso(request.user, PERM_VER) else PERM_VER
        return render(request, 'internet/sin_permiso.html',
                      {'mensaje': MENSAJES.get(codigo, 'Sin permiso.')}, status=403)

    def pagina(self, request, template, ctx=None, status=200):
        from .models import Ticket   # import local: evita ciclos al cargar la app
        ctx = dict(ctx or {})
        ctx.update(permisos_contexto(request.user))
        ctx['nav_tickets_abiertos'] = Ticket.objects.filter(estado__in=Ticket.ESTADOS_ABIERTOS).count()
        return render(request, template, ctx, status=status)


class AjaxInternet(VistaInternet):
    """Endpoint AJAX (POST). Sin permiso → JSON 403."""
    http_method_names = ['post']

    def denegar(self, request):
        codigo = self.permiso if tiene_permiso(request.user, PERM_VER) else PERM_VER
        return sin_permiso(request.user, codigo)


class BusquedaInternet(VistaInternet):
    """Endpoint AJAX de solo lectura (GET)."""
    http_method_names = ['get']

    def denegar(self, request):
        return sin_permiso(request.user, PERM_VER)


def paginar(request, qs, por_pagina=POR_PAGINA):
    pagina = Paginator(qs, por_pagina).get_page(request.GET.get('page') or 1)
    params = request.GET.copy()
    params.pop('page', None)
    return pagina, params.urlencode()


def ok(**extra):
    return JsonResponse({'success': True, **extra})


def error(mensaje, status=400):
    return JsonResponse({'success': False, 'error': mensaje}, status=status)
