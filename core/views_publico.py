import time

from django.http import Http404
from django.shortcuts import render
from django.views import View
from django.views.generic import TemplateView

from . import consulta_publica as cp


# ══════════════════════════════════════════════════════════════════
#  CONTENIDO DE LAS ÁREAS PÚBLICAS
#  Cada área es una página propia (/areas/<slug>/) con su info.
# ══════════════════════════════════════════════════════════════════

AREAS = {
    'cobranzas': {
        'slug': 'cobranzas',
        'nombre': 'Cobranzas',
        'titular': 'Pagá todo en un solo lugar',
        'intro': 'Nuestro centro de pagos presencial: servicios, impuestos, '
                 'recargas y transferencias, con comprobante en el momento y '
                 'atención cara a cara.',
        'destacado': 'Ya sos cliente y querés ver tus servicios contratados. '
                     'Podés consultarlos con tu DNI o tu número de cliente.',
        'features': [
            ('Pago Fácil y Rapipago',
             'Cobramos las boletas de las dos redes: luz, agua, gas, teléfono, '
             'tarjetas, AFIP, rentas y municipales.'),
            ('Western Union',
             'Envío y recepción de giros de dinero, con la mejor cotización del día.'),
            ('Recargas y SUBE',
             'Carga de crédito para celulares, transporte y tarjetas prepagas.'),
            ('Extracciones de efectivo',
             'Retirá plata de tu cuenta sin ir al banco ni al cajero.'),
            ('Comprobante al instante',
             'Te llevás el ticket de cada operación en el momento, sin esperas.'),
            ('Atención personal',
             'Alguien que te explica y te ayuda, no una máquina.'),
        ],
        'cta_titulo': '¿Ya sos cliente de Cobranzas?',
        'cta_texto': 'Consultá los servicios que tenés contratados y su estado.',
        'cta_label': 'Consultá tu cuenta',
        'cta_es_consulta': True,
    },
    'software': {
        'slug': 'software',
        'nombre': 'Software',
        'titular': 'Software que se adapta a tu negocio',
        'intro': 'Desarrollamos sistemas a medida, aplicaciones web y móviles, '
                 'y plataformas de gestión pensadas para cómo trabajás vos.',
        'destacado': 'Trabajamos de punta a punta: relevamiento, desarrollo, '
                     'puesta en marcha y mantenimiento continuo.',
        'features': [
            ('Sistemas ERP y CRM',
             'Gestión de ventas, stock, compras, clientes y facturación en un solo lugar.'),
            ('Aplicaciones web',
             'Paneles, portales y herramientas internas accesibles desde cualquier navegador.'),
            ('Apps para iOS y Android',
             'Aplicaciones móviles nativas y multiplataforma para tus clientes o tu equipo.'),
            ('Integración de APIs',
             'Conectamos tu operación con medios de pago, AFIP, logística y otros servicios.'),
            ('Arquitectura y consultoría',
             'Te ayudamos a decidir qué construir, con qué tecnología y en qué orden.'),
            ('Mantenimiento y soporte',
             'Acompañamos el sistema después del lanzamiento: mejoras, ajustes y respaldo.'),
        ],
        'plataformas': [
            ('Kai-Cart', 'Tienda online lista para vender, con catálogo, carrito y medios de pago.'),
            ('Kaircam', 'Monitoreo y gestión de cámaras de seguridad desde el celular.'),
        ],
        'cta_titulo': '¿Tenés un proyecto en mente?',
        'cta_texto': 'Contanos qué necesitás y armamos una propuesta sin cargo.',
        'cta_label': 'Escribinos',
        'cta_es_consulta': False,
    },
    'internet': {
        'slug': 'internet',
        'nombre': 'Internet',
        'titular': 'Conexión estable, soporte local',
        'intro': 'Conectividad de alta velocidad y redes WiFi robustas para tu '
                 'casa o tu empresa, instaladas y sostenidas por gente de acá.',
        'destacado': 'Nada de call centers eternos: si algo falla, hablás con '
                     'alguien que conoce tu instalación.',
        'features': [
            ('Fibra óptica',
             'Velocidad simétrica y baja latencia para trabajar, estudiar o transmitir.'),
            ('WiFi mesh',
             'Cobertura pareja en toda la casa o la oficina, sin zonas muertas.'),
            ('Enlaces dedicados',
             'Ancho de banda garantizado para empresas que no pueden quedarse sin servicio.'),
            ('VPN y redes privadas',
             'Conectá sucursales y equipos remotos de forma segura.'),
            ('Optimización de ancho de banda',
             'Priorizamos lo importante para que la conexión rinda cuando más la necesitás.'),
            ('Instalación y configuración',
             'Dejamos todo funcionando y te explicamos cómo sacarle el jugo.'),
        ],
        'cta_titulo': '¿Querés mejorar tu conexión?',
        'cta_texto': 'Contanos dónde estás y qué necesitás, y vemos la mejor opción. '
                     'Si ya sos abonado, consultá tu plan, tu saldo y el estado del servicio con tu DNI.',
        'cta_label': 'Escribinos',
        'cta_es_consulta': False,
        'consulta_abonados': True,
    },
}

