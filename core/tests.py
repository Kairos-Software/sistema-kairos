import os
import shutil
import subprocess
import tempfile
import unittest

from django.test import TestCase
from django.urls import reverse

from .models import Usuario
from .views_respaldo import _pg_dump


class CopiaSeguridadTests(TestCase):
    """Descarga de la base completa: solo superusuarios y con la contraseña."""

    def setUp(self):
        self.url = reverse('core:copia_seguridad')
        self.admin = Usuario.objects.create_superuser('admin_resp', 'r@test.local', 'clave-correcta')

    def test_un_usuario_comun_no_puede(self):
        comun = Usuario.objects.create_user('comun_resp', 'c@test.local', 'x', is_staff=True)
        self.client.force_login(comun)
        self.assertRedirects(self.client.get(self.url), reverse('core:home'), fetch_redirect_response=False)
        r = self.client.post(self.url, {'password': 'x'})
        self.assertEqual(r.status_code, 302)
        self.assertNotIn('Content-Disposition', r)

    def test_sin_sesion_va_al_login(self):
        r = self.client.post(self.url, {'password': 'clave-correcta'})
        self.assertEqual(r.status_code, 302)
        self.assertNotIn('Content-Disposition', r)

    def test_contrasena_incorrecta_no_descarga(self):
        self.client.force_login(self.admin)
        r = self.client.post(self.url, {'password': 'otra'})
        self.assertEqual(r.status_code, 400)
        self.assertNotIn('Content-Disposition', r)
        self.assertContains(r, 'La contraseña no es correcta', status_code=400)

    def test_get_no_descarga_nada(self):
        self.client.force_login(self.admin)
        r = self.client.get(self.url)
        self.assertEqual(r.status_code, 200)
        self.assertNotIn('Content-Disposition', r)

    @unittest.skipUnless(_pg_dump(), 'pg_dump no está instalado (en Windows: PG_DUMP_PATH)')
    def test_descarga_real_que_se_puede_restaurar(self):
        temporales = lambda: {f for f in os.listdir(tempfile.gettempdir())   # noqa: E731
                              if f.startswith('kairos_') and f.endswith('.dump')}
        antes = temporales()
        self.client.force_login(self.admin)
        r = self.client.post(self.url, {'password': 'clave-correcta'})
        self.assertEqual(r.status_code, 200)
        self.assertIn('attachment; filename="kairos_', r['Content-Disposition'])
        self.assertEqual(r['Cache-Control'], 'no-store')
        contenido = b''.join(r.streaming_content)   # al terminar de leerla se cierra
        self.assertEqual(temporales(), antes)         # y el archivo temporal se borró
        self.assertTrue(contenido.startswith(b'PGDMP'))   # formato custom de pg_dump
        # pg_restore la puede leer y trae la tabla de usuarios.
        pg_restore = os.path.join(os.path.dirname(_pg_dump()), 'pg_restore') if os.path.dirname(_pg_dump()) \
            else shutil.which('pg_restore')
        ruta = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_test_respaldo.dump')
        try:
            with open(ruta, 'wb') as f:
                f.write(contenido)
            lista = subprocess.run([pg_restore, '--list', ruta], capture_output=True, text=True, check=True).stdout
            self.assertIn('core_usuario', lista)
        finally:
            os.unlink(ruta)


class NavegacionTests(TestCase):
    """Menú general: en celular/tablet es un panel lateral con la ubicación marcada."""

    def setUp(self):
        self.admin = Usuario.objects.create_superuser('admin_nav', 'n@test.local', 'x')
        self.comun = Usuario.objects.create_user('comun_nav', 'c2@test.local', 'x', is_staff=True)

    def test_menu_marca_el_area_actual(self):
        self.client.force_login(self.admin)
        r = self.client.get(reverse('internet:index'))
        self.assertContains(r, 'id="gkMenu"')
        self.assertContains(r, 'data-bs-target="#gkMenu"')
        self.assertContains(r, 'gk-area-tile gk-area-tile--internet active')
        self.assertNotContains(r, 'gk-area-tile gk-area-tile--cobranzas active')
        self.assertContains(r, '<span class="gk-menu-toggler__area">Internet</span>', html=True)
        r = self.client.get(reverse('core:gestion_clientes'))
        self.assertNotContains(r, 'gk-menu-toggler__area')
        self.assertContains(r, 'class="nav-link active" href="%s"' % reverse('core:gestion_clientes'))

    def test_administracion_solo_para_superusuarios(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse('core:home')), 'Reiniciar sistema')
        self.client.force_login(self.comun)
        r = self.client.get(reverse('core:home'))
        self.assertNotContains(r, 'Reiniciar sistema')
        self.assertNotContains(r, reverse('core:copia_seguridad'))
        self.assertContains(r, 'Cerrar sesión', count=2)   # barra de escritorio + panel móvil

    def test_sin_sesion_solo_iniciar_sesion(self):
        r = self.client.get(reverse('core:login'))
        self.assertNotContains(r, 'id="gkMenu"')


