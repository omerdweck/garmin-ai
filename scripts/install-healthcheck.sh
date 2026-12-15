#!/usr/bin/env bash
#
# Installs the server health check (scripts/healthcheck.sh) as a systemd
# timer, every 10 minutes. Run once on the server:
#   sudo ~/garmin-ai/scripts/install-healthcheck.sh
#
# systemd rather than cron for the same reason as the backup: each run's
# result is in journalctl -u garmin-healthcheck.

set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
    echo "install-healthcheck.sh: must run as root (use sudo)" >&2
    exit 1
fi

RUN_AS="${SUDO_USER:-garmin}"
HOME_DIR="$(getent passwd "$RUN_AS" | cut -d: -f6)"

cat > /etc/systemd/system/garmin-healthcheck.service <<UNIT
[Unit]
Description=Garmin AI server health check
After=docker.service

[Service]
Type=oneshot
User=$RUN_AS
WorkingDirectory=$HOME_DIR/garmin-ai
ExecStart=$HOME_DIR/garmin-ai/scripts/healthcheck.sh
UNIT

cat > /etc/systemd/system/garmin-healthcheck.timer <<UNIT
[Unit]
Description=Run the Garmin AI health check every 10 minutes

[Timer]
# 20 minutes after boot: the app's check (every 15 minutes) has written its
# first heartbeat by then, so a reboot doesn't raise a false alarm.
OnBootSec=20min
OnUnitActiveSec=10min

[Install]
WantedBy=timers.target
UNIT

systemctl daemon-reload
systemctl enable --now garmin-healthcheck.timer

echo "--- timer installed ---"
systemctl list-timers garmin-healthcheck --no-pager
