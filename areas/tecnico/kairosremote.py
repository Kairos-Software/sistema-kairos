"""
kairosremote.py
Vínculo con KairosRemote (kairosremote.grupokairosarg.com).

KairosRemote es otro sistema, con su propia base, en la misma VPS. Cada
equipo que tiene instalada la app tiene un ID de conexión (9 números). Si el
ID de KairosRemote que se carga en un equipo de Servicio técnico coincide con
el de un equipo de KairosRemote, los dos se vinculan: se traen sus datos
(nombre, sistema, procesador, memoria, discos, si está en línea, el cliente de
KairosRemote) y se completan los datos del equipo que estén vacíos.

Solo lectura: se usa la conexión 'kairosremote' de settings.DATABASES, con un
usuario de PostgreSQL que solo puede leer estas columnas (nunca contraseñas,
tokens ni datos cifrados). Si la conexión no está configurada o no responde,
todo sigue funcionando con la última foto guardada en el equipo.
"""
import json
import logging
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import DatabaseError, connections
from django.utils import timezone
from django.utils.dateparse import parse_datetime

log = logging.getLogger(__name__)

ALIAS = 'kairosremote'
EN_LINEA_SEGUNDOS = 120          # la app manda señal cada 30 s
CACHE_SEGUNDOS = 30

SQL_EQUIPO = """
    SELECT e.codigo, e.alias, e.nombre_equipo, e.tipo, e.marca, e.fabricante, e.modelo, e.modelo_manual,
           e.serie, e.parte, e.sistema, e.version_sistema, e.arquitectura, e.version_kairos,
           e.procesador, e.memoria, e.discos, e.ultima_senal, e.en_linea_desde, e.relay_conectado,
           host(e.ultima_ip), e.bateria, e.cargando, e.baja, e.alta,
           c.numero, c.apellido, c.nombre, c.familia, c.celular, c.provincia
      FROM dispositivos_equipo e
      LEFT JOIN dispositivos_cliente c ON c.id = e.cliente_id
     WHERE e.codigo = %s
"""
COLUMNAS = ['codigo', 'alias', 'nombre_equipo', 'tipo', 'marca', 'fabricante', 'modelo', 'modelo_manual',
            'serie', 'parte', 'sistema', 'version_sistema', 'arquitectura', 'version_kairos',
            'procesador', 'memoria', 'discos', 'ultima_senal', 'en_linea_desde', 'relay_conectado',
            'ultima_ip', 'bateria', 'cargando', 'baja', 'alta',
            'cliente_numero', 'cliente_apellido', 'cliente_nombre', 'cliente_familia', 'cliente_celular',
            'cliente_provincia']
SISTEMAS = {'windows': 'Windows', 'android': 'Android'}
TIPOS = {'pc': 'pc', 'notebook': 'notebook', 'all_in_one': 'all_in_one', 'servidor': 'pc',
         'celular': 'celular', 'tablet': 'tablet'}


class NoDisponible(Exception):
    """KairosRemote no está configurado o no respondió."""


def configurado():
    return ALIAS in settings.DATABASES


def codigo_de(valor):
    """'482 915 337' → 482915337 (None si no es un ID de KairosRemote)."""
    digitos = ''.join(c for c in str(valor or '') if c.isdigit())
    return int(digitos) if 6 <= len(digitos) <= 10 else None


def _consultar(codigo):
    if not configurado():
        raise NoDisponible('La conexión con KairosRemote no está configurada.')
    try:
        with connections[ALIAS].cursor() as cur:
            cur.execute(SQL_EQUIPO, [codigo])
            fila = cur.fetchone()
    except DatabaseError as e:
        log.warning('KairosRemote no respondió: %s', e)
        connections[ALIAS].close()
        raise NoDisponible('KairosRemote no respondió.')
    return dict(zip(COLUMNAS, fila)) if fila else None


def _foto(fila):
    """Datos de KairosRemote listos para guardar en JSON y mostrar."""
    def iso(v):
        return v.isoformat() if v else None
    discos = []
    crudo = fila.get('discos') or []
    if isinstance(crudo, (str, bytes)):          # jsonb por consulta directa llega como texto
        try:
            crudo = json.loads(crudo)
        except ValueError:
            crudo = []
    for d in (crudo if isinstance(crudo, list) else [])[:8]:
        if isinstance(d, dict):
            discos.append({'modelo': str(d.get('modelo') or '')[:120], 'capacidad': str(d.get('capacidad') or '')[:40],
                           'bus': str(d.get('bus') or '')[:20]})
    cliente = None
    if fila.get('cliente_numero') is not None:
        cliente = {'numero': fila['cliente_numero'], 'apellido': fila['cliente_apellido'] or '',
                   'nombre': fila['cliente_nombre'] or '', 'familia': fila['cliente_familia'] or '',
                   'celular': fila['cliente_celular'] or '', 'provincia': fila['cliente_provincia'] or ''}
    sistema = SISTEMAS.get(fila.get('sistema') or '', fila.get('sistema') or '')
    version = fila.get('version_sistema') or ''
    if version.lower().startswith(sistema.lower()):   # "Windows 10 (…)" ya trae el nombre
        sistema = ''
    return {
        'codigo': fila['codigo'],
        'nombre_equipo': fila.get('nombre_equipo') or '',
        'alias': fila.get('alias') or '',
        'tipo': fila.get('tipo') or '',
        'marca': fila.get('marca') or fila.get('fabricante') or '',
        'modelo': fila.get('modelo_manual') or fila.get('modelo') or '',
        'serie': fila.get('serie') or '',
        'parte': fila.get('parte') or '',
        'sistema': f'{sistema} {version}'.strip(),
        'arquitectura': fila.get('arquitectura') or '',
        'version_kairos': fila.get('version_kairos') or '',
        'procesador': fila.get('procesador') or '',
        'memoria': fila.get('memoria') or '',
        'discos': discos,
        'ultima_senal': iso(fila.get('ultima_senal')),
        'ultima_ip': fila.get('ultima_ip') or '',
        'bateria': fila.get('bateria'),
        'cargando': fila.get('cargando'),
        'dado_de_baja': bool(fila.get('baja')),
        'alta': iso(fila.get('alta')),
        'cliente': cliente,
    }


