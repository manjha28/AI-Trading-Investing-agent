#!/usr/bin/env bash
# Points the DuckDNS record at VM_IP. Cron: every 5 minutes. The token is passed on stdin so it never shows in the process list.
set -euo pipefail
get() { sed -n "s/^$1=//p" /opt/nexus/compose.env | head -1; }
domain=$(get DUCKDNS_DOMAIN); token=$(get DUCKDNS_TOKEN); ip=$(get VM_IP)
[ -n "$domain" ] && [ -n "$token" ] && [ -n "$ip" ] || exit 0
reply=$(printf 'url = "https://www.duckdns.org/update?domains=%s&token=%s&ip=%s"\n' "$domain" "$token" "$ip" | curl -fsS -m 30 -K -)
[ "$reply" = OK ] || { echo "duckdns update failed" >&2; exit 1; }
