#!/usr/bin/env bash
#
# Rotate the scheduled-runner live log using logrotate (per-user, custom state).
#
# The live runner appends to the fixed path via cron:
#   ... >> logs/scheduled_runner_v20261130_final.log 2>&1
# so we use copytruncate to keep the path/inode stable for the next run.
# Scheduled on Saturday (cron runs Mon-Fri only) => no concurrent writer.
#
set -euo pipefail

REPO_DIR="/home/ubuntu/projects/gemini_ai"
LOG_DIR="$REPO_DIR/logs"
LOG_FILE="$LOG_DIR/scheduled_runner_v20261130_final.log"
STATE_FILE="$LOG_DIR/.logrotate_runner.state"
LOGROTATE_BIN="/usr/sbin/logrotate"

# weekly rotation, keep 8 weeks (~2 months), compress archives immediately
CONF_FILE="$(mktemp "${TMPDIR:-/tmp}/rotate_runner.XXXXXX.conf")"
trap 'rm -f "$CONF_FILE"' EXIT

cat > "$CONF_FILE" <<EOF
$LOG_FILE {
    weekly
    rotate 8
    compress
    missingok
    notifempty
    copytruncate
    dateext
    dateformat -%Y%m%d
}
EOF

"$LOGROTATE_BIN" -s "$STATE_FILE" "$CONF_FILE"
