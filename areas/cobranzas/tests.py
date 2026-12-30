import json
from decimal import Decimal as D
from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.models import Usuario

from .models import CierreDiario, Cobro, ComisionEntidad, ItemCobro, PagoCobro, Servicio, Turno
from .views_recaudaciones import _sistema_por_canal


def _servicio(codigo='CF1', familia='CF', tipo=Servicio.TIPO_RANGO):
    return Servicio.objects.create(codigo=codigo, descripcion=codigo, monto=D('100'),
                                   familia=familia, tipo_precio=tipo,
                                   rango_desde=D('0'), rango_hasta=D('999999'))


def _cobro(turno, items, pagos):
    """items: [(servicio, factura, adicional, canal)] ; pagos: [(metodo, monto)]"""
    c = Cobro.objects.create(turno=turno, estado=Cobro.ESTADO_CERRADO, fecha_cierre=timezone.now())
    for srv, fac, adi, canal in items:
        ItemCobro.objects.create(cobro=c, servicio=srv, monto_servicio=D(fac),
                                 monto_adicional=D(adi), canal=canal)
    for met, monto in pagos:
        PagoCobro.objects.create(cobro=c, metodo=met, monto=D(monto))
    return c


class RecaudacionSegunEntidadTests(TestCase):
    """
    PagoFácil: todo menos lo cobrado con tarjeta en su terminal ("Pago
    Electrónico"); las transferencias SÍ van en su "Efectivo".
    RapiPago: todo junto (menos su comisión).
    """

    def setUp(self):
        self.turno = Turno.objects.create(monto_inicial=D('0'))
        self.srv = _servicio()
        self.hoy = timezone.localdate()

    def test_pagofacil_deja_afuera_solo_la_tarjeta(self):
        # El caso real 24/11: 248.200 en efectivo + 18.300 con débito (Pago Electrónico).
        _cobro(self.turno, [(self.srv, '248200', '1000', 'pagofacil')], [('efectivo', '249200')])
        _cobro(self.turno, [(self.srv, '18300', '300', 'pagofacil')], [('debito', '18600')])
        s = _sistema_por_canal('pagofacil', self.hoy)
        self.assertTrue(s['sin_tarjeta'])
        self.assertEqual(s['boletas'], D('248200'))
        self.assertEqual(s['boletas_tarjeta'], D('18300'))
        self.assertEqual(s['boletas_todos'], D('266500'))
        self.assertEqual((s['cant'], s['cant_tarjeta']), (2, 1))

    def test_pagofacil_cuenta_las_transferencias(self):
        # Historial 17/09/2026: ticket $194.970,56 = efectivo + transferencias (- redondeo).
        _cobro(self.turno, [(self.srv, '40200', '1000', 'pagofacil')], [('efectivo', '41200')])
        _cobro(self.turno, [(self.srv, '154900', '2000', 'pagofacil')], [('transferencia', '156900')])
        self.assertEqual(_sistema_por_canal('pagofacil', self.hoy)['boletas'], D('195100'))

    def test_rapipago_cuenta_todos_los_medios(self):
        _cobro(self.turno, [(self.srv, '1000', '100', 'rapipago')], [('efectivo', '1100')])
        _cobro(self.turno, [(self.srv, '500', '50', 'rapipago')], [('debito', '550')])
        s = _sistema_por_canal('rapipago', self.hoy)
        self.assertFalse(s['sin_tarjeta'])
        self.assertEqual(s['valor_facial'], D('1500'))
        self.assertEqual(s['comision'], D('110.00'))    # 2 boletas × $55 (cargado por la migración)
        self.assertEqual(s['boletas'], D('1390.00'))

    def test_tarjeta_paga_la_factura_primero(self):
        # Cobro #800 (25/11): factura 31.200 con débito + adicional 1.500 en efectivo
        # → la factura entera fue Pago Electrónico: no se declara nada.
        _cobro(self.turno, [(self.srv, '31200', '1500', 'pagofacil')],
               [('debito', '31200'), ('efectivo', '1500')])
        s = _sistema_por_canal('pagofacil', self.hoy)
        self.assertEqual((s['boletas'], s['boletas_tarjeta'], s['cant_tarjeta_parcial']),
                         (D('0'), D('31200'), 0))

    def test_tarjeta_que_paga_parte_de_la_factura(self):
        # 1000 de factura + 200 adicional: 600 débito + 600 efectivo → se declaran 400.
        _cobro(self.turno, [(self.srv, '1000', '200', 'pagofacil')],
               [('efectivo', '600'), ('debito', '600')])
        s = _sistema_por_canal('pagofacil', self.hoy)
        self.assertEqual((s['boletas'], s['cant_tarjeta_parcial']), (D('400.00'), 1))

    def test_solo_cuenta_el_canal_pedido(self):
        _cobro(self.turno, [(self.srv, '1000', '0', 'pagofacil'), (self.srv, '700', '0', 'rapipago')],
               [('efectivo', '1700')])
        self.assertEqual(_sistema_por_canal('pagofacil', self.hoy)['boletas'], D('1000'))
        self.assertEqual(_sistema_por_canal('rapipago', self.hoy)['valor_facial'], D('700'))


class ComisionRapipagoTests(TestCase):
    """RapiPago descuenta $55 por boleta de lo que se declara (columna "Débito")."""

    def setUp(self):
        self.turno = Turno.objects.create(monto_inicial=D('0'))
        self.srv = _servicio()
        self.hoy = timezone.localdate()

    def test_resumen_real_de_rapipago(self):
        # Los 4 cobros del resumen "Transacciones Online PosPago" del 24/11/2026
        # (Valor facial − $55 = Débito en cada fila; total Débito = facial − 4 × 55).
        faciales = ['295485.48', '84415.24', '22000.00', '12487.00']
        for facial, medio in zip(faciales, ['efectivo', 'debito', 'efectivo', 'transferencia']):
            _cobro(self.turno, [(self.srv, facial, '500', 'rapipago')], [(medio, D(facial) + 500)])
        s = _sistema_por_canal('rapipago', self.hoy)
        self.assertEqual(s['valor_facial'], D('414387.72'))
        self.assertEqual(s['comision_cant'], 4)
        self.assertEqual(s['comision'], D('220.00'))
        self.assertEqual(s['boletas'], D('414167.72'))    # lo que se declara

    def test_cada_cambio_de_comision_rige_desde_su_fecha(self):
        _cobro(self.turno, [(self.srv, '1000', '0', 'rapipago')], [('efectivo', '1000')])
        ComisionEntidad.objects.create(entidad='rapipago', monto_por_boleta=D('70'),
                                       vigente_desde=self.hoy + timezone.timedelta(days=1))
        self.assertEqual(_sistema_por_canal('rapipago', self.hoy)['comision'], D('55.00'))
        ComisionEntidad.objects.create(entidad='rapipago', monto_por_boleta=D('60'), vigente_desde=self.hoy)
        self.assertEqual(_sistema_por_canal('rapipago', self.hoy)['comision'], D('60.00'))

    def test_pagofacil_no_tiene_comision(self):
        _cobro(self.turno, [(self.srv, '1000', '0', 'pagofacil')], [('efectivo', '1000')])
        s = _sistema_por_canal('pagofacil', self.hoy)
        self.assertEqual(s['comision'], D('0'))
        self.assertEqual(s['boletas'], D('1000'))

    def test_solo_staff_cambia_la_comision(self):
        url = reverse('cobranzas:recaudaciones_comision')
        body = json.dumps({'entidad': 'rapipago', 'monto': '60', 'vigente_desde': str(self.hoy)})
        cajero = Usuario.objects.create_user('cajero_comun', 'x@test.local', 'x')
        self.client.force_login(cajero)
        self.assertEqual(self.client.post(url, body, content_type='application/json').status_code, 403)
        admin = Usuario.objects.create_superuser('admin_test', 'a@test.local', 'x')
        self.client.force_login(admin)
        r = self.client.post(url, body, content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(ComisionEntidad.vigente('rapipago', self.hoy).monto_por_boleta, D('60'))


class RedondeoAlConfirmarTests(TestCase):
    def setUp(self):
        self.user = Usuario.objects.create_superuser('cajero_test', 'c@test.local', 'x')
        self.client.force_login(self.user)
        self.turno = Turno.objects.create(monto_inicial=D('0'), cajero=self.user)
        self.srv = _servicio()

    def _confirmar(self, items, pagos, redondeo=None):
        body = {'items': items, 'pagos': pagos}
        if redondeo is not None:
            body['redondeo'] = redondeo
        return self.client.post(reverse('cobranzas:cobro_confirmar'), json.dumps(body),
                                content_type='application/json')

    def test_ejemplo_142_mas_100_cobrado_300(self):
        r = self._confirmar(
            [{'servicio_id': self.srv.pk, 'monto_servicio': 142, 'monto_adicional': 100, 'canal': 'pagofacil'}],
            [{'metodo': 'efectivo', 'monto': 300}], redondeo=58)
        self.assertEqual(r.status_code, 200, r.content)
        cobro = Cobro.objects.get()
        item = cobro.items.get()
        self.assertEqual(item.monto_servicio, D('142'))     # la factura no se toca
        self.assertEqual(item.monto_adicional, D('158'))    # 100 + 58 de redondeo
        self.assertEqual(item.monto_redondeo, D('58'))
        self.assertEqual(cobro.total_redondeo(), D('58'))
        self.assertEqual(self.turno.total_efectivo(), D('300'))
        self.assertEqual(self.turno.total_adicionales(), D('158'))
        self.assertEqual(self.turno.total_redondeos(), D('58'))
        self.assertEqual(r.json()['redondeo'], 58.0)

    def test_el_redondeo_va_a_un_item_con_cantidad_1(self):
        fijo = _servicio('ACN1', 'ACN', Servicio.TIPO_FIJO)
        r = self._confirmar(
            [{'servicio_id': self.srv.pk, 'monto_servicio': 100, 'monto_adicional': 10, 'canal': 'pagofacil'},
             {'servicio_id': fijo.pk, 'monto_servicio': 50, 'monto_adicional': 20, 'cantidad': 2, 'canal': 'otro'}],
            [{'metodo': 'efectivo', 'monto': 200}], redondeo=20)
        self.assertEqual(r.status_code, 200, r.content)
        adic = dict(ItemCobro.objects.values_list('servicio__codigo', 'monto_adicional'))
        self.assertEqual(adic, {'CF1': D('30'), 'ACN1': D('20')})
        red = dict(ItemCobro.objects.values_list('servicio__codigo', 'monto_redondeo'))
        self.assertEqual(red, {'CF1': D('20'), 'ACN1': D('0')})

    def test_los_pagos_tienen_que_cubrir_el_redondeo(self):
        r = self._confirmar(
            [{'servicio_id': self.srv.pk, 'monto_servicio': 142, 'monto_adicional': 100, 'canal': 'pagofacil'}],
            [{'metodo': 'efectivo', 'monto': 242}], redondeo=58)
        self.assertEqual(r.status_code, 400)
        self.assertFalse(Cobro.objects.exists())

    def test_redondeo_negativo_se_rechaza(self):
        r = self._confirmar(
            [{'servicio_id': self.srv.pk, 'monto_servicio': 142, 'monto_adicional': 100, 'canal': 'pagofacil'}],
            [{'metodo': 'efectivo', 'monto': 242}], redondeo=-2)
        self.assertEqual(r.status_code, 400)

    def test_sin_redondeo_funciona_como_antes(self):
        r = self._confirmar(
            [{'servicio_id': self.srv.pk, 'monto_servicio': '28246.28', 'monto_adicional': 500, 'canal': 'pagofacil'}],
            [{'metodo': 'efectivo', 'monto': '28746.28'}])
        self.assertEqual(r.status_code, 200, r.content)
        cobro = Cobro.objects.get()
        self.assertEqual(cobro.total_redondeo(), D('0'))
        self.assertEqual(cobro.items.get().monto_servicio, D('28246.28'))

    def test_editar_conserva_y_corrige_el_redondeo(self):
        self._confirmar(
            [{'servicio_id': self.srv.pk, 'monto_servicio': 142, 'monto_adicional': 100, 'canal': 'pagofacil'}],
            [{'metodo': 'efectivo', 'monto': 300}], redondeo=58)
        cobro = Cobro.objects.get()
        url = reverse('cobranzas:cobro_editar', args=[cobro.pk])

        def editar(fac, adi, pago, red=None):
            item = {'servicio_id': self.srv.pk, 'monto_servicio': fac, 'monto_adicional': adi,
                    'canal': 'rapipago'}
            if red is not None:
                item['monto_redondeo'] = red
            return self.client.post(url, json.dumps({
                'items': [item], 'pagos': [{'metodo': 'efectivo', 'monto': pago}]}),
                content_type='application/json')

        # Edición sin tocar montos (ej. solo cambia el canal): el redondeo queda.
        self.assertEqual(editar(142, 158, 300, red=58).status_code, 200)
        self.assertEqual(cobro.items.get().monto_redondeo, D('58'))
        # El redondeo nunca puede ser mayor que el adicional de la boleta.
        editar(142, 40, 182, red=58)
        self.assertEqual(cobro.items.get().monto_redondeo, D('40'))
        # Corregir un cobro viejo con el redondeo metido en la factura (196,28 en vez de 142):
        # se baja la factura y se marca la diferencia como redondeo; el total no cambia.
        editar(142, 158, 300, red=58)
        self.assertEqual(cobro.items.get().monto_servicio, D('142'))
        self.assertEqual(cobro.total_general(), D('300'))
        # Si el front no manda el campo (versión vieja en caché), queda en 0 sin romper.
        self.assertEqual(editar(142, 158, 300).status_code, 200)
        self.assertEqual(cobro.items.get().monto_redondeo, D('0'))


class ConvertirExcedentesTests(TestCase):
    def setUp(self):
        self.turno = Turno.objects.create(monto_inicial=D('0'))
        self.srv = _servicio()

    def _correr(self, *args):
        out = StringIO()
        call_command('convertir_excedentes_en_redondeo', *args, stdout=out)
        return out.getvalue()

    def test_sin_aplicar_no_cambia_nada(self):
        c = _cobro(self.turno, [(self.srv, '142', '100', 'pagofacil')], [('efectivo', '300')])
        salida = self._correr()
        self.assertIn('Cobros a convertir: 1', salida)
        self.assertEqual(c.total_redondeo(), D('0'))
        self.assertEqual(c.items.get().monto_adicional, D('100'))

    def test_aplicar_convierte_el_excedente_sin_tocar_caja_ni_facturas(self):
        cierre = CierreDiario.objects.create(fecha_desde=timezone.localdate(), fecha_hasta=timezone.localdate(),
                                             total_adicionales=D('100'))
        self.turno.cierre_diario = cierre
        self.turno.save()
        c = _cobro(self.turno, [(self.srv, '142', '100', 'pagofacil')], [('efectivo', '300')])
        grande = _cobro(self.turno, [(self.srv, '28300', '500', 'pagofacil')], [('efectivo', '30000')])
        exacto = _cobro(self.turno, [(self.srv, '1000', '100', 'pagofacil')], [('efectivo', '1100')])
        efectivo_antes = self.turno.total_efectivo()

        self._correr('--aplicar')

        item = c.items.get()
        self.assertEqual(item.monto_redondeo, D('58'))
        self.assertEqual(item.monto_adicional, D('158'))   # 100 → 158 (el ejemplo)
        self.assertEqual(item.monto_servicio, D('142'))    # factura intacta
        self.assertEqual(self.turno.total_efectivo(), efectivo_antes)  # caja intacta
        cierre.refresh_from_db()
        self.assertEqual(cierre.total_adicionales, D('158'))
        self.assertEqual(cierre.total_redondeos, D('58'))
        # El excedente grande (1.200 > 1.000) se deja para revisar a mano.
        self.assertEqual(grande.total_redondeo(), D('0'))
        self.assertEqual(grande.items.get().monto_adicional, D('500'))
        self.assertEqual(exacto.total_redondeo(), D('0'))

        # Correrlo de nuevo no suma dos veces.
        self._correr('--aplicar')
        self.assertEqual(c.items.get().monto_adicional, D('158'))
        cierre.refresh_from_db()
        self.assertEqual(cierre.total_adicionales, D('158'))


class CorregirFacturasRedondeadasTests(TestCase):
    """
    El caso real del 24/11/2026: las 5 boletas de PagoFácil se cargaron con el
    redondeo ADENTRO de la factura (18.246,86 → 18.300, 68.818,74 → 68.900).
    El ticket de PagoFácil dice $248.065,60 en efectivo; el sistema, $248.200.
    """

    def setUp(self):
        self.admin = Usuario.objects.create_superuser('admin_bol', 'b@test.local', 'x')
        self.client.force_login(self.admin)
        self.turno = Turno.objects.create(monto_inicial=D('20000'), cajero=self.admin)
        self.srv = _servicio()
        self.hoy = timezone.localdate()
        self.url = reverse('cobranzas:recaudaciones_boletas')
        # (factura cargada, factura real, medio de pago)
        filas = [('18300', '18246.86', 'debito'), ('68900', '68818.74', 'efectivo'),
                 ('18300', '18246.86', 'efectivo'), ('55600', '55600', 'efectivo'),
                 ('105400', '105400', 'efectivo')]
        self.items = []
        for cargada, real, medio in filas:
            c = _cobro(self.turno, [(self.srv, cargada, '1300', 'pagofacil')],
                       [(medio, D(cargada) + 1300)])
            self.items.append((c.items.get(), D(real)))

    def _post(self, correcciones, entidad='pagofacil'):
        return self.client.post(self.url, json.dumps({
            'entidad': entidad, 'fecha': str(self.hoy),
            'correcciones': [{'item_id': it.pk, 'factura_real': str(real)} for it, real in correcciones],
        }), content_type='application/json')

    def test_lista_marca_lo_que_no_se_declara(self):
        r = self.client.get(self.url, {'entidad': 'pagofacil', 'fecha': str(self.hoy)})
        self.assertEqual(r.status_code, 200)
        boletas = r.json()['boletas']
        self.assertEqual(len(boletas), 5)
        self.assertEqual([b['factor'] for b in boletas], [0, 1, 1, 1, 1])   # el de débito no se declara
        self.assertTrue(r.json()['puede_corregir'])

    def test_caso_real_queda_igual_al_ticket_sin_tocar_la_caja(self):
        self.assertEqual(_sistema_por_canal('pagofacil', self.hoy)['boletas'], D('248200'))
        efectivo_esperado = self.turno.efectivo_esperado()
        totales = [it.cobro.total_general() for it, _ in self.items]

        r = self._post([(it, real) for it, real in self.items if it.monto_servicio != real])
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['total_redondeo'], 187.54)

        s = _sistema_por_canal('pagofacil', self.hoy)
        self.assertEqual(s['boletas'], D('248065.60'))          # = ticket de PagoFácil
        self.assertEqual(s['redondeos'], D('187.54'))           # incluye el del cobro con débito
        self.assertEqual(self.turno.efectivo_esperado(), efectivo_esperado)   # caja intacta
        for (it, real), total in zip(self.items, totales):
            it.refresh_from_db()
            self.assertEqual(it.monto_servicio, real)
            self.assertEqual(it.cobro.total_general(), total)   # el cobro suma lo mismo
        it = self.items[1][0]
        self.assertEqual((it.monto_adicional, it.monto_redondeo), (D('1381.26'), D('81.26')))
        self.assertIn('68.900,00 → $68.818,74', it.cobro.observaciones)

    def test_actualiza_el_cierre_diario_guardado(self):
        cierre = CierreDiario.objects.create(fecha_desde=self.hoy, fecha_hasta=self.hoy,
                                             total_adicionales=D('6500'), total_general=D('273000'))
        self.turno.cierre_diario = cierre
        self.turno.save()
        self.assertEqual(self._post([self.items[1]]).status_code, 200)
        cierre.refresh_from_db()
        self.assertEqual((cierre.total_adicionales, cierre.total_redondeos, cierre.total_general),
                         (D('6581.26'), D('81.26'), D('273000')))

    def test_rechaza_lo_que_no_es_un_redondeo_sin_cambiar_nada(self):
        it, _ = self.items[1]
        casos = [
            [(it, D('69000'))],                      # mayor que la factura cargada
            [(it, D('6890'))],                       # error de tipeo: diferencia enorme
            [(self.items[2][0], D('18246.86')), (it, D('0'))],   # una mala frena todas
        ]
        for correcciones in casos:
            self.assertEqual(self._post(correcciones).status_code, 400)
        for item, _ in self.items:
            self.assertEqual(ItemCobro.objects.get(pk=item.pk).monto_redondeo, D('0'))
        # Boleta de otro canal (pedida como RapiPago) tampoco.
        self.assertEqual(self._post([(it, D('68818.74'))], entidad='rapipago').status_code, 400)

    def test_solo_quien_puede_editar_cobros(self):
        cajero = Usuario.objects.create_user('cajero_bol', 'cb@test.local', 'x')
        self.client.force_login(cajero)
        self.assertEqual(self._post([self.items[1]]).status_code, 403)
        r = self.client.get(self.url, {'entidad': 'pagofacil', 'fecha': str(self.hoy)})
        self.assertFalse(r.json()['puede_corregir'])


