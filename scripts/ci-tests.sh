#!/usr/bin/env bash
#
# Chooses what CI runs for a change (.github/workflows/ci.yml).
#
#   scripts/ci-tests.sh scope BASE    compare with BASE; prints backend=all|related|none, frontend=yes|no
#   scripts/ci-tests.sh all           every backend test
#   scripts/ci-tests.sh record        the same, and records which code each test ran (main)
#   scripts/ci-tests.sh related       the tests that ran the changed code, plus ALWAYS
#
# The record (backend/.testmondata, by pytest-testmon) is made on main and kept
# in GitHub's cache. Without it, `related` runs everything.
#
# A related run can miss something, so main always runs everything, and
# deploy.yml refuses a commit whose full run did not pass.

set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

# What the record can't see: rules about the whole code or every route (read as
# text, or decided while importing), and the database rights.
ALWAYS=(
    tests/test_422_keeps_secrets.py
    tests/test_authorization_matrix.py
    tests/test_body_limit.py
    tests/test_bot_wiring.py
    tests/test_clock.py
    tests/test_config_secrets.py
    tests/test_csrf_every_route.py
    tests/test_imports.py
    tests/test_migrations.py
    tests/test_no_built_sql.py
    tests/test_task_safety.py
    tests/test_web_rw_real_connection.py
    tests/test_web_rw_role.py
)
# One file stays on one worker: its tests share a prepared database.
PARALLEL=(-n 4 --dist loadfile)

scope() {
    local files backend=none frontend=no file
    # Fails, rather than guessing, when there is nothing to compare with.
    files="$(git diff --name-only --no-renames "$1" HEAD)"
    while IFS= read -r file; do
        case "$file" in
            # The database's shape, the test setup, the packages, CI itself.
            backend/alembic/* | backend/alembic.ini | backend/tests/conftest.py | backend/requirements*.txt | \
                backend/pytest.ini | backend/ruff.toml | .github/workflows/ci.yml | scripts/ci-tests.sh)
                backend=all ;;
            # A file that is not Python is not in the record.
            backend/app/*.py | backend/tests/*.py) [ "$backend" = all ] || backend=related ;;
            backend/app/* | backend/tests/*) backend=all ;;
            backend/*) [ "$backend" = all ] || backend=related ;;
        esac
        case "$file" in
            frontend/* | .github/workflows/ci.yml | scripts/ci-tests.sh) frontend=yes ;;
        esac
    done <<< "$files"
    echo "backend=$backend"
    echo "frontend=$frontend"
}

all() { cd backend && pytest "${PARALLEL[@]}" -p no:testmon; }

record() {
    cd backend
    rm -f .testmondata*
    pytest "${PARALLEL[@]}" --testmon-noselect
}

related() {
    cd backend
    local ignore=() file
    for file in "${ALWAYS[@]}"; do ignore+=("--ignore=$file"); done
    pytest "${PARALLEL[@]}" -p no:testmon "${ALWAYS[@]}" "tests/test_input_fuzz.py::test_every_route_has_a_row"
    # Reads the record without changing it.
    pytest "${PARALLEL[@]}" --testmon --testmon-nocollect "${ignore[@]}"
}

case "${1:-}" in
    scope) scope "${2:?the commit to compare with}" ;;
    all) all ;;
    record) record ;;
    related) related ;;
    *) sed -n '3,15s/^# \{0,1\}//p' "$0"; exit 2 ;;
esac
