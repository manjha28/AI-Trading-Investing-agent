#!/usr/bin/env bash
# Sends a Telegram message when the VM disk passes THRESHOLD percent (default 85), at most once a day. Reads TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID from /opt/nexus/.env.
# Cron (UTC): 0 */6 * * * /opt/nexus/repo/deploy/vm/disk-alert.sh >> /opt/nexus/backups/disk-alert.log 2>&1
set -euo pipefail
THRESHOLD="${THRESHOLD:-85}"
ENV_FILE="${ENV_FILE:-/opt/nexus/.env}"
STAMP="/opt/nexus/backups/.disk-alert-sent"
used=$(df --output=pcent / | tail -1 | tr -dc '0-9')
echo "$(date -u +%FT%TZ) disk used ${used}% (alert at ${THRESHOLD}%)"
[ "$used" -ge "$THRESHOLD" ] || exit 0
[ -f "$STAMP" ] && [ "$(date -u +%F)" = "$(cat "$STAMP")" ] && exit 0          # one message a day
token=$(grep -E '^TELEGRAM_BOT_TOKEN=' "$ENV_FILE" | head -1 | cut -d= -f2- | tr -d '"')
chat=$(grep -E '^TELEGRAM_CHAT_ID=' "$ENV_FILE" | head -1 | cut -d= -f2- | tr -d '"')
if [ -z "$token" ] || [ -z "$chat" ]; then echo "Telegram is not configured: no alert sent"; exit 1; fi
curl -fsS -m 20 "https://api.telegram.org/bot${token}/sendMessage" --data-urlencode "chat_id=${chat}" \
  --data-urlencode "text=FinByte Nexus VM: disk is ${used}% full. Free space or add disk before the database stops." >/dev/null
date -u +%F > "$STAMP"
echo "alert sent"