def buscar(codigo, usar_cache=True):
    """Foto del equipo de KairosRemote con ese ID, o None si no existe."""
    clave = f'kairosremote:equipo:{codigo}'
    if usar_cache:
        en_cache = cache.get(clave)
        if en_cache is not None:
            return en_cache or None
    fila = _consultar(codigo)
    foto = _foto(fila) if fila else None
    cache.set(clave, foto or {}, CACHE_SEGUNDOS)
    return foto


def en_linea(foto):
    if not foto or foto.get('dado_de_baja') or not foto.get('ultima_senal'):
        return False
    senal = parse_datetime(foto['ultima_senal'])
    return bool(senal and timezone.now() - senal <= timedelta(seconds=EN_LINEA_SEGUNDOS))


def _normal(texto):
    import unicodedata
    texto = unicodedata.normalize('NFKD', texto or '')
    return ''.join(c for c in texto if c.isalnum() and not unicodedata.combining(c)).lower()


def mismo_titular(equipo, foto):
    """¿El cliente de KairosRemote es el mismo titular? (por apellido/familia o celular)."""
    cli = (foto or {}).get('cliente')
    if not cli:
        return None
    cliente = equipo.cliente
    apellidos = {_normal(cli.get('apellido')), _normal(cli.get('familia'))} - {''}
    if _normal(cliente.apellido or cliente.razon_social) in apellidos:
        return True
    celular = ''.join(c for c in cli.get('celular', '') if c.isdigit())[-8:]
    if celular and any(''.join(c for c in t.numero if c.isdigit()).endswith(celular) for t in cliente.telefonos.all()):
        return True
    return False


def vincular(equipo, guardar=True, usar_cache=True):
    """
    Busca el ID de KairosRemote del equipo y, si existe, lo vincula: guarda la
    foto y completa los datos vacíos del equipo. Devuelve (estado, foto):
    'vinculado', 'no_encontrado', 'sin_id', 'no_configurado' o 'no_disponible'.
    """
    codigo = codigo_de(equipo.remoto_id)
    if codigo is None:
        return 'sin_id', None
    if not configurado():
        return 'no_configurado', equipo.kr
    try:
        foto = buscar(codigo, usar_cache=usar_cache)
    except NoDisponible:
        return 'no_disponible', equipo.kr
    if foto is None:
        if equipo.kr_vinculado_en and guardar:
            equipo.kr_vinculado_en = None
            equipo.kr_datos = None
            equipo.kr_sincronizado = None
            equipo.save(update_fields=['kr_vinculado_en', 'kr_datos', 'kr_sincronizado'])
        return 'no_encontrado', None

    cambios = ['kr_datos', 'kr_sincronizado', 'kr_vinculado_en']
    ahora = timezone.now()
    equipo.kr_datos = foto
    equipo.kr_sincronizado = ahora
    equipo.kr_vinculado_en = equipo.kr_vinculado_en or ahora
    # Completa solo lo que está vacío: nunca pisa lo que cargó el técnico.
    completar = {
        'marca': foto['marca'][:60], 'modelo': foto['modelo'][:80], 'numero_serie': foto['serie'][:80],
        'numero_parte': foto['parte'][:80], 'sistema_operativo': foto['sistema'][:60],
    }
    for campo, valor in completar.items():
        if valor and not getattr(equipo, campo):
            setattr(equipo, campo, valor)
            cambios.append(campo)
    if not equipo.especificaciones:
        partes = [foto['procesador'], f'{foto["memoria"]} de RAM' if foto['memoria'] else '']
        partes += [f'{d["modelo"]} {d["capacidad"]}'.strip() for d in foto['discos']]
        texto = ' · '.join(p for p in partes if p)
        if texto:
            equipo.especificaciones = texto
            cambios.append('especificaciones')
    if guardar:
        equipo.save(update_fields=cambios + ['fecha_modificacion'])
    return 'vinculado', foto


MENSAJES = {
    'vinculado': 'Vinculado con KairosRemote: se trajeron los datos del equipo.',
    'no_encontrado': 'Ese ID no está registrado en KairosRemote.',
    'no_configurado': 'La conexión con KairosRemote no está configurada en este servidor.',
    'no_disponible': 'KairosRemote no respondió: se muestran los últimos datos guardados.',
    'sin_id': '',
}
