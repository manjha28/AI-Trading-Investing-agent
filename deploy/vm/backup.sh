#!/usr/bin/env bash
# Nightly database dump (7 daily + 4 weekly), a weekly tar of the lab data, then a copy to Cloudflare R2. Cron: 21:00 UTC = 02:30 IST.
set -euo pipefail
umask 077
root=/opt/nexus/backups
mkdir -p "$root/daily" "$root/weekly" "$root/lab"
compose() { docker compose --env-file /opt/nexus/compose.env -f /opt/nexus/repo/deploy/vm/docker-compose.yml "$@"; }
day=$(date +%F)
tmp="$root/daily/.nexus-$day.part"
compose exec -T postgres sh -c 'pg_dump -Fc -U "$POSTGRES_USER" "$POSTGRES_DB"' > "$tmp"
mv "$tmp" "$root/daily/nexus-$day.dump"
if [ "$(date +%u)" = 7 ]; then
  cp "$root/daily/nexus-$day.dump" "$root/weekly/"
  # the recorder may be writing: a file that changed while being read is expected, not a failure
  tar -C /opt/nexus --warning=no-file-changed -czf "$root/lab/labdata-$day.tar.gz" labdata || [ $? = 1 ]
fi
prune() { ls -1t "$1" | tail -n +$(($2 + 1)) | while read -r f; do rm -f -- "$1/$f"; done; }
prune "$root/daily" 7
prune "$root/weekly" 4
prune "$root/lab" 2
if rclone listremotes 2>/dev/null | grep -qx 'r2:'; then
  rclone copy "$root" r2:nexus-backups --transfers 2
else
  echo "rclone remote 'r2' is not configured: the backup exists only on this VM" >&2
fi
echo "backup done $day"
