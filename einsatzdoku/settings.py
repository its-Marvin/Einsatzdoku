"""
Django settings for einsatzdoku project.

Alle umgebungsabhaengigen Werte kommen aus einsatzdoku/env.py, siehe auch
.env.example. Referenz: https://docs.djangoproject.com/en/6.1/ref/settings/
"""

import sys
from pathlib import Path

from django.utils.csp import CSP

import einsatzdoku.env as env

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = env.DJANGO_SECRET
DEBUG = env.DJANGO_DEBUG
TESTING = len(sys.argv) > 1 and sys.argv[1] == 'test'


# --- Hosts und HTTPS --------------------------------------------------------
ALLOWED_HOSTS = env.ALLOWED_HOSTS
if '*' not in ALLOWED_HOSTS:
    # Wird vom Healthcheck im Container benoetigt
    ALLOWED_HOSTS = [*ALLOWED_HOSTS, 'localhost', '127.0.0.1']

CSRF_TRUSTED_ORIGINS = env.CSRF_TRUSTED_ORIGINS
CSRF_FAILURE_VIEW = 'doku.views.csrf_fehler'
HINTER_PROXY = env.BEHIND_PROXY

if env.BEHIND_TLS_PROXY:
    # Der Proxy muss X-Forwarded-Proto selbst setzen (Traefik macht das)
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True


# --- Anwendung --------------------------------------------------------------
INSTALLED_APPS = [
    'daphne',
    'einsatzdoku.apps.ProjektConfig',
    'doku.apps.DokuConfig',
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'einsatzdoku.middleware.AsgiWhiteNoiseMiddleware',
    'django.middleware.csp.ContentSecurityPolicyMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]
# Keine GZipMiddleware: sie wuerde den SSE-Stream (/<id>/events) puffern.
if TESTING:
    # In Tests gibt es kein STATIC_ROOT
    MIDDLEWARE.remove('einsatzdoku.middleware.AsgiWhiteNoiseMiddleware')

ROOT_URLCONF = 'einsatzdoku.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'doku.context_processors.basis',
            ],
        },
    },
]

ASGI_APPLICATION = 'einsatzdoku.asgi.application'


# --- Datenbank --------------------------------------------------------------
if env.DB_TYPE == "POSTGRES":
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': env.DB_NAME,
            'USER': env.DB_USER,
            'PASSWORD': env.DB_PASSWORD,
            'HOST': env.DB_HOST,
            'PORT': env.DB_PORT,
            'OPTIONS': {
                # Unter ASGI hat jede Anfrage einen eigenen Thread. Ohne Pool
                # oeffnen z.B. nach einem Neustart alle Browser gleichzeitig
                # Verbindungen und ueberschreiten das Limit von PostgreSQL (100).
                # reconnect_timeout: der Pool verdoppelt sonst nach jedem
                # Fehlversuch seine Wartezeit und bliebe nach einem laengeren
                # Ausfall noch lange ohne Verbindung.
                'pool': {'min_size': 2, 'max_size': 20, 'timeout': 15, 'reconnect_timeout': 5},
            },
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': env.DB_PATH or BASE_DIR / 'db.sqlite3',
            'OPTIONS': {
                # Schreibsperre schon zu Beginn der Transaktion holen: SQLite
                # kennt kein SELECT ... FOR UPDATE.
                'transaction_mode': 'IMMEDIATE',
                'timeout': 20,
            },
        }
    }

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'


# --- Anmeldung --------------------------------------------------------------
LOGIN_URL = 'doku:login'
LOGIN_REDIRECT_URL = 'doku:index'
LOGOUT_REDIRECT_URL = 'doku:login'

# Gilt nur fuer neu gesetzte Passwoerter, bestehende bleiben gueltig
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
        'OPTIONS': {'min_length': 8},
    },
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
]
if TESTING:
    # Absichtlich schwacher, dafuer schneller Hasher nur fuer die Tests
    PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']

# Abmeldung beim Schliessen des Browsers, spaetestens nach 8 Stunden ohne
# Schreibzugriff (die Views verlaengern die Sitzung bei jeder Eingabe)
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_AGE = 28800


# --- Browser-Sicherheit -----------------------------------------------------
# Keine Inline-Skripte: JavaScript gehoert in Dateien unter doku/static/doku
SECURE_CSP = {
    'default-src': [CSP.SELF],
    'script-src': [CSP.SELF],
    # Zug- und Ortsfarben werden als style-Attribut gesetzt
    'style-src': [CSP.SELF, CSP.UNSAFE_INLINE],
    'img-src': [CSP.SELF, 'data:'],
    'connect-src': [CSP.SELF],
    'frame-src': [CSP.NONE],
    'frame-ancestors': [CSP.NONE],
    'base-uri': [CSP.SELF],
    'form-action': [CSP.SELF],
    'object-src': [CSP.NONE],
}
X_FRAME_OPTIONS = 'DENY'


# --- Sprache und Zeit -------------------------------------------------------
LANGUAGE_CODE = 'de-de'
TIME_ZONE = 'Europe/Berlin'
USE_I18N = True
USE_TZ = True


# --- Statische Dateien ------------------------------------------------------
# Quelle ist doku/static/doku, STATIC_ROOT wird von collectstatic erzeugt.
STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
WHITENOISE_ALLOW_ALL_ORIGINS = False

STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'
        if DEBUG or TESTING else 'einsatzdoku.storage.StatischeDateien',
    },
}


# --- Logging ----------------------------------------------------------------
# Alles auf die Konsole, damit Fehler in "docker compose logs" sichtbar sind.
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'standard': {'format': '%(asctime)s %(levelname)s %(name)s: %(message)s'},
    },
    'handlers': {
        'console': {
            'class': 'logging.NullHandler' if TESTING else 'logging.StreamHandler',
            'formatter': 'standard',
        },
    },
    'root': {'handlers': ['console'], 'level': 'INFO'},
    'loggers': {
        # Ersetzt Djangos Vorgabe, die ohne DEBUG nur E-Mails verschickt
        'django': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
    },
}
