#!/usr/bin/env bash
# Copies the owner's rows, and only theirs, from production into the preview.
# Production is only read. What belongs to the preview is kept: its logins, the
# goal race, the profile picture and the settings choice.
set -euo pipefail
cd "$(dirname "$0")"
PROD_DB=${PROD_DB:-garmin-ai-db-1}
PROD_NETWORK=${PROD_NETWORK:-garmin-ai_default}
PROD_DIR=${PROD_DIR:-$HOME/garmin-ai}
OWNER_SQL=${OWNER_SQL:-is_admin}

src() { docker exec -i "$PROD_DB" sh -c 'psql -qAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"'; }
dst() { docker compose exec -T db psql -qAt -v ON_ERROR_STOP=1 -U preview -d garmin_preview; }

OWNER=$(echo "SELECT id FROM \"user\" WHERE $OWNER_SQL" | src)
case $OWNER in ''|*[!0-9]*) echo "expected exactly one owner"; exit 1;; esac

# Logins, emailed links, phone subscriptions and Garmin hand-offs stay behind.
TABLES=$(src <<SQL
SELECT c.table_name || '|' || string_agg(quote_ident(c.column_name), ',' ORDER BY ordinal_position)
FROM information_schema.columns c JOIN information_schema.tables t USING (table_schema, table_name)
WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
  AND (table_name = 'user' OR table_name IN (SELECT table_name FROM information_schema.columns WHERE column_name = 'user_id'))
  AND table_name NOT IN ('auth_token','web_session','web_signup','push_subscription','garmin_token_handoff','goal_race','user_avatar')
GROUP BY c.table_name;
SQL
)

KEEP="web_signup web_session goal_race user_avatar"
WORK=$(mktemp -d); trap 'rm -rf "$WORK"' EXIT
{
  echo "BEGIN; SET LOCAL session_replication_role = replica;"
  for t in $KEEP; do echo "CREATE TEMP TABLE keep_$t AS SELECT * FROM $t;"; done
  echo "CREATE TEMP TABLE keep_choice AS SELECT id, gender_choice FROM \"user\";"
  # Every copied table is named: not all of them reference "user" (audit_event).
  echo "TRUNCATE $(cut -d'|' -f1 <<< "$TABLES" | sed 's/.*/"&"/' | paste -sd, -) CASCADE;"
  while IFS='|' read -r table cols; do
    key=user_id; [ "$table" = user ] && key=id
    echo "COPY \"$table\" ($cols) FROM stdin;"
    echo "COPY (SELECT $cols FROM \"$table\" WHERE $key = $OWNER) TO STDOUT;" | src
    echo '\.'
    echo "SELECT setval(pg_get_serial_sequence('\"$table\"','id'), (SELECT coalesce(max(id),1) FROM \"$table\"));"
  done <<< "$TABLES"
  for t in $KEEP; do echo "INSERT INTO $t SELECT * FROM keep_$t WHERE user_id = $OWNER;"; done
  echo "UPDATE \"user\" u SET gender_choice = coalesce(k.gender_choice, u.gender_choice) FROM keep_choice k WHERE k.id = u.id;"
  # Never a working Garmin token here.
  echo "UPDATE garmin_account SET encrypted_token = 'preview';"
  # Production may still hold Garmin's -1 for "not measured" (d3f5b7c9e1a4).
  for c in avg_stress_level max_stress_level avg_sleep_stress; do echo "UPDATE daily_metric SET $c = NULL WHERE $c < 0;"; done
  echo "COMMIT;"
} > "$WORK/data.sql"
dst < "$WORK/data.sql" 2>&1 >/dev/null | { grep -v "^NOTICE:" || true; }

# With this switch set the app treats Garmin as busy, and never calls it.
docker compose exec -T redis redis-cli set garmin-throttled 1 >/dev/null

# The last week's day view and the gender are read through production's own
# session (its database, lock and token), so a refreshed token is saved there.
if [ "${SKIP_GARMIN:-}" != 1 ]; then
  docker run --rm -i --network "$PROD_NETWORK" --env-file "$PROD_DIR/.env" garmin-preview-worker \
    python - "$OWNER" < garmin_days.py > "$WORK/days.json"
  docker compose run --rm -T -v "$PWD/store_days.py:/store_days.py:ro" -e PYTHONPATH=/code worker \
    python /store_days.py "$OWNER" < "$WORK/days.json"
fi
echo "copied: $(echo 'SELECT count(*) || $$ member, $$ || (SELECT count(*) FROM activity) || $$ workouts, $$ || (SELECT count(*) FROM daily_metric) || $$ days$$ FROM "user"' | dst)"
