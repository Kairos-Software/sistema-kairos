"""
permisos_internet.py
Permisos del área Internet (usa el sistema central de core/permisos.py:
superusuario > override individual > rol). Todos los códigos terminan en
'_internet' para que la pantalla de permisos los agrupe en el módulo
"Internet".
"""
from django.http import JsonResponse

from core.permisos import chequear_permiso

PERM_VER          = 'ver_internet'                    # panel, abonados, planes, tickets (lectura)
PERM_ABONADOS     = 'gestionar_abonados_internet'     # alta / edición de abonados
PERM_ELIMINAR     = 'eliminar_abonados_internet'      # borrar abonados
PERM_CREDENCIALES = 'ver_credenciales_internet'       # ver claves PPPoE / hotspot
PERM_ESTADO       = 'suspender_servicio_internet'     # suspender, reactivar, bajas, procesar mora
PERM_PLANES       = 'gestionar_planes_internet'       # planes y nodos
PERM_SOPORTE      = 'gestionar_soporte_internet'      # tickets, notas y órdenes de trabajo
PERM_EQUIPOS      = 'gestionar_equipos_internet'      # inventario y comodatos
PERM_FACTURACION  = 'gestionar_facturacion_internet'  # cargos, pagos, generar abonos

MENSAJES = {
    PERM_VER:          'No tenés permiso para ver el área Internet.',
    PERM_ABONADOS:     'No tenés permiso para cargar o editar abonados.',
    PERM_ELIMINAR:     'No tenés permiso para eliminar abonados.',
    PERM_CREDENCIALES: 'No tenés permiso para ver las credenciales del servicio.',
    PERM_ESTADO:       'No tenés permiso para suspender, reactivar o dar de baja el servicio.',
    PERM_PLANES:       'No tenés permiso para gestionar planes y nodos.',
    PERM_SOPORTE:      'No tenés permiso para gestionar la asistencia técnica.',
    PERM_EQUIPOS:      'No tenés permiso para gestionar el inventario de equipos.',
    PERM_FACTURACION:  'No tenés permiso para gestionar la facturación.',
}


def tiene_permiso(user, codigo) -> bool:
    """
    Igual que en cobranzas: los usuarios staff son los administradores y
    pasan todos los chequeos. El resto depende de su rol / override.
    """
    return bool(user.is_authenticated and (user.is_staff or chequear_permiso(user, codigo)))


def sin_permiso(user, codigo):
    """None si el usuario tiene el permiso; si no, la respuesta 403 lista para devolver."""
    if tiene_permiso(user, codigo):
        return None
    return JsonResponse({'error': MENSAJES.get(codigo, 'Sin permiso.')}, status=403)


def permisos_contexto(user) -> dict:
    """Flags para las plantillas (qué botones mostrar)."""
    return {
        'puede_abonados':     tiene_permiso(user, PERM_ABONADOS),
        'puede_eliminar':     tiene_permiso(user, PERM_ELIMINAR),
        'puede_credenciales': tiene_permiso(user, PERM_CREDENCIALES),
        'puede_estado':       tiene_permiso(user, PERM_ESTADO),
        'puede_planes':       tiene_permiso(user, PERM_PLANES),
        'puede_soporte':      tiene_permiso(user, PERM_SOPORTE),
        'puede_equipos':      tiene_permiso(user, PERM_EQUIPOS),
        'puede_facturacion':  tiene_permiso(user, PERM_FACTURACION),
        # Alta de clientes desde el área: respeta el permiso central de core.
        'puede_crear_clientes': bool(user.is_authenticated and chequear_permiso(user, 'crear_clientes')),
    }
