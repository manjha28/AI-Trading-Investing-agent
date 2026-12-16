#!/usr/bin/env bash
# Run from the Codespace after deploying: NEXUS_VM=user@address deploy/vm/ranking-experiment.sh [--horizons swing,positional]
# Prints whether a tree model that ranks stocks against each other passes its walk-forward test on the server's own stored data (read-only against the
# database). scikit-learn is installed only inside the throwaway container that runs the test, never in the app's image. Writes no model, restarts
# nothing, places no orders, calls no broker.
set -euo pipefail
vm=${NEXUS_VM:?set NEXUS_VM=user@address}
key=${NEXUS_KEY:-$HOME/.ssh/nexus_vm}
args="${*:-}"
ssh -i "$key" "$vm" "ARGS='$args' bash -s" <<'REMOTE'
set -euo pipefail
cd /opt/nexus/repo
c() { docker compose --env-file /opt/nexus/compose.env -f deploy/vm/docker-compose.yml "$@"; }
c run --rm -T api sh -c "pip install --quiet --no-cache-dir scikit-learn==1.9.1 && python scripts/ranking_experiment.py $ARGS"
REMOTE