class DiagnosticoCajaTests(TestCase):
    def test_puente_del_total_general_al_efectivo_esperado(self):
        turno = Turno.objects.create(monto_inicial=D('20000'))
        srv = _servicio()
        ext = _servicio('EX1', familia='EX')
        _cobro(turno, [(srv, '68900', '1300', 'pagofacil')], [('efectivo', '70200')])
        _cobro(turno, [(srv, '18300', '1300', 'pagofacil')], [('debito', '19600')])
        _cobro(turno, [(srv, '1000', '100', 'otro')], [('efectivo', '1100')])
        _cobro(turno, [(ext, '4000', '400', 'rapipago')], [('transferencia', '4400')])
        out = StringIO()
        call_command('diagnostico_caja', str(timezone.localdate()), '--contado', '86.400', stdout=out)
        salida = out.getvalue()
        # Historial PF+RP: 70.200 + 19.600 + 4.400 = 94.200 (no es el efectivo del cajón)
        self.assertIn('TOTAL GENERAL:       $94.200,00', salida)
        # 20.000 fondo + 70.200 + 1.100 (canal Otro) − 4.000 entregados en la extracción
        esperado = turno.efectivo_esperado()
        self.assertEqual(esperado, D('87300'))
        self.assertIn('= EFECTIVO ESPERADO                                   $87.300,00', salida)
        self.assertIn('-$900,00   (FALTA)', salida)
        self.assertIn('Facturas "redondas" (múltiplo de $50, sin centavos): 2', salida)   # la EX no cuenta


class RedondeoDesdeElTicketTests(TestCase):
    """
    El redondeo que quedó cargado DENTRO de las facturas se deduce solo del
    ticket de la recaudación, sin corregir los cobros uno por uno.
    Caso real PagoFácil 24/11/2026: sistema $248.200 en efectivo, ticket $248.065,60.
    """

    def setUp(self):
        self.admin = Usuario.objects.create_superuser('admin_red', 'r@test.local', 'x')
        self.client.force_login(self.admin)
        self.turno = Turno.objects.create(monto_inicial=D('0'), cajero=self.admin)
        self.srv = _servicio()
        self.hoy = timezone.localdate()
        filas = [('18300', '1000', 'debito'), ('68900', '1500', 'efectivo'),
                 ('18300', '1000', 'efectivo'), ('55600', '1000', 'efectivo'),
                 ('105400', '2000', 'efectivo')]
        self.cobros = [_cobro(self.turno, [(self.srv, f, a, 'pagofacil')], [(m, D(f) + D(a))])
                       for f, a, m in filas]

    def _registrar(self, monto):
        return self.client.post(reverse('cobranzas:recaudaciones_registrar'), json.dumps({
            'entidad': 'pagofacil', 'fecha': str(self.hoy), 'monto': monto,
        }), content_type='application/json')

    def _rec(self):
        from .models import RecaudacionDiaria
        return RecaudacionDiaria.objects.get(entidad='pagofacil', fecha=self.hoy)

    def test_la_diferencia_a_favor_es_redondeo(self):
        r = self._registrar('248065.60')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['redondeo'], 134.40)
        self.assertEqual(self._rec().redondeo, D('134.40'))
        from .views_ganancias import _totales
        t = _totales()
        self.assertEqual(t['redondeos'], D('134.40'))
        self.assertEqual(t['ganado'], D('6500') + D('134.40'))
        self.assertEqual(t['adicionales'], D('6500'))

    def test_lo_que_no_parece_redondeo_no_se_toma(self):
        # El ticket tiene MÁS que el sistema: falta algo, no es redondeo.
        self._registrar('248300')
        self.assertEqual(self._rec().redondeo, D('0'))
        # El sistema tiene $434,40 más: más de $100 por boleta redonda (4) → revisar.
        # (antes el tope era $1.000 y en producción tomó como redondeo, por ejemplo,
        # $8.311,91 en RapiPago 19/10: $520 por boleta, eso no es redondeo).
        self._registrar('247765.60')
        self.assertEqual(self._rec().redondeo, D('0'))
        self._registrar('247800')                     # $400 = justo el tope: sí
        self.assertEqual(self._rec().redondeo, D('400'))

    def test_corregir_boletas_despues_no_lo_cuenta_dos_veces(self):
        self._registrar('248065.60')
        items = [c.items.get() for c in self.cobros]
        r = self.client.post(reverse('cobranzas:recaudaciones_boletas'), json.dumps({
            'entidad': 'pagofacil', 'fecha': str(self.hoy),
            'correcciones': [{'item_id': items[1].pk, 'factura_real': '68818.74'},
                             {'item_id': items[2].pk, 'factura_real': '18246.86'}],
        }), content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self._rec().redondeo, D('0'))      # ya está en cada boleta
        from .views_ganancias import _totales
        self.assertEqual(_totales()['redondeos'], D('134.40'))

    def test_editar_un_cobro_recalcula(self):
        self._registrar('248065.60')
        c = self.cobros[1]
        r = self.client.post(reverse('cobranzas:cobro_editar', args=[c.pk]), json.dumps({
            'items': [{'servicio_id': self.srv.pk, 'monto_servicio': 68818.74,
                       'monto_adicional': 1581.26, 'monto_redondeo': 81.26, 'canal': 'pagofacil'}],
            'pagos': [{'metodo': 'efectivo', 'monto': 70400}],
        }), content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self._rec().redondeo, D('53.14'))   # queda solo el de la otra boleta

    def test_historial_lo_suma_a_las_tarjetas(self):
        self._registrar('248065.60')
        url = reverse('cobranzas:historial_cobros')
        r = self.client.get(url, {'desde': str(self.hoy), 'hasta': str(self.hoy), 'canales': 'pagofacil'})
        self.assertEqual(r.context['redondeo_recaudaciones'], D('134.40'))
        r = self.client.get(url, {'desde': str(self.hoy), 'canales': 'rapipago'})
        self.assertEqual(r.context['redondeo_recaudaciones'], D('0'))
        r = self.client.get(url, {'desde': str(self.hoy), 'metodos': 'efectivo'})
        self.assertEqual(r.context['redondeo_recaudaciones'], D('0'))


