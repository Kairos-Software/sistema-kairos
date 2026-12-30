from django.db import migrations


def a_crki(apps, schema_editor):
    """Los abonados pasan a numerarse CRKI-000123 (antes INT-000123)."""
    Abonado = apps.get_model('internet', 'Abonado')
    for ab in Abonado.objects.filter(numero__startswith='INT-'):
        Abonado.objects.filter(pk=ab.pk).update(numero='CRKI-' + ab.numero[4:])


def a_int(apps, schema_editor):
    Abonado = apps.get_model('internet', 'Abonado')
    for ab in Abonado.objects.filter(numero__startswith='CRKI-'):
        Abonado.objects.filter(pk=ab.pk).update(numero='INT-' + ab.numero[5:])


class Migration(migrations.Migration):
    dependencies = [('internet', '0001_initial')]
    operations = [migrations.RunPython(a_crki, a_int)]
