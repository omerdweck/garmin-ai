#!/usr/bin/env bash
#
# The only thing GitHub's deploy key may run on this server. The key's line in
# ~/.ssh/authorized_keys pins it here, whatever command the caller asks for:
#   restrict,command="/home/garmin/garmin-ai/scripts/deploy-from-github.sh" ssh-ed25519 AAAA... github-deploy
#
# The caller sends one thing, the commit that was approved. It is deployed
# only if it is what main points to right now.
#
# The repository is public, and so are its workflow logs: the full output
# stays in a file here, and the caller gets one line.

set -euo pipefail

cd "$(dirname "$0")/.."
APPROVED="${SSH_ORIGINAL_COMMAND:-}"
LOG_DIR="$HOME/deploy-logs"

if ! [[ "$APPROVED" =~ ^[0-9a-f]{40}$ ]]; then
    echo "refused: expected a full commit id"
    exit 1
fi

umask 077
mkdir -p "$LOG_DIR"
exec 9> "$LOG_DIR/lock"
flock -n 9 || { echo "refused: another deploy is running"; exit 1; }

LOG="$LOG_DIR/$(date +%Y%m%d-%H%M%S).log"
if ! git fetch -q origin main 2> "$LOG"; then
    echo "failed: could not reach GitHub"
    exit 1
fi
if [ "$(git rev-parse origin/main)" != "$APPROVED" ]; then
    echo "refused: main has moved since this was approved"
    exit 1
fi

# 9>&-: containers and builds must not inherit the lock.
if scripts/deploy.sh >> "$LOG" 2>&1 9>&- && [ "$(git rev-parse HEAD)" = "$APPROVED" ]; then
    echo "deploy OK: ${APPROVED:0:7}"
else
    echo "DEPLOY FAILED: details on the server in $(basename "$LOG")"
    exit 1
fi