class CorregirSaldoAFavorTests(TestCase):
    """
    "Corregir saldo a favor" al depositar: el saldo que se escribe REEMPLAZA
    al calculado (la plataforma descuenta cosas que el sistema no ve); antes
    se sumaba al depósito y el saldo a favor crecía sin parar.
    """

    def setUp(self):
        from datetime import timedelta
        from .models import DepositoBancario, RecaudacionDiaria
        self.DB, self.RD = DepositoBancario, RecaudacionDiaria
        self.user = Usuario.objects.create_user('dep_test', 'd@test.local', 'x', is_staff=True)
        self.client.force_login(self.user)
        self.hoy = timezone.localdate()
        self.url = reverse('cobranzas:depositos_registrar')
        # Depósito anterior que dejó $5.000 a favor.
        self.DB.objects.create(entidad='pagofacil', fecha=self.hoy - timedelta(days=3),
                               monto_efectivo_fisico=D('100000'), monto=D('100000'),
                               diferencia=D('5000'), realizado_por=self.user)
        self.rec = self.RD.objects.create(entidad='pagofacil', fecha=self.hoy - timedelta(days=1),
                                          monto=D('500000'), registrado_por=self.user)

    def _depositar(self, **extra):
        body = {'entidad': 'pagofacil', 'fecha': str(self.hoy), 'monto_efectivo_fisico': 500000,
                'monto_ya_en_banco': 0, 'recaudaciones_ids': [self.rec.pk]}
        body.update(extra)
        return self.client.post(self.url, json.dumps(body), content_type='application/json')

    def test_la_correccion_reemplaza_el_saldo_no_lo_suma(self):
        from .views_recaudaciones import _totales_por_entidad, _ultima_diferencia
        r = self._depositar(saldo_favor_real=3000)
        self.assertEqual(r.status_code, 200, r.content)
        dep = self.DB.objects.get(pk=r.json()['deposito_id'])
        self.assertEqual(dep.monto, D('500000'))              # la corrección no es plata depositada
        self.assertEqual(dep.diferencia, D('3000'))           # no 8.000 ni 5.000
        self.assertEqual(dep.diferencia_calculada, D('5000'))
        self.assertEqual(dep.ajuste_saldo, D('-2000'))
        self.assertEqual(r.json()['diferencia_calculada'], 5000.0)
        self.assertEqual(_ultima_diferencia('pagofacil'), D('3000'))
        self.rec.refresh_from_db()
        self.assertEqual(self.rec.cubierta_por, dep)
        # El ciclo siguiente arranca desde los $3.000 corregidos.
        self.RD.objects.create(entidad='pagofacil', fecha=self.hoy, monto=D('100000'),
                               registrado_por=self.user)
        self.assertEqual(_totales_por_entidad('pagofacil')['pendiente'], D('97000'))
        # Las pantallas lo muestran.
        for nombre in ('cobranzas:depositos', 'cobranzas:depositos_historial'):
            self.assertContains(self.client.get(reverse(nombre), {'entidad': 'pagofacil'}),
                                'El sistema calculaba $5000,00')

    def test_vacio_lo_calcula_el_sistema_como_siempre(self):
        r = self._depositar(saldo_favor_real='')
        dep = self.DB.objects.get(pk=r.json()['deposito_id'])
        self.assertEqual(dep.diferencia, D('5000'))
        self.assertIsNone(dep.diferencia_calculada)
        # Escribir el mismo saldo que calcula el sistema tampoco es una corrección.
        self.rec.cubierta_por = None
        self.rec.save()
        dep2 = self.DB.objects.get(pk=self._depositar(saldo_favor_real=5000).json()['deposito_id'])
        self.assertEqual(dep2.diferencia, D('5000'))
        self.assertIsNone(dep2.diferencia_calculada)

    def test_corregir_sin_depositar_no_cubre_dias(self):
        # Sin plata y con días tildados: no (taparía una deuda con un número).
        r = self._depositar(monto_efectivo_fisico=0, saldo_favor_real=0)
        self.assertEqual(r.status_code, 400)
        # Sin plata ni corrección: no.
        r = self._depositar(monto_efectivo_fisico=0, recaudaciones_ids=[])
        self.assertEqual(r.status_code, 400)
        # Solo corregir el saldo (sin días): sí.
        r = self._depositar(monto_efectivo_fisico=0, recaudaciones_ids=[], saldo_favor_real=0)
        self.assertEqual(r.status_code, 200, r.content)
        dep = self.DB.objects.get(pk=r.json()['deposito_id'])
        self.assertEqual((dep.monto, dep.diferencia, dep.diferencia_calculada), (D('0'), D('0'), D('5000')))
        self.rec.refresh_from_db()
        self.assertIsNone(self.rec.cubierta_por)

    def test_rechaza_negativos_y_la_pagina_vieja(self):
        self.assertEqual(self._depositar(saldo_favor_real=-100).status_code, 400)
        # Una página abierta antes del cambio todavía manda la corrección que se sumaba.
        self.assertEqual(self._depositar(monto_saldo_plataforma=3000).status_code, 400)
        self.assertFalse(self.DB.objects.filter(fecha=self.hoy).exists())


# ═════════════════════════════════════════════════════════════════════
# Correcciones de la revisión de errores de cobranzas (26/12/2026)
# ═════════════════════════════════════════════════════════════════════

def _post(client, nombre, body, **kw):
    return client.post(reverse(nombre, **kw), json.dumps(body), content_type='application/json')


class ValidacionCobroTests(TestCase):
    """El servidor valida lo que manda el navegador (antes guardaba cualquier cosa)."""

    def setUp(self):
        self.user = Usuario.objects.create_superuser('val_test', 'v@test.local', 'x')
        self.client.force_login(self.user)
        self.turno = Turno.objects.create(monto_inicial=D('1000'), cajero=self.user)
        self.fijo = Servicio.objects.create(codigo='ZZ1', descripcion='zz', monto=D('100'),
                                            adicional_fijo=D('50'), familia='ZZ')
        self.ex = _servicio('EX1', 'EX')

    def _confirmar(self, items, pagos, **extra):
        return _post(self.client, 'cobranzas:cobro_confirmar', {'items': items, 'pagos': pagos, **extra})

    def _item(self, **kw):
        base = {'servicio_id': self.fijo.pk, 'monto_servicio': 100, 'monto_adicional': 50, 'canal': 'pagofacil'}
        base.update(kw)
        return base

    def test_extraccion_con_id_como_texto_igual_controla_el_efectivo(self):
        for sid in (self.ex.pk, str(self.ex.pk)):
            r = self._confirmar([{'servicio_id': sid, 'monto_servicio': 100000000, 'monto_adicional': 0,
                                  'canal': 'otro'}], [{'metodo': 'transferencia', 'monto': 100000000}])
            self.assertEqual(r.status_code, 400, r.content)
            self.assertIn('No hay suficiente efectivo', r.json()['error'])
        self.assertFalse(Cobro.objects.exists())

    def test_rechaza_pagos_mayores_al_total(self):
        r = self._confirmar([self._item()], [{'metodo': 'efectivo', 'monto': 1000}])
        self.assertEqual(r.status_code, 400)
        self.assertIn('superan el total', r.json()['error'])
        self.assertEqual(self.turno.total_efectivo(), 0)

    def test_rechaza_metodo_y_canal_inventados(self):
        r = self._confirmar([self._item()], [{'metodo': 'bitcoin', 'monto': 150}])
        self.assertEqual(r.status_code, 400)
        r = self._confirmar([self._item(canal='cualquiera')], [{'metodo': 'efectivo', 'monto': 150}])
        self.assertEqual(r.status_code, 400)
        self.assertFalse(Cobro.objects.exists())

    def test_rechaza_negativos_texto_e_infinito(self):
        for malo in (-5000, 'abc', 'Infinity', 'NaN', '1e20'):
            r = self._confirmar([self._item(monto_servicio=malo)], [{'metodo': 'efectivo', 'monto': 1}])
            self.assertEqual(r.status_code, 400, (malo, r.content))
        self.assertFalse(Cobro.objects.exists())

    def test_payload_incompleto_da_400_y_no_500(self):
        r = self._confirmar([{'monto_servicio': 1}], [{'metodo': 'efectivo', 'monto': 1}])
        self.assertEqual(r.status_code, 400)
        r = self._confirmar([self._item()], [{'metodo': 'efectivo', 'monto': 150}], observaciones=None)
        self.assertEqual(r.status_code, 200, r.content)

    def test_servicio_inactivo_da_error_json(self):
        self.fijo.activo = False
        self.fijo.save()
        r = self._confirmar([self._item()], [{'metodo': 'efectivo', 'monto': 150}])
        self.assertEqual(r.status_code, 400)
        self.assertIn('desactivado', r.json()['error'])

    def test_el_efectivo_que_paga_el_cliente_cuenta_para_la_extraccion(self):
        # Caja con 1000; extracción de 1500 pagada 1000 por transferencia + 500 en efectivo.
        r = self._confirmar([{'servicio_id': self.ex.pk, 'monto_servicio': 1500, 'monto_adicional': 0,
                              'canal': 'otro'}],
                            [{'metodo': 'transferencia', 'monto': 1000}, {'metodo': 'efectivo', 'monto': 500}])
        self.assertEqual(r.status_code, 200, r.content)


class CajaGrandeEfectivoTests(TestCase):
    """Caja Grande solo presta EFECTIVO: las transferencias/tarjeta no se pueden entregar en mano."""

    def setUp(self):
        from .models import CierreDiario
        self.user = Usuario.objects.create_superuser('cg_test', 'cg@test.local', 'x')
        self.client.force_login(self.user)
        hoy = timezone.localdate()
        CierreDiario.objects.create(fecha_desde=hoy, fecha_hasta=hoy, total_efectivo=D('1000'),
                                    total_transferencia=D('50000'), total_general=D('51000'))
        self.turno = Turno.objects.create(monto_inicial=D('0'), cajero=self.user)
        self.ex = _servicio('EX1', 'EX')

    def _cuerpo(self, monto):
        return {'items': [{'servicio_id': self.ex.pk, 'monto_servicio': monto, 'monto_adicional': 0,
                           'canal': 'otro'}],
                'pagos': [{'metodo': 'transferencia', 'monto': monto}]}

    def test_efectivo_excluye_transferencias(self):
        from .views_caja_grande import get_efectivo_caja_grande, get_pendiente_caja_grande
        self.assertEqual(get_efectivo_caja_grande(), D('1000'))
        self.assertEqual(get_pendiente_caja_grande(), D('51000'))

    def test_extraccion_solo_hasta_el_efectivo_real(self):
        from .views_caja_grande import get_efectivo_caja_grande
        self.assertEqual(_post(self.client, 'cobranzas:cobro_confirmar', self._cuerpo(5000)).status_code, 400)
        r = _post(self.client, 'cobranzas:cobro_confirmar', self._cuerpo(800))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(get_efectivo_caja_grande(), D('200'))   # 1000 − 800 prestados al turno


class EdicionYBorradoTests(TestCase):
    def setUp(self):
        from .models import CierreDiario
        self.CD = CierreDiario
        self.user = Usuario.objects.create_superuser('ed_test', 'e@test.local', 'x')
        self.client.force_login(self.user)
        self.srv = Servicio.objects.create(codigo='ZZ1', descripcion='zz', monto=D('100'), familia='ZZ')

    def _turno_cerrado(self, declarado):
        t = Turno.objects.create(monto_inicial=D('0'), cajero=self.user)
        c = _cobro(t, [(self.srv, '100', '50', 'pagofacil')], [('efectivo', '150')])
        t.estado = Turno.ESTADO_CERRADO
        t.efectivo_declarado = D(declarado)
        t.diferencia = D(declarado) - t.efectivo_esperado()
        t.save()
        return t, c

    def _cierre(self, **kw):
        hoy = timezone.localdate()
        return self.CD.objects.create(fecha_desde=hoy, fecha_hasta=hoy, **kw)

    def _editar(self, cobro, factura, adicional, pago):
        return _post(self.client, 'cobranzas:cobro_editar', {
            'items': [{'servicio_id': self.srv.pk, 'monto_servicio': factura, 'monto_adicional': adicional,
                       'canal': 'pagofacil'}],
            'pagos': [{'metodo': 'efectivo', 'monto': pago}]}, kwargs={'cobro_id': cobro.pk})

    def test_no_se_edita_un_turno_consolidado(self):
        t, c = self._turno_cerrado('150')
        t.cierre_diario = self._cierre()
        t.save()
        r = self._editar(c, 200, 50, 250)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(c.items.get().monto_servicio, D('100'))

    def test_editar_un_turno_cerrado_recalcula_su_diferencia(self):
        t, c = self._turno_cerrado('150')
        self.assertEqual(t.diferencia, D('0'))
        r = self._editar(c, 200, 50, 250)
        self.assertEqual(r.status_code, 200, r.content)
        t.refresh_from_db()
        self.assertEqual(t.diferencia, D('-100'))
        self.assertEqual(t.tipo_diferencia, Turno.TIPO_DIF_FALTANTE)

    def test_editar_rechaza_sobrepago(self):
        t, c = self._turno_cerrado('150')
        self.assertEqual(self._editar(c, 100, 50, 999).status_code, 400)

    def test_limpieza_no_baja_las_ganancias_ni_borra_lo_sin_consolidar(self):
        from .views_cobros import limpiar_cobros_consolidados
        from .views_ganancias import _totales
        t, c = self._turno_cerrado('150')
        t.cierre_diario = self._cierre(total_adicionales=D('50'), total_general=D('150'),
                                       total_efectivo=D('150'))
        t.save()
        t2, c2 = self._turno_cerrado('150')     # sin cierre diario
        self.assertEqual(_totales()['ganado'], D('100'))
        ahora = timezone.localtime()
        borrados, quedan = limpiar_cobros_consolidados(ahora.year, ahora.month)
        self.assertEqual((borrados, quedan), (1, 1))
        self.assertTrue(Cobro.objects.filter(pk=c2.pk).exists())
        self.assertEqual(_totales()['ganado'], D('100'))

    def test_no_se_elimina_un_turno_abierto_ni_uno_consolidado(self):
        turno = Turno.objects.create(monto_inicial=D('0'), cajero=self.user)
        r = _post(self.client, 'cobranzas:turnos_eliminar', {'ids': [turno.pk]})
        self.assertEqual(r.status_code, 400)
        turno.estado = Turno.ESTADO_CERRADO
        turno.cierre_diario = self._cierre()
        turno.save()
        r = _post(self.client, 'cobranzas:turnos_eliminar', {'ids': [turno.pk]})
        self.assertEqual(r.status_code, 400)
        self.assertTrue(Turno.objects.filter(pk=turno.pk).exists())

    def test_no_se_elimina_un_cierre_cuyos_cobros_se_depuraron(self):
        t, c = self._turno_cerrado('150')
        cierre = self._cierre(total_general=D('150'), total_adicionales=D('50'))
        t.cierre_diario = cierre
        t.save()
        c.delete()
        r = _post(self.client, 'cobranzas:cierres_eliminar', {'ids': [cierre.pk]})
        self.assertEqual(r.status_code, 400)
        self.assertTrue(self.CD.objects.filter(pk=cierre.pk).exists())


