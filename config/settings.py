import os
from datetime import timedelta
from pathlib import Path

from corsheaders.defaults import default_headers
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / '.env')

SECRET_KEY = os.getenv('DJANGO_SECRET_KEY')
if not SECRET_KEY:
    raise ImproperlyConfigured('Set DJANGO_SECRET_KEY in backend/.env.')

DEBUG = os.getenv('DJANGO_DEBUG', 'False').lower() in {'1', 'true', 'yes'}
ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv('DJANGO_ALLOWED_HOSTS', 'localhost,127.0.0.1').split(',')
    if host.strip()
]

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'corsheaders',
    'rest_framework',
    'rest_framework_simplejwt.token_blacklist',
    'core.apps.CoreConfig',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'corsheaders.middleware.CorsMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'core.monitoring.PrivacySafeApiMonitoringMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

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

WSGI_APPLICATION = 'config.wsgi.application'
ASGI_APPLICATION = 'config.asgi.application'

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.getenv('DB_NAME', 'medirecord_db'),
        'USER': os.getenv('DB_USER', 'postgres'),
        'PASSWORD': os.getenv('DB_PASSWORD', ''),
        'HOST': os.getenv('DB_HOST', 'localhost'),
        'PORT': os.getenv('DB_PORT', '5432'),
        'CONN_HEALTH_CHECKS': True,
    }
}

AUTHENTICATION_BACKENDS = [
    'core.auth_backends.EmailOrUsernameBackend',
]

REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': (
        'rest_framework_simplejwt.authentication.JWTAuthentication',
    ),
    'DEFAULT_PERMISSION_CLASSES': (
        'rest_framework.permissions.IsAuthenticated',
    ),
}

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'handlers': {
        'console': {'class': 'logging.StreamHandler'},
    },
    'loggers': {
        'core.monitoring': {
            'handlers': ['console'],
            'level': 'WARNING',
            'propagate': False,
        },
    },
}

SIMPLE_JWT = {
    'ACCESS_TOKEN_LIFETIME': timedelta(minutes=15),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=7),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': True,
    'AUTH_HEADER_TYPES': ('Bearer',),
}

AUTH_PASSWORD_VALIDATORS = [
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

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Asia/Kolkata'
USE_I18N = True
USE_TZ = True

STATIC_URL = 'static/'
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'
PRIVATE_DOCUMENT_ROOT = Path(os.getenv(
    'PRIVATE_DOCUMENT_ROOT',
    str(BASE_DIR.parent / 'private-media'),
))
PRIVATE_DOCUMENT_RESTORE_TEST_ROOT = Path(os.getenv(
    'PRIVATE_DOCUMENT_RESTORE_TEST_ROOT',
    str(BASE_DIR.parent / '.private-documents-restore_test'),
))
DATABASE_BACKUP_DIR = Path(os.getenv(
    'DATABASE_BACKUP_DIR',
    str(BASE_DIR.parent / '.private-backups'),
))
DATABASE_BACKUP_ENCRYPTION_KEY = os.getenv('DATABASE_BACKUP_ENCRYPTION_KEY', '')
DATABASE_BACKUP_FREQUENCY_HOURS = int(os.getenv('DATABASE_BACKUP_FREQUENCY_HOURS', '24'))
DATABASE_BACKUP_RETENTION_DAYS = int(os.getenv('DATABASE_BACKUP_RETENTION_DAYS', '30'))
DATABASE_BACKUP_PG_DUMP = os.getenv('DATABASE_BACKUP_PG_DUMP', 'pg_dump')
DATABASE_BACKUP_PG_RESTORE = os.getenv('DATABASE_BACKUP_PG_RESTORE', 'pg_restore')
DATABASE_RESTORE_TEST_DATABASE = {
    'NAME': os.getenv('DATABASE_RESTORE_TEST_NAME', ''),
    'USER': os.getenv('DATABASE_RESTORE_TEST_USER', ''),
    'PASSWORD': os.getenv('DATABASE_RESTORE_TEST_PASSWORD', ''),
    'HOST': os.getenv('DATABASE_RESTORE_TEST_HOST', ''),
    'PORT': os.getenv('DATABASE_RESTORE_TEST_PORT', '5432'),
}
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

EMAIL_HOST_USER = os.getenv('DJANGO_EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.getenv('DJANGO_EMAIL_HOST_PASSWORD', '')
EMAIL_BACKEND = os.getenv('DJANGO_EMAIL_BACKEND') or (
    'django.core.mail.backends.smtp.EmailBackend'
    if (EMAIL_HOST_USER and EMAIL_HOST_PASSWORD) or not DEBUG
    else 'django.core.mail.backends.console.EmailBackend'
)
EMAIL_HOST = os.getenv('DJANGO_EMAIL_HOST', 'smtp.gmail.com')
EMAIL_PORT = int(os.getenv('DJANGO_EMAIL_PORT', '587'))
EMAIL_USE_TLS = os.getenv('DJANGO_EMAIL_USE_TLS', 'True').lower() in {'1', 'true', 'yes'}
DEFAULT_FROM_EMAIL = os.getenv(
    'DJANGO_DEFAULT_FROM_EMAIL',
    f'MediRecord <{EMAIL_HOST_USER}>' if EMAIL_HOST_USER else 'MediRecord <noreply@localhost>',
)
FRONTEND_BASE_URL = os.getenv('FRONTEND_BASE_URL', 'http://localhost:5173').rstrip('/')
CORS_ALLOWED_ORIGINS = [FRONTEND_BASE_URL]
CORS_ALLOW_CREDENTIALS = True
CORS_ALLOW_HEADERS = (*default_headers, 'x-hospital-id')
CSRF_TRUSTED_ORIGINS = [FRONTEND_BASE_URL]
AUTH_REFRESH_COOKIE_NAME = 'medirecord_refresh'
AUTH_REFRESH_COOKIE_PATH = '/api/auth/'
AUTH_REFRESH_COOKIE_SAMESITE = os.getenv(
    'AUTH_REFRESH_COOKIE_SAMESITE',
    'Lax' if DEBUG else 'None',
)
