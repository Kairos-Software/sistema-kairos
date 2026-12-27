"""
Suspende a los abonados con deuda vencida (vencimiento + días de gracia) y
reactiva a los suspendidos por mora que ya regularizaron. Pensado para
correr una vez por día (tarea programada / cron):

    python manage.py procesar_mora_internet
    python manage.py procesar_mora_internet --generar-abonos   # además factura el mes en curso
"""
from django.core.management.base import BaseCommand
from django.utils import timezone

from areas.internet import servicios


class Command(BaseCommand):
    help = 'Suspensión / reactivación automática por mora del área Internet.'

    def add_arguments(self, parser):
        parser.add_argument('--generar-abonos', action='store_true',
                            help='Antes de procesar la mora, genera los abonos del mes en curso.')

    def handle(self, *args, **opts):
        if opts['generar_abonos']:
            creados, omitidos = servicios.generar_abonos(timezone.localdate())
            self.stdout.write(f'Abonos generados: {creados} (omitidos: {omitidos}).')
        suspendidos, reactivados = servicios.procesar_mora()
        self.stdout.write(self.style.SUCCESS(f'Suspendidos: {suspendidos}. Reactivados: {reactivados}.'))
