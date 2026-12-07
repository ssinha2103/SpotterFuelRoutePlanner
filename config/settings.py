import os
import secrets
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured


BASE_DIR = Path(__file__).resolve().parent.parent
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY") or secrets.token_urlsafe(64)
DEBUG = os.getenv("DJANGO_DEBUG", "0") == "1"
ALLOWED_HOSTS = os.getenv("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]").split(",")
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

INSTALLED_APPS = ["django.contrib.staticfiles", "stations"]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "trips" / "templates"],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": ["django.template.context_processors.request"]},
}]
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "trips" / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedStaticFilesStorage"},
}
DATABASES = {"default": {
    "ENGINE": "django.db.backends.sqlite3",
    "NAME": os.getenv("SPOTTER_DB", BASE_DIR / "spotter.sqlite3"),
    "CONN_MAX_AGE": 60,
    "OPTIONS": {"timeout": 15},
}}

SPOTTER_MODE = os.getenv("SPOTTER_MODE", "fixture")
if SPOTTER_MODE not in {"fixture", "live"}:
    raise ImproperlyConfigured("SPOTTER_MODE must be fixture or live.")
OSRM_BASE_URL = os.getenv("SPOTTER_OSRM_URL", "https://routing.openstreetmap.de/routed-car").rstrip("/")
OSRM_USER_AGENT = os.getenv("SPOTTER_USER_AGENT", "SpotterFuelRoutePlanner/1.0 (local assessment demo)")
SPOTTER_REDIS_URL = os.getenv("SPOTTER_REDIS_URL", "").strip()
try:
    OSRM_MIN_INTERVAL_MS = int(os.getenv("SPOTTER_OSRM_MIN_INTERVAL_MS", "1000"))
except ValueError as exc:
    raise ImproperlyConfigured("SPOTTER_OSRM_MIN_INTERVAL_MS must be a nonnegative integer.") from exc
if OSRM_MIN_INTERVAL_MS < 0:
    raise ImproperlyConfigured("SPOTTER_OSRM_MIN_INTERVAL_MS must be a nonnegative integer.")
CACHES = {"default": {
    "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
    "LOCATION": "spotter-trip-plans",
    "TIMEOUT": 600,
    "OPTIONS": {"MAX_ENTRIES": 128},
}}
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"trips": {"handlers": ["console"], "level": "INFO", "propagate": False}},
}
