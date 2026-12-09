"""
Django settings for the Pocus at River site.

Everything that differs between a laptop and production comes from environment
variables. See .env.example for the full list.
"""

import os
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def env_bool(name: str, default: bool = False) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


DEBUG = env_bool("DJANGO_DEBUG")

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured("Set DJANGO_SECRET_KEY (or DJANGO_DEBUG=true for local work).")
    SECRET_KEY = "local-development-only-not-secret"

# The site runs on Railway (main host) or Vercel; each is detected from its own variables.
# Railway sets RAILWAY_ENVIRONMENT_NAME on every service, and RAILWAY_PUBLIC_DOMAIN (e.g.
# pocus.up.railway.app) once the service has a generated domain.
ON_RAILWAY = bool(os.environ.get("RAILWAY_ENVIRONMENT_NAME"))
RAILWAY_PUBLIC_DOMAIN = os.environ.get("RAILWAY_PUBLIC_DOMAIN", "").strip()
# Vercel sets VERCEL=1 during builds and at runtime.
ON_VERCEL = bool(os.environ.get("VERCEL"))

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")
if RAILWAY_PUBLIC_DOMAIN:
    ALLOWED_HOSTS.append(RAILWAY_PUBLIC_DOMAIN)
    CSRF_TRUSTED_ORIGINS.append(f"https://{RAILWAY_PUBLIC_DOMAIN}")
if ON_RAILWAY:
    ALLOWED_HOSTS.append("healthcheck.railway.app")  # Railway's deploy healthcheck
if ON_VERCEL:
    ALLOWED_HOSTS.append(".vercel.app")  # production and preview deployment addresses


# Application definition

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "whitenoise.runserver_nostatic",
    "django.contrib.staticfiles",
    "bookings",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "bookings.context_processors.venue_settings",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"


# Database: Postgres, from DATABASE_URL (Railway's Postgres, Neon on Vercel, or docker-compose).
# On Railway and locally, connections are kept open for 10 minutes and checked before reuse.
# On Vercel, Neon's DATABASE_URL goes through its connection pooler and functions can pause
# between requests, so each request opens a fresh, short-lived connection.

DATABASE_URL = os.environ.get("DATABASE_URL")
if not DATABASE_URL:
    raise ImproperlyConfigured("Set DATABASE_URL, e.g. postgres://pocus:pocus@localhost:5432/pocus")
CONN_MAX_AGE = int(os.environ.get("DJANGO_CONN_MAX_AGE", "0" if ON_VERCEL else "600"))
DATABASES = {
    "default": {
        **dj_database_url.parse(
            DATABASE_URL, conn_max_age=CONN_MAX_AGE, conn_health_checks=CONN_MAX_AGE > 0
        ),
        # Transaction-mode poolers (Neon on Vercel) can't keep a server-side cursor open.
        "DISABLE_SERVER_SIDE_CURSORS": True,
    }
}


# Password validation

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]


# Internationalization. "Today" for bookings is the venue's local date in Aurora, IL.

LANGUAGE_CODE = "en-us"
TIME_ZONE = "America/Chicago"
USE_I18N = True
USE_TZ = True


# Static files, served by WhiteNoise in production.

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if DEBUG
            else "whitenoise.storage.CompressedManifestStaticFilesStorage"
        )
    },
}


# Security settings that only make sense behind HTTPS.

if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = env_bool("DJANGO_SECURE_SSL_REDIRECT", True)
    SECURE_REDIRECT_EXEMPT = [r"^healthz/$"]  # Railway's healthcheck uses plain HTTP
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 60 * 60 * 24 * 30
    SECURE_CONTENT_TYPE_NOSNIFF = True


# Email for account password resets. Production uses SMTP; development prints to the
# console. services.py sends the event notifications through the same connection.

# SiteBackend chooses SendGrid when a key is set (environment or admin Integrations), else
# SMTP with these options, or the console when DEBUG is on.
SENDGRID_API_KEY = os.environ.get("SENDGRID_API_KEY", "")
MAILERS = {
    "default": {
        "BACKEND": "bookings.email_backend.SiteBackend",
        "OPTIONS": {
            "host": os.environ.get("EMAIL_HOST", "localhost"),
            "port": int(os.environ.get("EMAIL_PORT", "587")),
            "username": os.environ.get("EMAIL_HOST_USER", ""),
            "password": os.environ.get("EMAIL_HOST_PASSWORD", ""),
            "use_tls": env_bool("EMAIL_USE_TLS", True),
        },
    }
}
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "events@pocusatriver.com")

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# Booking rules.

BOOKING_MAX_MONTHS_AHEAD = 24
BOOKING_MAX_GUESTS = 200

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "accounts:dashboard"
LOGOUT_REDIRECT_URL = "home"
PASSWORD_RESET_TIMEOUT = 3600

# Messaging providers and the public origin used in notification links.
SITE_URL = os.environ.get("PUBLIC_SITE_URL", "https://pocusatriver.com").rstrip("/")
TWILIO_ACCOUNT_SID = os.environ.get("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "")
TWILIO_FROM_NUMBER = os.environ.get("TWILIO_FROM_NUMBER", "")
CRON_SECRET = os.environ.get("CRON_SECRET", "")

# Online payments (Stripe Checkout). Both empty means payments are by invoice only.
STRIPE_SECRET_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
STRIPE_WEBHOOK_SECRET = os.environ.get("STRIPE_WEBHOOK_SECRET", "")

# Toast menu import (Standard API access, menus:read). Empty means not connected.
TOAST_CLIENT_ID = os.environ.get("TOAST_CLIENT_ID", "")
TOAST_CLIENT_SECRET = os.environ.get("TOAST_CLIENT_SECRET", "")
TOAST_RESTAURANT_GUID = os.environ.get("TOAST_RESTAURANT_GUID", "")
TOAST_API_HOST = os.environ.get("TOAST_API_HOST", "https://ws-api.toasttab.com").rstrip("/")
TOAST_MENU_NAME = os.environ.get("TOAST_MENU_NAME", "")  # e.g. Catering; empty imports every menu
