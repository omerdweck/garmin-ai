#!/usr/bin/env bash
#
# The server's own health check, every 10 minutes from a systemd timer
# (scripts/install-healthcheck.sh).
#
# Runs on the host, not in a container, so it still sees what the app cannot:
# a stopped container, a dead worker, a full disk, a missed backup. The app
# checks what only it can see (services/health.py); this script watches that
# check's heartbeat, so the two cover each other.
#
# Each run hands one reading of the server and the problems it found to the
# app (app/ops/server_report.py), which keeps them for the owner's dashboard
# and pushes critical ones to the admins' phones. Nothing goes to Telegram.
#
# If the app can't take the report (the worker or the database is down) for
# UNREACHABLE_MINUTES, one notice goes straight to the admins' phones from a
# fresh container (app/ops/fallback_push.py), using the push addresses the
# last good run left here - then again every REPEAT_HOURS, and once when the
# app is back.
#
# Run by hand with:  ~/garmin-ai/scripts/healthcheck.sh
# Dry run (print the report, send nothing):  DRY_RUN=1 ~/garmin-ai/scripts/healthcheck.sh

set -uo pipefail

PROJECT_DIR="${PROJECT_DIR:-$HOME/garmin-ai}"
BACKUP_DIR="${BACKUP_DIR:-$HOME/backups}"
STATE_DIR="${STATE_DIR:-$HOME/.garmin-ai/health}"
COMPOSE_FILE="docker-compose.prod.yml"
DISK_LIMIT_PERCENT="${DISK_LIMIT_PERCENT:-85}"
DISK_CRITICAL_PERCENT="${DISK_CRITICAL_PERCENT:-90}"
MEMORY_MIN_MB="${MEMORY_MIN_MB:-200}"
BACKUP_MAX_HOURS="${BACKUP_MAX_HOURS:-26}"
HEARTBEAT_MAX_MINUTES="${HEARTBEAT_MAX_MINUTES:-40}"
ERRORS_PER_RUN_LIMIT="${ERRORS_PER_RUN_LIMIT:-10}"
UNREACHABLE_MINUTES="${UNREACHABLE_MINUTES:-15}"
REPEAT_HOURS="${REPEAT_HOURS:-12}"
SERVICES="db redis api webapp bot worker worker_coach worker_chat beat caddy"

cd "$PROJECT_DIR" || exit 1
mkdir -p "$STATE_DIR" && chmod 700 "$STATE_DIR"
umask 077
SUBS_FILE="$STATE_DIR/subs.json"
UNREACHABLE_FILE="$STATE_DIR/unreachable"

env_value() { grep -m1 "^$1=" .env | cut -d= -f2- | tr -d '"'"'"; }
DOMAIN="$(env_value MINIAPP_DOMAIN)"
DOMAIN="${DOMAIN:-garmin-ai.duckdns.org}"

compose() { docker compose -f "$COMPOSE_FILE" "$@"; }
now=$(date +%s)
json_text() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }

# --- the reading, and the problems: "key|severity|text" lines -------------

disk_used=$(df --output=pcent / | tail -1 | tr -dc '0-9')
mem_total=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
mem_avail=$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo)
load1=$(cut -d' ' -f1 /proc/loadavg)
cpus=$(nproc)

newest=$(find "$BACKUP_DIR" -maxdepth 1 -name 'garmin_ai-*.enc' -printf '%T@\n' 2>/dev/null | sort -n | tail -1)
backup_age_h="null"
[ -n "$newest" ] && backup_age_h=$(( (now - ${newest%.*}) / 3600 ))

running=" $(compose ps --status running --format '{{.Service}}' </dev/null | tr '\n' ' ') "
services_total=0 services_up=0 down=""
for service in $SERVICES; do
    services_total=$((services_total + 1))
    case "$running" in *" $service "*) services_up=$((services_up + 1)) ;; *) down="$down $service" ;; esac
done

site_code=$(curl -s -o /dev/null -m 15 -w '%{http_code}' "https://$DOMAIN/")
site_ok=false
[ "$site_code" = "200" ] && site_ok=true

errors=$(compose logs --since 10m bot worker worker_coach worker_chat webapp api </dev/null 2>&1 | grep -c 'Traceback')
commit=$(git rev-parse --short HEAD 2>/dev/null || echo "")

