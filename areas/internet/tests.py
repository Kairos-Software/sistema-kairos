from datetime import date, timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Cliente, PERMISOS_CHOICES, Rol, Usuario, UsuarioPermisoOverride
from . import servicios
from .models import Abonado, CambioPlan, Cargo, Equipo, EventoAbonado, Nodo, OrdenTrabajo, Pago, Plan, Ticket
from .templatetags.internet_tags import json_campos, pesos

D = Decimal


class Base(TestCase):
    """Datos mínimos: un staff (pasa todos los permisos), un plan, un nodo y un cliente."""

    @classmethod
    def setUpTestData(cls):
        cls.staff = Usuario.objects.create_user('staff_net', 's@test.local', 'x', is_staff=True)
        cls.plan = Plan.objects.create(nombre='Fibra 300', tecnologia='fibra', bajada_mbps=300, subida_mbps=100,
                                       precio_mensual=D('20000.00'), costo_instalacion=D('15000.00'))
        cls.plan2 = Plan.objects.create(nombre='Fibra 600', tecnologia='fibra', bajada_mbps=600, subida_mbps=300,
                                        precio_mensual=D('30000.00'))
        cls.nodo = Nodo.objects.create(nombre='Nodo Centro', capacidad=100)
        cls.cliente = Cliente.objects.create(nombre='Ana', apellido='Gómez', dni='30111222',
                                             calle='San Martín', numero='123', localidad='Luján')

    def setUp(self):
        self.client.force_login(self.staff)

    def crear_abonado(self, **kw):
        datos = dict(cliente=self.cliente, plan=self.plan, estado=Abonado.ESTADO_ACTIVO, calle='San Martín',
                     altura='123', localidad='Luján', fecha_alta=date(2026, 1, 5),
                     fecha_inicio_servicio=date(2026, 1, 5), creado_por=self.staff)
        datos.update(kw)
        return Abonado.objects.create(**datos)

    def form_abonado(self, **kw):
        datos = {
            'cliente': self.cliente.pk, 'plan': self.plan.pk, 'estado': 'pendiente', 'fecha_alta': '2026-12-01',
            'calle': 'Mitre', 'altura': '450', 'localidad': 'Luján', 'provincia': 'Buenos Aires',
            'tipo_acceso': 'pppoe', 'usuario_pppoe': 'ana.gomez', 'clave_pppoe': 'secreta123',
            'portal_habilitado': 'on', 'nodo': self.nodo.pk, 'tipo_ip': 'dinamica', 'mac': 'aa-bb-cc-dd-ee-ff',
            'dia_vencimiento': '10', 'dias_gracia': '5', 'bonificacion_pct': '0', 'suspension_automatica': 'on',
        }
        datos.update(kw)
        return datos


# ══════════════════════════════════════════════════════════════════
#  PERMISOS
# ══════════════════════════════════════════════════════════════════

class PermisosTests(Base):
    def test_codigos_en_el_catalogo_y_agrupados_como_internet(self):
        codigos = {c for c, _ in PERMISOS_CHOICES if c.endswith('_internet')}
        self.assertEqual(len(codigos), 9)
        self.assertIn('ver_internet', codigos)
        self.assertTrue(all(len(c) <= 50 for c in codigos))

    def test_sin_sesion_va_al_login(self):
        self.client.logout()
        r = self.client.get(reverse('internet:index'))
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse('core:login'), r['Location'])

    def test_usuario_sin_permiso_ve_aviso_403(self):
        u = Usuario.objects.create_user('sinperm', 'n@test.local', 'x')
        self.client.force_login(u)
        r = self.client.get(reverse('internet:abonados'))
        self.assertContains(r, 'No tenés permiso para ver el área Internet', status_code=403)
        r = self.client.post(reverse('internet:plan_acciones'), {'nombre': 'X'})
        self.assertEqual(r.status_code, 403)
        self.assertIn('error', r.json())

    def test_solo_lectura_por_rol_no_puede_modificar(self):
        rol = Rol.objects.create(nombre='Atención', permisos='ver_internet')
        u = Usuario.objects.create_user('lector', 'l@test.local', 'x', rol=rol)
        self.client.force_login(u)
        self.assertEqual(self.client.get(reverse('internet:index')).status_code, 200)
        self.assertEqual(self.client.get(reverse('internet:abonado_nuevo')).status_code, 403)
        r = self.client.post(reverse('internet:plan_acciones'), {'nombre': 'Nuevo'})
        self.assertEqual(r.status_code, 403)
        ab = self.crear_abonado()
        r = self.client.post(reverse('internet:abonado_estado', args=[ab.pk]), {'estado': 'suspendido'})
        self.assertEqual(r.status_code, 403)

    def test_override_individual_habilita_una_accion(self):
        rol = Rol.objects.create(nombre='Técnico', permisos='ver_internet')
        u = Usuario.objects.create_user('tecnico1', 't@test.local', 'x', rol=rol)
        UsuarioPermisoOverride.objects.create(usuario=u, permiso='gestionar_planes_internet', concedido=True)
        self.client.force_login(u)
        r = self.client.post(reverse('internet:nodo_acciones'), {'nombre': 'Torre Norte', 'tipo': 'torre'})
        self.assertEqual(r.status_code, 200, r.content)

    def test_claves_ocultas_sin_permiso_de_credenciales(self):
        ab = self.crear_abonado(usuario_pppoe='u1', clave_pppoe='MiClaveSecreta')
        rol = Rol.objects.create(nombre='Lector', permisos='ver_internet')
        u = Usuario.objects.create_user('lector2', 'l2@test.local', 'x', rol=rol)
        self.client.force_login(u)
        r = self.client.get(reverse('internet:abonado_detalle', args=[ab.pk]))
        self.assertNotContains(r, 'MiClaveSecreta')
        self.assertContains(r, 'Oculta (sin permiso)')
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(reverse('internet:abonado_detalle', args=[ab.pk])), 'MiClaveSecreta')


# ══════════════════════════════════════════════════════════════════
#  PÁGINAS (smoke + filtros con basura)
# ══════════════════════════════════════════════════════════════════

