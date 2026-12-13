#!/usr/bin/env bash
# Run ON THE SERVER, from anywhere:   bash /opt/nexus/repo/deploy/vm/build-ipo-history.sh [options for the builder, e.g. --start-year 2015]
#   first, to see what NSE returns:   bash /opt/nexus/repo/deploy/vm/build-ipo-history.sh --probe [SYMBOL]
#   open and upcoming issues now:     bash /opt/nexus/repo/deploy/vm/build-ipo-history.sh --refresh-open   (runs in the foreground)
#   listing prices as traded on NSE:  bash /opt/nexus/repo/deploy/vm/build-ipo-history.sh --listings   (re-checks every stored listing against NSE's daily file, then retrains)
#   read the filed drafts (DRHPs):    bash /opt/nexus/repo/deploy/vm/build-ipo-history.sh --read-drafts 100   (newest filing first; the IPO watch also reads a few every 3 hours)
#   Chittorgarh, see what it gives:   bash /opt/nexus/repo/deploy/vm/build-ipo-history.sh --chittorgarh-probe 2025   (runs in the foreground)
#   one issue's documents again:      bash /opt/nexus/repo/deploy/vm/build-ipo-history.sh --reread FIBE   (runs in the foreground, prints what was found)
#   day-wise bids of past issues:     bash /opt/nexus/repo/deploy/vm/build-ipo-history.sh --chittorgarh 2023-2026   (free subscription articles; kept only where the final day matches NSE)
# (or from the Codespace: ssh -i ~/.ssh/nexus_vm user@address 'bash /opt/nexus/repo/deploy/vm/build-ipo-history.sh')
#
# Builds the IPO analyser's history (past mainboard issues, their closing category bids, offer documents read by code, listing-day and day-30 prices as traded, from NSE's daily file, with Dhan's candles to find the dates) into the database,
# trains the apply-or-skip model and saves it to /opt/nexus/var/ipo_model.json (which the app reads first), then restarts the API.
# Runs in the background and logs to /opt/nexus/ipo_history/build.log. Polite to NSE (one request every 2.2 s or more, stops after 5 failures in a row). Every download is kept
# in /opt/nexus/ipo_history/raw, so running this again carries on where it left off. IPO_NSE_ENABLED is set for this one run only. Places no orders, applies for nothing.
set -euo pipefail
work=/opt/nexus/ipo_history
mkdir -p "$work"
cd /opt/nexus/repo
c() { docker compose --env-file /opt/nexus/compose.env -f deploy/vm/docker-compose.yml "$@"; }
if [ "${1:-}" = "--probe" ] || [ "${1:-}" = "--refresh-open" ] || [ "${1:-}" = "--chittorgarh-probe" ] || [ "${1:-}" = "--reread" ]; then
  c run --rm -T -e IPO_NSE_ENABLED=true -e IPO_RAW_DIR=/work/raw -v $work:/work api python scripts/build_ipo_history.py "$@"
  exit 0
fi
if pgrep -f build_ipo_history.py >/dev/null; then
  echo "A build is already running. Follow it with: tail -f $work/build.log"; exit 0
fi
extra=""; if [ $# -gt 0 ]; then extra=$(printf " %q" "$@"); fi
nohup bash -c "
set -uo pipefail
cd /opt/nexus/repo
c() { docker compose --env-file /opt/nexus/compose.env -f deploy/vm/docker-compose.yml \"\$@\"; }
echo \"== build started \$(date -u +%FT%TZ)\"
c run --rm -T --user \"\$(id -u nexus):\$(id -g nexus)\" -e IPO_NSE_ENABLED=true -e IPO_RAW_DIR=/work/raw -v $work:/work -v /opt/nexus/var:/out api python scripts/build_ipo_history.py --out /out/ipo_model.json$extra
rc=\$?
if [ \$rc -ne 0 ]; then echo \"== build stopped (exit \$rc): run this script again later to carry on\"; exit \$rc; fi
c restart api
echo \"== done \$(date -u +%FT%TZ): model saved to /opt/nexus/var/ipo_model.json and the API restarted\"
" >>"$work/build.log" 2>&1 &
echo "Started in the background. Follow it with: tail -f $work/build.log"
