import json
from datetime import timedelta
from decimal import Decimal as D
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Cliente, ClienteTelefono, Rol, Usuario, UsuarioPermisoOverride

from . import servicios as sv
from .models import (Articulo, Equipo, FichaTecnica, ItemOrden, MovimientoCuenta, MovimientoStock, OrdenServicio,
                     PlanMantenimiento)
from .servicios import ErrorTecnico


class Base(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = Usuario.objects.create_user('staff_st', 's@test.local', 'x', is_staff=True)
        cls.cliente = Cliente.objects.create(nombre='Juan', apellido='López', dni='30111222')
        cls.equipo = Equipo.objects.create(cliente=cls.cliente, tipo='celular', marca='Samsung', modelo='A10',
                                           imei='356938035643809')
        cls.pantalla = Articulo.objects.create(nombre='Pantalla A10', tipo='repuesto', costo=D('15000'),
                                               precio_venta=D('30000'), stock_minimo=D('1'))
        sv.mover_stock(cls.pantalla, 3, 'compra', motivo='Stock inicial')

    def setUp(self):
        self.client.force_login(self.staff)

    def post(self, nombre, data=None, args=None):
        return self.client.post(reverse(f'tecnico:{nombre}', args=args or []), json.dumps(data or {}),
                                content_type='application/json')

    def orden(self, **kw):
        datos = dict(falla_reportada='No carga', tipo_servicio='reparacion')
        datos.update(kw)
        return sv.crear_orden(self.cliente, self.equipo, self.staff, **datos)


# ══════════════════════════════════════════════════════════════════
#  FAMILIA
# ══════════════════════════════════════════════════════════════════

class FamiliaTests(Base):
    def test_familia_se_numera_si_se_repite_el_apellido(self):
        f1 = sv.ficha_de(self.cliente)
        otro = Cliente.objects.create(nombre='Ana', apellido='Lopez', dni='28000111')
        tercero = Cliente.objects.create(nombre='Luis', apellido='LÓPEZ', dni='27000222')
        self.assertEqual(f1.familia, 'FAMILIALOPEZ')
        self.assertEqual(sv.ficha_de(otro).familia, 'FAMILIALOPEZ2')
        self.assertEqual(sv.ficha_de(tercero).familia, 'FAMILIALOPEZ3')
        # Un apellido que empieza igual no choca
        lg = Cliente.objects.create(nombre='Eva', apellido='López García')
        self.assertEqual(sv.ficha_de(lg).familia, 'FAMILIALOPEZGARCIA')
        # Siempre la misma ficha
        self.assertEqual(sv.ficha_de(self.cliente).pk, f1.pk)
        empresa = Cliente.objects.create(tipo='empresa', razon_social='Ñandú S.A.')
        self.assertEqual(sv.ficha_de(empresa).familia, 'FAMILIANANDUSA')
        sin = Cliente.objects.create(nombre='X')
        self.assertEqual(sv.ficha_de(sin).familia, 'FAMILIAX')


# ══════════════════════════════════════════════════════════════════
#  CONTACTOS
# ══════════════════════════════════════════════════════════════════

class ContactosTests(Base):
    def test_tres_personales_con_titular_y_dos_laborales(self):
        r = self.post('contactos_guardar', {
            'personales': [{'numero': '11 1111-1111', 'tiene_whatsapp': True},
                           {'numero': '11 2222-2222', 'descripcion': 'Esposa María'},
                           {'numero': '11 3333-3333', 'descripcion': 'Hijo Tomás'}],
            'laborales': [{'numero': '011 4444-4444', 'tipo': 'fijo', 'descripcion': 'Oficina'},
                          {'numero': '11 5555-5555', 'descripcion': 'Comercio'}]}, [self.cliente.pk])
        self.assertEqual(r.status_code, 200, r.content)
        personales, laborales = sv.contactos_de(self.cliente)
        self.assertEqual([t.numero for t in personales], ['11 1111-1111', '11 2222-2222', '11 3333-3333'])
        self.assertTrue(personales[0].es_titular)
        self.assertFalse(any(t.es_titular for t in personales[1:] + laborales))
        self.assertEqual([t.descripcion for t in laborales], ['Oficina', 'Comercio'])
        self.assertEqual(sv.telefono_titular(self.cliente).numero, '11 1111-1111')

    def test_limites_y_obligatorios(self):
        cuatro = [{'numero': f'11 000{i}', 'descripcion': 'x'} for i in range(4)]
        self.assertEqual(self.post('contactos_guardar', {'personales': cuatro}, [self.cliente.pk]).status_code, 400)
        tres_lab = [{'numero': f'11 900{i}'} for i in range(3)]
        r = self.post('contactos_guardar', {'personales': [{'numero': '1'}], 'laborales': tres_lab}, [self.cliente.pk])
        self.assertEqual(r.status_code, 400)
        r = self.post('contactos_guardar', {'personales': [{'numero': '1'}, {'numero': '2'}]}, [self.cliente.pk])
        self.assertIn('a quién pertenece', r.json()['error'])
        r = self.post('contactos_guardar', {'personales': [], 'laborales': [{'numero': '3'}]}, [self.cliente.pk])
        self.assertIn('titular', r.json()['error'])
        self.assertFalse(self.cliente.telefonos.exists())

    def test_la_ficha_de_clientes_conserva_el_uso_y_controla_el_maximo(self):
        sv.guardar_contactos(self.cliente, [{'numero': '111'}], [{'numero': '999', 'descripcion': 'Oficina'}])
        admin = Usuario.objects.create_superuser('adm_st', 'a@test.local', 'x')
        self.client.force_login(admin)
        base = {'pk': self.cliente.pk, 'tipo': 'persona', 'nombre': 'Juan', 'apellido': 'López', 'estado': 'activo',
                'canal_preferido': 'whatsapp', 'nivel_riesgo': 'bajo', 'scoring': '1000'}
        r = self.client.post(reverse('core:cliente_acciones'), {
            **base, 'tel_numero[]': ['111', '999'], 'tel_tipo[]': ['movil', 'movil'],
            'tel_desc[]': ['', 'Oficina'], 'tel_titular[]': ['1', '0'], 'tel_whatsapp[]': ['0', '0']})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(dict(self.cliente.telefonos.values_list('numero', 'uso')), {'111': 'personal', '999': 'laboral'})
        r = self.client.post(reverse('core:cliente_acciones'), {
            **base, 'tel_numero[]': ['1', '2', '3', '4'], 'tel_tipo[]': ['movil'] * 4,
            'tel_desc[]': [''] * 4, 'tel_titular[]': ['0'] * 4, 'tel_whatsapp[]': ['0'] * 4})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.cliente.telefonos.count(), 2)
        # Alta suelta desde la ficha: también controla el máximo
        sv.guardar_contactos(self.cliente, [{'numero': '1'}, {'numero': '2', 'descripcion': 'a'},
                                            {'numero': '3', 'descripcion': 'b'}], [])
        r = self.client.post(reverse('core:cliente_telefonos', args=[self.cliente.pk]),
                             {'numero': '4', 'tipo': 'movil'})
        self.assertEqual(r.status_code, 400)


