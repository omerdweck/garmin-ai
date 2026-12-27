#!/usr/bin/env bash
#
# Development in a Claude Code cloud session (Ubuntu, no .env, no secrets).
#
#   scripts/cloud.sh deps    install Python and npm packages
#   scripts/cloud.sh start   deps, plus a throwaway Postgres and Redis
#   scripts/cloud.sh test    everything CI checks
#   scripts/cloud.sh test-backend [pytest arguments]
#   scripts/cloud.sh test-frontend
#   scripts/cloud.sh web     the website on invented data, at localhost:5173
#
# Uses the Postgres and Redis already on the cloud machine, with the same
# invented credentials as .github/workflows/ci.yml. Production credentials
# must never be added to the cloud environment: nothing here needs them.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="${CLOUD_VENV:-$HOME/.garmin-cloud/venv}"

# On a laptop this would change the password of whatever Postgres is running.
if [ "$(uname -s)" != Linux ] || { [ "${CLAUDE_CODE_REMOTE:-}" != true ] && [ "${CLOUD_SETUP:-}" != 1 ]; }; then
    echo "cloud.sh: for Claude Code cloud sessions only (on a laptop: docker compose --profile test run --rm tests)" >&2
    exit 1
fi

export POSTGRES_HOST=localhost POSTGRES_PORT=5432 POSTGRES_USER=postgres
export POSTGRES_PASSWORD=test POSTGRES_DB=garmin_test
export REDIS_HOST=localhost REDIS_PORT=6379

as_root() { if [ "$(id -u)" = 0 ]; then "$@"; else sudo -n "$@"; fi; }
as_postgres() { (cd / && as_root runuser -u postgres -- "$@"); }

deps() {
    local wanted
    wanted="$(cat "$ROOT"/backend/requirements*.txt | sha256sum | cut -d' ' -f1)"
    if [ "$(cat "$VENV/.requirements" 2>/dev/null)" != "$wanted" ]; then
        echo "==> Python packages"
        # 3.12 is what production and CI run.
        if command -v uv >/dev/null; then
            uv venv -q --clear --python 3.12 "$VENV"
            uv pip install -q --python "$VENV/bin/python" -r "$ROOT/backend/requirements-dev.txt"
        else
            python3.12 -m venv --clear "$VENV"
            "$VENV/bin/pip" install -q -r "$ROOT/backend/requirements-dev.txt"
        fi
        echo "$wanted" > "$VENV/.requirements"
    fi

    wanted="$(sha256sum "$ROOT/frontend/package-lock.json" | cut -d' ' -f1)"
    if [ "$(cat "$ROOT/frontend/node_modules/.lockfile" 2>/dev/null)" != "$wanted" ]; then
        echo "==> npm packages"
        npm --prefix "$ROOT/frontend" ci --no-audit --no-fund --silent
        echo "$wanted" > "$ROOT/frontend/node_modules/.lockfile"
    fi
}

services() {
    echo "==> Postgres and Redis"
    redis-cli ping >/dev/null 2>&1 || as_root service redis-server start >/dev/null
    as_postgres pg_isready -q || as_root service postgresql start >/dev/null
    for _ in $(seq 30); do
        as_postgres pg_isready -q && redis-cli ping >/dev/null 2>&1 && break
        sleep 1
    done
    as_postgres psql -qc "ALTER ROLE postgres PASSWORD 'test'"
    [ -n "$(as_postgres psql -qtAc "SELECT 1 FROM pg_database WHERE datname = 'garmin_test'")" ] ||
        as_postgres createdb garmin_test
    redis-cli ping >/dev/null
}

test_backend() { (cd "$ROOT/backend" && "$VENV/bin/ruff" check . && "$VENV/bin/pytest" "$@"); }
test_frontend() { (cd "$ROOT/frontend" && npm run build && npm test); }

case "${1:-}" in
    deps) deps ;;
    start) deps; services; echo "==> ready" ;;
    test) deps; services; test_backend -n 4 --dist loadfile; test_frontend ;;
    test-backend) shift; deps; services; test_backend "$@" ;;
    test-frontend) deps; test_frontend ;;
    web)
        deps
        cd "$ROOT/frontend"
        node dev/mock-api.mjs &
        trap 'kill %1' EXIT
        npm run dev -- --port 5173 --strictPort
        ;;
    *) sed -n '3,10s/^# \{0,1\}//p' "$0"; exit 2 ;;
esac