class SaldoAFavorYDepositosTests(TestCase):
    def setUp(self):
        from datetime import timedelta
        from .models import DepositoBancario
        self.DB, self.td = DepositoBancario, timedelta
        self.user = Usuario.objects.create_superuser('sf_test', 's@test.local', 'x')
        self.client.force_login(self.user)
        self.hoy = timezone.localdate()
        self.d1 = self.DB.objects.create(entidad='pagofacil', fecha=self.hoy - timedelta(days=10),
                                         monto=D('100'), monto_efectivo_fisico=D('100'), diferencia=D('300'))
        self.d2 = self.DB.objects.create(entidad='pagofacil', fecha=self.hoy - timedelta(days=5),
                                         monto=D('100'), monto_efectivo_fisico=D('100'), diferencia=D('500'))

    def _usar(self, monto, dias_atras=0):
        return _post(self.client, 'cobranzas:depositos_saldo_favor_usar', {
            'entidad': 'pagofacil', 'fecha': str(self.hoy - self.td(days=dias_atras)),
            'monto': monto, 'motivo': 'SUBE'})

    def test_no_se_usa_mas_saldo_del_que_hay(self):
        self.assertEqual(self._usar(600).status_code, 400)
        self.assertEqual(self._usar(500).status_code, 200)
        self.assertEqual(self._usar(1).status_code, 400)

    def test_uso_con_fecha_anterior_al_ultimo_deposito_se_rechaza(self):
        self.assertEqual(self._usar(100, dias_atras=7).status_code, 400)

    def test_deposito_con_fecha_anterior_al_ultimo_se_rechaza(self):
        r = _post(self.client, 'cobranzas:depositos_registrar', {
            'entidad': 'pagofacil', 'fecha': str(self.hoy - self.td(days=7)),
            'monto_efectivo_fisico': 100, 'monto_ya_en_banco': 0, 'recaudaciones_ids': []})
        self.assertEqual(r.status_code, 400)

    def test_solo_se_elimina_el_ultimo_deposito(self):
        r = _post(self.client, 'cobranzas:depositos_eliminar', {'ids': [self.d1.pk]})
        self.assertEqual(r.status_code, 400)
        r = _post(self.client, 'cobranzas:depositos_eliminar', {'ids': [self.d2.pk]})
        self.assertEqual(r.status_code, 200)

    def test_ticket_que_no_es_imagen_se_rechaza(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        archivo = SimpleUploadedFile('x.png', b'esto no es una imagen', content_type='image/png')
        r = self.client.post(reverse('cobranzas:depositos_ticket'),
                             {'deposito_id': self.d2.pk, 'tipo': 'ticket_1', 'imagen': archivo})
        self.assertEqual(r.status_code, 400)
        self.assertFalse(self.d2.tickets.exists())


class PermisosCajaTests(TestCase):
    def setUp(self):
        self.comun = Usuario.objects.create_user('comun_test', 'u@test.local', 'x')
        self.client.force_login(self.comun)

    def test_usuario_sin_permiso_no_opera_la_caja(self):
        for nombre in ('cobranzas:caja_abrir', 'cobranzas:cierre_ejecutar',
                       'cobranzas:ganancias_registrar', 'cobranzas:depositos_registrar',
                       'cobranzas:cobro_confirmar', 'cobranzas:caja_reabrir_turno'):
            self.assertEqual(_post(self.client, nombre, {}).status_code, 403, nombre)
        self.assertFalse(Turno.objects.exists())

    def test_con_el_permiso_si(self):
        from core.models import UsuarioPermisoOverride
        UsuarioPermisoOverride.objects.create(usuario=self.comun, permiso='operar_caja', concedido=True)
        r = _post(self.client, 'cobranzas:caja_abrir', {'monto_inicial': 0})
        self.assertEqual(r.status_code, 200, r.content)

    def test_solo_se_reabre_el_ultimo_turno(self):
        admin = Usuario.objects.create_superuser('adm_test', 'a@test.local', 'x')
        self.client.force_login(admin)
        viejo = Turno.objects.create(monto_inicial=D('0'), cajero=admin, estado=Turno.ESTADO_CERRADO)
        ultimo = Turno.objects.create(monto_inicial=D('0'), cajero=admin, estado=Turno.ESTADO_CERRADO)
        self.assertEqual(_post(self.client, 'cobranzas:caja_reabrir_turno', {'turno_id': viejo.pk}).status_code, 400)
        self.assertEqual(_post(self.client, 'cobranzas:caja_reabrir_turno', {'turno_id': 'abc'}).status_code, 400)
        self.assertEqual(_post(self.client, 'cobranzas:caja_reabrir_turno', {'turno_id': ultimo.pk}).status_code, 200)


class SinErrores500Tests(TestCase):
    """Datos mal formados devuelven 400/404 con mensaje, nunca un error 500."""

    def setUp(self):
        self.user = Usuario.objects.create_superuser('e500_test', 'x5@test.local', 'x')
        self.client.force_login(self.user)
        self.turno = Turno.objects.create(monto_inicial=D('100'), cajero=self.user)

    def test_filtros_get_con_fechas_y_montos_invalidos(self):
        urls = [
            ('cobranzas:historial_cobros', {'desde': 'abc', 'hasta': '2026-02-30'}),
            ('cobranzas:historial_turnos', {'desde': '2026-02-30', 'order_by': 'total_general'}),
            ('cobranzas:exportar_turnos_csv', {'desde': 'xx'}),
            ('cobranzas:historial_movimientos', {'desde': 'xx', 'monto_min': 'inf', 'turno': 'abc'}),
            ('cobranzas:exportar_movimientos_csv', {'hasta': '2026-13-01'}),
            ('cobranzas:historial_cierres', {'desde': 'xx'}),
            ('cobranzas:depositos_historial', {'desde': 'xx'}),
            ('cobranzas:recaudaciones_historial', {'hasta': '2026-02-30'}),
            ('cobranzas:ganancias_listar', {'desde': '2026-02-30'}),
            ('cobranzas:recaudaciones_sistema', {'entidad': 'pagofacil', 'fecha': '2026-02-30'}),
            ('cobranzas:cobro_buscar_servicio', {'q': 'inf'}),
            ('cobranzas:cobro_buscar_servicio', {'prefijo': 'EX', 'valor': 'nan'}),
            ('cobranzas:depositos_ticket', {'deposito_id': 'abc', 'tipo': 'ticket_1'}),
            ('cobranzas:gestion_servicios', {'monto': 'inf'}),
        ]
        for nombre, params in urls:
            r = self.client.get(reverse(nombre), params)
            self.assertLess(r.status_code, 500, (nombre, params))

    def test_posts_con_datos_rotos(self):
        casos = [
            ('cobranzas:caja_retiro', {'tipo': 'retiro', 'motivo': 'x', 'monto': '1e20'}),
            ('cobranzas:caja_retiro', {'tipo': None, 'motivo': None, 'monto': 'Infinity'}),
            ('cobranzas:caja_retiro', {'tipo': 'retiro', 'motivo': 'x' * 500, 'monto': 10}),
            ('cobranzas:recaudaciones_registrar', {'entidad': 'pagofacil', 'fecha': '2026-02-30', 'monto': 10}),
            ('cobranzas:recaudaciones_registrar', {'entidad': None, 'fecha': None, 'monto': None}),
            ('cobranzas:recaudaciones_registrar', {'entidad': 'pagofacil', 'fecha': '2026-01-01',
                                                   'monto': 10, 'id': 'abc'}),
            ('cobranzas:ganancias_registrar', {'fecha': '2026-02-30', 'persona': 'a', 'motivo': 'b', 'monto': 1}),
            ('cobranzas:ganancias_registrar', {'fecha': '2026-01-01', 'persona': 'a' * 500, 'motivo': 'b',
                                               'monto': 1}),
            ('cobranzas:ganancias_eliminar', {'id': 'abc'}),
            ('cobranzas:depositos_saldo_favor_eliminar', {'id': 'abc'}),
            ('cobranzas:depositos_registrar', {'entidad': 'pagofacil', 'fecha': '2026-01-01',
                                               'monto_efectivo_fisico': 'Infinity'}),
            ('cobranzas:recaudaciones_comision', {'entidad': 'rapipago', 'monto': '1e20',
                                                  'vigente_desde': '2026-01-01'}),
            ('cobranzas:cobros_eliminar', {'ids': '123'}),
            ('cobranzas:turnos_eliminar', {'ids': {'a': 1}}),
            ('cobranzas:cierre_previsualizar', {'desde': None, 'hasta': None}),
        ]
        for nombre, body in casos:
            r = _post(self.client, nombre, body)
            self.assertLess(r.status_code, 500, (nombre, body, r.content[:200]))
            self.assertGreaterEqual(r.status_code, 400, (nombre, body))
        # Un JSON que no es un objeto, o que no es UTF-8.
        for cuerpo in (b'[1, 2]', b'"hola"', b'\xff\xfe'):
            r = self.client.post(reverse('cobranzas:caja_retiro'), cuerpo, content_type='application/json')
            self.assertEqual(r.status_code, 400)
        self.assertEqual(self.turno.retiros.count(), 0)

    def test_ids_como_texto_no_borran_otros_registros(self):
        otros = [Turno.objects.create(monto_inicial=D('0'), cajero=self.user, estado=Turno.ESTADO_CERRADO)
                 for _ in range(3)]
        _post(self.client, 'cobranzas:turnos_eliminar', {'ids': ''.join(str(t.pk) for t in otros)})
        self.assertEqual(Turno.objects.filter(pk__in=[t.pk for t in otros]).count(), 3)


class ConcurrenciaTests(TestCase):
    def setUp(self):
        self.user = Usuario.objects.create_superuser('conc_test', 'cc@test.local', 'x')
        self.client.force_login(self.user)

    def test_la_base_no_permite_dos_turnos_abiertos(self):
        from django.db import IntegrityError, transaction
        Turno.objects.create(monto_inicial=D('0'), cajero=self.user)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Turno.objects.create(monto_inicial=D('0'), cajero=self.user)

    def test_abrir_caja_si_ya_hay_una_abierta_da_400(self):
        Turno.objects.create(monto_inicial=D('0'), cajero=self.user)
        r = _post(self.client, 'cobranzas:caja_abrir', {'monto_inicial': 0})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(Turno.objects.count(), 1)

    def test_el_cierre_diario_no_se_ejecuta_dos_veces_con_los_mismos_turnos(self):
        from .models import CierreDiario
        Turno.objects.create(monto_inicial=D('0'), cajero=self.user, estado=Turno.ESTADO_CERRADO)
        hoy = str(timezone.localdate())
        cuerpo = {'desde': hoy, 'hasta': hoy, 'efectivo_fisico': 0}
        self.assertEqual(_post(self.client, 'cobranzas:cierre_ejecutar', cuerpo).status_code, 200)
        self.assertEqual(_post(self.client, 'cobranzas:cierre_ejecutar', cuerpo).status_code, 400)
        self.assertEqual(CierreDiario.objects.count(), 1)

    def test_reintentar_un_cobro_con_la_misma_clave_no_lo_duplica(self):
        turno = Turno.objects.create(monto_inicial=D('0'), cajero=self.user)
        srv = Servicio.objects.create(codigo='ZZ1', descripcion='zz', monto=D('100'), familia='ZZ')
        cuerpo = {'items': [{'servicio_id': srv.pk, 'monto_servicio': 100, 'monto_adicional': 50,
                             'canal': 'pagofacil'}],
                  'pagos': [{'metodo': 'efectivo', 'monto': 150}], 'clave': 'abc-123'}
        r1 = _post(self.client, 'cobranzas:cobro_confirmar', cuerpo)
        r2 = _post(self.client, 'cobranzas:cobro_confirmar', cuerpo)
        self.assertEqual(r1.status_code, 200, r1.content)
        self.assertEqual(r2.status_code, 200, r2.content)
        self.assertEqual(r1.json()['cobro_id'], r2.json()['cobro_id'])
        self.assertFalse(r1.json()['repetido'])
        self.assertTrue(r2.json()['repetido'])
        self.assertEqual(Cobro.objects.count(), 1)
        self.assertEqual(turno.total_efectivo(), D('150'))
        # Otra clave = otro cobro.
        cuerpo['clave'] = 'otra'
        _post(self.client, 'cobranzas:cobro_confirmar', cuerpo)
        self.assertEqual(Cobro.objects.count(), 2)

    def test_movimiento_en_turno_que_se_cerro_se_rechaza(self):
        turno = Turno.objects.create(monto_inicial=D('100'), cajero=self.user)
        self.assertEqual(_post(self.client, 'cobranzas:caja_cerrar_turno',
                               {'efectivo_declarado': 100}).status_code, 200)
        r = _post(self.client, 'cobranzas:caja_retiro', {'tipo': 'retiro', 'motivo': 'x', 'monto': 10})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(turno.retiros.count(), 0)


class ServiciosYTramosTests(TestCase):
    def setUp(self):
        self.user = Usuario.objects.create_superuser('srv_test', 'srv@test.local', 'x')
        self.client.force_login(self.user)

    def _tramo(self, codigo, desde, hasta, activo=True):
        return Servicio.objects.create(codigo=codigo, descripcion=codigo, monto=D('100'), familia='EX',
                                       tipo_precio=Servicio.TIPO_RANGO, rango_desde=D(desde),
                                       rango_hasta=D(hasta), activo=activo)

    def _guardar(self, **campos):
        datos = {'codigo': 'ZZ1', 'descripcion': 'd', 'monto': '100', 'adicional_fijo': '0',
                 'activo': 'on', 'proveedor': '', 'tipo_precio': 'fijo', 'rango_desde': '', 'rango_hasta': ''}
        datos.update(campos)
        return self.client.post(reverse('cobranzas:servicio_acciones'), datos)

    def test_boleta_con_centavos_entre_dos_tramos_va_al_siguiente(self):
        from .views_cobros import resolver_adicional
        self._tramo('EX1', '1', '600000')
        ex2 = self._tramo('EX2', '600001', '700000')
        r = resolver_adicional('EX', D('600000.50'))
        self.assertEqual(r['tipo'], 'rango')
        self.assertEqual(r['servicio'], ex2)
        self.assertEqual(resolver_adicional('EX', D('600000'))['servicio'].codigo, 'EX1')

    def test_no_se_carga_un_tramo_que_pisa_otro(self):
        self._tramo('EX1', '1', '600000')
        r = self._guardar(codigo='EX2', tipo_precio='rango', rango_desde='500000', rango_hasta='700000')
        self.assertEqual(r.status_code, 400)
        self.assertIn('superpone', json.dumps(r.json(), ensure_ascii=False))
        r = self._guardar(codigo='EX2', tipo_precio='rango', rango_desde='600001', rango_hasta='700000')
        self.assertEqual(r.status_code, 200, r.content)

    def test_no_se_reactiva_un_tramo_que_pisa_otro(self):
        self._tramo('EX1', '1', '600000')
        viejo = self._tramo('EX9', '500000', '700000', activo=False)
        r = self.client.post(reverse('cobranzas:servicio_activar'), {'pk': viejo.pk, 'activo': 'true'})
        self.assertEqual(r.status_code, 400)
        viejo.refresh_from_db()
        self.assertFalse(viejo.activo)

    def test_codigo_se_guarda_en_mayuscula_y_no_se_repite(self):
        r = self._guardar(codigo='zz5')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(Servicio.objects.filter(codigo='ZZ5').exists())
        self.assertEqual(self._guardar(codigo='Zz5').status_code, 400)
        from .views_cobros import resolver_adicional
        self.assertEqual(resolver_adicional('zz5')['servicio'].codigo, 'ZZ5')

    def test_servicio_con_cobros_no_entra_ni_sale_de_ex(self):
        ex = self._tramo('EX1', '1', '600000')
        turno = Turno.objects.create(monto_inicial=D('0'), cajero=self.user)
        _cobro(turno, [(ex, '1000', '100', 'otro')], [('transferencia', '1100')])
        r = self._guardar(pk=ex.pk, codigo='ZZ1', tipo_precio='rango', rango_desde='1', rango_hasta='600000')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(Servicio.objects.get(pk=ex.pk).familia, 'EX')
        self.assertEqual(turno.total_extracciones(), D('1000'))
        # Sin cobros sí se puede.
        libre = self._tramo('EX5', '800000', '900000')
        r = self._guardar(pk=libre.pk, codigo='ZZ7', tipo_precio='rango', rango_desde='1', rango_hasta='10')
        self.assertEqual(r.status_code, 200, r.content)

    def test_csv_con_tramos_superpuestos_no_importa_nada(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self._tramo('EX1', '1', '600000')
        csv_ = ('codigo,descripcion,monto,tipo_precio,rango_desde,rango_hasta\n'
                'EX2,tramo,100,rango,550000,700000\n'
                'ZZ3,fijo,50,fijo,,\n')
        r = self.client.post(reverse('cobranzas:servicio_importar'),
                             {'archivo': SimpleUploadedFile('s.csv', csv_.encode('utf-8'))})
        self.assertEqual(r.status_code, 400, r.content)
        self.assertFalse(Servicio.objects.filter(codigo__in=['EX2', 'ZZ3']).exists())

    def test_csv_no_cambia_la_familia_ex_de_un_servicio_con_cobros(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        ex = self._tramo('EX1', '1', '600000')
        turno = Turno.objects.create(monto_inicial=D('0'), cajero=self.user)
        _cobro(turno, [(ex, '1000', '100', 'otro')], [('transferencia', '1100')])
        csv_ = ('codigo,descripcion,monto,familia,tipo_precio,rango_desde,rango_hasta\n'
                'EX1,tramo,100,OTRA,rango,1,600000\n')
        r = self.client.post(reverse('cobranzas:servicio_importar'),
                             {'archivo': SimpleUploadedFile('s.csv', csv_.encode('utf-8'))})
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(Servicio.objects.get(pk=ex.pk).familia, 'EX')


class EsperadoCierreDiarioTests(TestCase):
    def setUp(self):
        self.user = Usuario.objects.create_superuser('cd_test', 'cd@test.local', 'x')
        self.client.force_login(self.user)
        self.srv = Servicio.objects.create(codigo='ZZ1', descripcion='zz', monto=D('100'), familia='ZZ')

    def _turno(self, fondo, cobrado, declarado):
        t = Turno.objects.create(monto_inicial=D(fondo), cajero=self.user)
        _cobro(t, [(self.srv, cobrado, '0', 'pagofacil')], [('efectivo', cobrado)])
        t.estado = Turno.ESTADO_CERRADO
        t.efectivo_declarado = D(declarado)
        t.diferencia = D(declarado) - t.efectivo_esperado()
        t.save()
        return t

    def test_fondo_agregado_entre_turnos_no_es_un_sobrante(self):
        from .models import CierreDiario
        self._turno('1000', '500', '1500')    # cierra justo
        self._turno('2000', '300', '2300')    # abrió con $500 más que lo que dejó el 1ro; cierra justo
        hoy = str(timezone.localdate())
        r = _post(self.client, 'cobranzas:cierre_previsualizar', {'desde': hoy, 'hasta': hoy})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['efectivo_esperado'], 2300.0)     # antes: 1000 + 800 = 1800
        self.assertEqual(r.json()['ajuste_entre_turnos'], 500.0)
        r = _post(self.client, 'cobranzas:cierre_ejecutar', {'desde': hoy, 'hasta': hoy, 'efectivo_fisico': 2300})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(CierreDiario.objects.get().diferencia_caja, D('0'))

    def test_la_diferencia_del_dia_es_la_suma_de_los_turnos(self):
        from .models import CierreDiario
        self._turno('1000', '500', '1450')    # faltan 50
        self._turno('1450', '300', '1730')    # faltan 20
        hoy = str(timezone.localdate())
        _post(self.client, 'cobranzas:cierre_ejecutar', {'desde': hoy, 'hasta': hoy, 'efectivo_fisico': 1730})
        self.assertEqual(CierreDiario.objects.get().diferencia_caja, D('-70'))


class AbmServiciosTests(TestCase):
    """ABM Servicios: alta, edición, activar/desactivar y baja de cada servicio."""

    def setUp(self):
        self.user = Usuario.objects.create_superuser('abm_admin', 'abm@test.local', 'x')
        self.client.force_login(self.user)

    def datos(self, **kw):
        d = {'codigo': 'EX1', 'descripcion': 'Extracción de prueba', 'monto': '1500', 'adicional_fijo': '200',
             'activo': 'on', 'proveedor': '', 'tipo_precio': Servicio.TIPO_FIJO}
        d.update(kw)
        return d

    def test_alta_edicion_desactivar_activar_y_baja(self):
        r = self.client.post(reverse('cobranzas:servicio_acciones'), self.datos())
        self.assertEqual(r.status_code, 200, r.content)
        pk = r.json()['servicio']['id']
        s = Servicio.objects.get(pk=pk)
        self.assertEqual((s.codigo, s.familia, s.monto, s.adicional_fijo, s.activo), ('EX1', 'EX', D('1500'), D('200'), True))
        self.assertEqual(s.creado_por, self.user)

        r = self.client.post(reverse('cobranzas:servicio_acciones'), self.datos(pk=pk, descripcion='Editado', monto='1800'))
        self.assertEqual(r.status_code, 200, r.content)
        s.refresh_from_db()
        self.assertEqual((s.descripcion, s.monto, s.modificado_por), ('Editado', D('1800'), self.user))

        r = self.client.post(reverse('cobranzas:servicio_activar'), {'pk': pk, 'activo': 'false'})
        self.assertEqual(r.json(), {'success': True, 'activo': False})
        r = self.client.post(reverse('cobranzas:servicio_activar'), {'pk': pk, 'activo': 'true'})
        self.assertTrue(r.json()['activo'])

        r = self.client.post(reverse('cobranzas:servicio_eliminar'), {'pk': pk})
        self.assertEqual(r.json(), {'success': True})
        self.assertFalse(Servicio.objects.filter(pk=pk).exists())

    def test_validaciones_del_alta(self):
        r = self.client.post(reverse('cobranzas:servicio_acciones'), self.datos(descripcion='', monto=''))
        self.assertEqual(r.status_code, 400)
        self.assertIn('descripcion', r.json()['errors'])
        self.assertIn('monto', r.json()['errors'])
        self.assertFalse(Servicio.objects.exists())

    def test_con_cobros_no_se_borra_y_sugiere_desactivar(self):
        srv = _servicio('CF9')
        _cobro(Turno.objects.create(monto_inicial=D('0')), [(srv, '100', '0', 'pagofacil')], [('efectivo', '100')])
        r = self.client.post(reverse('cobranzas:servicio_eliminar'), {'pk': srv.pk})
        self.assertEqual(r.status_code, 400)
        self.assertIn('desactivarlo', r.json()['error'])
        self.assertTrue(Servicio.objects.filter(pk=srv.pk).exists())

    def test_la_pantalla_pasa_los_permisos_al_js(self):
        # Con la lista vacía, el JS dibuja los botones de la fila nueva según estos permisos.
        r = self.client.get(reverse('cobranzas:gestion_servicios'))
        self.assertContains(r, 'editar:   true')
        self.assertContains(r, 'eliminar: true')
        self.assertContains(r, 'gestion_servicios.js?v=')   # carga el JS (la versión cambia con cada ajuste)
        comun = Usuario.objects.create_user('abm_lector', 'l@test.local', 'x')
        self.client.force_login(comun)
        r = self.client.post(reverse('cobranzas:servicio_acciones'), self.datos())
        self.assertEqual(r.status_code, 403)


class EdicionMasivaServiciosTests(TestCase):
    """ABM Servicios: cambiar varios servicios de una sola vez (todo un prefijo o algunos)."""

    def setUp(self):
        self.user = Usuario.objects.create_superuser('mas_test', 'mas@test.local', 'x')
        self.client.force_login(self.user)
        # Tramos de SUBE (prefijo S): el 'monto' es el adicional del tramo.
        self.s = [Servicio.objects.create(codigo=f'S{i}', descripcion=f'SUBE {i}', monto=D('500'),
                                          familia='S', tipo_precio=Servicio.TIPO_RANGO,
                                          rango_desde=D(i * 1000 - 999), rango_hasta=D(i * 1000))
                  for i in range(1, 8)]
        self.fijo = Servicio.objects.create(codigo='FT1', descripcion='Fotocopia', monto=D('100'),
                                            adicional_fijo=D('50'), familia='FT')

    def _masivo(self, **body):
        return _post(self.client, 'cobranzas:servicio_masivo', body)

    def _montos(self):
        return {s.codigo: s.monto for s in Servicio.objects.filter(familia='S')}

    def test_lista_por_prefijo_ordenada(self):
        r = self.client.get(reverse('cobranzas:servicio_masivo'), {'prefijo': 's'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual([x['codigo'] for x in r.json()['servicios']], [f'S{i}' for i in range(1, 8)])

    def test_sumar_500_a_todo_el_prefijo(self):
        ids = [s.pk for s in self.s]
        r = self._masivo(ids=ids, accion='precio', campo='adicional', operacion='sumar', valor='500')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['modificados'], 7)
        self.assertTrue(all(m == D('1000') for m in self._montos().values()))

    def test_solo_algunos_codigos(self):
        elegidos = [self.s[0].pk, self.s[1].pk, self.s[4].pk, self.s[6].pk]   # S1, S2, S5, S7
        self._masivo(ids=elegidos, accion='precio', campo='adicional', operacion='sumar', valor='500')
        m = self._montos()
        self.assertEqual([c for c, v in sorted(m.items()) if v == D('1000')], ['S1', 'S2', 'S5', 'S7'])
        self.assertEqual(m['S3'], D('500'))

    def test_vista_previa_no_guarda(self):
        r = self._masivo(ids=[self.s[0].pk], accion='precio', campo='adicional', operacion='sumar',
                         valor='500', previsualizar=True)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['cambios'][0]['despues'], '1000.00')
        self.assertEqual(Servicio.objects.get(pk=self.s[0].pk).monto, D('500'))

    def test_adicional_de_un_fijo_es_adicional_fijo(self):
        self._masivo(ids=[self.fijo.pk], accion='precio', campo='adicional', operacion='porcentaje', valor='10')
        self.fijo.refresh_from_db()
        self.assertEqual((self.fijo.monto, self.fijo.adicional_fijo), (D('100'), D('55.00')))
        self._masivo(ids=[self.fijo.pk], accion='precio', campo='monto', operacion='fijar', valor='120')
        self.fijo.refresh_from_db()
        self.assertEqual(self.fijo.monto, D('120'))

    def test_si_alguno_queda_negativo_no_cambia_ninguno(self):
        Servicio.objects.filter(pk=self.s[0].pk).update(monto=D('100'))
        r = self._masivo(ids=[s.pk for s in self.s], accion='precio', campo='adicional',
                         operacion='restar', valor='200')
        self.assertEqual(r.status_code, 400)
        self.assertIn('S1', r.json()['error'])
        self.assertEqual(self._montos()['S2'], D('500'))

    def test_valores_invalidos(self):
        ids = [self.s[0].pk]
        for body in ({'operacion': 'sumar', 'valor': 'abc'}, {'operacion': 'sumar', 'valor': '0'},
                     {'operacion': 'sumar', 'valor': '1e20'}, {'operacion': 'porcentaje', 'valor': '-150'},
                     {'operacion': 'otra', 'valor': '5'}):
            r = self._masivo(ids=ids, accion='precio', campo='adicional', **body)
            self.assertEqual(r.status_code, 400, body)
        self.assertEqual(self._masivo(ids='1,2', accion='activar').status_code, 400)
        self.assertEqual(self._masivo(ids=[], accion='activar').status_code, 400)
        self.assertEqual(self._masivo(ids=[999999], accion='activar').status_code, 404)

    def test_desactivar_y_activar_varios(self):
        ids = [self.s[1].pk, self.s[2].pk]
        self._masivo(ids=ids, accion='desactivar')
        self.assertEqual(Servicio.objects.filter(pk__in=ids, activo=False).count(), 2)
        r = self._masivo(ids=ids, accion='activar')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(Servicio.objects.filter(pk__in=ids, activo=True).count(), 2)

    def test_no_activa_tramos_que_se_pisan(self):
        a = Servicio.objects.create(codigo='S20', descripcion='x', monto=D('1'), familia='S', activo=False,
                                    tipo_precio=Servicio.TIPO_RANGO, rango_desde=D('500'), rango_hasta=D('1500'))
        r = self._masivo(ids=[a.pk], accion='activar')
        self.assertEqual(r.status_code, 400)
        a.refresh_from_db()
        self.assertFalse(a.activo)

    def test_eliminar_varios_salta_los_que_tienen_cobros(self):
        turno = Turno.objects.create(monto_inicial=D('0'), cajero=self.user)
        _cobro(turno, [(self.s[0], '1000', '500', 'otro')], [('transferencia', '1500')])
        r = self._masivo(ids=[self.s[0].pk, self.s[1].pk, self.s[2].pk], accion='eliminar')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['protegidos'], ['S1'])
        self.assertEqual(r.json()['modificados'], 2)
        self.assertEqual(sorted(self._montos()), ['S1', 'S4', 'S5', 'S6', 'S7'])

    def test_la_tabla_trae_casillas_y_barra_de_seleccion(self):
        r = self.client.get(reverse('cobranzas:gestion_servicios'))
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn('id="selTodosPagina"', html)
        self.assertIn('id="selBarra"', html)
        self.assertEqual(html.count('class="form-check-input sel-servicio"'), 8)   # 8 por página
        self.assertIn('data-sel-accion="eliminar"', html)

    def test_sin_permiso(self):
        comun = Usuario.objects.create_user('mas_comun', 'c@test.local', 'x')
        self.client.force_login(comun)
        self.assertEqual(self._masivo(ids=[self.s[0].pk], accion='eliminar').status_code, 403)
        self.assertEqual(self._masivo(ids=[self.s[0].pk], accion='activar').status_code, 403)
        self.assertEqual(Servicio.objects.filter(familia='S').count(), 7)


class AltaEnSerieServiciosTests(TestCase):
    """Alta de varios servicios del mismo prefijo numerados en serie + aviso de repetidos."""

    def setUp(self):
        self.user = Usuario.objects.create_superuser('serie_admin', 'serie@test.local', 'x')
        self.client.force_login(self.user)
        Servicio.objects.create(codigo='S1', familia='S', descripcion='Adicional SUBE', monto=D('0'),
                                adicional_fijo=D('500'))

    def post(self, **kw):
        datos = {'prefijo': 'S', 'tipo_precio': 'fijo', 'proveedor': 'Red SUBE', 'activo': True,
                 'previsualizar': False, 'filas': [
                     {'descripcion': 'Carga SUBE $1000', 'monto': '0', 'adicional_fijo': '500'},
                     {'descripcion': 'Carga SUBE $2000', 'monto': '0', 'adicional_fijo': '700'},
                     {'descripcion': 'Carga SUBE $3000', 'monto': '0', 'adicional_fijo': '900'},
                 ]}
        datos.update(kw)
        return self.client.post(reverse('cobranzas:servicio_serie'), json.dumps(datos),
                                content_type='application/json')

    def test_crea_todos_numerados_con_su_adicional(self):
        r = self.post()
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertTrue(d['guardado'])
        self.assertEqual(d['codigos'], ['S2', 'S3', 'S4'])
        creados = {s.codigo: s for s in Servicio.objects.filter(codigo__in=d['codigos'])}
        self.assertEqual([creados[c].adicional_fijo for c in d['codigos']], [D('500'), D('700'), D('900')])
        self.assertTrue(all(s.familia == 'S' and s.proveedor == 'Red SUBE' and s.creado_por == self.user
                            for s in creados.values()))

    def test_previsualizar_no_guarda(self):
        r = self.post(previsualizar=True)
        self.assertTrue(r.json()['ok'])
        self.assertFalse(r.json()['guardado'])
        self.assertEqual(Servicio.objects.count(), 1)

    def test_un_error_no_guarda_ninguno(self):
        r = self.post(filas=[{'descripcion': 'Bien', 'monto': '10'}, {'descripcion': '', 'monto': '10'}])
        d = r.json()
        self.assertFalse(d['guardado'])
        self.assertEqual([e['fila'] for e in d['errores']], [1])
        self.assertEqual(Servicio.objects.count(), 1)

    def test_descripcion_repetida_pide_confirmacion(self):
        filas = [{'descripcion': 'adicional  sube', 'monto': '0'},          # igual a S1 (mayúsculas/espacios)
                 {'descripcion': 'Otra', 'monto': '0'},
                 {'descripcion': 'OTRA', 'monto': '0'}]                     # repetida dentro de la serie
        d = self.post(filas=filas).json()
        self.assertFalse(d['guardado'])
        self.assertTrue(d['requiere_confirmacion'])
        tipos = {(x['fila'], x['tipo']) for x in d['duplicados']}
        self.assertEqual(tipos, {(0, 'existente'), (2, 'serie')})
        self.assertEqual(Servicio.objects.count(), 1)

        d = self.post(filas=filas, confirmar_duplicados=True).json()
        self.assertTrue(d['guardado'])
        self.assertEqual(Servicio.objects.count(), 4)

    def test_tramos_de_la_serie_no_se_pisan(self):
        filas = [{'descripcion': 'Tramo A', 'monto': '100', 'rango_desde': '0', 'rango_hasta': '1000'},
                 {'descripcion': 'Tramo B', 'monto': '150', 'rango_desde': '900', 'rango_hasta': '2000'}]
        d = self.post(prefijo='CF', tipo_precio='rango', filas=filas).json()
        self.assertFalse(d['guardado'])
        self.assertEqual([e['fila'] for e in d['errores']], [1])
        self.assertFalse(Servicio.objects.filter(familia='CF').exists())

    def test_validaciones_y_permiso(self):
        self.assertEqual(self.post(prefijo='s1').status_code, 400)
        self.assertEqual(self.post(filas=[]).status_code, 400)
        self.assertEqual(self.post(filas=[{'descripcion': 'x', 'monto': '1'}] * 101).status_code, 400)
        comun = Usuario.objects.create_user('sin_permiso', 'np@test.local', 'x')
        self.client.force_login(comun)
        self.assertEqual(self.post().status_code, 403)

    def test_alta_de_uno_con_descripcion_repetida(self):
        url = reverse('cobranzas:servicio_acciones')
        datos = {'codigo': 'S9', 'descripcion': 'Adicional Sube', 'monto': '0', 'adicional_fijo': '300',
                 'activo': 'on', 'tipo_precio': 'fijo'}
        r = self.client.post(url, datos)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()['duplicados'][0]['codigo'], 'S1')
        self.assertFalse(Servicio.objects.filter(codigo='S9').exists())
        r = self.client.post(url, dict(datos, confirmar_duplicado='1'))
        self.assertEqual(r.status_code, 200, r.content)
        # Editar sin cambiar la descripción no se avisa contra sí mismo.
        s1 = Servicio.objects.get(codigo='S1')
        r = self.client.post(url, {'pk': s1.pk, 'codigo': 'S1', 'descripcion': 'Adicional SUBE nuevo',
                                   'monto': '0', 'adicional_fijo': '600', 'activo': 'on', 'tipo_precio': 'fijo'})
        self.assertEqual(r.status_code, 200, r.content)

    def test_pantalla_carga_la_ventana_movible_y_la_serie(self):
        r = self.client.get(reverse('cobranzas:gestion_servicios'))
        self.assertContains(r, 'data-ventana-movible')
        self.assertContains(r, 'servicios_serie.js?v=')
        self.assertContains(r, 'id="panelSerie"')