# ══════════════════════════════════════════════════════════════════
#  ÓRDENES
# ══════════════════════════════════════════════════════════════════

class OrdenTests(Base):
    def test_recorrido_completo_con_presupuesto_sena_repuesto_y_entrega(self):
        orden = self.orden(sena=D('5000'))
        self.assertTrue(orden.numero.startswith('OS-'))
        self.assertEqual(orden.pagado, D('5000'))
        self.assertEqual(sv.saldo_cliente(self.cliente), D('-5000'))   # seña a favor hasta la entrega
        sv.cambiar_estado(orden, 'diagnostico', self.staff)
        # Sin ítems ni diagnóstico no hay presupuesto
        with self.assertRaises(ErrorTecnico):
            sv.cambiar_estado(orden, 'presupuestado', self.staff)
        sv.agregar_item(orden, 'mano_obra', 'Cambio de pantalla', 1, '8000', usuario=self.staff)
        sv.agregar_item(orden, 'repuesto', cantidad=1, articulo=self.pantalla, usuario=self.staff)
        self.pantalla.refresh_from_db()
        self.assertEqual(self.pantalla.stock, D('2'))
        with self.assertRaises(ErrorTecnico):
            sv.cambiar_estado(orden, 'presupuestado', self.staff)
        OrdenServicio.objects.filter(pk=orden.pk).update(diagnostico='Pantalla rota')
        sv.cambiar_estado(orden, 'presupuestado', self.staff)
        with self.assertRaises(ErrorTecnico):
            sv.cambiar_estado(orden, 'aprobado', self.staff)              # falta el medio
        sv.cambiar_estado(orden, 'aprobado', self.staff, medio_aprobacion='whatsapp')
        sv.cambiar_estado(orden, 'reparacion', self.staff)
        with self.assertRaises(ErrorTecnico):
            sv.cambiar_estado(orden, 'listo', self.staff)                 # falta el trabajo realizado
        orden.refresh_from_db()
        orden.trabajo_realizado = 'Se cambió la pantalla'
        orden.save()
        sv.cambiar_estado(orden, 'listo', self.staff)
        with self.assertRaises(ErrorTecnico):
            sv.cambiar_estado(orden, 'entregado', self.staff)             # falta quién retira
        orden = sv.cambiar_estado(orden, 'entregado', self.staff, entregado_a='Juan López', pago=D('33000'),
                                  medio_pago='transferencia')
        self.assertEqual(orden.total, D('38000'))
        self.assertEqual(orden.saldo, D('0'))
        self.assertEqual(sv.saldo_cliente(self.cliente), D('0'))
        self.assertEqual(MovimientoCuenta.objects.filter(orden=orden, tipo='cargo').count(), 1)
        self.assertEqual(orden.garantia_hasta, timezone.localdate() + timedelta(days=30))
        self.assertTrue(orden.en_garantia)
        # Cerrada: no se cambian ítems ni se pasa a otro estado
        with self.assertRaises(ErrorTecnico):
            sv.agregar_item(orden, 'mano_obra', 'Extra', 1, '100')
        with self.assertRaises(ErrorTecnico):
            sv.cambiar_estado(orden, 'reparacion', self.staff)
        self.assertGreaterEqual(orden.eventos.count(), 8)

    def test_transicion_invalida(self):
        orden = self.orden()
        with self.assertRaises(ErrorTecnico):
            sv.cambiar_estado(orden, 'entregado', self.staff, entregado_a='x')
        with self.assertRaises(ErrorTecnico):
            sv.cambiar_estado(orden, 'inventado', self.staff)

    def test_cancelar_devuelve_repuestos_y_quitar_tambien(self):
        orden = self.orden()
        item = sv.agregar_item(orden, 'repuesto', cantidad=2, articulo=self.pantalla, usuario=self.staff)
        self.pantalla.refresh_from_db()
        self.assertEqual(self.pantalla.stock, D('1'))
        sv.quitar_item(item, self.staff)
        self.pantalla.refresh_from_db()
        self.assertEqual(self.pantalla.stock, D('3'))
        sv.agregar_item(orden, 'repuesto', cantidad=1, articulo=self.pantalla, usuario=self.staff)
        with self.assertRaises(ErrorTecnico):
            sv.cambiar_estado(orden, 'cancelado', self.staff)             # falta el motivo
        sv.cambiar_estado(orden, 'cancelado', self.staff, nota='El cliente no quiso')
        self.pantalla.refresh_from_db()
        self.assertEqual(self.pantalla.stock, D('3'))
        self.assertFalse(MovimientoCuenta.objects.filter(orden=orden, tipo='cargo').exists())

    def test_stock_insuficiente(self):
        orden = self.orden()
        with self.assertRaises(ErrorTecnico):
            sv.agregar_item(orden, 'repuesto', cantidad=4, articulo=self.pantalla)
        self.assertFalse(orden.items.exists())
        self.pantalla.refresh_from_db()
        self.assertEqual(self.pantalla.stock, D('3'))

    def test_presupuesto_rechazado_se_devuelve_sin_reparar_y_sin_garantia(self):
        orden = self.orden()
        sv.agregar_item(orden, 'mano_obra', 'Revisión', 1, '3000')
        orden.diagnostico = 'Placa dañada'
        orden.save()
        sv.cambiar_estado(orden, 'diagnostico')
        sv.cambiar_estado(orden, 'presupuestado')
        sv.cambiar_estado(orden, 'rechazado')
        orden = sv.cambiar_estado(orden, 'listo', resultado='reparado')
        self.assertEqual(orden.resultado, 'rechazado')
        orden = sv.cambiar_estado(orden, 'entregado', entregado_a='Juan')
        self.assertIsNone(orden.garantia_hasta)
        self.assertEqual(sv.saldo_cliente(self.cliente), D('3000'))    # la revisión se cobra

    def test_endpoints_recepcion_con_equipo_nuevo_y_cambio_de_estado(self):
        r = self.post('orden_crear', {
            'cliente_id': self.cliente.pk,
            'equipo': {'tipo': 'impresora', 'marca': 'Epson', 'modelo': 'L3150', 'tecnologia_impresion': 'continuo'},
            'falla_reportada': 'Imprime con rayas', 'tipo_servicio': 'reparacion', 'prioridad': 'urgente',
            'accesorios': 'Cable de alimentación', 'clave_desbloqueo': '', 'contador_ingreso': 12000,
            'remoto': False, 'garantia_dias': 60, 'sena': '2000', 'medio_sena': 'efectivo'})
        self.assertEqual(r.status_code, 200, r.content)
        orden = OrdenServicio.objects.get(pk=r.json()['id'])
        self.assertEqual(orden.equipo.marca, 'Epson')
        self.assertEqual(orden.equipo.contador_paginas, 12000)
        self.assertEqual(orden.prioridad, 'urgente')
        self.assertEqual(orden.garantia_dias, 60)
        self.assertEqual(orden.pagado, D('2000'))
        self.assertTrue(FichaTecnica.objects.filter(cliente=self.cliente).exists())
        # Equipo nuevo inválido: no crea nada
        r = self.post('orden_crear', {'cliente_id': self.cliente.pk, 'equipo': {'tipo': 'celular', 'marca': ''},
                                      'falla_reportada': 'No prende'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('equipo_marca', r.json()['errors'])
        self.assertEqual(Equipo.objects.count(), 2)
        # Falla vacía
        r = self.post('orden_crear', {'cliente_id': self.cliente.pk, 'equipo_id': self.equipo.pk, 'falla_reportada': ''})
        self.assertEqual(r.status_code, 400)
        # Cambio de estado e ítem por endpoint
        self.assertEqual(self.post('orden_estado', {'estado': 'diagnostico'}, [orden.pk]).status_code, 200)
        r = self.post('orden_estado', {'estado': 'presupuestado'}, [orden.pk])
        self.assertEqual(r.status_code, 400)
        self.assertIn('mano de obra', r.json()['error'])
        r = self.post('orden_item', {'accion': 'agregar', 'tipo': 'mano_obra', 'descripcion': 'Limpieza de cabezal',
                                     'cantidad': '1', 'precio_unitario': '9.500,50'}, [orden.pk])
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(orden.items.get().precio_unitario, D('9500.50'))
        # Actualizar solo un campo no borra los demás
        self.assertEqual(self.post('orden_actualizar', {'diagnostico': 'Cabezal tapado'}, [orden.pk]).status_code, 200)
        orden.refresh_from_db()
        self.assertEqual((orden.diagnostico, orden.accesorios, orden.prioridad),
                         ('Cabezal tapado', 'Cable de alimentación', 'urgente'))
        self.assertEqual(self.post('orden_nota', {'texto': 'Llamar a la tarde', 'visible': False}, [orden.pk]).status_code, 200)
        self.assertEqual(self.post('orden_pago', {'monto': '1000', 'medio': 'mercadopago'}, [orden.pk]).status_code, 200)
        self.assertEqual(orden.pagado, D('3000'))

    def test_la_clave_de_desbloqueo_solo_con_permiso(self):
        orden = self.orden(clave_desbloqueo='1-5-9-8')
        r = self.client.get(reverse('tecnico:orden_clave', args=[orden.pk]))
        self.assertEqual(r.json()['clave'], '1-5-9-8')
        tecnico = _usuario_con('tec_sin_clave', ['ver_tecnico', 'gestionar_ordenes_tecnico'])
        self.client.force_login(tecnico)
        self.assertEqual(self.client.get(reverse('tecnico:orden_clave', args=[orden.pk])).status_code, 403)
        r = self.client.get(reverse('tecnico:orden_detalle', args=[orden.pk]))
        self.assertNotContains(r, '1-5-9-8')
        # Sin permiso de credenciales, editar la orden no borra la clave
        self.post('orden_actualizar', {'diagnostico': 'x', 'clave_desbloqueo': ''}, [orden.pk])
        orden.refresh_from_db()
        self.assertEqual(orden.clave_desbloqueo, '1-5-9-8')
        r = self.client.get(reverse('tecnico:orden_imprimir', args=[orden.pk]))
        self.assertNotContains(r, '1-5-9-8')


# ══════════════════════════════════════════════════════════════════
#  CUENTA CORRIENTE Y STOCK
# ══════════════════════════════════════════════════════════════════

class CuentaStockTests(Base):
    def test_venta_de_insumo_descuenta_stock_y_anular_lo_devuelve(self):
        tinta = Articulo.objects.create(nombre='Tinta negra T664', tipo='insumo', precio_venta=D('4500'))
        sv.mover_stock(tinta, 10, 'compra', costo=D('2000'))
        tinta.refresh_from_db()
        self.assertEqual(tinta.costo, D('2000'))
        r = self.post('cuenta_cargo', {'articulo_id': tinta.pk, 'cantidad': 2}, [self.cliente.pk])
        self.assertEqual(r.status_code, 200, r.content)
        tinta.refresh_from_db()
        self.assertEqual(tinta.stock, D('8'))
        self.assertEqual(sv.saldo_cliente(self.cliente), D('9000'))
        mov = MovimientoCuenta.objects.get(pk=r.json()['id'])
        self.assertEqual(self.post('movimiento_anular', {'id': mov.pk}).status_code, 400)   # falta motivo
        self.assertEqual(self.post('movimiento_anular', {'id': mov.pk, 'motivo': 'Error'}).status_code, 200)
        tinta.refresh_from_db()
        self.assertEqual(tinta.stock, D('10'))
        self.assertEqual(sv.saldo_cliente(self.cliente), D('0'))
        self.assertEqual(self.post('movimiento_anular', {'id': mov.pk, 'motivo': 'otra vez'}).status_code, 400)

    def test_pagos_y_cargos_manuales(self):
        self.assertEqual(self.post('cuenta_cargo', {'concepto': 'Visita a domicilio', 'monto': '7000'},
                                   [self.cliente.pk]).status_code, 200)
        self.assertEqual(self.post('cuenta_pago', {'monto': '2000', 'medio': 'efectivo'}, [self.cliente.pk]).status_code, 200)
        self.assertEqual(sv.saldo_cliente(self.cliente), D('5000'))
        for malo in ({'monto': '0', 'medio': 'efectivo'}, {'monto': '10', 'medio': 'bitcoin'},
                     {'monto': 'abc', 'medio': 'efectivo'},
                     {'monto': '10', 'medio': 'efectivo', 'fecha': str(timezone.localdate() + timedelta(days=1))}):
            self.assertEqual(self.post('cuenta_pago', malo, [self.cliente.pk]).status_code, 400, malo)
        self.assertEqual(self.post('cuenta_cargo', {'concepto': '', 'monto': '5'}, [self.cliente.pk]).status_code, 400)

    def test_articulos_entrada_y_ajuste(self):
        r = self.post('articulo_guardar', {'nombre': 'Batería A10', 'tipo': 'repuesto', 'codigo': 'BAT-A10',
                                           'costo': '6000', 'precio_venta': '12000', 'stock_minimo': '2',
                                           'stock_inicial': '5'})
        self.assertEqual(r.status_code, 200, r.content)
        art = Articulo.objects.get(codigo='BAT-A10')
        self.assertEqual(art.stock, D('5'))
        self.assertEqual(self.post('articulo_guardar', {'nombre': 'Otra', 'codigo': 'BAT-A10'}).status_code, 400)
        self.assertEqual(self.post('articulo_movimiento', {'id': art.pk, 'tipo': 'compra', 'cantidad': '3',
                                                           'costo': '6500'}).status_code, 200)
        self.assertEqual(self.post('articulo_movimiento', {'id': art.pk, 'tipo': 'ajuste', 'stock_real': '7',
                                                           'motivo': 'Conteo'}).status_code, 200)
        art.refresh_from_db()
        self.assertEqual((art.stock, art.costo), (D('7'), D('6500')))
        self.assertEqual(list(art.movimientos.values_list('tipo', flat=True)), ['ajuste', 'compra', 'compra'])
        self.assertEqual(self.post('articulo_movimiento', {'id': art.pk, 'tipo': 'ajuste', 'stock_real': '-1'}).status_code, 400)
        # Editar solo el precio no toca el resto
        self.assertEqual(self.post('articulo_guardar', {'id': art.pk, 'precio_venta': '13000'}).status_code, 200)
        art.refresh_from_db()
        self.assertEqual((art.nombre, art.precio_venta, art.stock), ('Batería A10', D('13000'), D('7')))


# ══════════════════════════════════════════════════════════════════
#  MANTENIMIENTO Y EQUIPOS
# ══════════════════════════════════════════════════════════════════

class MantenimientoTests(Base):
    def test_plan_genera_orden_y_al_entregar_reprograma(self):
        pc = Equipo.objects.create(cliente=self.cliente, tipo='pc', marca='HP', remoto_id='123 456 789')
        r = self.post('plan_guardar', {'equipo_id': pc.pk, 'nombre': 'Mantenimiento semestral', 'frecuencia_dias': 180,
                                       'proxima_fecha': str(timezone.localdate()), 'remoto': True, 'precio': '15000'})
        self.assertEqual(r.status_code, 200, r.content)
        plan = PlanMantenimiento.objects.get()
        self.assertTrue(plan.vencido)
        r = self.post('plan_generar', {'id': plan.pk})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.post('plan_generar', {'id': plan.pk}).status_code, 400)   # ya hay una abierta
        orden = plan.ordenes.get()
        self.assertTrue(orden.remoto)
        self.assertEqual(orden.total, D('15000'))
        orden.trabajo_realizado = 'Limpieza y actualización'
        orden.save()
        sv.cambiar_estado(orden, 'reparacion')
        sv.cambiar_estado(orden, 'listo')
        sv.cambiar_estado(orden, 'entregado', entregado_a='Remoto')
        plan.refresh_from_db()
        self.assertEqual(plan.ultima_fecha, timezone.localdate())
        self.assertEqual(plan.proxima_fecha, timezone.localdate() + timedelta(days=180))
        self.assertFalse(plan.vencido)

    def test_remoto_necesita_id_y_la_clave_solo_con_permiso(self):
        r = self.post('equipo_guardar', {'cliente_id': self.cliente.pk, 'tipo': 'notebook', 'marca': 'Lenovo',
                                         'remoto_id': 'abc'})
        self.assertIn('remoto_id', r.json()['errors'])
        r = self.post('equipo_guardar', {'cliente_id': self.cliente.pk, 'tipo': 'notebook', 'marca': 'Lenovo',
                                         'remoto_id': '987654321', 'remoto_clave': 'Secreta#1'})
        self.assertEqual(r.status_code, 200, r.content)
        nb = Equipo.objects.get(pk=r.json()['id'])
        r = self.client.get(reverse('tecnico:equipo_credenciales', args=[nb.pk]))
        self.assertEqual(r.json()['remoto_clave'], 'Secreta#1')
        tecnico = _usuario_con('tec_equipos', ['ver_tecnico', 'gestionar_equipos_tecnico'])
        self.client.force_login(tecnico)
        self.assertEqual(self.client.get(reverse('tecnico:equipo_credenciales', args=[nb.pk])).status_code, 403)
        self.assertNotContains(self.client.get(reverse('tecnico:equipo', args=[nb.pk])), 'Secreta#1')
        # Editar sin permiso de credenciales no borra la contraseña
        self.post('equipo_guardar', {'id': nb.pk, 'modelo': 'T14', 'remoto_clave': ''})
        nb.refresh_from_db()
        self.assertEqual((nb.modelo, nb.remoto_clave, nb.marca), ('T14', 'Secreta#1', 'Lenovo'))

    def test_imei_invalido_y_baja_con_ordenes_abiertas(self):
        r = self.post('equipo_guardar', {'cliente_id': self.cliente.pk, 'tipo': 'celular', 'marca': 'Moto', 'imei': '123'})
        self.assertIn('imei', r.json()['errors'])
        self.orden()
        self.assertEqual(self.post('equipo_activo', {'id': self.equipo.pk, 'activo': False}).status_code, 400)


# ══════════════════════════════════════════════════════════════════
#  PERMISOS Y PANTALLAS
# ══════════════════════════════════════════════════════════════════

def _usuario_con(username, permisos):
    u = Usuario.objects.create_user(username, f'{username}@test.local', 'x')
    for p in permisos:
        UsuarioPermisoOverride.objects.create(usuario=u, permiso=p, concedido=True)
    return u


class PantallasTests(Base):
    def _datos(self):
        orden = self.orden(clave_desbloqueo='0000')
        sv.agregar_item(orden, 'repuesto', cantidad=1, articulo=self.pantalla)
        sv.guardar_contactos(self.cliente, [{'numero': '11 1111-1111', 'tiene_whatsapp': True}],
                             [{'numero': '011 4444-4444', 'descripcion': 'Oficina'}])
        plan = PlanMantenimiento.objects.create(equipo=self.equipo, proxima_fecha=timezone.localdate())
        sv.registrar_pago(self.cliente, '100', 'efectivo')
        return orden, plan

    def test_todas_las_pantallas_cargan(self):
        orden, plan = self._datos()
        paginas = [
            ('index', []), ('ordenes', []), ('orden_nueva', []), ('orden_detalle', [orden.pk]),
            ('orden_imprimir', [orden.pk]), ('clientes', []), ('cliente', [self.cliente.pk]),
            ('equipos', []), ('equipo', [self.equipo.pk]), ('mantenimiento', []), ('stock', []),
            ('articulo', [self.pantalla.pk]), ('cuentas', []),
        ]
        for nombre, args in paginas:
            r = self.client.get(reverse(f'tecnico:{nombre}', args=args))
            self.assertEqual(r.status_code, 200, f'{nombre}: {r.status_code}')
        filtros = [('ordenes', {'estado': e}) for e in ('todas', 'atrasadas', 'listo', 'abiertas')]
        filtros += [('ordenes', {'q': 'samsung', 'tipo_equipo': 'celular', 'desde': '2020-01-01'}),
                    ('clientes', {'q': 'lopez'}), ('clientes', {'q': 'juan lopez'}),
                    ('equipos', {'q': '3569', 'remoto': '1', 'inactivos': '1'}),
                    ('mantenimiento', {'ver': 'vencidos'}), ('mantenimiento', {'ver': 'todos'}),
                    ('stock', {'bajo': '1', 'tipo': 'repuesto'}), ('cuentas', {'ver': 'todos'}),
                    ('cuentas', {'ver': 'favor'}), ('orden_nueva', {'cliente': self.cliente.pk}),
                    ('orden_nueva', {'equipo': self.equipo.pk}), ('orden_nueva', {'garantia': orden.pk})]
        for nombre, params in filtros:
            r = self.client.get(reverse(f'tecnico:{nombre}'), params)
            self.assertEqual(r.status_code, 200, f'{nombre} {params}')
        r = self.client.get(reverse('tecnico:cliente_buscar'), {'q': 'FAMILIALOPEZ'})
        self.assertEqual(r.json()['resultados'][0]['familia'], 'FAMILIALOPEZ')
        r = self.client.get(reverse('tecnico:articulo_buscar'), {'q': 'pantalla'})
        self.assertEqual(r.json()['resultados'][0]['nombre'], 'Pantalla A10')
        # El área aparece en el inicio del sistema
        self.assertContains(self.client.get(reverse('core:home')), reverse('tecnico:index'))

    def test_sin_permiso(self):
        orden, _ = self._datos()
        nadie = Usuario.objects.create_user('nadie_st', 'n@test.local', 'x')
        self.client.force_login(nadie)
        self.assertEqual(self.client.get(reverse('tecnico:index')).status_code, 403)
        self.assertEqual(self.post('orden_estado', {'estado': 'diagnostico'}, [orden.pk]).status_code, 403)
        lector = _usuario_con('lector_st', ['ver_tecnico'])
        self.client.force_login(lector)
        self.assertEqual(self.client.get(reverse('tecnico:orden_detalle', args=[orden.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse('tecnico:orden_nueva')).status_code, 403)
        for nombre, data, args in [('orden_estado', {'estado': 'diagnostico'}, [orden.pk]),
                                   ('cuenta_pago', {'monto': '1', 'medio': 'efectivo'}, [self.cliente.pk]),
                                   ('articulo_guardar', {'nombre': 'x'}, []),
                                   ('contactos_guardar', {'personales': [{'numero': '1'}]}, [self.cliente.pk])]:
            self.assertEqual(self.post(nombre, data, args).status_code, 403, nombre)
        # Con órdenes pero sin permiso de cancelar
        tecnico = _usuario_con('tec_st', ['ver_tecnico', 'gestionar_ordenes_tecnico'])
        self.client.force_login(tecnico)
        self.assertEqual(self.post('orden_estado', {'estado': 'cancelado', 'nota': 'x'}, [orden.pk]).status_code, 403)
        self.assertEqual(self.post('orden_estado', {'estado': 'diagnostico'}, [orden.pk]).status_code, 200)

    def test_cliente_rapido(self):
        r = self.post('cliente_rapido', {'nombre': 'Carla', 'apellido': 'Gómez', 'dni': '33.444.555',
                                         'personales': [{'numero': '11 7777-7777'}]})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['familia'], 'FAMILIAGOMEZ')
        nuevo = Cliente.objects.get(dni='33444555')
        self.assertTrue(nuevo.telefonos.get().es_titular)
        r = self.post('cliente_rapido', {'nombre': 'Otra', 'apellido': 'Persona', 'dni': '33444555'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('Ya existe un cliente con ese DNI', r.json()['error'])
        self.assertEqual(self.post('cliente_rapido', {'nombre': 'Sin apellido'}).status_code, 400)
        self.assertEqual(self.post('ficha_crear', {'cliente_id': self.cliente.pk}).json()['familia'], 'FAMILIALOPEZ')


# ══════════════════════════════════════════════════════════════════
#  CONSULTA PÚBLICA
# ══════════════════════════════════════════════════════════════════

class PortalTests(Base):
    def setUp(self):
        super().setUp()
        cache.clear()
        parche = mock.patch('core.views_publico.time.sleep')
        parche.start()
        self.addCleanup(parche.stop)
        self.client.logout()

    def test_el_cliente_ve_su_equipo_en_el_taller_por_familia(self):
        orden = self.orden(observaciones_cliente='Esperamos el repuesto el lunes')
        sv.agregar_item(orden, 'mano_obra', 'Revisión', 1, '3000')
        orden.diagnostico = 'Pin de carga'
        orden.notas_internas = 'NOTA-INTERNA-SECRETA'
        orden.clave_desbloqueo = 'CLAVE-0000'
        orden.save()
        sv.cambiar_estado(orden, 'diagnostico')
        sv.cambiar_estado(orden, 'presupuestado')
        # Otro López con familia FAMILIALOPEZ2
        otro = Cliente.objects.create(nombre='Ana', apellido='Lopez', dni='28000999')
        sv.ficha_de(otro)
        r = self.client.post(reverse('core:consulta'), {'dato': 'familialopez', 'verificacion': '222'})
        self.assertEqual(r.context['modo'], 'resultado')
        self.assertEqual([f['cliente'] for f in r.context['fichas']], [self.cliente])
        f = r.context['fichas'][0]
        self.assertEqual(f['resumen']['equipos_taller'], 1)
        self.assertIn(('Familia', 'FAMILIALOPEZ'), f['identificaciones'])
        self.assertContains(r, 'Samsung A10')
        self.assertContains(r, 'Presupuesto enviado')
        self.assertContains(r, 'Esperamos el repuesto el lunes')
        for secreto in ('NOTA-INTERNA-SECRETA', 'CLAVE-0000'):
            self.assertNotContains(r, secreto)
        # FAMILIALOPEZ + DNI de Ana → la otra familia (FAMILIALOPEZ2)
        r = self.client.post(reverse('core:consulta'), {'dato': 'FAMILIALOPEZ', 'verificacion': '999'})
        self.assertEqual([f['cliente'] for f in r.context['fichas']], [otro])
        r = self.client.post(reverse('core:consulta'), {'dato': 'Familia López 2', 'verificacion': '999'})
        self.assertEqual([f['cliente'] for f in r.context['fichas']], [otro])
        # Familia con número exacto pero DNI de otro: nada
        r = self.client.post(reverse('core:consulta'), {'dato': 'FAMILIALOPEZ2', 'verificacion': '222'})
        self.assertNotIn('fichas', r.context)

    def test_saldo_del_taller_suma_en_el_estado_de_cuenta(self):
        sv.registrar_cargo(self.cliente, 'Reparación', '12000')
        sv.registrar_pago(self.cliente, '2000', 'efectivo')
        r = self.client.post(reverse('core:consulta'), {'dato': '30111222'})
        f = r.context['fichas'][0]
        self.assertEqual(f['resumen']['saldo'], D('10000'))
        self.assertEqual(f['resumen']['ultimo_pago']['monto'], '$ 2.000,00')

    def test_pagina_publica_del_area(self):
        r = self.client.get(reverse('core:area', args=['tecnico']))
        self.assertContains(r, 'Servicio técnico')
        self.assertContains(r, 'FAMILIALOPEZ')


class DemoTests(TestCase):
    def test_carga_y_borra_los_datos_de_ejemplo(self):
        from io import StringIO
        from django.core.management import call_command
        call_command('demo_tecnico', stdout=StringIO())
        self.assertEqual(OrdenServicio.objects.count(), 6)
        self.assertEqual(set(FichaTecnica.objects.values_list('familia', flat=True)),
                         {'FAMILIALOPEZ', 'FAMILIALOPEZ2', 'FAMILIAGOMEZ'})
        self.assertEqual(OrdenServicio.objects.get(estado='entregado').saldo, D('5000'))
        call_command('demo_tecnico', stdout=StringIO())           # no duplica
        self.assertEqual(OrdenServicio.objects.count(), 6)
        call_command('demo_tecnico', '--borrar', stdout=StringIO())
        self.assertFalse(OrdenServicio.objects.exists())
        self.assertFalse(Articulo.objects.exists())
        self.assertFalse(Cliente.objects.filter(tags='DEMO-TECNICO').exists())



# ══════════════════════════════════════════════════════════════════
#  N.º DE PARTE, CARTUCHOS, IDs REMOTOS Y KAIROSREMOTE
# ══════════════════════════════════════════════════════════════════

FILA_KR = {
    'codigo': 121785391, 'alias': 'PC Juan', 'nombre_equipo': 'DESKTOP-JUAN', 'tipo': 'pc', 'marca': '',
    'fabricante': 'Dell Inc.', 'modelo': 'OptiPlex 3080', 'modelo_manual': '', 'serie': 'DELL-SN-42',
    'parte': 'P/N-3080-X', 'sistema': 'windows', 'version_sistema': '11 Pro 23H2', 'arquitectura': 'x64',
    'version_kairos': '0.7.0', 'procesador': 'Intel Core i5-10500', 'memoria': '16 GB',
    'discos': [{'bus': 'NVMe', 'modelo': 'Kingston NV2', 'capacidad': '512 GB', 'particiones': []}],
    'ultima_senal': None, 'en_linea_desde': None, 'relay_conectado': None, 'ultima_ip': '190.1.2.3',
    'bateria': None, 'cargando': None, 'baja': None, 'alta': None,
    'cliente_numero': 7, 'cliente_apellido': 'López', 'cliente_nombre': 'Juan', 'cliente_familia': 'López',
    'cliente_celular': '11 5555-1111', 'cliente_provincia': 'Buenos Aires',
}


class IdsRemotosTests(Base):
    def test_campos_nuevos_y_validacion_de_ids(self):
        r = self.post('equipo_guardar', {'cliente_id': self.cliente.pk, 'tipo': 'impresora', 'marca': 'HP',
                                         'modelo': 'LaserJet P1102w', 'numero_parte': 'CE658A', 'cartuchos': '85A',
                                         'teamviewer_id': '1 234 567 890', 'anydesk_id': 'taller@ad',
                                         'rustdesk_id': '123456789'})
        self.assertEqual(r.status_code, 200, r.content)
        hp = Equipo.objects.get(pk=r.json()['id'])
        self.assertEqual((hp.numero_parte, hp.cartuchos), ('CE658A', '85A'))
        self.assertTrue(hp.remoto_habilitado)            # se habilita solo al tener un ID
        self.assertEqual([a['nombre'] for a in hp.accesos_remotos], ['TeamViewer', 'AnyDesk', 'RustDesk'])
        self.assertEqual(hp.accesos_remotos[1]['abrir'], 'anydesk:taller@ad')
        self.assertEqual(hp.identificacion, 'P/N CE658A')
        for campo, valor in (('teamviewer_id', '12ab'), ('rustdesk_id', '12'), ('anydesk_id', 'mal;id')):
            r = self.post('equipo_guardar', {'id': hp.pk, campo: valor})
            self.assertIn(campo, r.json()['errors'], campo)
        # Un celular no guarda cartuchos
        r = self.post('equipo_guardar', {'id': self.equipo.pk, 'cartuchos': '664'})
        self.equipo.refresh_from_db()
        self.assertEqual(self.equipo.cartuchos, '')
        # Sin IDs, sin acceso remoto
        self.post('equipo_guardar', {'id': hp.pk, 'teamviewer_id': '', 'anydesk_id': '', 'rustdesk_id': ''})
        hp.refresh_from_db()
        self.assertFalse(hp.remoto_habilitado)
        # Se busca por N.º de parte, cartucho e ID remoto
        self.post('equipo_guardar', {'id': hp.pk, 'anydesk_id': '987 654 321'})
        for q in ('CE658A', '85A', '987 654 321'):
            r = self.client.get(reverse('tecnico:equipos'), {'q': q})
            self.assertEqual([e.pk for e in r.context['pagina'].object_list], [hp.pk], q)

    def test_insumos_compatibles_con_la_impresora(self):
        epson = Equipo.objects.create(cliente=self.cliente, tipo='impresora', marca='Epson', cartuchos='664 · T544')
        Articulo.objects.create(nombre='Tinta Epson 664 negra', tipo='insumo', precio_venta=D('5000'))
        Articulo.objects.create(nombre='Tóner 85A', tipo='insumo')
        r = self.client.get(reverse('tecnico:equipo', args=[epson.pk]))
        self.assertEqual([a.nombre for a in r.context['insumos_compatibles']], ['Tinta Epson 664 negra'])


@mock.patch('areas.tecnico.kairosremote.configurado', return_value=True)
class KairosRemoteTests(Base):
    def setUp(self):
        super().setUp()
        cache.clear()
        sv.guardar_contactos(self.cliente, [{'numero': '11 5555-1111'}], [])

    def _pc(self, **kw):
        datos = dict(cliente=self.cliente, tipo='pc', marca='', remoto_id='121 785 391')
        datos.update(kw)
        return Equipo.objects.create(**datos)

    def test_vincula_trae_los_datos_y_completa_lo_vacio(self, _configurado):
        from . import kairosremote as kr
        pc = self._pc(modelo='Lo cargó el técnico')
        with mock.patch.object(kr, '_consultar', return_value=dict(FILA_KR)) as consulta:
            estado, foto = kr.vincular(pc)
        consulta.assert_called_once_with(121785391)
        self.assertEqual(estado, 'vinculado')
        pc.refresh_from_db()
        self.assertIsNotNone(pc.kr_vinculado_en)
        self.assertEqual(pc.kr['nombre_equipo'], 'DESKTOP-JUAN')
        self.assertEqual(pc.marca, 'Dell Inc.')                       # estaba vacío
        self.assertEqual(pc.modelo, 'Lo cargó el técnico')            # no se pisa
        self.assertEqual((pc.numero_serie, pc.numero_parte), ('DELL-SN-42', 'P/N-3080-X'))
        self.assertEqual(pc.sistema_operativo, 'Windows 11 Pro 23H2')
        self.assertIn('Intel Core i5-10500', pc.especificaciones)
        self.assertIn('Kingston NV2 512 GB', pc.especificaciones)
        self.assertTrue(kr.mismo_titular(pc, foto))
        self.assertFalse(kr.en_linea(foto))
        foto_en_linea = dict(foto, ultima_senal=timezone.now().isoformat())
        self.assertTrue(kr.en_linea(foto_en_linea))

    def test_pantalla_del_equipo_y_boton_actualizar(self, _configurado):
        from . import kairosremote as kr
        pc = self._pc()
        fila = dict(FILA_KR, ultima_senal=timezone.now())
        with mock.patch.object(kr, '_consultar', return_value=fila):
            r = self.client.get(reverse('tecnico:equipo', args=[pc.pk]))
            self.assertContains(r, 'DESKTOP-JUAN')
            self.assertContains(r, 'Intel Core i5-10500')
            self.assertContains(r, 'Mismo titular')
            self.assertContains(r, 'En línea')
            self.assertContains(r, 'acc-%d-kairosremote' % pc.pk)
            self.assertEqual(self.post('equipo_kairosremote', args=[pc.pk]).json()['estado'], 'vinculado')

    def test_otro_titular_no_encontrado_y_sin_conexion(self, _configurado):
        from . import kairosremote as kr
        pc = self._pc()
        otro = dict(FILA_KR, cliente_apellido='Pérez', cliente_familia='Pérez', cliente_celular='11 9999-0000')
        with mock.patch.object(kr, '_consultar', return_value=otro):
            r = self.client.get(reverse('tecnico:equipo', args=[pc.pk]))
        self.assertContains(r, 'no coincide con el titular')
        # KairosRemote no responde: se muestra la última foto
        pc.refresh_from_db()
        with mock.patch.object(kr, '_consultar', side_effect=kr.NoDisponible('caído')):
            cache.clear()
            estado, foto = kr.vincular(pc)
        self.assertEqual(estado, 'no_disponible')
        self.assertEqual(foto['nombre_equipo'], 'DESKTOP-JUAN')
        # El ID ya no existe en KairosRemote: se desvincula
        with mock.patch.object(kr, '_consultar', return_value=None):
            cache.clear()
            self.assertEqual(kr.vincular(pc)[0], 'no_encontrado')
        pc.refresh_from_db()
        self.assertIsNone(pc.kr)
        # Al guardar el equipo con el ID se vincula
        with mock.patch.object(kr, '_consultar', return_value=dict(FILA_KR)):
            r = self.post('equipo_guardar', {'id': pc.pk, 'remoto_id': '121785391'})
        self.assertEqual(r.json()['kairosremote'], 'vinculado')
        # Borrar el ID borra el vínculo
        self.post('equipo_guardar', {'id': pc.pk, 'remoto_id': ''})
        pc.refresh_from_db()
        self.assertIsNone(pc.kr_vinculado_en)

    def test_discos_como_texto_y_sistema_sin_repetir(self, _configurado):
        from . import kairosremote as kr
        import json
        fila = dict(FILA_KR, discos=json.dumps(FILA_KR['discos']), version_sistema='Windows 10 (10.0.19044)')
        foto = kr._foto(fila)
        self.assertEqual(foto['discos'][0]['modelo'], 'Kingston NV2')
        self.assertEqual(foto['sistema'], 'Windows 10 (10.0.19044)')
        self.assertEqual(kr._foto(dict(FILA_KR, sistema='android', version_sistema='16'))['sistema'], 'Android 16')

    def test_sin_conexion_configurada(self, _configurado):
        from . import kairosremote as kr
        with mock.patch.object(kr, 'configurado', return_value=False):
            pc = self._pc()
            self.assertEqual(kr.vincular(pc)[0], 'no_configurado')
            r = self.client.get(reverse('tecnico:equipo', args=[pc.pk]))
            self.assertEqual(r.status_code, 200)
        self.assertEqual(kr.codigo_de('121 785 391'), 121785391)
        self.assertIsNone(kr.codigo_de('12'))

    def test_nunca_se_migra_ni_se_escribe_en_kairosremote(self, _configurado):
        from .routers import SoloLecturaKairosRemote
        router = SoloLecturaKairosRemote()
        self.assertFalse(router.allow_migrate('kairosremote', 'tecnico'))
        self.assertIsNone(router.allow_migrate('default', 'tecnico'))
        from . import kairosremote as kr
        self.assertTrue(kr.SQL_EQUIPO.strip().upper().startswith('SELECT'))
        for prohibido in ('token_hash', 'remoto_cifrado', 'usuario_cifrado', 'usuarios'):
            self.assertNotIn(prohibido, kr.SQL_EQUIPO.replace('e.usuario_actual', ''))
