#!/usr/bin/env bash
#
# The server's own health check, every 10 minutes from a systemd timer
# (scripts/install-healthcheck.sh). Alerts the owner in Telegram.
#
# Runs on the host, not in a container, so it still speaks when the app
# cannot: a stopped container, a dead worker, a full disk, a missed backup.
# The app checks what only it can see (services/health.py); this script
# watches that check's heartbeat, so the two cover each other.
#
# A new problem is sent at once, a lasting one again every REPEAT_HOURS, and
# one that clears sends "resolved". State is a small file per problem.
#
# Run by hand with:  ~/garmin-ai/scripts/healthcheck.sh
# Dry run (print, don't send):  DRY_RUN=1 ~/garmin-ai/scripts/healthcheck.sh

set -uo pipefail

PROJECT_DIR="${PROJECT_DIR:-$HOME/garmin-ai}"
BACKUP_DIR="${BACKUP_DIR:-$HOME/backups}"
STATE_DIR="${STATE_DIR:-$HOME/.garmin-ai/health}"
COMPOSE_FILE="docker-compose.prod.yml"
DISK_LIMIT_PERCENT="${DISK_LIMIT_PERCENT:-85}"
MEMORY_MIN_MB="${MEMORY_MIN_MB:-200}"
BACKUP_MAX_HOURS="${BACKUP_MAX_HOURS:-26}"
HEARTBEAT_MAX_MINUTES="${HEARTBEAT_MAX_MINUTES:-40}"
ERRORS_PER_RUN_LIMIT="${ERRORS_PER_RUN_LIMIT:-10}"
REPEAT_HOURS="${REPEAT_HOURS:-12}"
SERVICES="db redis api webapp bot worker worker_coach beat caddy"

cd "$PROJECT_DIR" || exit 1
mkdir -p "$STATE_DIR" && chmod 700 "$STATE_DIR"

# Only the two values needed, read without sourcing the whole .env into
# this shell, and never printed.
env_value() { grep -m1 "^$1=" .env | cut -d= -f2- | tr -d '"'"'"; }
BOT_TOKEN="$(env_value TELEGRAM_BOT_TOKEN)"
CHAT_ID="$(env_value ADMIN_CHAT_ID)"
DOMAIN="$(env_value MINIAPP_DOMAIN)"
DOMAIN="${DOMAIN:-garmin-ai.duckdns.org}"

compose() { docker compose -f "$COMPOSE_FILE" "$@" </dev/null; }
now=$(date +%s)

send() {
    if [ -n "${DRY_RUN:-}" ] || [ -z "$BOT_TOKEN" ] || [ -z "$CHAT_ID" ]; then
        echo "ALERT: $1"
        return 0
    fi
    # The token goes in a config read from stdin, not on the command line,
    # where any user on the host could see it in the process list.
    local code
    code=$(printf 'url = "https://api.telegram.org/bot%s/sendMessage"\n' "$BOT_TOKEN" |
        curl -sS -m 20 -o /dev/null -w '%{http_code}' -K - \
            --data-urlencode "chat_id=$CHAT_ID" --data-urlencode "text=🖥 שרת: $1")
    [ "$code" = "200" ]
}

# --- the checks: each prints "key|text" for a problem ---------------------

check() {
    local used avail
    used=$(df --output=pcent / | tail -1 | tr -dc '0-9')
    [ "$used" -ge "$DISK_LIMIT_PERCENT" ] && echo "disk|⚠️ הדיסק מלא ב־ ${used}% (סף ${DISK_LIMIT_PERCENT}%)."

    avail=$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo)
    [ "$avail" -lt "$MEMORY_MIN_MB" ] && echo "memory|⚠️ נשאר מעט זיכרון פנוי: ${avail}MB."

    local newest age_h
    newest=$(find "$BACKUP_DIR" -maxdepth 1 -name 'garmin_ai-*.enc' -printf '%T@\n' 2>/dev/null | sort -n | tail -1)
    if [ -z "$newest" ]; then
        echo "backup|⚠️ אין אף גיבוי ב־ $BACKUP_DIR."
    else
        age_h=$(( (now - ${newest%.*}) / 3600 ))
        [ "$age_h" -ge "$BACKUP_MAX_HOURS" ] && echo "backup|⚠️ הגיבוי האחרון בן ${age_h} שעות."
    fi
    systemctl is-failed --quiet garmin-backup.service && echo "backup_failed|⚠️ הגיבוי הלילי נכשל. פרטים: journalctl -u garmin-backup."

    local running service down=""
    running=" $(compose ps --status running --format '{{.Service}}' | tr '\n' ' ') "
    for service in $SERVICES; do
        case "$running" in *" $service "*) ;; *) down="$down $service" ;; esac
    done
    [ -n "$down" ] && echo "down|🚨 שירותים לא רצים:$down."

    local code
    code=$(curl -s -o /dev/null -m 15 -w '%{http_code}' "https://$DOMAIN/")
    [ "$code" != "200" ] && echo "site|🚨 האתר לא עונה כרגיל (קוד $code)."

    local beat
    beat=$(compose exec -T redis redis-cli --raw get health:heartbeat 2>/dev/null | tr -dc '0-9')
    if [ -z "$beat" ] || [ $(( (now - beat) / 60 )) -ge "$HEARTBEAT_MAX_MINUTES" ]; then
        echo "heartbeat|🚨 בדיקת הבריאות של האפליקציה לא רצה מעל ${HEARTBEAT_MAX_MINUTES} דקות: ה־ worker או ה־ beat תקועים."
    fi

    local errors
    errors=$(compose logs --since 10m bot worker worker_coach webapp api 2>&1 | grep -c 'Traceback')
    [ "$errors" -ge "$ERRORS_PER_RUN_LIMIT" ] && echo "errors|⚠️ ${errors} שגיאות בלוגים ב־ 10 הדקות האחרונות. בדוק: docker compose logs --since 15m."
}

label() {
    case "$1" in
        disk) echo "דיסק" ;; memory) echo "זיכרון" ;; backup|backup_failed) echo "גיבוי" ;;
        down) echo "שירותים" ;; site) echo "האתר" ;; heartbeat) echo "בדיקת האפליקציה" ;;
        errors) echo "שגיאות בלוגים" ;; *) echo "$1" ;;
    esac
}

# --- alert on change -------------------------------------------------------

current=""
while IFS='|' read -r key text; do
    [ -z "$key" ] && continue
    current="$current $key "
    file="$STATE_DIR/$key"
    if [ ! -f "$file" ]; then
        send "$text" && echo "$now $now" > "$file"
    else
        read -r since last < "$file"
        if [ $(( now - last )) -ge $(( REPEAT_HOURS * 3600 )) ]; then
            send "🔁 עדיין: $text" && echo "$since $now" > "$file"
        fi
    fi
done < <(check)

for file in "$STATE_DIR"/*; do
    [ -f "$file" ] || continue
    key=$(basename "$file")
    case "$current" in *" $key "*) continue ;; esac
    read -r since _ < "$file"
    send "✅ נפתר: $(label "$key") (אחרי $(( (now - since) / 60 )) דקות)." && rm -f "$file"
done
exit 0
