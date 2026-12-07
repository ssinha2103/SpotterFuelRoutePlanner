#!/bin/sh
set -eu

if [ "${1:-}" != serve ]; then
    exec "$@"
fi

python manage.py migrate --noinput
case "${SPOTTER_MODE:-fixture}" in
    fixture)
        python manage.py import_stations --prices tests/fixtures/prices.csv \
            --coordinates tests/fixtures/coordinates.csv
        ;;
    live)
        if [ -n "${SPOTTER_COORDINATES_FILE:-}" ]; then
            python manage.py import_stations --prices "$SPOTTER_PRICES_FILE" \
                --coordinates "$SPOTTER_COORDINATES_FILE"
        else
            python manage.py import_stations --prices "$SPOTTER_PRICES_FILE"
        fi
        ;;
esac
if [ -z "${DJANGO_SECRET_KEY:-}" ]; then
    DJANGO_SECRET_KEY=$(python -c "from secrets import token_urlsafe; print(token_urlsafe(64))")
    export DJANGO_SECRET_KEY
fi
workers=${SPOTTER_WEB_WORKERS:-4}
if [ "${SPOTTER_MODE:-fixture}" = live ] && [ -z "${SPOTTER_REDIS_URL:-}" ]; then
    workers=1
fi
exec gunicorn config.wsgi:application --preload --bind 0.0.0.0:8000 \
    --worker-class gthread --workers "$workers" \
    --threads "${SPOTTER_WEB_THREADS:-8}" --keep-alive "${SPOTTER_WEB_KEEPALIVE:-5}"