class ListadosPaginadosTests(TestCase):
    """Historiales y ABM Servicios: paginados, con totales de todo lo filtrado
    y sin una consulta por fila."""

    def setUp(self):
        self.user = Usuario.objects.create_superuser('pag_admin', 'pag@test.local', 'x')
        self.client.force_login(self.user)
        self.srv = _servicio('PG1', 'PG', Servicio.TIPO_FIJO)

    def _turno_con_cobros(self, n):
        t = Turno.objects.create(monto_inicial=D('0'), cajero=self.user)
        for _ in range(n):
            _cobro(t, [(self.srv, '100', '10', 'pagofacil')], [('efectivo', '60'), ('qr', '50')])
        t.estado = Turno.ESTADO_CERRADO
        t.save()
        return t

    def _consultas(self, url, **params):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as ctx:
            r = self.client.get(url, params)
        self.assertEqual(r.status_code, 200)
        return r, len(ctx.captured_queries)

    def test_historial_cobros_pagina_y_suma_todo_lo_filtrado(self):
        self._turno_con_cobros(30)
        r, consultas_30 = self._consultas(reverse('cobranzas:historial_cobros'))
        self.assertEqual(len(r.context['cobros']), 25)
        self.assertContains(r, 'page=2" title="Última página"')
        self.assertContains(r, 'data-total-cantidad="30"')
        self.assertEqual(r.context['totales']['boletas'], D('3000'))
        self.assertEqual(r.context['totales']['general'], D('3300'))
        r2 = self.client.get(reverse('cobranzas:historial_cobros'), {'page': 2})
        self.assertEqual(len(r2.context['cobros']), 5)
        # Más cobros no suman consultas (antes eran ~7 por fila).
        self._turno_con_cobros(30)
        _, consultas_60 = self._consultas(reverse('cobranzas:historial_cobros'))
        self.assertEqual(consultas_30, consultas_60)

    def test_historial_turnos_totales_por_subconsulta_y_paginado(self):
        turnos = [self._turno_con_cobros(2) for _ in range(27)]
        r, consultas_27 = self._consultas(reverse('cobranzas:historial_turnos'))
        pagina = r.context['turnos']
        self.assertEqual(len(pagina), 25)
        t = next(x for x in pagina if x.pk == turnos[-1].pk)
        self.assertEqual(t.total_gral, turnos[-1].total_general())
        self.assertEqual(t.total_efe, D('120'))
        self.assertEqual(t.total_otros_medios, D('100'))
        self.assertContains(r, 'page=2" title="Última página"')
        self.assertIsNotNone(r.context['resumen'])
        for _ in range(10):
            self._turno_con_cobros(2)
        _, consultas_37 = self._consultas(reverse('cobranzas:historial_turnos'))
        self.assertEqual(consultas_27, consultas_37)
        # Ordenar por total y filtrar por método siguen funcionando.
        r = self.client.get(reverse('cobranzas:historial_turnos'), {'order_by': 'total_general', 'metodos': 'qr'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context['pagina'].paginator.count, 37)

    def test_otros_historiales_responden_paginados(self):
        for nombre in ('historial_movimientos', 'historial_cierres', 'depositos_historial',
                       'recaudaciones_historial'):
            r = self.client.get(reverse(f'cobranzas:{nombre}'), {'page': 'abc', 'por': '9999'})
            self.assertEqual(r.status_code, 200, nombre)
            self.assertIn('pagina', r.context, nombre)

    def test_servicios_busqueda_mantiene_paginas_y_orden_natural(self):
        for i in range(2, 31):
            Servicio.objects.create(codigo=f'PG{i}', familia='PG', descripcion=f'Carga {i}', monto=D(i))
        url = reverse('cobranzas:gestion_servicios')
        r = self.client.get(url, {'q': 'carga'})
        self.assertEqual(len(r.context['servicios']), 25)
        self.assertContains(r, 'q=carga&page=2')
        # Orden natural de códigos en todo el listado: PG9 antes que PG10.
        codigos = [s.codigo for s in self.client.get(url).context['servicios']]
        self.assertEqual(codigos[:3], ['PG1', 'PG2', 'PG3'])
        self.assertLess(codigos.index('PG9'), codigos.index('PG10'))
        r = self.client.get(url, {'orden': 'monto_desc', 'por': '50'})
        self.assertEqual(r.context['servicios'][0].codigo, 'PG1')   # monto 100
        self.assertEqual(r.context['servicios'][1].codigo, 'PG30')
        self.assertEqual(len(r.context['servicios']), 30)
        self.assertEqual(r.context['orden'], 'monto_desc')
        self.assertEqual(self.client.get(url, {'orden': '__x'}).status_code, 200)


class PaginacionCoreTests(TestCase):
    def test_numeros_visibles(self):
        from core.paginacion import numeros_visibles
        self.assertEqual(numeros_visibles(1, 1), [1])
        self.assertEqual(numeros_visibles(1, 5), [1, 2, 3, 4, 5])
        self.assertEqual(numeros_visibles(10, 20), [1, None, 8, 9, 10, 11, 12, None, 20])
        self.assertEqual(numeros_visibles(4, 20), [1, 2, 3, 4, 5, 6, None, 20])


class MovimientosPorOperadorTests(TestCase):
    """Cada retiro / ingreso guarda qué usuario u operador lo hizo, y el
    historial se filtra por operador, por mes, por rango de meses o por año."""

    def setUp(self):
        from datetime import datetime
        from .models import RetiroCaja
        self.RetiroCaja = RetiroCaja
        self.admin = Usuario.objects.create_superuser('mov_admin', 'mov@test.local', 'x')
        self.ana = Usuario.objects.create_user('ana_op', 'ana@test.local', 'x', first_name='Ana', last_name='Gómez')
        self.client.force_login(self.admin)
        self.turno = Turno.objects.create(monto_inicial=D('1000'), cajero=self.admin)
        tz = timezone.get_current_timezone()
        self.fecha = lambda a, m, d: timezone.make_aware(datetime(a, m, d, 12, 0), tz)

    def _post(self, **datos):
        return self.client.post(reverse('cobranzas:caja_retiro'), json.dumps(datos), content_type='application/json')

    def test_registra_operador_elegido_o_el_usuario_por_defecto(self):
        r = self._post(tipo='retiro', motivo='Depósito banco', monto='5000', operador=self.ana.pk)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['operador'], 'Ana Gómez')
        mov = self.RetiroCaja.objects.get(pk=r.json()['retiro_id'])
        self.assertEqual(mov.operador, self.ana)
        self.assertEqual(mov.registrado_por, self.admin)
        r = self._post(tipo='ingreso', motivo='Cambio', monto='300')
        self.assertEqual(self.RetiroCaja.objects.get(pk=r.json()['retiro_id']).operador, self.admin)
        # Operador inexistente o inactivo: error claro, no se guarda.
        self.assertEqual(self._post(tipo='retiro', motivo='x', monto='1', operador=999999).status_code, 400)
        self.ana.is_active = False
        self.ana.save()
        self.assertEqual(self._post(tipo='retiro', motivo='x', monto='1', operador=self.ana.pk).status_code, 400)
        self.assertEqual(self.RetiroCaja.objects.count(), 2)

    def test_editar_cambia_el_operador_y_caja_lo_muestra(self):
        r = self._post(tipo='retiro', motivo='Gasto', monto='100')
        rid = r.json()['retiro_id']
        r = self.client.put(reverse('cobranzas:caja_retiro'),
                            json.dumps({'id': rid, 'tipo': 'retiro', 'motivo': 'Gasto', 'monto': '100',
                                        'operador': self.ana.pk}), content_type='application/json')
        self.assertEqual(r.json()['operador'], 'Ana Gómez')
        estado = self.client.get(reverse('cobranzas:caja_estado')).json()
        self.assertEqual(estado['turno']['retiros'][0]['operador'], 'Ana Gómez')
        pagina = self.client.get(reverse('cobranzas:caja'))
        self.assertContains(pagina, 'id="retiroOperador"')
        self.assertContains(pagina, 'Ana Gómez')

    def test_historial_filtra_por_operador_mes_rango_y_anio(self):
        M = self.RetiroCaja
        crear = lambda op, fecha, monto, tipo='retiro', reg=None: M.objects.filter(pk=M.objects.create(
            turno=self.turno, tipo=tipo, motivo='m', monto=D(monto), operador=op,
            registrado_por=reg or self.admin).pk).update(fecha=fecha)
        crear(self.ana, self.fecha(2026, 1, 10), '100')
        crear(self.ana, self.fecha(2026, 3, 5), '200', 'ingreso')
        crear(self.admin, self.fecha(2026, 3, 20), '300')
        crear(self.ana, self.fecha(2025, 12, 31), '400')
        crear(None, self.fecha(2026, 2, 1), '50', reg=self.ana)   # viejo: sin operador → cuenta para quien lo registró
        url = reverse('cobranzas:historial_movimientos')
        cuenta = lambda **f: self.client.get(url, f).context['pagina'].paginator.count
        self.assertEqual(cuenta(operador=self.ana.pk), 4)
        self.assertEqual(cuenta(operador=self.ana.pk, anio=2026), 3)
        self.assertEqual(cuenta(mes='2026-03'), 2)
        self.assertEqual(cuenta(mes='2026-01', mes_hasta='2026-02'), 2)
        self.assertEqual(cuenta(operador=self.ana.pk, mes='2026-01', mes_hasta='2026-03'), 3)
        self.assertEqual(cuenta(anio=2025), 1)
        self.assertEqual(cuenta(mes='basura', anio='x'), 5)
        r = self.client.get(url, {'anio': 2026})
        por_op = {o['nombre']: o for o in r.context['por_operador']}
        self.assertEqual(por_op['Ana Gómez']['cant'], 3)
        self.assertEqual(por_op['Ana Gómez']['ingresos'], D('200'))
        self.assertEqual(por_op['Ana Gómez']['retiros'], D('150'))
        self.assertContains(r, 'Usuario / operador')
        csv = self.client.get(reverse('cobranzas:exportar_movimientos_csv'), {'operador': self.ana.pk}).content.decode()
        self.assertIn('Usuario / operador', csv.splitlines()[0])
        self.assertEqual(csv.count('Ana Gómez'), 4)


