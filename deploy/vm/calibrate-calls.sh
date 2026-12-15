#!/usr/bin/env bash
# Run ON THE SERVER as the nexus user (not with sudo):   bash /opt/nexus/repo/deploy/vm/calibrate-calls.sh [--stocks 80] [--years 4] [--dry-run]
#
# Picks the locked-call settings per horizon from the stored daily bars (Dhan data already in the database) and saves them to the call_book_settings table; the app reads them
# at its next Daily report build. Runs in the background and logs to /opt/nexus/var/calibrate-calls.log. Reads the database, writes only call_book_settings, calls no broker,
# places no orders. Takes from a few minutes to about an hour, depending on how many stocks it replays. Safe to run again: each run replaces the previous settings.
set -euo pipefail
log=/opt/nexus/var/calibrate-calls.log
if pgrep -f "app.services.call_calibration" >/dev/null; then
  echo "A calibration is already running. Follow it with: tail -f $log"; exit 0
fi
extra=""; if [ $# -gt 0 ]; then extra=$(printf " %q" "$@"); fi
nohup bash -c "
set -uo pipefail
cd /opt/nexus/repo
echo \"== calibration started \$(date -u +%FT%TZ)\"
docker compose --env-file /opt/nexus/compose.env -f deploy/vm/docker-compose.yml run --rm -T api python -m app.services.call_calibration$extra
rc=\$?
echo \"== finished \$(date -u +%FT%TZ) (exit \$rc)\"
" >>"$log" 2>&1 &
echo "Started in the background. Follow it with: tail -f $log"