class TemasPorAreaTests(TestCase):
    """Cada área tiene su tema visual y accesos a las demás desde su menú lateral."""

    def setUp(self):
        self.client.force_login(Usuario.objects.create_superuser('admin_tema', 't@test.local', 'x'))

    def test_clase_de_tema_segun_el_area(self):
        casos = {'core:home': 'tema-core', 'core:gestion_clientes': 'tema-core', 'cobranzas:index': 'tema-cobranzas',
                 'software:index': 'tema-software', 'internet:index': 'tema-internet'}
        for nombre, clase in casos.items():
            r = self.client.get(reverse(nombre))
            self.assertContains(r, f'<body class="{clase}">', msg_prefix=nombre)
            self.assertContains(r, 'core/css/temas.css', msg_prefix=nombre)

    def test_ir_a_otra_area_no_repite_la_actual(self):
        for area in ('cobranzas', 'software', 'internet'):
            r = self.client.get(reverse(f'{area}:index'))
            html = r.content.decode()
            bloque = html[html.index('class="otras-areas"'):html.index('</nav>', html.index('class="otras-areas"'))]
            self.assertIn(reverse('core:gestion_clientes'), bloque)
            self.assertNotIn(f'otras-areas__link--{area}', bloque)
            otras = {'cobranzas', 'software', 'internet'} - {area}
            for o in otras:
                self.assertIn(f'otras-areas__link--{o}', bloque)


class InicioTests(TestCase):
    """Inicio: portada de la empresa y las áreas como menú principal."""

    def test_muestra_las_tres_areas_con_entrada_y_accesos(self):
        self.client.force_login(Usuario.objects.create_user('comun_ini', 'i@test.local', 'x'))
        r = self.client.get(reverse('core:home'))
        for area in ('cobranzas', 'software', 'internet'):
            self.assertContains(r, f'gk-area gk-area--{area}')
            self.assertContains(r, f'href="{reverse(area + ":index")}"')
        for url in ('cobranzas:gestion_cobros', 'software:gestion_vps', 'internet:abonados',
                    'core:gestion_clientes', 'core:gestion_usuarios'):
            self.assertContains(r, f'href="{reverse(url)}"')
        self.assertContains(r, 'Grupo <span>Kairos</span>', html=True)
        # Copia de seguridad solo aparece para superusuarios
        self.assertNotContains(r, 'Copia de seguridad')

    def test_superusuario_ve_copia_de_seguridad(self):
        self.client.force_login(Usuario.objects.create_superuser('admin_ini', 'a@test.local', 'x'))
        self.assertContains(self.client.get(reverse('core:home')), 'class="gk-modulo" href="%s"' % reverse('core:copia_seguridad'))


class ModoOscuroTests(TestCase):
    """Modo de trabajo: oscuro por defecto, con botón para pasar a claro (escritorio y celular)."""

    def test_oscuro_por_defecto_y_boton_para_cambiar(self):
        self.client.force_login(Usuario.objects.create_superuser('admin_modo', 'm@test.local', 'x'))
        for nombre in ('core:home', 'cobranzas:index', 'software:index', 'internet:index'):
            r = self.client.get(reverse(nombre))
            self.assertContains(r, '<html lang="es" data-modo="oscuro" data-bs-theme="dark">', msg_prefix=nombre)
            self.assertContains(r, "localStorage.getItem('kairos-modo')", msg_prefix=nombre)
            self.assertContains(r, 'class="gk-modo-btn" data-modo-toggle', msg_prefix=nombre)          # barra de escritorio
            self.assertContains(r, 'class="gk-modo-btn gk-modo-btn--movil" data-modo-toggle', msg_prefix=nombre)  # menú del celular
