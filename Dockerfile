FROM python:3.13-slim-bookworm

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

COPY requirements.lock ./
RUN python -m pip install --no-cache-dir --require-hashes -r requirements.lock \
    && groupadd --gid 10001 spotter \
    && useradd --uid 10001 --gid spotter --no-create-home spotter \
    && install -d -o spotter -g spotter /var/lib/spotter

COPY . .
RUN python manage.py collectstatic --noinput
USER spotter
EXPOSE 8000
ENTRYPOINT ["sh", "/app/docker-entrypoint.sh"]
CMD ["serve"]
