"""
Permisos del área Servicio técnico (sistema central de core/permisos.py).
Todos los códigos terminan en '_tecnico' para que la pantalla de permisos los
agrupe en su módulo. Los usuarios staff pasan todos los chequeos.
"""
from django.http import JsonResponse

from core.permisos import chequear_permiso

PERM_VER          = 'ver_tecnico'
PERM_ORDENES      = 'gestionar_ordenes_tecnico'
PERM_EQUIPOS      = 'gestionar_equipos_tecnico'
PERM_CREDENCIALES = 'ver_credenciales_tecnico'
PERM_STOCK        = 'gestionar_stock_tecnico'
PERM_CUENTA       = 'gestionar_cuenta_tecnico'
PERM_ELIMINAR     = 'eliminar_tecnico'

MENSAJES = {
    PERM_VER:          'No tenés permiso para ver el área Servicio técnico.',
    PERM_ORDENES:      'No tenés permiso para gestionar órdenes de servicio.',
    PERM_EQUIPOS:      'No tenés permiso para cargar o editar fichas, equipos y mantenimientos.',
    PERM_CREDENCIALES: 'No tenés permiso para ver claves de desbloqueo ni accesos remotos.',
    PERM_STOCK:        'No tenés permiso para gestionar repuestos e insumos.',
    PERM_CUENTA:       'No tenés permiso para registrar pagos o cargos.',
    PERM_ELIMINAR:     'No tenés permiso para cancelar, anular o dar de baja.',
}


def tiene_permiso(user, codigo) -> bool:
    return bool(user.is_authenticated and (user.is_staff or chequear_permiso(user, codigo)))


def sin_permiso(user, codigo):
    if tiene_permiso(user, codigo):
        return None
    return JsonResponse({'success': False, 'error': MENSAJES.get(codigo, 'Sin permiso.')}, status=403)


def permisos_contexto(user) -> dict:
    return {
        'puede_ordenes':      tiene_permiso(user, PERM_ORDENES),
        'puede_equipos':      tiene_permiso(user, PERM_EQUIPOS),
        'puede_credenciales': tiene_permiso(user, PERM_CREDENCIALES),
        'puede_stock':        tiene_permiso(user, PERM_STOCK),
        'puede_cuenta':       tiene_permiso(user, PERM_CUENTA),
        'puede_eliminar':     tiene_permiso(user, PERM_ELIMINAR),
    }