class PaginasTests(Base):
    def test_todas_las_pantallas_responden(self):
        ab = self.crear_abonado(usuario_pppoe='ana')
        t = Ticket.objects.create(abonado=ab, asunto='Sin servicio')
        Equipo.objects.create(marca='Huawei', modelo='HG8145', numero_serie='S1')
        OrdenTrabajo.objects.create(abonado=ab, tipo='visita', fecha_programada=timezone.now())
        urls = [
            reverse('internet:index'), reverse('internet:abonados'), reverse('internet:abonado_nuevo'),
            reverse('internet:abonado_detalle', args=[ab.pk]), reverse('internet:abonado_editar', args=[ab.pk]),
            reverse('internet:planes'), reverse('internet:nodos'), reverse('internet:equipos'),
            reverse('internet:tickets'), reverse('internet:ticket_detalle', args=[t.pk]),
            reverse('internet:ordenes'), reverse('internet:facturacion'),
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_filtros_invalidos_no_rompen(self):
        self.crear_abonado()
        casos = [
            (reverse('internet:abonados'), {'page': 'abc', 'plan': 'x', 'nodo': '1e9', 'estado': 'zzz', 'orden': '<script>', 'mora': '1', 'q': 'a' * 500}),
            (reverse('internet:equipos'), {'estado': 'x', 'tipo': 'y', 'page': '-1'}),
            (reverse('internet:tickets'), {'estado': 'x', 'prioridad': 'y', 'tecnico': 'z'}),
            (reverse('internet:ordenes'), {'fecha': '2026-02-30', 'tecnico': 'abc', 'tipo': '?'}),
            (reverse('internet:facturacion'), {'periodo': '2026-13'}),
            (reverse('internet:planes'), {'tecnologia': 'laser'}),
        ]
        for url, params in casos:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url, params).status_code, 200)

    def test_listado_filtra_por_estado_y_busca(self):
        self.crear_abonado(usuario_pppoe='buscable')
        otro = Cliente.objects.create(nombre='Luis', apellido='Pérez', dni='22333444')
        self.crear_abonado(cliente=otro, estado='suspendido')
        r = self.client.get(reverse('internet:abonados'), {'estado': 'suspendido'})
        self.assertContains(r, 'Pérez')
        self.assertNotContains(r, 'Gómez</a>')
        r = self.client.get(reverse('internet:abonados'), {'q': 'buscable'})
        self.assertContains(r, 'Gómez')

    def test_menu_y_home_enlazan_el_area(self):
        r = self.client.get(reverse('core:home'))
        self.assertContains(r, reverse('internet:index'))
        self.assertContains(r, 'gk-area gk-area--internet')

    def test_busquedas_json(self):
        ab = self.crear_abonado()
        r = self.client.get(reverse('internet:cliente_buscar'), {'q': 'Góm'})
        self.assertEqual(r.json()['resultados'][0]['id'], self.cliente.pk)
        r = self.client.get(reverse('internet:abonado_buscar'), {'q': ab.numero})
        self.assertEqual(r.json()['resultados'][0]['id'], ab.pk)
        self.assertEqual(self.client.get(reverse('internet:abonado_buscar'), {'q': 'a'}).json()['resultados'], [])


# ══════════════════════════════════════════════════════════════════
#  ABONADOS
# ══════════════════════════════════════════════════════════════════

class AbonadoFormTests(Base):
    def test_alta_completa(self):
        r = self.client.post(reverse('internet:abonado_nuevo'),
                             self.form_abonado(cobrar_instalacion='1', crear_orden='1'))
        ab = Abonado.objects.get()
        self.assertRedirects(r, reverse('internet:abonado_detalle', args=[ab.pk]))
        self.assertEqual(ab.numero, f'CRKI-{ab.pk:06d}')
        self.assertEqual(ab.mac, 'AA:BB:CC:DD:EE:FF')
        self.assertEqual(ab.creado_por, self.staff)
        self.assertTrue(ab.eventos.filter(tipo='alta').exists())
        cargo = ab.cargos.get()
        self.assertEqual((cargo.tipo, cargo.monto), ('instalacion', D('15000.00')))
        self.assertEqual(ab.ordenes.get().tipo, 'instalacion')

    def test_alta_activa_completa_fechas(self):
        self.client.post(reverse('internet:abonado_nuevo'), self.form_abonado(estado='activo'))
        ab = Abonado.objects.get()
        self.assertEqual(ab.fecha_instalacion, date(2026, 12, 1))
        self.assertEqual(ab.fecha_inicio_servicio, date(2026, 12, 1))
        self.assertFalse(ab.ordenes.exists())

    def test_validaciones(self):
        self.crear_abonado(usuario_pppoe='ana.gomez', ip='10.0.0.5')
        casos = {
            'usuario_pppoe': {'usuario_pppoe': 'ana.gomez'},
            'ip': {'tipo_ip': 'fija', 'ip': ''},
            'mac': {'mac': 'no-es-mac'},
            'vlan': {'vlan': '5000'},
            'dia_vencimiento': {'dia_vencimiento': '31'},
            'cliente': {'cliente': ''},
            'estado': {'estado': 'baja'},
            'fecha_inicio_servicio': {'fecha_inicio_servicio': '2026-11-01'},
        }
        for campo, extra in casos.items():
            with self.subTest(campo=campo):
                datos = self.form_abonado(**{'usuario_pppoe': 'otro.user', **extra})
                r = self.client.post(reverse('internet:abonado_nuevo'), datos)
                self.assertEqual(r.status_code, 400)
                self.assertIn(campo, r.context['form'].errors)
        r = self.client.post(reverse('internet:abonado_nuevo'), self.form_abonado(tipo_ip='fija', ip='10.0.0.5', usuario_pppoe='x2'))
        self.assertIn('ip', r.context['form'].errors)   # IP repetida
        self.assertEqual(Abonado.objects.count(), 1)

    def test_edicion_no_cambia_plan_ni_estado_y_deja_evento(self):
        ab = self.crear_abonado()
        datos = self.form_abonado(plan=self.plan2.pk, estado='baja', calle='Belgrano', usuario_pppoe='nuevo')
        r = self.client.post(reverse('internet:abonado_editar', args=[ab.pk]), datos)
        self.assertEqual(r.status_code, 302)
        ab.refresh_from_db()
        self.assertEqual((ab.plan, ab.estado, ab.calle), (self.plan, 'activo', 'Belgrano'))
        self.assertTrue(ab.eventos.filter(tipo='edicion').exists())

    def test_edicion_sin_permiso_de_credenciales_no_pisa_la_clave(self):
        ab = self.crear_abonado(usuario_pppoe='u', clave_pppoe='original')
        rol = Rol.objects.create(nombre='Carga', permisos='ver_internet,gestionar_abonados_internet')
        u = Usuario.objects.create_user('carga', 'c@test.local', 'x', rol=rol)
        self.client.force_login(u)
        self.client.post(reverse('internet:abonado_editar', args=[ab.pk]),
                         self.form_abonado(usuario_pppoe='u', clave_pppoe='pisada'))
        ab.refresh_from_db()
        self.assertEqual(ab.clave_pppoe, 'original')

    def test_eliminar(self):
        ab = self.crear_abonado()
        Pago.objects.create(abonado=ab, monto=D('10'))
        r = self.client.post(reverse('internet:abonado_eliminar', args=[ab.pk]))
        self.assertEqual(r.status_code, 400)
        ab.pagos.all().delete()
        r = self.client.post(reverse('internet:abonado_eliminar', args=[ab.pk]))
        self.assertEqual(r.json()['redirect'], reverse('internet:abonados'))
        self.assertFalse(Abonado.objects.exists())

    def test_nota_en_bitacora(self):
        ab = self.crear_abonado()
        self.assertEqual(self.client.post(reverse('internet:abonado_nota', args=[ab.pk]), {'texto': ''}).status_code, 400)
        self.assertEqual(self.client.post(reverse('internet:abonado_nota', args=[ab.pk]), {'texto': 'x' * 301}).status_code, 400)
        self.client.post(reverse('internet:abonado_nota', args=[ab.pk]), {'texto': 'Llamar a la tarde'})
        self.assertTrue(ab.eventos.filter(tipo='nota', descripcion='Llamar a la tarde').exists())


