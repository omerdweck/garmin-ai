#!/usr/bin/env bash
# Lets the preview be opened at its own address, for whoever has the link.
#   preview/publish.sh         on
#   preview/publish.sh off     off
# No production file changes: the running Caddy is given an extra site in
# memory. A production deploy recreates Caddy and so also turns this off.
set -euo pipefail
cd "$(dirname "$0")"
CADDY=${PROD_CADDY:-garmin-ai-caddy-1}
NET=garmin-preview_edge
if [ "${1:-on}" = off ]; then
  docker exec "$CADDY" caddy reload --config /etc/caddy/Caddyfile
  docker network disconnect "$NET" "$CADDY" 2>/dev/null || true
  echo "preview is closed"; exit 0
fi
. ./.env
docker network inspect "$NET" --format '{{range .Containers}}{{.Name}} {{end}}' | grep -qw "$CADDY" || docker network connect "$NET" "$CADDY"
sed -e "s/__KEY__/$PREVIEW_KEY/g" -e "s/__HOST__/$PREVIEW_HOST/g" Caddyfile.edge \
  | docker exec -i "$CADDY" sh -c 'umask 077; cat > /tmp/preview.Caddyfile'
docker exec "$CADDY" caddy validate --config /tmp/preview.Caddyfile >/dev/null 2>&1 || { echo "bad config, nothing changed"; exit 1; }
docker exec "$CADDY" caddy reload --config /tmp/preview.Caddyfile
echo "https://$PREVIEW_HOST/?key=$PREVIEW_KEY"