class ContadorBilletesTests(TestCase):
    def test_sin_billete_de_5000_y_paneles_redimensionables(self):
        from django.contrib.staticfiles import finders
        js = Path(finders.find('cobranzas/js/contador_billetes.js')).read_text(encoding='utf-8')
        self.assertNotIn('valor:  5000', js)
        self.assertIn("valor: 20000", js)
        self.assertIn('kairosPanelRedimensionable', js)
        self.assertIn('kairosPanelRedimensionable', Path(finders.find('cobranzas/js/vuelto.js')).read_text(encoding='utf-8'))


class ACuentaDelOperadorTests(TestCase):
    """Boleta personal de un operario pagada por PagoFácil / RapiPago / Western
    Union sin poner la plata: se declara a la entidad, no suma al cajón y queda
    para descontarle del sueldo. También los retiros "se descuenta del sueldo"."""

    def setUp(self):
        from .models import RetiroCaja
        self.RetiroCaja = RetiroCaja
        self.admin = Usuario.objects.create_superuser('cta_admin', 'cta@test.local', 'x')
        self.cinthia = Usuario.objects.create_user('cinthia', 'c@test.local', 'x', first_name='Cinthia')
        self.client.force_login(self.admin)
        self.turno = Turno.objects.create(monto_inicial=D('1000'), cajero=self.admin)
        self.srv = Servicio.objects.create(codigo='SG1', descripcion='Seguro', monto=D('0'), familia='SG')

    def _cobro(self, canal='pagofacil', operador='x', monto='12239'):
        pago = {'metodo': 'cuenta_operador', 'monto': monto}
        if operador == 'x':
            pago['operador'] = self.cinthia.pk
        elif operador is not None:
            pago['operador'] = operador
        return _post(self.client, 'cobranzas:cobro_confirmar', {
            'items': [{'servicio_id': self.srv.pk, 'monto_servicio': monto, 'monto_adicional': 0, 'canal': canal}],
            'pagos': [pago]})

    def test_boleta_personal_se_declara_no_suma_al_cajon_y_se_descuenta(self):
        from .views_recaudaciones import _sistema_por_canal
        esperado_antes = self.turno.efectivo_esperado()
        r = self._cobro()
        self.assertEqual(r.status_code, 200, r.content)
        pago = PagoCobro.objects.get()
        self.assertEqual((pago.metodo, pago.operador), ('cuenta_operador', self.cinthia))
        # No entra plata al cajón, pero cuenta como cobrado y se declara a PagoFácil.
        self.assertEqual(self.turno.efectivo_esperado(), esperado_antes)
        self.assertEqual(self.turno.total_cuenta_operador(), D('12239'))
        self.assertEqual(self.turno.total_general(), D('12239'))
        hoy = timezone.localdate()
        self.assertEqual(_sistema_por_canal('pagofacil', hoy)['valor_facial'], D('12239'))
        # RapiPago y Western Union también.
        self.assertEqual(self._cobro(canal='rapipago', monto='500').status_code, 200)
        self.assertEqual(self._cobro(canal='western_union', monto='300').status_code, 200)
        self.assertEqual(_sistema_por_canal('rapipago', hoy)['boletas_todos'], D('500'))
        # Resumen de descuentos del mes.
        r = self.client.get(reverse('cobranzas:historial_movimientos'),
                            {'operador': self.cinthia.pk, 'mes': f'{hoy:%Y-%m}'})
        d = r.context['descuentos_por_operador']
        self.assertEqual(len(d), 1)
        self.assertEqual((d[0]['nombre'], d[0]['boletas'], d[0]['total']), ('Cinthia', D('13039'), D('13039')))
        self.assertContains(r, 'Boleta personal')

    def test_sin_operador_o_inactivo_no_se_guarda(self):
        self.assertEqual(self._cobro(operador=None).status_code, 400)
        self.assertIn('operador', self._cobro(operador=None).json()['error'])
        self.assertEqual(self._cobro(operador=999999).status_code, 400)
        self.cinthia.is_active = False
        self.cinthia.save()
        self.assertEqual(self._cobro().status_code, 400)
        self.assertFalse(Cobro.objects.exists())

    def test_editar_el_cobro_mantiene_el_operador(self):
        cobro_id = self._cobro().json()['cobro_id']
        r = _post(self.client, 'cobranzas:cobro_editar', {
            'items': [{'servicio_id': self.srv.pk, 'monto_servicio': '12300', 'monto_adicional': 0, 'canal': 'pagofacil'}],
            'pagos': [{'metodo': 'cuenta_operador', 'monto': '12300'}]}, kwargs={'cobro_id': cobro_id})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(PagoCobro.objects.get().operador, self.cinthia)

    def test_retiro_a_descontar_del_sueldo(self):
        url = reverse('cobranzas:caja_retiro')
        enviar = lambda **d: self.client.post(url, json.dumps(d), content_type='application/json')
        r = enviar(tipo='retiro', motivo='Adelanto', monto='5000', operador=self.cinthia.pk, descontar_sueldo=True)
        self.assertTrue(r.json()['descontar_sueldo'])
        # Un ingreso nunca es descuento de sueldo.
        r = enviar(tipo='ingreso', motivo='Cambio', monto='100', descontar_sueldo=True)
        self.assertFalse(r.json()['descontar_sueldo'])
        enviar(tipo='retiro', motivo='Gasto', monto='700')
        self.assertEqual(self.turno.efectivo_esperado(), D('1000') - D('5000') + D('100') - D('700'))
        r = self.client.get(reverse('cobranzas:historial_movimientos'))
        d = {x['nombre']: x for x in r.context['descuentos_por_operador']}
        self.assertEqual(list(d), ['Cinthia'])
        self.assertEqual(d['Cinthia']['adelantos'], D('5000'))
        self.assertEqual(r.context['descuentos_total'], D('5000'))
        csv = self.client.get(reverse('cobranzas:exportar_movimientos_csv')).content.decode()
        self.assertIn('Se descuenta del sueldo', csv.splitlines()[0])

    def test_turnos_y_cierres_incluyen_el_medio_nuevo(self):
        self._cobro(monto='1000')
        self.turno.estado = Turno.ESTADO_CERRADO
        self.turno.save()
        r = self.client.get(reverse('cobranzas:historial_turnos'), {'metodos': 'cuenta_operador'})
        t = r.context['turnos'][0]
        self.assertEqual((t.total_cta, t.total_gral), (D('1000'), D('1000')))
        self.assertEqual(self.client.get(reverse('cobranzas:historial_cierres'), {'metodos': 'cuenta_operador'}).status_code, 200)
        self.assertContains(self.client.get(reverse('cobranzas:gestion_cobros')), 'cobroOperadores')