class EstadoTests(Base):
    def url(self, ab):
        return reverse('internet:abonado_estado', args=[ab.pk])

    def test_instalacion_suspension_baja_y_reactivacion(self):
        ab = self.crear_abonado(estado='pendiente', fecha_inicio_servicio=None)
        self.assertEqual(self.client.post(self.url(ab), {'estado': 'activo'}).status_code, 200)
        ab.refresh_from_db()
        hoy = timezone.localdate()
        self.assertEqual((ab.estado, ab.fecha_instalacion, ab.fecha_inicio_servicio), ('activo', hoy, hoy))
        self.client.post(self.url(ab), {'estado': 'suspendido', 'motivo': 'Pedido del cliente'})
        ab.refresh_from_db()
        self.assertEqual(ab.estado, 'suspendido')
        self.assertFalse(ab.suspendido_por_mora)
        r = self.client.post(self.url(ab), {'estado': 'baja'})
        self.assertEqual(r.status_code, 400)          # la baja pide motivo
        self.client.post(self.url(ab), {'estado': 'baja', 'motivo': 'Se mudó'})
        ab.refresh_from_db()
        self.assertEqual((ab.estado, ab.motivo_baja, ab.fecha_baja), ('baja', 'Se mudó', hoy))
        self.client.post(self.url(ab), {'estado': 'activo'})
        ab.refresh_from_db()
        self.assertEqual((ab.estado, ab.fecha_baja, ab.motivo_baja), ('activo', None, ''))
        tipos = list(ab.eventos.values_list('tipo', flat=True))
        for t in ('instalacion', 'suspension', 'baja', 'reactivacion'):
            self.assertIn(t, tipos)

    def test_transiciones_invalidas(self):
        ab = self.crear_abonado(estado='pendiente')
        self.assertEqual(self.client.post(self.url(ab), {'estado': 'suspendido'}).status_code, 400)
        self.assertEqual(self.client.post(self.url(ab), {'estado': 'pendiente'}).status_code, 400)
        self.assertEqual(self.client.post(self.url(ab), {'estado': 'inventado'}).status_code, 400)
        self.assertEqual(self.client.post(self.url(ab), {}).status_code, 400)