AREAS['tecnico'] = {
    'slug': 'tecnico',
    'nombre': 'Servicio técnico',
    'titular': 'Tu equipo en buenas manos',
    'intro': 'Reparamos y mantenemos celulares, computadoras, notebooks, impresoras y '
             'otros equipos, con presupuesto antes de reparar y seguimiento online.',
    'destacado': 'Seguí el estado de tu equipo en el taller con tu DNI, tu familia '
                 '(por ejemplo FAMILIALOPEZ) o tu número de cliente.',
    'features': [
        ('Celulares y tablets',
         'Pantallas, baterías, pines de carga, software y recuperación.'),
        ('PC y notebooks',
         'Diagnóstico, limpieza, actualización de componentes, formateo y virus.'),
        ('Impresoras',
         'Tinta, láser y sistema continuo: cabezales, rodillos, recarga y mantenimiento.'),
        ('Presupuesto previo',
         'Te avisamos qué tiene y cuánto sale antes de tocar nada.'),
        ('Mantenimiento preventivo',
         'Planes periódicos para que tus equipos no fallen cuando más los necesitás, también a distancia.'),
        ('Garantía escrita',
         'Cada reparación tiene su garantía y su comprobante.'),
    ],
    'cta_titulo': '¿Dejaste un equipo en el taller?',
    'cta_texto': 'Consultá en qué estado está, el presupuesto y cuánto falta pagar.',
    'cta_label': 'Consultá tu equipo',
    'cta_es_consulta': True,
}

AREAS_ORDEN = ['cobranzas', 'software', 'internet', 'tecnico']

OTROS_SERVICIOS = [
    'Informática', 'Cámaras de seguridad', 'Telefonía', 'Electricidad',
    'Construcción', 'Diseño web', 'Diseño gráfico', 'Impresión 3D', 'Refrigeración',
]

# Contacto — REEMPLAZAR por los datos reales antes de publicar.
CONTACTO = {
    'whatsapp_display': '+54 9 11 0000-0000',
    'whatsapp_link': 'https://wa.me/5491100000000',
    'email': 'hola@grupokairosarg.com',
}


def _nav(activo=None):
    return {
        'nav_areas': [AREAS[s] for s in AREAS_ORDEN],
        'nav_activo': activo,
        'contacto': CONTACTO,
    }


class HomeView(TemplateView):
    template_name = 'core/publico/home.html'

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(_nav('inicio'))
        ctx['otros_servicios'] = OTROS_SERVICIOS
        ctx['identificadores'] = cp.IDENTIFICADORES
        ctx['verificacion_largo'] = cp.VERIFICACION_LARGO
        return ctx


class AreaView(View):
    def get(self, request, slug):
        area = AREAS.get(slug)
        if area is None:
            raise Http404('Área no encontrada')
        ctx = {'area': area}
        ctx.update(_nav(slug))
        return render(request, 'core/publico/area.html', ctx)


class ConsultaClienteView(View):
    """Consultá tu cuenta: DNI, N.º de cliente (GK / CRKI), familia o nombre."""
    template_name = 'core/publico/consulta.html'

    def _render(self, request, extra=None, status=200):
        ctx = _nav('consulta')
        ctx['identificadores'] = cp.IDENTIFICADORES
        ctx['verificacion_largo'] = cp.VERIFICACION_LARGO
        ctx.setdefault('modo', 'form')
        if extra:
            ctx.update(extra)
        resp = render(request, self.template_name, ctx, status=status)
        resp['Cache-Control'] = 'no-store'
        return resp

    def get(self, request):
        return self._render(request, {'dato': request.GET.get('dato', '').strip()[:80]})

    def post(self, request):
        # Honeypot: los bots completan el campo oculto.
        if request.POST.get('empresa', '').strip():
            return self._render(request, {'error': 'No pudimos procesar la consulta.'}, status=400)

        ip = cp.ip_de(request)
        dato = request.POST.get('dato', '').strip()[:80]
        verificacion = cp.solo_digitos(request.POST.get('verificacion', ''))[:cp.VERIFICACION_LARGO]
        base = {'dato': dato}
        try:
            cp.controlar_tope(ip)
        except cp.ConsultaBloqueada:
            return self._render(request, {**base, 'error': 'Hiciste demasiadas consultas sin éxito. '
                                          'Esperá unos minutos y volvé a intentar.', 'bloqueado': True},
                                status=429)
        time.sleep(0.4)

        tipo, valor = cp.identificar(dato)
        if tipo is None:
            return self._render(request, {**base, 'error': 'Ingresá tu DNI, tu número de cliente '
                                          '(GK o CRKI), tu familia o tu apellido y nombre completo.'})
        base.update({'tipo': tipo, 'tipo_nombre': cp.TIPOS_NOMBRE[tipo],
                     'pide_verificacion': cp.pide_verificacion(tipo)})

        if base['pide_verificacion'] and len(verificacion) != cp.VERIFICACION_LARGO:
            return self._render(request, {**base, 'modo': 'verificar',
                                          'error': '' if not verificacion else
                                          f'Ingresá los últimos {cp.VERIFICACION_LARGO} números del DNI.'})

        clientes, familia = cp.buscar(tipo, valor, verificacion)
        if not clientes:
            cp.registrar_fallido(ip)
            return self._render(request, {**base, 'modo': 'verificar' if base['pide_verificacion'] else 'form',
                                          'error': 'No encontramos una cuenta con esos datos. '
                                                   'Revisalos y volvé a intentar.'})

        fichas = [cp.ficha_cliente(c) for c in clientes]
        return self._render(request, {
            **base,
            'modo': 'resultado',
            'fichas': fichas,
            'familia': ({'nombre': familia.get_nombre_display(), 'codigo': familia.codigo,
                         'direccion': familia.direccion_referencia, 'miembros': len(fichas)}
                        if familia else None),
            # Compatibilidad con la plantilla anterior.
            'consultado': True,
            'cliente': clientes[0],
        })
