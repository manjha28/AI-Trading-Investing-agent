#!/usr/bin/env bash
# Run ON THE SERVER, from anywhere:   bash /opt/nexus/repo/deploy/vm/build-engine-replay.sh [--workers N]
# (or from the Codespace: ssh -i ~/.ssh/nexus_vm user@address 'bash /opt/nexus/repo/deploy/vm/build-engine-replay.sh')
#
# The wider engine model 0.3, end to end, in the background (log: /opt/nexus/engine_history/build.log):
#   1. waits while the multibagger history build is still running (both call NSE; one at a time keeps NSE's pace polite)
#   2. downloads NSE's daily prices and delivery files since 2011 into /opt/nexus/engine_history (about 8,000 requests, about 5 hours; kept, so a rerun carries on)
#   3. copies the last 200 days of delivery shares for tracked stocks into the app's delivery table (from the downloaded files, no new requests)
#   4. replays the recommendation engine every 10 sessions since 2012 on the 500 most traded stocks of each date (a few hours; uses the multibagger history's yearly results if built)
#   5. prints the step-by-step test of each kind of input, trains, keeps the old model file as engine_v4_wide_model.v02.json, saves the new one and restarts the API
# Touches no orders, no broker. NSE_RESULTS_ENABLED is set for the download only; the API's own setting is unchanged.
set -euo pipefail
work=/opt/nexus/engine_history
mkdir -p "$work"
if pgrep -f "build_engine_history_nse.py|build_engine_replay.py|train_engine_replay.py" >/dev/null; then
  echo "A replay build is already running. Follow it with: tail -f $work/build.log"; exit 0
fi
extra=""; if [ $# -gt 0 ]; then extra=$(printf " %q" "$@"); fi
nohup bash -c "
set -uo pipefail
cd /opt/nexus/repo
c() { docker compose --env-file /opt/nexus/compose.env -f deploy/vm/docker-compose.yml \"\$@\"; }
while pgrep -f build_multibagger_history_nse.py >/dev/null; do echo \"== waiting for the multibagger build to finish \$(date -u +%FT%TZ)\"; sleep 900; done
echo \"== download started \$(date -u +%FT%TZ)\"
c run --rm -T -e NSE_RESULTS_ENABLED=true -v $work:/work api python scripts/build_engine_history_nse.py --cache /work/raw --out /work/data
rc=\$?; if [ \$rc -ne 0 ]; then echo \"== download stopped (exit \$rc): run this script again later to carry on\"; exit \$rc; fi
c run --rm -T -v $work:/work api python scripts/load_delivery_from_cache.py --cache /work/raw || echo \"== delivery copy skipped\"
fund=\"\"; if [ -f /opt/nexus/nse_history/csv/fundamentals.csv ]; then fund=\"--fundamentals /mb\"; fi
echo \"== replay started \$(date -u +%FT%TZ)\"
c run --rm -T -v $work:/work -v /opt/nexus/nse_history/csv:/mb:ro api python scripts/build_engine_replay.py --history /work/data --out /work/replay \$fund$extra
rc=\$?; if [ \$rc -ne 0 ]; then echo \"== replay stopped (exit \$rc): run this script again to carry on; nothing was trained\"; exit \$rc; fi
[ -f /opt/nexus/var/engine_v4_wide_model.json ] && cp -n /opt/nexus/var/engine_v4_wide_model.json /opt/nexus/var/engine_v4_wide_model.v02.json || true
c run --rm -T --user \"\$(id -u nexus):\$(id -g nexus)\" -v $work:/work -v /opt/nexus/var:/out api python scripts/train_engine_replay.py --replay /work/replay --experiments --out /out/engine_v4_wide_model.json && c restart api
echo \"== done \$(date -u +%FT%TZ): model 0.3 saved to /opt/nexus/var/engine_v4_wide_model.json and the API restarted\"
" >>"$work/build.log" 2>&1 &
echo "Started in the background. Follow it with: tail -f $work/build.log"