class CobroAtrasadoTests(TestCase):
    """Boleta de un día anterior que no se cargó: se registra en SU turno ya
    cerrado, con su fecha y hora, sin reabrir nada ni tocar el turno de hoy."""

    def setUp(self):
        from datetime import datetime, timedelta
        self.admin = Usuario.objects.create_superuser('atr_admin', 'atr@test.local', 'x')
        self.client.force_login(self.admin)
        tz = timezone.get_current_timezone()
        self.apertura = timezone.make_aware(datetime(2026, 12, 29, 8, 5), tz)
        self.cierre = timezone.make_aware(datetime(2026, 12, 29, 20, 45), tz)
        self.viejo = Turno.objects.create(monto_inicial=D('1000'), cajero=self.admin)
        Turno.objects.filter(pk=self.viejo.pk).update(
            estado=Turno.ESTADO_CERRADO, fecha_apertura=self.apertura, fecha_cierre=self.cierre,
            efectivo_declarado=D('1000'), total_efectivo_sistema=D('0'), diferencia=D('0'),
            tipo_diferencia='sin_diferencia')
        self.viejo.refresh_from_db()
        self.hoy = Turno.objects.create(monto_inicial=D('500'), cajero=self.admin)   # turno abierto de hoy
        self.srv = Servicio.objects.create(codigo='SU1', descripcion='SUBE', monto=D('0'), familia='SU')
        self.timedelta = timedelta

    def _cargar(self, fecha='2026-12-29T17:22', turno=None, metodo='efectivo', monto='10000', **extra):
        return _post(self.client, 'cobranzas:cobro_confirmar', {
            'items': [{'servicio_id': self.srv.pk, 'monto_servicio': monto, 'monto_adicional': 0, 'canal': 'pagofacil'}],
            'pagos': [{'metodo': metodo, 'monto': monto}],
            'turno_atrasado': turno or self.viejo.pk, 'fecha_atrasado': fecha, **extra})

    def test_queda_en_el_turno_cerrado_con_su_fecha_y_recalcula_la_diferencia(self):
        from .views_recaudaciones import _sistema_por_canal
        esperado_hoy = self.hoy.efectivo_esperado()
        r = self._cargar()
        self.assertEqual(r.status_code, 200, r.content)
        cobro = Cobro.objects.get(pk=r.json()['cobro_id'])
        self.assertEqual(cobro.turno, self.viejo)
        self.assertEqual(timezone.localtime(cobro.fecha_cierre).strftime('%d/%m %H:%M'), '29/12 17:22')
        self.assertIn('Cargado tarde', cobro.observaciones)
        # Cuenta para la recaudación del 29/12 ...
        from datetime import date
        self.assertEqual(_sistema_por_canal('pagofacil', date(2026, 12, 29))['valor_facial'], D('10000'))
        # ... el efectivo va a la caja de ESE turno (que ahora muestra la diferencia)
        self.viejo.refresh_from_db()
        self.assertEqual(self.viejo.diferencia, D('-10000'))
        self.assertEqual(self.viejo.tipo_diferencia, 'faltante')
        self.assertEqual(r.json()['atrasado']['turno'], self.viejo.numero)
        # ... y el turno de hoy no cambia.
        self.assertEqual(self.hoy.efectivo_esperado(), esperado_hoy)
        self.assertFalse(Cobro.objects.filter(turno=self.hoy).exists())

    def test_a_cuenta_del_operador_no_cambia_la_caja_del_turno_viejo(self):
        cinthia = Usuario.objects.create_user('cinthia_atr', 'ca@test.local', 'x')
        r = _post(self.client, 'cobranzas:cobro_confirmar', {
            'items': [{'servicio_id': self.srv.pk, 'monto_servicio': '13890.30', 'monto_adicional': 0, 'canal': 'pagofacil'}],
            'pagos': [{'metodo': 'cuenta_operador', 'monto': '13890.30', 'operador': cinthia.pk}],
            'turno_atrasado': self.viejo.pk, 'fecha_atrasado': '2026-12-29T19:00'})
        self.assertEqual(r.status_code, 200, r.content)
        self.viejo.refresh_from_db()
        self.assertEqual(self.viejo.diferencia, D('0'))

    def test_controles(self):
        # Fuera del horario del turno
        self.assertEqual(self._cargar(fecha='2026-12-29T21:30').status_code, 400)
        self.assertEqual(self._cargar(fecha='').status_code, 400)
        # El turno abierto no es "atrasado"
        self.assertEqual(self._cargar(turno=self.hoy.pk).status_code, 400)
        # Turno consolidado en un cierre diario
        from datetime import date
        cierre = CierreDiario.objects.create(fecha_desde=date(2026, 12, 29), fecha_hasta=date(2026, 12, 29),
                                             realizado_por=self.admin)
        Turno.objects.filter(pk=self.viejo.pk).update(cierre_diario=cierre)
        self.assertEqual(self._cargar().status_code, 400)
        Turno.objects.filter(pk=self.viejo.pk).update(cierre_diario=None)
        # Solo administradores
        cajero = Usuario.objects.create_user('cajero_atr', 'cj@test.local', 'x')
        self.client.force_login(cajero)
        self.assertIn(self._cargar().status_code, (403,))
        self.assertFalse(Cobro.objects.exists())

    def test_la_pantalla_ofrece_los_turnos_cerrados(self):
        r = self.client.get(reverse('cobranzas:gestion_cobros'))
        self.assertEqual([t['numero'] for t in r.context['turnos_atrasados']], [self.viejo.numero])
        self.assertContains(r, 'id="atrasadoTurno"')


