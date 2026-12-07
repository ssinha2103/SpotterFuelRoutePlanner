#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"

usage() {
    cat <<'EOF'
Usage: ./run.sh [start|stop|restart|status|logs|build|test|shell|manage]

start        Build, start, and wait for the health check (default)
stop         Stop the server and preserve the database
restart      Stop, then rebuild and start
status       Show the container state
logs         Follow server logs (Ctrl-C leaves the server running)
build        Build the Docker image
test         Run the deterministic Django test suite
shell        Open a shell in the running container
manage ...   Run a Django management command in the container
EOF
}

action=${1:-start}
if [[ "$action" == help || "$action" == --help || "$action" == -h ]]; then
    usage
    exit 0
fi
if [[ $# -gt 0 ]]; then shift; fi
if ! docker compose version >/dev/null 2>&1; then
    echo "Docker with the Compose plugin is required." >&2
    exit 1
fi
mkdir -p data/local

start() {
    docker compose up --detach --build --wait
    local address
    address=$(docker compose port web 8000)
    printf 'Spotter is running at http://%s/\n' "$address"
}

case "$action" in
    start) start ;;
    stop) docker compose stop ;;
    restart) docker compose stop; start ;;
    status|ps) docker compose ps --all ;;
    logs) docker compose logs --follow "$@" ;;
    build) docker compose build "$@" ;;
    test)
        docker compose run --rm --build --no-deps -e SPOTTER_MODE=fixture \
            -e SPOTTER_REDIS_URL= -e SPOTTER_DB=:memory: \
            web python manage.py test "$@"
        ;;
    shell) docker compose exec web sh ;;
    manage) docker compose exec web python manage.py "$@" ;;
    *) usage >&2; exit 2 ;;
esac
