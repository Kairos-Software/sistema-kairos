import os
from pathlib import Path
from dotenv import load_dotenv

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

# Cargar archivos de entorno
# Primero cargamos .env (base, si existe)
load_dotenv(BASE_DIR / '.env')

# Determinar el entorno actual (por defecto 'local')
DJANGO_ENV = os.environ.get('DJANGO_ENV', 'local')

# Cargar el archivo específico del entorno
env_specific = BASE_DIR / f'.env.{DJANGO_ENV}'
if env_specific.exists():
    load_dotenv(env_specific)

# Quick-start development settings - unsuitable for production
# See https://docs.djangoproject.com/en/6.0/howto/deployment/checklist/

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = os.environ.get('SECRET_KEY', 'django-insecure-$gc1(xfm5zb7n$k)=e4c+42)k#&^q@q&bdrdv9q2)x*f(%ebw(')

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = os.environ.get('DEBUG', 'False') == 'True'

ALLOWED_HOSTS = os.environ.get('ALLOWED_HOSTS', '').split(',')

AUTH_USER_MODEL = 'core.Usuario'

# Login: la pantalla dejó de estar en '/' (ahora es la landing pública).
LOGIN_URL = 'core:login'
LOGIN_REDIRECT_URL = 'core:home'
LOGOUT_REDIRECT_URL = 'core:landing'

# Application definition

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'core',  # tu aplicación core
    'areas.cobranzas.apps.CobranzasConfig',
    'areas.software.apps.SoftwareConfig',
    'areas.internet.apps.InternetConfig',
    'areas.tecnico.apps.TecnicoConfig',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'sistema.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'sistema.wsgi.application'

# Database
# https://docs.djangoproject.com/en/6.0/ref/settings/#databases

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.environ.get('DB_NAME'),
        'USER': os.environ.get('DB_USER'),
        'PASSWORD': os.environ.get('DB_PASSWORD'),
        'HOST': os.environ.get('DB_HOST', 'localhost'),
        'PORT': os.environ.get('DB_PORT', '5432'),
    }
}

# KairosRemote (kairosremote.grupokairosarg.com): base de otro sistema, solo
# lectura. Servicio técnico la consulta para vincular cada equipo con el de su
# mismo ID de conexión (areas/tecnico/kairosremote.py). Si no hay variables,
# no se conecta y todo funciona igual. Nunca se migra ni se escribe en ella.
if os.environ.get('KAIROSREMOTE_DB_NAME'):
    DATABASES['kairosremote'] = {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.environ['KAIROSREMOTE_DB_NAME'],
        'USER': os.environ.get('KAIROSREMOTE_DB_USER', ''),
        'PASSWORD': os.environ.get('KAIROSREMOTE_DB_PASSWORD', ''),
        'HOST': os.environ.get('KAIROSREMOTE_DB_HOST', '127.0.0.1'),
        'PORT': os.environ.get('KAIROSREMOTE_DB_PORT', '5432'),
        'CONN_MAX_AGE': 60,
        'OPTIONS': {'connect_timeout': 3, 'options': '-c default_transaction_read_only=on -c statement_timeout=3000'},
        'TEST': {'MIRROR': 'default'},
    }

DATABASE_ROUTERS = ['areas.tecnico.routers.SoloLecturaKairosRemote']

# Password validation
# https://docs.djangoproject.com/en/6.0/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = []

'''
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

'''

# Internationalization
# https://docs.djangoproject.com/en/6.0/topics/i18n/

LANGUAGE_CODE = os.environ.get('LANGUAGE_CODE', 'en-us')
# Hora argentina en todo el sistema (Cobranzas, Internet, etc.), aunque el servidor esté en UTC.
TIME_ZONE = os.environ.get('TIME_ZONE', 'America/Argentina/Buenos_Aires')
USE_I18N = True
USE_TZ = True

# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/6.0/howto/static-files/

STATIC_URL = os.environ.get('STATIC_URL', 'static/')
STATIC_ROOT = BASE_DIR / 'staticfiles'  # Para producción
STATICFILES_DIRS = [
    BASE_DIR / 'static',  # Para desarrollo (carpeta opcional)
]

# Media files (uploads)
MEDIA_URL  = '/media/'
MEDIA_ROOT = os.path.join(BASE_DIR, 'media')

# Default primary key field type
# https://docs.djangoproject.com/en/6.0/ref/settings/#default-auto-field

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'