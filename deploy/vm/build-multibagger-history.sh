#!/usr/bin/env bash
# Run ON THE SERVER, from anywhere:   bash /opt/nexus/repo/deploy/vm/build-multibagger-history.sh [extra options for the builder, e.g. --start 2012-01-01]
# (or from the Codespace: ssh -i ~/.ssh/nexus_vm user@address 'bash /opt/nexus/repo/deploy/vm/build-multibagger-history.sh')
#
# Builds the multibagger scanner's long history from NSE's public files (daily bhavcopies, year-end results filings, the NIFTY 500 history) into /opt/nexus/nse_history,
# then trains the scanner on it and saves the model to /opt/nexus/var/multibagger_ml_model.json (which the app reads first), then restarts the API.
# Runs in the background and logs to /opt/nexus/nse_history/build.log. Polite to NSE (one request every 2.2 s or more, stops after 5 failures in a row). Every download is kept,
# so if it stops or the server restarts, running this again carries on where it left off. The first full run takes a day or more; later runs only fetch what is new.
# Touches no database, places no orders, calls no broker. NSE_RESULTS_ENABLED is set for this one run only; the API's own setting is unchanged.
set -euo pipefail
work=/opt/nexus/nse_history
mkdir -p "$work"
if pgrep -f build_multibagger_history_nse.py >/dev/null; then
  echo "A build is already running. Follow it with: tail -f $work/build.log"; exit 0
fi
extra=""; if [ $# -gt 0 ]; then extra=$(printf " %q" "$@"); fi
nohup bash -c "
set -uo pipefail
cd /opt/nexus/repo
c() { docker compose --env-file /opt/nexus/compose.env -f deploy/vm/docker-compose.yml \"\$@\"; }
echo \"== build started \$(date -u +%FT%TZ)\"
c run --rm -T -e NSE_RESULTS_ENABLED=true -v $work:/work api python scripts/build_multibagger_history_nse.py --cache /work/raw --out /work/csv$extra
rc=\$?
if [ \$rc -ne 0 ]; then echo \"== build stopped (exit \$rc): run this script again later to carry on; nothing was trained\"; exit \$rc; fi
c run --rm -T --user \"\$(id -u nexus):\$(id -g nexus)\" -v $work:/work -v /opt/nexus/var:/out api python scripts/train_multibagger_ml.py --csv /work/csv --write --out /out/multibagger_ml_model.json && c restart api
echo \"== done \$(date -u +%FT%TZ): model saved to /opt/nexus/var/multibagger_ml_model.json and the API restarted\"
" >>"$work/build.log" 2>&1 &
echo "Started in the background. Follow it with: tail -f $work/build.log"