class QuitarBoletasTests(TestCase):
    def test_nuevo_cobro_tiene_quitar_y_cancelar_todas(self):
        self.client.force_login(Usuario.objects.create_superuser('qb_admin', 'qb@test.local', 'x'))
        r = self.client.get(reverse('cobranzas:gestion_cobros'))
        self.assertContains(r, 'id="btnCancelarTodo"')
        self.assertContains(r, 'id="btnCancelarTodoSi"')
        from django.contrib.staticfiles import finders
        js = Path(finders.find('cobranzas/js/gestion_cobros.js')).read_text(encoding='utf-8')
        self.assertIn('function quitarBoleta', js)
        self.assertIn('Deshacer', js)


class GastosNegocioTests(TestCase):
    """Gastos para que funcione el negocio (rollos, resmas, impuestos): se
    cargan, modifican y eliminan, y en el balance del mes se restan de la
    ganancia por adicionales. Pagados con la caja, la caja del turno los descuenta."""

    def setUp(self):
        from .models import GastoNegocio, RetiroCaja
        self.GastoNegocio, self.RetiroCaja = GastoNegocio, RetiroCaja
        self.admin = Usuario.objects.create_superuser('gn_admin', 'gn@test.local', 'x')
        self.client.force_login(self.admin)
        self.hoy = timezone.localdate()
        self.mes = self.hoy.strftime('%Y-%m')

    def _guardar(self, **datos):
        base = {'fecha': str(self.hoy), 'categoria': 'insumos', 'descripcion': '10 rollos térmicos',
                'monto': '15000', 'medio_pago': 'efectivo'}
        base.update(datos)
        return _post(self.client, 'cobranzas:gastos_negocio_guardar', base)

    def _cobro_con_adicional(self, adicional):
        srv = Servicio.objects.get_or_create(codigo='GN1', defaults={
            'descripcion': 'Luz', 'monto': D('0'), 'familia': 'LU'})[0]
        r = _post(self.client, 'cobranzas:cobro_confirmar', {
            'items': [{'servicio_id': srv.pk, 'monto_servicio': '10000', 'monto_adicional': adicional,
                       'canal': 'pagofacil'}],
            'pagos': [{'metodo': 'efectivo', 'monto': str(D('10000') + D(adicional))}]})
        self.assertEqual(r.status_code, 200, r.content)

    def test_balance_del_mes_resta_los_gastos_de_los_adicionales(self):
        from .views_gastos import balance_mes
        Turno.objects.create(monto_inicial=D('0'), cajero=self.admin)
        self._cobro_con_adicional('500')
        self._cobro_con_adicional('700')
        self.assertEqual(self._guardar(monto='300').status_code, 200)
        self.assertEqual(self._guardar(categoria='impuestos', descripcion='Tasa municipal', monto='200',
                                       medio_pago='transferencia').status_code, 200)
        b = balance_mes(self.hoy.year, self.hoy.month)
        self.assertEqual(b['ganancia'], D('1200'))
        self.assertEqual(b['gastos'], D('500'))
        self.assertEqual(b['neto'], D('700'))
        self.assertEqual([c['clave'] for c in b['por_categoria']], ['insumos', 'impuestos'])
        # Un mes sin movimientos
        b = balance_mes(2001, 1)
        self.assertEqual((b['ganancia'], b['gastos'], b['neto']), (D('0'), D('0'), D('0')))
        # La página muestra el balance y la lista
        r = self.client.get(reverse('cobranzas:gastos_negocio'), {'mes': self.mes})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'Tasa municipal')
        self.assertEqual(r.context['balance']['neto'], D('700'))
        r = self.client.get(reverse('cobranzas:gastos_negocio'), {'mes': self.mes, 'categoria': 'impuestos'})
        self.assertEqual([g.descripcion for g in r.context['gastos']], ['Tasa municipal'])
        # Ganancias también los descuenta del saldo disponible
        from .views_ganancias import _totales
        t = _totales()
        self.assertEqual(t['gastos_negocio'], D('500'))
        self.assertEqual(t['saldo'], t['ganado'] - t['gastado'] - D('500'))

    def test_pagado_con_la_caja_descuenta_del_turno_y_se_corrige_solo_desde_gastos(self):
        turno = Turno.objects.create(monto_inicial=D('20000'), cajero=self.admin)
        r = self._guardar(medio_pago='caja', monto='3000', fecha='2001-01-01')
        self.assertEqual(r.status_code, 200, r.content)
        gasto = self.GastoNegocio.objects.get(pk=r.json()['id'])
        self.assertEqual(gasto.fecha, self.hoy)          # sale del cajón de hoy
        self.assertEqual(gasto.retiro.turno, turno)
        self.assertEqual(turno.efectivo_esperado(), D('17000'))
        # Desde Caja no se puede editar ni anular ese retiro
        url = reverse('cobranzas:caja_retiro')
        r = self.client.put(url, json.dumps({'id': gasto.retiro_id, 'tipo': 'retiro', 'motivo': 'x', 'monto': '1'}),
                            content_type='application/json')
        self.assertEqual(r.status_code, 400)
        r = self.client.delete(url, json.dumps({'id': gasto.retiro_id}), content_type='application/json')
        self.assertEqual(r.status_code, 400)
        self.assertEqual(turno.efectivo_esperado(), D('17000'))
        # Se corrige el monto desde Gastos: el retiro acompaña
        self.assertEqual(self._guardar(id=gasto.pk, medio_pago='caja', monto='2500').status_code, 200)
        self.assertEqual(turno.efectivo_esperado(), D('17500'))
        # Si en realidad se pagó por transferencia, el retiro se anula
        self.assertEqual(self._guardar(id=gasto.pk, medio_pago='transferencia', monto='2500').status_code, 200)
        self.assertEqual(turno.efectivo_esperado(), D('20000'))
        gasto.refresh_from_db()
        self.assertIsNone(gasto.retiro)
        # Vuelve a la caja y se elimina: también se anula su retiro
        self.assertEqual(self._guardar(id=gasto.pk, medio_pago='caja', monto='1000').status_code, 200)
        self.assertEqual(turno.efectivo_esperado(), D('19000'))
        r = _post(self.client, 'cobranzas:gastos_negocio_eliminar', {'id': gasto.pk})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(self.GastoNegocio.objects.exists())
        self.assertEqual(turno.efectivo_esperado(), D('20000'))

    def test_controles(self):
        # Con la caja pero sin turno abierto
        self.assertEqual(self._guardar(medio_pago='caja').status_code, 400)
        self.assertEqual(self._guardar(descripcion='').status_code, 400)
        self.assertEqual(self._guardar(categoria='nada').status_code, 400)
        self.assertEqual(self._guardar(monto='0').status_code, 400)
        from datetime import timedelta
        self.assertEqual(self._guardar(fecha=str(self.hoy + timedelta(days=1))).status_code, 400)
        self.assertFalse(self.GastoNegocio.objects.exists())
        # Solo administradores eliminan
        gid = self._guardar().json()['id']
        cajero = Usuario.objects.create_user('gn_cajero', 'gc@test.local', 'x')
        self.client.force_login(cajero)
        self.assertEqual(_post(self.client, 'cobranzas:gastos_negocio_eliminar', {'id': gid}).status_code, 403)
        self.assertTrue(self.GastoNegocio.objects.filter(pk=gid).exists())

    def test_turno_consolidado_no_deja_cambiar_el_monto(self):
        from datetime import date
        turno = Turno.objects.create(monto_inicial=D('5000'), cajero=self.admin)
        gid = self._guardar(medio_pago='caja', monto='1000').json()['id']
        cierre = CierreDiario.objects.create(fecha_desde=self.hoy, fecha_hasta=self.hoy, realizado_por=self.admin)
        Turno.objects.filter(pk=turno.pk).update(estado=Turno.ESTADO_CERRADO, cierre_diario=cierre)
        self.assertEqual(self._guardar(id=gid, medio_pago='caja', monto='900').status_code, 400)
        self.assertEqual(_post(self.client, 'cobranzas:gastos_negocio_eliminar', {'id': gid}).status_code, 400)
        # La descripción sí se puede corregir
        self.assertEqual(self._guardar(id=gid, medio_pago='caja', monto='1000', descripcion='Resma A4').status_code, 200)


class RetiroParaDepositoTests(TestCase):
    """Retiro anticipado de la caja del día para completar un depósito de
    PagoFácil o RapiPago: el cierre del turno lo descuenta y queda separado."""

    def setUp(self):
        from .models import RetiroCaja
        self.RetiroCaja = RetiroCaja
        self.admin = Usuario.objects.create_superuser('rd_admin', 'rd@test.local', 'x')
        self.client.force_login(self.admin)
        self.turno = Turno.objects.create(monto_inicial=D('50000'), cajero=self.admin)

    def _post(self, **datos):
        return _post(self.client, 'cobranzas:caja_retiro', datos)

    def test_retiro_para_deposito_descuenta_de_la_caja_y_se_separa_por_entidad(self):
        r = self._post(tipo='retiro', motivo='', monto='30000', destino='deposito_pagofacil', descontar_sueldo=True)
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertEqual(d['motivo'], 'Retiro para depósito PagoFácil')
        self.assertFalse(d['descontar_sueldo'])
        self.assertEqual(d['total_retiros_dep_pf'], 30000)
        self.assertEqual(d['total_retiros_dep_rp'], 0)
        self.assertEqual(d['efectivo_esperado'], 20000)
        r = self._post(tipo='retiro', motivo='Completar RP', monto='5000', destino='deposito_rapipago')
        self.assertEqual(r.json()['total_retiros_dep_rp'], 5000)
        self.assertEqual(self.turno.efectivo_esperado(), D('15000'))
        # El resumen del turno lo trae para la pantalla de Caja
        from .views_caja import _resumen_turno
        res = _resumen_turno(self.turno)
        self.assertEqual((res['total_retiros_dep_pf'], res['total_retiros_dep_rp']), (30000, 5000))
        self.assertEqual({m['destino'] for m in res['retiros']}, {'deposito_pagofacil', 'deposito_rapipago'})
        # Editar: pasa a ser un retiro común
        rid = d['retiro_id']
        r = self.client.put(reverse('cobranzas:caja_retiro'), json.dumps(
            {'id': rid, 'tipo': 'retiro', 'motivo': 'Adelanto', 'monto': '30000', 'destino': ''}),
            content_type='application/json')
        self.assertEqual(r.json()['total_retiros_dep_pf'], 0)

    def test_controles(self):
        self.assertEqual(self._post(tipo='retiro', motivo='x', monto='10', destino='otra').status_code, 400)
        # Un retiro común sigue necesitando motivo
        self.assertEqual(self._post(tipo='retiro', motivo='', monto='10').status_code, 400)
        # Un ingreso nunca es "para depósito"
        r = self._post(tipo='ingreso', motivo='Cambio', monto='10', destino='deposito_pagofacil')
        self.assertEqual(r.json()['destino'], '')

    def test_depositos_muestra_lo_sacado_de_la_caja_hasta_el_proximo_deposito(self):
        from .models import DepositoBancario
        self._post(tipo='retiro', monto='12000', destino='deposito_pagofacil')
        self._post(tipo='retiro', monto='4000', destino='deposito_rapipago')
        r = self.client.get(reverse('cobranzas:depositos'), {'entidad': 'pagofacil'})
        self.assertEqual(r.context['retiros_dep_total'], D('12000'))
        self.assertContains(r, 'Sacado de la caja del día para este depósito')
        DepositoBancario.objects.create(entidad='pagofacil', fecha=timezone.localdate(), monto=D('12000'),
                                        realizado_por=self.admin)
        r = self.client.get(reverse('cobranzas:depositos'), {'entidad': 'pagofacil'})
        self.assertEqual(r.context['retiros_dep'], [])
        r = self.client.get(reverse('cobranzas:depositos'), {'entidad': 'rapipago'})
        self.assertEqual(r.context['retiros_dep_total'], D('4000'))