class PlanTests(Base):
    def test_cambio_de_plan_con_historial(self):
        ab = self.crear_abonado(bonificacion_pct=D('10'))
        r = self.client.post(reverse('internet:abonado_plan', args=[ab.pk]), {'plan': self.plan2.pk, 'motivo': 'Más velocidad'})
        self.assertEqual(r.status_code, 200)
        ab.refresh_from_db()
        self.assertEqual(ab.plan, self.plan2)
        c = CambioPlan.objects.get()
        self.assertEqual((c.plan_anterior, c.plan_nuevo, c.precio_anterior, c.precio_nuevo),
                         (self.plan, self.plan2, D('18000.00'), D('27000.00')))
        self.assertTrue(ab.eventos.filter(tipo='cambio_plan').exists())

    def test_cambio_invalido(self):
        ab = self.crear_abonado()
        url = reverse('internet:abonado_plan', args=[ab.pk])
        self.assertEqual(self.client.post(url, {'plan': self.plan.pk}).status_code, 400)   # mismo plan
        self.assertEqual(self.client.post(url, {'plan': 'abc'}).status_code, 400)
        inactivo = Plan.objects.create(nombre='Viejo', bajada_mbps=10, subida_mbps=1, precio_mensual=1, activo=False)
        self.assertEqual(self.client.post(url, {'plan': inactivo.pk}).status_code, 400)

    def test_crud_plan_y_proteccion(self):
        r = self.client.post(reverse('internet:plan_acciones'), {
            'nombre': 'Aire 50', 'tecnologia': 'inalambrico', 'bajada_mbps': '50', 'subida_mbps': '10',
            'precio_mensual': '12000', 'costo_instalacion': '0', 'activo': 'on'})
        self.assertEqual(r.status_code, 200, r.content)
        p = Plan.objects.get(nombre='Aire 50')
        r = self.client.post(reverse('internet:plan_acciones'), {'pk': p.pk, 'nombre': 'Aire 50', 'tecnologia': 'inalambrico',
                                                                  'bajada_mbps': '0', 'subida_mbps': '10', 'precio_mensual': '-1'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('bajada_mbps', r.json()['errors'])
        self.assertIn('precio_mensual', r.json()['errors'])
        self.crear_abonado()
        r = self.client.post(reverse('internet:plan_eliminar'), {'pk': self.plan.pk})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.client.post(reverse('internet:plan_eliminar'), {'pk': p.pk}).status_code, 200)

    def test_nodo_con_abonados_no_se_elimina(self):
        self.crear_abonado(nodo=self.nodo)
        self.assertEqual(self.client.post(reverse('internet:nodo_eliminar'), {'pk': self.nodo.pk}).status_code, 400)


# ══════════════════════════════════════════════════════════════════
#  FACTURACIÓN Y MORA
# ══════════════════════════════════════════════════════════════════

class FacturacionTests(Base):
    def test_generar_abonos_idempotente_y_selectivo(self):
        a1 = self.crear_abonado(dia_vencimiento=15)
        a2 = self.crear_abonado(estado='suspendido', precio_especial=D('5000'))
        self.crear_abonado(estado='pendiente')
        self.crear_abonado(estado='baja')
        self.crear_abonado(fecha_alta=date(2027, 3, 1), fecha_inicio_servicio=date(2027, 3, 1))   # empieza después
        creados, omitidos = servicios.generar_abonos(date(2027, 1, 20), self.staff)
        self.assertEqual((creados, omitidos), (2, 1))
        c1 = a1.cargos.get()
        self.assertEqual((c1.periodo, c1.fecha_vencimiento, c1.monto), (date(2027, 1, 1), date(2027, 1, 15), D('20000.00')))
        self.assertEqual(a2.cargos.get().monto, D('5000.00'))
        self.assertEqual(servicios.generar_abonos(date(2027, 1, 1))[0], 0)    # no duplica
        self.assertEqual(Cargo.objects.count(), 2)

    def test_generar_abonos_por_http(self):
        self.crear_abonado()
        r = self.client.post(reverse('internet:generar_abonos'), {'periodo': '2027-01'})
        self.assertEqual(r.status_code, 200)
        self.assertIn('Se generaron 1 abono', r.json()['mensaje'])
        for malo in ('', '2027-13', 'enero', '2099-01'):
            with self.subTest(periodo=malo):
                self.assertEqual(self.client.post(reverse('internet:generar_abonos'), {'periodo': malo}).status_code, 400)

    def test_pagos_se_imputan_fifo_y_saldo_a_favor(self):
        ab = self.crear_abonado()
        viejo = Cargo.objects.create(abonado=ab, concepto='Enero', monto=D('100'), fecha_vencimiento=date(2026, 1, 10))
        nuevo = Cargo.objects.create(abonado=ab, concepto='Febrero', monto=D('100'), fecha_vencimiento=date(2026, 2, 10))
        servicios.registrar_pago(ab, D('150'), 'efectivo', self.staff)
        viejo.refresh_from_db(); nuevo.refresh_from_db()
        self.assertEqual((viejo.pagado, nuevo.pagado), (D('100'), D('50')))
        self.assertEqual((viejo.estado, nuevo.estado), ('pagado', 'vencido'))
        self.assertEqual(servicios.saldo(ab), D('50'))
        servicios.registrar_pago(ab, D('80'), 'transferencia', self.staff)
        self.assertEqual(servicios.saldo(ab), D('-30'))      # 30 a favor
        tercero = Cargo.objects.create(abonado=ab, concepto='Marzo', monto=D('100'), fecha_vencimiento=date(2026, 3, 10))
        servicios.imputar_pagos(ab)
        tercero.refresh_from_db()
        self.assertEqual(tercero.pagado, D('30'))

    def test_anular_cargo_y_pago_reimputan(self):
        ab = self.crear_abonado()
        c1 = Cargo.objects.create(abonado=ab, concepto='A', monto=D('100'), fecha_vencimiento=date(2026, 1, 1))
        c2 = Cargo.objects.create(abonado=ab, concepto='B', monto=D('100'), fecha_vencimiento=date(2026, 2, 1))
        pago = servicios.registrar_pago(ab, D('100'), 'efectivo', self.staff)
        self.client.post(reverse('internet:cargo_anular', args=[c1.pk]))
        c1.refresh_from_db(); c2.refresh_from_db()
        self.assertEqual((c1.anulado, c1.pagado, c2.pagado), (True, D('0'), D('100')))
        self.assertEqual(self.client.post(reverse('internet:cargo_anular', args=[c1.pk])).status_code, 400)
        self.client.post(reverse('internet:pago_eliminar', args=[pago.pk]))
        c2.refresh_from_db()
        self.assertEqual(c2.pagado, D('0'))

    def test_registrar_pago_valida_datos(self):
        ab = self.crear_abonado()
        url = reverse('internet:abonado_pago', args=[ab.pk])
        manana = (timezone.localdate() + timedelta(days=1)).isoformat()
        malos = [{'monto': 'abc'}, {'monto': '-5'}, {'monto': '0'}, {'monto': 'Infinity'}, {'monto': '1e20'},
                 {'monto': 'NaN'}, {'monto': '10', 'medio': 'bitcoin'}, {'monto': '10', 'fecha': '2026-02-30'},
                 {'monto': '10', 'fecha': manana}, {'monto': '10', 'referencia': 'x' * 101}]
        for datos in malos:
            datos.setdefault('medio', 'efectivo')
            with self.subTest(datos=datos):
                self.assertEqual(self.client.post(url, datos).status_code, 400)
        self.assertFalse(Pago.objects.exists())
        r = self.client.post(url, {'monto': '1.234,50'.replace('.', ''), 'medio': 'efectivo'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Pago.objects.get().monto, D('1234.50'))

    def test_cargo_manual(self):
        ab = self.crear_abonado()
        url = reverse('internet:abonado_cargo', args=[ab.pk])
        r = self.client.post(url, {'tipo': 'abono', 'concepto': 'X', 'monto': '10', 'fecha_vencimiento': '2026-12-31'})
        self.assertEqual(r.status_code, 400)      # el abono lo genera el proceso mensual
        r = self.client.post(url, {'tipo': 'reconexion', 'concepto': 'Reconexión', 'monto': '3000', 'fecha_vencimiento': '2026-12-31'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(ab.cargos.get().tipo, 'reconexion')


class MoraTests(Base):
    def test_suspende_despues_de_la_gracia_y_reactiva_al_pagar(self):
        hoy = timezone.localdate()
        moroso = self.crear_abonado(dias_gracia=5)
        Cargo.objects.create(abonado=moroso, concepto='Vencido', monto=D('100'), fecha_vencimiento=hoy - timedelta(days=10))
        en_gracia = self.crear_abonado(dias_gracia=5)
        Cargo.objects.create(abonado=en_gracia, concepto='Reciente', monto=D('100'), fecha_vencimiento=hoy - timedelta(days=2))
        exento = self.crear_abonado(suspension_automatica=False)
        Cargo.objects.create(abonado=exento, concepto='Vencido', monto=D('100'), fecha_vencimiento=hoy - timedelta(days=30))

        r = self.client.post(reverse('internet:procesar_mora'))
        self.assertIn('Suspendidos por mora: 1', r.json()['mensaje'])
        for ab, estado in ((moroso, 'suspendido'), (en_gracia, 'activo'), (exento, 'activo')):
            ab.refresh_from_db()
            self.assertEqual(ab.estado, estado)
        self.assertTrue(moroso.suspendido_por_mora)

        r = self.client.post(reverse('internet:abonado_pago', args=[moroso.pk]), {'monto': '100', 'medio': 'efectivo'})
        self.assertEqual(r.json()['estado'], 'activo')
        moroso.refresh_from_db()
        self.assertFalse(moroso.suspendido_por_mora)

    def test_suspension_manual_no_se_reactiva_sola(self):
        ab = self.crear_abonado(estado='suspendido')
        self.assertEqual(servicios.procesar_mora(), (0, 0))
        ab.refresh_from_db()
        self.assertEqual(ab.estado, 'suspendido')

    def test_comando(self):
        from io import StringIO
        from django.core.management import call_command
        out = StringIO()
        self.crear_abonado()
        call_command('procesar_mora_internet', '--generar-abonos', stdout=out)
        self.assertIn('Abonos generados: 1', out.getvalue())


# ══════════════════════════════════════════════════════════════════
#  SOPORTE
# ══════════════════════════════════════════════════════════════════

class SoporteTests(Base):
    def test_ticket_ciclo_completo(self):
        ab = self.crear_abonado()
        r = self.client.post(reverse('internet:ticket_crear'), {'abonado': ab.pk, 'categoria': 'lentitud',
                                                               'prioridad': 'alta', 'asunto': 'Anda lento',
                                                               'tecnico': self.staff.pk})
        t = Ticket.objects.get()
        self.assertEqual(r.json()['redirect'], reverse('internet:ticket_detalle', args=[t.pk]))
        self.assertEqual((t.numero, t.estado), (f'TK-{t.pk:06d}', 'en_curso'))
        url = reverse('internet:ticket_actualizar', args=[t.pk])
        self.assertEqual(self.client.post(url, {'estado': 'resuelto'}).status_code, 400)   # falta solución
        self.assertEqual(self.client.post(url, {'estado': 'resuelto', 'solucion': 'Se cambió el canal WiFi',
                                                'tecnico': self.staff.pk}).status_code, 200)
        t.refresh_from_db()
        self.assertEqual(t.estado, 'resuelto')
        self.assertIsNotNone(t.fecha_cierre)
        self.assertEqual(self.client.post(url, {'tecnico': self.staff.pk}).status_code, 400)  # sin cambios
        self.client.post(reverse('internet:ticket_nota', args=[t.pk]), {'texto': 'El cliente confirmó'})
        self.assertEqual(t.notas.filter(sistema=False).count(), 1)
        self.assertGreaterEqual(t.notas.filter(sistema=True).count(), 2)

    def test_ticket_invalido(self):
        ab = self.crear_abonado(estado='baja')
        self.assertEqual(self.client.post(reverse('internet:ticket_crear'), {'asunto': 'x'}).status_code, 400)
        r = self.client.post(reverse('internet:ticket_crear'), {'abonado': ab.pk, 'categoria': 'otro', 'prioridad': 'media', 'asunto': 'x'})
        self.assertEqual(r.status_code, 400)
        t = Ticket.objects.create(abonado=self.crear_abonado(), asunto='x')
        self.assertEqual(self.client.post(reverse('internet:ticket_actualizar', args=[t.pk]), {'prioridad': 'urgentisima'}).status_code, 400)
        self.assertEqual(self.client.post(reverse('internet:ticket_actualizar', args=[t.pk]), {'tecnico': '99999'}).status_code, 400)

    def test_sla(self):
        t = Ticket.objects.create(abonado=self.crear_abonado(), asunto='Caído', prioridad='critica',
                                  fecha_apertura=timezone.now() - timedelta(hours=5))
        self.assertTrue(t.sla_vencido)
        t.estado = 'cerrado'
        self.assertFalse(t.sla_vencido)

    def test_orden_de_instalacion_activa_al_abonado(self):
        ab = self.crear_abonado(estado='pendiente', fecha_inicio_servicio=None)
        r = self.client.post(reverse('internet:orden_acciones'), {'abonado': ab.pk, 'tipo': 'instalacion',
                                                                 'fecha_programada': '2026-12-28T10:30'})
        self.assertEqual(r.status_code, 200, r.content)
        o = OrdenTrabajo.objects.get()
        self.assertEqual(o.numero, f'OT-{o.pk:06d}')
        url = reverse('internet:orden_estado', args=[o.pk])
        self.assertEqual(self.client.post(url, {'estado': 'completada'}).status_code, 400)   # falta informe
        self.assertEqual(self.client.post(url, {'estado': 'completada', 'informe': 'ONU instalada, -19 dBm'}).status_code, 200)
        ab.refresh_from_db()
        self.assertEqual(ab.estado, 'activo')
        self.assertEqual(ab.fecha_inicio_servicio, timezone.localdate())
        self.assertEqual(self.client.post(url, {'estado': 'cancelada'}).status_code, 400)    # ya cerrada
        r = self.client.post(reverse('internet:orden_acciones'), {'pk': o.pk, 'abonado': ab.pk, 'tipo': 'visita'})
        self.assertEqual(r.status_code, 400)

    def test_orden_desde_ticket_queda_vinculada(self):
        ab = self.crear_abonado()
        t = Ticket.objects.create(abonado=ab, asunto='Sin señal')
        self.client.post(reverse('internet:orden_acciones'), {'abonado': ab.pk, 'tipo': 'visita', 'ticket': t.pk})
        self.assertEqual(OrdenTrabajo.objects.get().ticket, t)
        self.assertTrue(t.notas.filter(texto__startswith='Se generó la orden').exists())


# ══════════════════════════════════════════════════════════════════
#  EQUIPOS
# ══════════════════════════════════════════════════════════════════

class EquiposTests(Base):
    def test_alta_comodato_y_devolucion(self):
        r = self.client.post(reverse('internet:equipo_acciones'), {'tipo': 'onu', 'marca': 'Huawei', 'modelo': 'HG8145V5',
                                                                  'numero_serie': ' abc123 ', 'mac': '00:11:22:33:44:55',
                                                                  'estado': 'stock'})
        self.assertEqual(r.status_code, 200, r.content)
        e = Equipo.objects.get()
        self.assertEqual(e.numero_serie, 'ABC123')
        ab = self.crear_abonado()
        self.assertEqual(self.client.post(reverse('internet:equipo_asignar'), {'pk': e.pk, 'abonado': ab.pk}).status_code, 200)
        e.refresh_from_db()
        self.assertEqual((e.estado, e.abonado, e.fecha_asignacion), ('comodato', ab, timezone.localdate()))
        # No se puede asignar dos veces, ni borrar, ni cambiarle el estado a mano mientras está entregado.
        self.assertEqual(self.client.post(reverse('internet:equipo_asignar'), {'pk': e.pk, 'abonado': ab.pk}).status_code, 400)
        self.assertEqual(self.client.post(reverse('internet:equipo_eliminar'), {'pk': e.pk}).status_code, 400)
        r = self.client.post(reverse('internet:equipo_acciones'), {'pk': e.pk, 'tipo': 'onu', 'marca': 'Huawei',
                                                                  'modelo': 'X', 'numero_serie': 'ABC123', 'estado': 'stock'})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.client.post(reverse('internet:equipo_devolver'), {'pk': e.pk, 'estado': 'reparacion'}).status_code, 200)
        e.refresh_from_db()
        self.assertEqual((e.estado, e.abonado), ('reparacion', None))
        self.assertEqual(ab.eventos.filter(tipo='equipo').count(), 2)

    def test_serie_duplicada_y_destino_invalido(self):
        Equipo.objects.create(marca='TP-Link', modelo='C6', numero_serie='DUP1')
        r = self.client.post(reverse('internet:equipo_acciones'), {'tipo': 'router', 'marca': 'TP-Link', 'modelo': 'C6',
                                                                  'numero_serie': 'dup1', 'estado': 'stock'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('numero_serie', r.json()['errors'])
        e = Equipo.objects.get()
        e.abonado = self.crear_abonado(); e.estado = 'comodato'; e.save()
        self.assertEqual(self.client.post(reverse('internet:equipo_devolver'), {'pk': e.pk, 'estado': 'comodato'}).status_code, 400)


# ══════════════════════════════════════════════════════════════════
#  ALTA RÁPIDA DE CLIENTE (ventana flotante)
# ══════════════════════════════════════════════════════════════════

class ClienteRapidoTests(Base):
    URL = 'internet:cliente_nuevo'

    def setUp(self):
        super().setUp()
        # El alta de clientes respeta el permiso central de core (staff no alcanza).
        UsuarioPermisoOverride.objects.create(usuario=self.staff, permiso='crear_clientes', concedido=True)

    def datos(self, **kw):
        d = {'tipo': 'persona', 'nombre': 'Luis', 'apellido': 'Pérez', 'dni': '28.555.666',
             'telefono': '11 5555-1234', 'whatsapp': 'on', 'email_principal': 'luis@test.local',
             'calle': 'Belgrano', 'numero': '80', 'piso_depto': '2B', 'localidad': 'Luján', 'provincia': 'Buenos Aires'}
        d.update(kw)
        return d

    def test_crea_en_el_maestro_de_clientes_y_vuelve_listo_para_elegir(self):
        r = self.client.post(reverse(self.URL), self.datos())
        self.assertEqual(r.status_code, 200, r.content)
        item = r.json()['cliente']
        c = Cliente.objects.get(pk=item['id'])
        self.assertTrue(c.codigo.startswith('GK-'))
        self.assertEqual((c.nombre, c.apellido, c.creado_por), ('Luis', 'Pérez', self.staff))
        self.assertEqual(c.estado, 'activo')          # defaults del modelo, no vacíos
        self.assertEqual(c.pais, 'Argentina')
        tel = c.telefonos.get()
        self.assertTrue(tel.es_titular and tel.tiene_whatsapp)
        self.assertEqual(item['label'], 'Luis Pérez')
        self.assertIn(c.codigo, item['detalle'])
        self.assertEqual(item['datos']['calle'], 'Belgrano')
        self.assertEqual(item['datos']['altura'], '80')
        self.assertEqual(item['datos']['telefono_contacto'], '11 5555-1234')
        self.assertIn('creado', r.json()['mensaje'])

    def test_el_cliente_nuevo_aparece_en_el_buscador_del_area(self):
        self.client.post(reverse(self.URL), self.datos())
        r = self.client.get(reverse('internet:cliente_buscar'), {'q': 'Pérez'})
        self.assertEqual([x['label'] for x in r.json()['resultados']], ['Luis Pérez'])
        r = self.client.get(reverse('internet:cliente_buscar'), {'q': '28.555'})
        self.assertEqual(len(r.json()['resultados']), 1)

    def test_empresa_y_persona_validan_su_identificacion(self):
        r = self.client.post(reverse(self.URL), {'tipo': 'empresa', 'cuit': '30-71234567-1'})
        self.assertEqual(r.status_code, 400)
        self.assertIn('razon_social', r.json()['errors'])
        r = self.client.post(reverse(self.URL), {'tipo': 'persona', 'dni': '40111222'})
        self.assertIn('nombre', r.json()['errors'])
        r = self.client.post(reverse(self.URL), {'tipo': 'empresa', 'razon_social': 'Red Sur SRL', 'cuit': '30-71234567-1',
                                                 'cond_iva': 'Responsable inscripto'})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['cliente']['label'], 'Red Sur SRL')
        self.assertIn('CUIT 30-71234567-1', r.json()['cliente']['detalle'])

    def test_documento_repetido_no_duplica_y_ofrece_el_existente(self):
        antes = Cliente.objects.count()
        r = self.client.post(reverse(self.URL), self.datos(dni='30111222'))
        self.assertEqual(r.status_code, 400)
        data = r.json()
        self.assertIn('Ana Gómez', data['errors']['dni'][0])
        self.assertEqual(data['existente']['id'], self.cliente.pk)
        self.assertEqual(Cliente.objects.count(), antes)

    def test_datos_invalidos_y_largos(self):
        r = self.client.post(reverse(self.URL), self.datos(email_principal='no-es-mail', telefono='9' * 40))
        self.assertEqual(r.status_code, 400)
        self.assertIn('email_principal', r.json()['errors'])
        self.assertIn('telefono', r.json()['errors'])
        self.assertEqual(self.client.get(reverse(self.URL)).status_code, 405)

    def test_sin_permiso_de_crear_clientes(self):
        UsuarioPermisoOverride.objects.filter(usuario=self.staff).delete()
        r = self.client.post(reverse(self.URL), self.datos())
        self.assertEqual(r.status_code, 403)
        self.assertFalse(Cliente.objects.filter(apellido='Pérez').exists())
        pagina = self.client.get(reverse('internet:abonado_nuevo'))
        self.assertNotContains(pagina, 'modalClienteRapido')
        self.assertNotContains(pagina, 'data-nuevo-cliente')

    def test_sin_permiso_del_area_no_entra(self):
        u = Usuario.objects.create_user('solo_clientes', 'c@test.local', 'x')
        UsuarioPermisoOverride.objects.create(usuario=u, permiso='crear_clientes', concedido=True)
        self.client.force_login(u)
        self.assertEqual(self.client.post(reverse(self.URL), self.datos()).status_code, 403)

    def test_la_ventana_esta_en_el_alta_y_no_en_la_edicion(self):
        r = self.client.get(reverse('internet:abonado_nuevo'))
        self.assertContains(r, 'id="modalClienteRapido"')
        self.assertContains(r, 'data-nuevo-cliente="#clienteBuscar"')
        self.assertContains(r, 'data-crear-cliente')
        self.assertNotContains(r, 'Crealo en Clientes')
        # Los campos de la ventana no pisan los ids del formulario del abonado.
        self.assertContains(r, 'id="cr_calle"')
        self.assertContains(r, 'id="id_calle"', count=1)
        ab = self.crear_abonado()
        self.assertNotContains(self.client.get(reverse('internet:abonado_editar', args=[ab.pk])), 'modalClienteRapido')
        # Panel y Abonados: un solo botón (Nuevo abonado); el cliente se crea dentro del alta.
        for nombre in ('internet:index', 'internet:abonados'):
            pagina = self.client.get(reverse(nombre))
            self.assertNotContains(pagina, 'data-nuevo-cliente')
            self.assertContains(pagina, reverse('internet:abonado_nuevo'))
        self.assertContains(r, 'data-ventana-movible')

    def test_alta_del_abonado_con_el_cliente_precargado(self):
        item = self.client.post(reverse(self.URL), self.datos()).json()['cliente']
        r = self.client.get(reverse('internet:abonado_nuevo'), {'cliente': item['id']})
        self.assertContains(r, 'value="11 5555-1234"')
        self.assertContains(r, 'value="Belgrano"')
        self.assertContains(r, 'seleccion-chip show')


# ══════════════════════════════════════════════════════════════════
#  CUENTA ONLINE DEL CLIENTE (consulta pública)
# ══════════════════════════════════════════════════════════════════

class ConsultaPublicaTests(Base):
    def test_muestra_plan_y_saldo_sin_datos_sensibles(self):
        self.client.logout()
        ab = self.crear_abonado(usuario_pppoe='ana.pppoe', clave_pppoe='ClaveSuperSecreta', ip='100.64.0.9')
        Cargo.objects.create(abonado=ab, concepto='Abono', monto=D('20000'), fecha_vencimiento=date(2027, 1, 10))
        r = self.client.post(reverse('core:consulta'), {'dato': '30111222'})
        self.assertContains(r, 'Internet Fibra 300')
        self.assertContains(r, '300/100 Mbps')
        self.assertContains(r, 'Saldo pendiente $ 20.000,00')
        self.assertContains(r, 'Vence el 10/01/2027')
        self.assertContains(r, ab.numero)
        for sensible in ('ClaveSuperSecreta', 'ana.pppoe', '100.64.0.9'):
            self.assertNotContains(r, sensible)

    def test_cuenta_completa_por_numero_crki(self):
        self.client.logout()
        from django.core.cache import cache
        cache.clear()
        ab = self.crear_abonado()
        Cargo.objects.create(abonado=ab, concepto='Abono enero', monto=D('20000'), fecha_vencimiento=date(2027, 1, 10))
        Pago.objects.create(abonado=ab, fecha=date(2026, 12, 12), monto=D('5000'), medio='transferencia')
        servicios.imputar_pagos(ab)
        Equipo.objects.create(tipo='onu', marca='Huawei', modelo='HG8145', numero_serie='SN-SECRETO-1',
                              mac='AA:BB:CC:00:11:22', estado=Equipo.ESTADO_COMODATO, abonado=ab)
        Ticket.objects.create(abonado=ab, asunto='Se corta de noche', categoria='intermitencia')
        self.assertTrue(ab.numero.startswith('CRKI-'))
        corto = 'crki' + str(ab.pk)                       # CRKI-000001 también se escribe crki1
        r = self.client.post(reverse('core:consulta'), {'dato': corto, 'verificacion': '222'})
        self.assertEqual(r.context['modo'], 'resultado')
        f = r.context['fichas'][0]
        self.assertEqual(f['resumen']['saldo'], D('15000'))
        self.assertEqual(f['resumen']['ultimo_pago']['fecha'], date(2026, 12, 12))
        self.assertEqual(f['resumen']['proximo_vencimiento']['fecha'], date(2027, 1, 10))
        self.assertIn(('Internet', ab.numero), f['identificaciones'])
        a = f['internet'][0]
        self.assertEqual([e['modelo'] for e in a['equipos']], ['Huawei HG8145'])
        self.assertEqual([t['asunto'] for t in a['reclamos']], ['Se corta de noche'])
        self.assertContains(r, 'Saldo pendiente $ 15.000,00')
        self.assertContains(r, 'Se corta de noche')
        for sensible in ('SN-SECRETO-1', 'AA:BB:CC:00:11:22'):
            self.assertNotContains(r, sensible)
        # Sin verificar no muestra nada
        r = self.client.post(reverse('core:consulta'), {'dato': ab.numero})
        self.assertEqual(r.context['modo'], 'verificar')
        self.assertNotContains(r, 'Se corta de noche')

    def test_portal_deshabilitado_no_aparece(self):
        self.client.logout()
        self.crear_abonado(portal_habilitado=False)
        r = self.client.post(reverse('core:consulta'), {'dato': '30111222'})
        self.assertNotContains(r, 'Internet Fibra 300')

    def test_pagina_publica_del_area_ofrece_la_consulta(self):
        self.client.logout()
        r = self.client.get(reverse('core:area', args=['internet']))
        self.assertContains(r, 'Ya soy abonado')


# ══════════════════════════════════════════════════════════════════
#  UTILIDADES
# ══════════════════════════════════════════════════════════════════

class UtilidadesTests(TestCase):
    def test_pesos(self):
        self.assertEqual(pesos(D('1234567.5')), '$ 1.234.567,50')
        self.assertEqual(pesos(D('-30')), '$ -30,00')
        self.assertEqual(pesos(None), '$ 0,00')

    def test_json_campos(self):
        p = Plan(pk=3, nombre='Fibra "Pro"', bajada_mbps=10, subida_mbps=5, precio_mensual=D('12.50'), activo=True)
        self.assertEqual(json_campos(p, 'pk,nombre,precio_mensual,activo'),
                         '{"pk": 3, "nombre": "Fibra \\"Pro\\"", "precio_mensual": "12.50", "activo": true}')

    def test_nivel_senal(self):
        plan = Plan(tecnologia='fibra')
        self.assertEqual(Abonado(plan=plan, senal_dbm=D('-20')).nivel_senal(), 'buena')
        self.assertEqual(Abonado(plan=plan, senal_dbm=D('-27')).nivel_senal(), 'regular')
        self.assertEqual(Abonado(plan=plan, senal_dbm=D('-30')).nivel_senal(), 'mala')
        self.assertEqual(Abonado(plan=Plan(tecnologia='inalambrico'), senal_dbm=D('-60')).nivel_senal(), 'buena')


class PaginacionYPanelTests(Base):
    def test_abonados_conserva_busqueda_hasta_la_ultima_pagina(self):
        for _ in range(31):
            self.crear_abonado()
        r = self.client.get(reverse('internet:abonados'), {'q': 'Ana'})
        self.assertContains(r, 'href="?q=Ana&page=2"')
        self.assertContains(r, 'href="?q=Ana&page=3" title="Última página"')

    def test_equipos_pagina_y_los_contadores_son_del_stock_total(self):
        for i in range(16):
            Equipo.objects.create(marca='Huawei', modelo='HG8145', numero_serie=f'S{i}')
        Equipo.objects.create(marca='Otra', modelo='C6', numero_serie='X')
        url = reverse('internet:equipos')
        r = self.client.get(url, {'q': 'Huawei'})
        self.assertContains(r, 'href="?q=Huawei&page=2"')
        self.assertEqual(len(r.context['equipos']), 15)
        # Los botones de estado muestran el stock de todos los equipos, no solo los buscados.
        self.assertEqual(sum(n for _, _, n in r.context['estados_conteo']), 17)
        r = self.client.get(url, {'q': 'Huawei', 'page': 2})
        self.assertEqual(len(r.context['equipos']), 1)

    def test_panel_muestra_seis_meses_de_altas(self):
        self.crear_abonado(fecha_alta=timezone.localdate())
        r = self.client.get(reverse('internet:index'))
        self.assertEqual(r.status_code, 200)
        self.assertEqual([m['total'] for m in r.context['altas_meses']], [0, 0, 0, 0, 0, 1])


class HoraArgentinaTests(TestCase):
    """A las 23:30 de Argentina (02:30 UTC del día siguiente) "hoy" sigue siendo
    el día argentino: un cargo que vence hoy todavía no está vencido."""

    def test_hoy_es_el_dia_argentino_aunque_en_utc_ya_sea_manana(self):
        from datetime import date, datetime, timezone as dt_tz
        from unittest import mock
        from django.conf import settings
        from django.utils import timezone
        from .models import Cargo
        self.assertEqual(settings.TIME_ZONE, 'America/Argentina/Buenos_Aires')
        ahora_utc = datetime(2026, 12, 30, 2, 30, tzinfo=dt_tz.utc)   # 29/12 23:30 en Argentina
        with mock.patch('django.utils.timezone.now', return_value=ahora_utc):
            self.assertEqual(timezone.localdate(), date(2026, 12, 29))
            cargo = Cargo(monto=D('100'), pagado=D('0'), fecha_vencimiento=date(2026, 12, 29))
            self.assertEqual(cargo.estado, 'pendiente')
