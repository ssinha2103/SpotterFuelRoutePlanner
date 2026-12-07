import os

from django.core.wsgi import get_wsgi_application
from django.urls import get_resolver

from trips.places import preload_geography


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
application = get_wsgi_application()
# Initialize immutable lookups and URL patterns in the Gunicorn master.
preload_geography()
get_resolver().url_patterns