problems() {
    if [ "$disk_used" -ge "$DISK_CRITICAL_PERCENT" ]; then
        echo "disk|critical|🚨 הדיסק כמעט מלא: ${disk_used}%."
    elif [ "$disk_used" -ge "$DISK_LIMIT_PERCENT" ]; then
        echo "disk|warning|⚠️ הדיסק מלא ב־ ${disk_used}% (סף ${DISK_LIMIT_PERCENT}%)."
    fi
    [ "$mem_avail" -lt "$MEMORY_MIN_MB" ] && echo "memory|warning|⚠️ נשאר מעט זיכרון פנוי: ${mem_avail}MB."

    if [ -z "$newest" ]; then
        echo "backup|critical|🚨 אין אף גיבוי ב־ $BACKUP_DIR."
    elif [ "$backup_age_h" -ge "$BACKUP_MAX_HOURS" ]; then
        echo "backup|critical|🚨 הגיבוי האחרון בן ${backup_age_h} שעות."
    fi
    systemctl is-failed --quiet garmin-backup.service &&
        echo "backup_failed|critical|🚨 הגיבוי הלילי נכשל. פרטים: journalctl -u garmin-backup."

    [ -n "$down" ] && echo "down|critical|🚨 שירותים לא רצים:$down."
    [ "$site_ok" = false ] && echo "site|critical|🚨 האתר לא עונה כרגיל (קוד $site_code)."

    local beat
    beat=$(compose exec -T redis redis-cli --raw get health:heartbeat </dev/null 2>/dev/null | tr -dc '0-9')
    # A deploy starts Redis empty. Until the app's next check there is no
    # heartbeat, so count from when Redis started; no start time counts as late.
    if [ -z "$beat" ]; then
        local started
        started=$(docker inspect -f '{{.State.StartedAt}}' "$(compose ps -q redis </dev/null)" 2>/dev/null)
        beat=0
        [ -n "$started" ] && beat=$(date -d "$started" +%s)
    fi
    if [ $(( (now - beat) / 60 )) -ge "$HEARTBEAT_MAX_MINUTES" ]; then
        echo "heartbeat|critical|🚨 בדיקת הבריאות של האפליקציה לא רצה מעל ${HEARTBEAT_MAX_MINUTES} דקות: ה־ worker או ה־ beat תקועים."
    fi

    [ "$errors" -ge "$ERRORS_PER_RUN_LIMIT" ] &&
        echo "errors|warning|⚠️ ${errors} שגיאות בלוגים ב־ 10 הדקות האחרונות."
    return 0
}

found="$(problems)"
items="" critical=""
while IFS='|' read -r key severity text; do
    [ -z "$key" ] && continue
    items="$items${items:+,}{\"key\":\"$key\",\"severity\":\"$severity\",\"text\":\"$(json_text "$text")\"}"
    [ "$severity" = critical ] && critical="$critical $text"
done <<< "$found"

report=$(printf '{"sample":{"load1":%s,"cpu_count":%s,"mem_used_pct":%s,"disk_used_pct":%s,"services_up":%s,"services_total":%s,"site_ok":%s,"error_lines":%s,"backup_age_h":%s,"commit":"%s"},"problems":[%s]}' \
    "$load1" "$cpus" "$(( (mem_total - mem_avail) * 100 / mem_total ))" "$disk_used" \
    "$services_up" "$services_total" "$site_ok" "$errors" "$backup_age_h" "$(json_text "$commit")" "$items")

if [ -n "${DRY_RUN:-}" ]; then
    echo "$report"
    exit 0
fi

# --- hand it to the app; if it can't take it, the fallback ----------------

# Per-problem files from the Telegram version of this script.
find "$STATE_DIR" -maxdepth 1 -type f ! -name subs.json ! -name unreachable ! -name report.err -delete

fallback() {
    # $1: the notice. $2: "exec" when the worker runs, "run" for a fresh container.
    [ -s "$SUBS_FILE" ] || return 1
    local subs how=(exec -T)
    [ "$2" = run ] && how=(run --rm --no-deps -T)
    subs=$(cat "$SUBS_FILE")
    printf '{"text":"%s",%s' "$(json_text "$1")" "${subs#\{}" |
        compose "${how[@]}" worker python -m app.ops.fallback_push >/dev/null 2>>"$STATE_DIR/report.err"
}

if answer=$(printf '%s' "$report" | compose exec -T worker python -m app.ops.server_report 2>"$STATE_DIR/report.err"); then
    printf '%s' "$answer" > "$SUBS_FILE"
    if [ -f "$UNREACHABLE_FILE" ]; then
        read -r since pushed < "$UNREACHABLE_FILE"
        [ "$pushed" != 0 ] && fallback "✅ השרת חזר לדווח לאפליקציה אחרי $(( (now - since) / 60 )) דקות." exec
        rm -f "$UNREACHABLE_FILE"
    fi
    exit 0
fi

[ -f "$UNREACHABLE_FILE" ] || echo "$now 0" > "$UNREACHABLE_FILE"
read -r since pushed < "$UNREACHABLE_FILE"
minutes=$(( (now - since) / 60 ))
if [ "$minutes" -ge "$UNREACHABLE_MINUTES" ] && { [ "$pushed" = 0 ] || [ $(( now - pushed )) -ge $(( REPEAT_HOURS * 3600 )) ]; }; then
    notice="🚨 השרת לא מצליח לדווח לאפליקציה כבר $minutes דקות.${critical:- בדוק את השרת.}"
    fallback "$notice" run && echo "$since $now" > "$UNREACHABLE_FILE"
fi
exit 0
