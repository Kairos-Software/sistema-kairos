"""
Datos de ejemplo para ver Servicio técnico funcionando (solo para probar en
local). Todo lo que crea queda marcado:
    clientes con la etiqueta DEMO-TECNICO, artículos con código DEMO-…

    python manage.py demo_tecnico            # carga los datos
    python manage.py demo_tecnico --borrar   # borra todo lo que cargó
"""
from datetime import timedelta
from decimal import Decimal as D

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from core.models import Cliente
from areas.tecnico import servicios as sv
from areas.tecnico.models import (Articulo, Equipo, EventoOrden, FichaTecnica, ItemOrden, MovimientoCuenta,
                                  MovimientoStock, OrdenServicio, PlanMantenimiento)

ETIQUETA = 'DEMO-TECNICO'


class Command(BaseCommand):
    help = 'Carga (o borra con --borrar) datos de ejemplo de Servicio técnico.'

    def add_arguments(self, parser):
        parser.add_argument('--borrar', action='store_true')

    def handle(self, *args, **opts):
        if opts['borrar']:
            self.borrar()
        else:
            self.cargar()

    @transaction.atomic
    def borrar(self):
        clientes = Cliente.objects.filter(tags=ETIQUETA)
        ordenes = OrdenServicio.objects.filter(cliente__in=clientes)
        MovimientoStock.objects.filter(articulo__codigo__startswith='DEMO-').delete()
        MovimientoCuenta.objects.filter(cliente__in=clientes).delete()
        ItemOrden.objects.filter(orden__in=ordenes).delete()
        EventoOrden.objects.filter(orden__in=ordenes).delete()
        ordenes.delete()
        PlanMantenimiento.objects.filter(equipo__cliente__in=clientes).delete()
        Equipo.objects.filter(cliente__in=clientes).delete()
        FichaTecnica.objects.filter(cliente__in=clientes).delete()
        Articulo.objects.filter(codigo__startswith='DEMO-').delete()
        n = clientes.count()
        clientes.delete()
        self.stdout.write(self.style.SUCCESS(f'Datos de ejemplo borrados ({n} clientes).'))

    @transaction.atomic
    def cargar(self):
        if Cliente.objects.filter(tags=ETIQUETA).exists():
            self.stdout.write('Los datos de ejemplo ya están cargados (usá --borrar para quitarlos).')
            return
        hoy = timezone.localdate()

        def cliente(nombre, apellido, dni, personales, laborales=()):
            c = Cliente.objects.create(nombre=nombre, apellido=apellido, dni=dni, tags=ETIQUETA,
                                       calle='San Martín', numero='450', localidad='Luján')
            sv.guardar_contactos(c, personales, list(laborales))
            sv.ficha_de(c)
            return c

        lopez = cliente('Juan Carlos', 'López', '30111222',
                        [{'numero': '11 5555-1111', 'tiene_whatsapp': True},
                         {'numero': '11 5555-2222', 'descripcion': 'Esposa María', 'tiene_whatsapp': True},
                         {'numero': '11 5555-3333', 'descripcion': 'Hijo Tomás'}],
                        [{'numero': '011 4444-1000', 'tipo': 'fijo', 'descripcion': 'Oficina'},
                         {'numero': '11 6666-1000', 'descripcion': 'Comercio'}])
        lopez2 = cliente('Ana', 'López', '28999555', [{'numero': '11 7777-2000', 'tiene_whatsapp': True}])
        gomez = cliente('Carla', 'Gómez', '33444555', [{'numero': '11 8888-3000', 'tiene_whatsapp': True},
                                                      {'numero': '11 8888-3001', 'descripcion': 'Mamá'}],
                        [{'numero': '011 4777-0000', 'tipo': 'fijo', 'descripcion': 'Estudio contable'}])

        def articulo(codigo, nombre, tipo, categoria, costo, precio, stock, minimo, compatible=''):
            a = Articulo.objects.create(codigo=f'DEMO-{codigo}', nombre=nombre, tipo=tipo, categoria=categoria,
                                        costo=D(costo), precio_venta=D(precio), stock_minimo=D(minimo),
                                        compatible_con=compatible)
            if stock:
                sv.mover_stock(a, stock, 'compra', motivo='Stock inicial (demo)', costo=D(costo))
            return a

        pantalla = articulo('PANT-A10', 'Pantalla Samsung A10', 'repuesto', 'Pantalla', '15000', '32000', 3, 1, 'Galaxy A10 / A10s')
        bateria = articulo('BAT-IP11', 'Batería iPhone 11', 'repuesto', 'Batería', '18000', '38000', 1, 2, 'iPhone 11')
        pin = articulo('PIN-USBC', 'Pin de carga USB-C', 'repuesto', 'Conector', '1500', '6000', 12, 4)
        ssd = articulo('SSD-480', 'Disco SSD 480 GB', 'repuesto', 'Almacenamiento', '28000', '52000', 4, 2)
        articulo('TINTA-664', 'Tinta Epson 664 negra', 'insumo', 'Tinta', '2500', '5500', 18, 6, 'L210 / L355 / L3150')
        articulo('TONER-85A', 'Tóner HP 85A alternativo', 'insumo', 'Tóner', '9000', '19000', 2, 3, 'P1102 / M1132')
        articulo('PASTA-T', 'Pasta térmica', 'insumo', 'Limpieza', '1200', '3000', 9, 3)

        a10 = Equipo.objects.create(cliente=lopez, tipo='celular', marca='Samsung', modelo='Galaxy A10',
                                    imei='356938035643809', color='Negro', sistema_operativo='Android 11')
        nb = Equipo.objects.create(cliente=lopez, tipo='notebook', marca='Lenovo', modelo='IdeaPad 3',
                                   numero_serie='PF2X9K8L', sistema_operativo='Windows 11',
                                   especificaciones='Ryzen 5, 8 GB RAM, SSD 256 GB', numero_parte='82KU00JPAR',
                                   remoto_id='482 915 337', remoto_clave='Kairos#2026',
                                   anydesk_id='1 234 567 890', rustdesk_id='482915337')
        epson = Equipo.objects.create(cliente=lopez2, tipo='impresora', marca='Epson', modelo='L3150',
                                      numero_serie='X5DY012345', numero_parte='C11CG86301',
                                      tecnologia_impresion='continuo', cartuchos='664 · T664120',
                                      contador_paginas=18450)
        iphone = Equipo.objects.create(cliente=gomez, tipo='celular', marca='Apple', modelo='iPhone 11',
                                       imei='353988104523117', color='Blanco')
        pc = Equipo.objects.create(cliente=gomez, tipo='pc', marca='Armada', modelo='Ryzen 7 oficina',
                                   numero_serie='GK-PC-0042', sistema_operativo='Windows 10',
                                   remoto_id='731 004 265', remoto_clave='Estudio!99', teamviewer_id='1 452 778 309')
        hp = Equipo.objects.create(cliente=gomez, tipo='impresora', marca='HP', modelo='LaserJet P1102w',
                                   numero_parte='CE658A', tecnologia_impresion='laser', cartuchos='85A · CE285A',
                                   contador_paginas=40210)

        def orden(c, e, falla, dias=0, **kw):
            o = sv.crear_orden(c, e, falla_reportada=falla, **kw)
            OrdenServicio.objects.filter(pk=o.pk).update(fecha_ingreso=timezone.now() - timedelta(days=dias))
            o.refresh_from_db()
            return o

        # 1) Celular: presupuesto enviado, esperando aprobación
        o1 = orden(lopez, a10, 'La pantalla quedó negra después de una caída. Vibra y suena.', dias=2,
                   accesorios='Funda, Chip', estado_fisico='Pantalla astillada en la esquina superior',
                   clave_desbloqueo='1-5-9-8', fecha_prometida=hoy + timedelta(days=3), sena=D('5000'))
        sv.cambiar_estado(o1, 'diagnostico', nota='Se revisa el display')
        sv.agregar_item(o1, 'repuesto', articulo=pantalla)
        sv.agregar_item(o1, 'mano_obra', 'Cambio de pantalla', 1, '9000')
        OrdenServicio.objects.filter(pk=o1.pk).update(diagnostico='Display roto. La placa funciona bien.')
        sv.cambiar_estado(o1, 'presupuestado', nota='Se envió el presupuesto por WhatsApp')

        # 2) Notebook: en reparación, atrasada
        o2 = orden(lopez, nb, 'Muy lenta, tarda 10 minutos en arrancar.', dias=6, prioridad='urgente',
                   accesorios='Cargador', fecha_prometida=hoy - timedelta(days=1))
        sv.cambiar_estado(o2, 'diagnostico')
        sv.agregar_item(o2, 'repuesto', articulo=ssd)
        sv.agregar_item(o2, 'mano_obra', 'Clonado de disco y limpieza interna', 1, '15000')
        sv.agregar_item(o2, 'insumo', 'Pasta térmica', 1, '3000')
        OrdenServicio.objects.filter(pk=o2.pk).update(diagnostico='Disco mecánico con sectores dañados.')
        sv.cambiar_estado(o2, 'presupuestado')
        sv.cambiar_estado(o2, 'aprobado', medio_aprobacion='telefono')
        sv.cambiar_estado(o2, 'reparacion', nota='Clonando el disco')

        # 3) Impresora: lista para retirar
        o3 = orden(lopez2, epson, 'Imprime con rayas y no toma el papel.', dias=4, contador_ingreso=18450,
                   accesorios='Cable de alimentación')
        sv.cambiar_estado(o3, 'diagnostico')
        sv.agregar_item(o3, 'mano_obra', 'Limpieza de cabezal y rodillos', 1, '14000')
        OrdenServicio.objects.filter(pk=o3.pk).update(diagnostico='Cabezal tapado y rodillo gastado.',
                                                      trabajo_realizado='Limpieza profunda de cabezal y rodillo de arrastre.',
                                                      observaciones_cliente='Le recomendamos imprimir al menos una vez por semana.')
        sv.cambiar_estado(o3, 'reparacion')
        sv.cambiar_estado(o3, 'listo', nota='Lista para retirar')

        # 4) iPhone: esperando repuesto
        o4 = orden(gomez, iphone, 'La batería dura dos horas.', dias=3, fecha_prometida=hoy + timedelta(days=5))
        sv.cambiar_estado(o4, 'diagnostico')
        sv.agregar_item(o4, 'repuesto', articulo=bateria)
        sv.agregar_item(o4, 'mano_obra', 'Cambio de batería', 1, '8000')
        OrdenServicio.objects.filter(pk=o4.pk).update(diagnostico='Batería al 71 % de salud.')
        sv.cambiar_estado(o4, 'presupuestado')
        sv.cambiar_estado(o4, 'aprobado', medio_aprobacion='presencial')
        sv.cambiar_estado(o4, 'espera_repuesto', nota='La batería llega el viernes')

        # 5) Celular recién ingresado
        moto = Equipo.objects.create(cliente=lopez2, tipo='celular', marca='Motorola', modelo='Moto G20',
                                     imei='359876543210987', color='Azul')
        orden(lopez2, moto, 'No carga con ningún cable.', dias=0, tipo_servicio='diagnostico',
              accesorios='Cargador', fecha_prometida=hoy + timedelta(days=2))

        # 6) Impresora láser entregada con saldo pendiente
        o6 = orden(gomez, hp, 'Mancha la hoja.', dias=12, contador_ingreso=40210)
        sv.cambiar_estado(o6, 'diagnostico')
        sv.agregar_item(o6, 'mano_obra', 'Limpieza de fusor', 1, '12000')
        OrdenServicio.objects.filter(pk=o6.pk).update(diagnostico='Fusor sucio', trabajo_realizado='Limpieza de fusor y prueba.')
        sv.cambiar_estado(o6, 'reparacion')
        sv.cambiar_estado(o6, 'listo')
        sv.cambiar_estado(o6, 'entregado', entregado_a='Carla Gómez', pago=D('7000'), medio_pago='efectivo')

        # Ventas de insumos y pagos
        sv.registrar_cargo(gomez, '', articulo=Articulo.objects.get(codigo='DEMO-TONER-85A'), cantidad=1)
        sv.registrar_pago(lopez2, '3000', 'transferencia', concepto='Pago a cuenta')

        # Mantenimientos
        PlanMantenimiento.objects.create(equipo=pc, nombre='Mantenimiento remoto mensual', remoto=True,
                                         tareas='Actualizaciones, antivirus, limpieza de temporales, copia de seguridad',
                                         frecuencia_dias=30, proxima_fecha=hoy - timedelta(days=2), precio=D('12000'))
        PlanMantenimiento.objects.create(equipo=epson, nombre='Limpieza de cabezal', frecuencia_dias=90,
                                         proxima_fecha=hoy + timedelta(days=10), precio=D('9000'))
        PlanMantenimiento.objects.create(equipo=nb, nombre='Limpieza interna y pasta térmica', frecuencia_dias=180,
                                         proxima_fecha=hoy + timedelta(days=45), ultima_fecha=hoy - timedelta(days=135))
        familias = ', '.join(FichaTecnica.objects.filter(cliente__tags=ETIQUETA).values_list('familia', flat=True))
        self.stdout.write(self.style.SUCCESS(
            f'Datos de ejemplo cargados: familias {familias}; 7 equipos, 6 órdenes, 7 artículos '
            f'y 3 planes de mantenimiento.'))
