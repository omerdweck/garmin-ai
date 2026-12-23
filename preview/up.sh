#!/usr/bin/env bash
# Builds and starts the preview, and fills it with the owner's data.
#   PROD_DIR=~/garmin-ai preview/up.sh
# Changes nothing in production. Publishing it is a separate step (publish.sh).
set -euo pipefail
cd "$(dirname "$0")"
PROD_DIR=${PROD_DIR:-$HOME/garmin-ai}
HOST=${PREVIEW_HOST:-preview.garmin-ai.duckdns.org}
SITE=${SITE_HOST:-garmin-ai.duckdns.org}
umask 077

if [ ! -f .env ]; then
  {
    echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)"
    echo "WEB_DB_PASSWORD=$(openssl rand -hex 24)"
    echo "PREVIEW_KEY=$(openssl rand -hex 16)"
    echo "PREVIEW_HOST=$HOST"
  } > .env
  {
    echo "SECRET_KEY=$(openssl rand -hex 32)"
    # A Fernet key is 32 random bytes in url-safe base64.
    echo "FERNET_KEY=$(openssl rand -base64 32 | tr '+/' '-_')"
    grep POSTGRES_PASSWORD .env
    echo "POSTGRES_USER=preview"
    echo "POSTGRES_DB=garmin_preview"
    echo "POSTGRES_HOST=db"
    echo "POSTGRES_PORT=5432"
    echo "REDIS_HOST=redis"
    echo "REDIS_PORT=6379"
    echo "MINIAPP_URL=https://$HOST"
    # Passkeys made on the real site belong to its domain and may be used
    # from a subdomain of it.
    echo "WEBAUTHN_RP_ID=$SITE"
    echo "WEBAUTHN_ORIGINS=https://$HOST"
    # The bot token only checks Telegram's signature, in webapp. The Claude
    # key lets the coach answer, in worker. No mail, push or Garmin keys.
    grep -E '^(TELEGRAM_BOT_TOKEN|TELEGRAM_BOT_USERNAME|ANTHROPIC_API_KEY|CLAUDE_MODEL|DAILY_MESSAGE_LIMIT|MONTHLY_COST_LIMIT_USD|WORKOUT_UPLOAD_SPORTS)=' "$PROD_DIR/.env"
  } > preview.env
fi

docker compose build
docker compose up -d --wait db redis
docker compose run --rm worker alembic upgrade head
. ./.env
docker compose exec -T db psql -q -U preview -d garmin_preview -v ON_ERROR_STOP=1 <<SQL
ALTER ROLE web_rw LOGIN PASSWORD '$WEB_DB_PASSWORD';
SQL
./refresh.sh
docker compose up -d --force-recreate web webapp worker
echo "preview is running"
