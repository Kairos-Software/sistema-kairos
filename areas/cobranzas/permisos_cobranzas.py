"""
permisos_cobranzas.py
Permisos de las operaciones de cobranzas (usa el sistema central de
core/permisos.py: superusuario > override individual > rol).

Antes cualquier usuario logueado podía abrir/cerrar la caja, reabrir
turnos, hacer el cierre diario, registrar depósitos o retirar ganancias.
"""
from django.http import JsonResponse

from core.permisos import chequear_permiso

PERM_OPERAR_CAJA          = 'operar_caja'          # abrir caja, cobrar, movimientos, cerrar turno
PERM_REABRIR_CAJA         = 'reabrir_caja'         # reabrir un turno cerrado
PERM_CIERRE_CAJA          = 'cierre_caja'          # cierre diario
PERM_REGISTRAR_DEPOSITOS  = 'registrar_depositos'  # recaudaciones, depósitos, tickets, saldo a favor
PERM_REGISTRAR_GASTOS     = 'registrar_gastos'     # retirar plata de las ganancias

MENSAJES = {
    PERM_OPERAR_CAJA:         'No tenés permiso para operar la caja.',
    PERM_REABRIR_CAJA:        'No tenés permiso para reabrir turnos.',
    PERM_CIERRE_CAJA:         'No tenés permiso para hacer el cierre diario.',
    PERM_REGISTRAR_DEPOSITOS: 'No tenés permiso para registrar recaudaciones ni depósitos.',
    PERM_REGISTRAR_GASTOS:    'No tenés permiso para registrar gastos de ganancias.',
}


def tiene_permiso(user, codigo) -> bool:
    """
    En cobranzas los usuarios staff son los administradores (pueden editar y
    eliminar cobros, depósitos, cierres), así que también pasan estos permisos.
    El resto depende de su rol / override individual.
    """
    return bool(user.is_staff or chequear_permiso(user, codigo))


def sin_permiso(user, codigo):
    """None si el usuario tiene el permiso; si no, la respuesta 403 lista para devolver."""
    if tiene_permiso(user, codigo):
        return None
    return JsonResponse({'error': MENSAJES.get(codigo, 'Sin permiso.')}, status=403)
