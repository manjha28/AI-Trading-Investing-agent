#!/usr/bin/env bash
# Run from the Codespace after deploying: NEXUS_VM=user@address deploy/vm/engine-wide-experiments.sh
# Prints how each step of the engine v4 wider model scores on the server's own stored bars (read-only against the database). Writes no model, restarts
# nothing, places no orders, calls no broker. Train with train-engine-wide.sh afterwards if a step passes.
set -euo pipefail
vm=${NEXUS_VM:?set NEXUS_VM=user@address}
key=${NEXUS_KEY:-$HOME/.ssh/nexus_vm}
ssh -i "$key" "$vm" 'bash -s' <<'REMOTE'
set -euo pipefail
cd /opt/nexus/repo
c() { docker compose --env-file /opt/nexus/compose.env -f deploy/vm/docker-compose.yml "$@"; }
c run --rm -T api python scripts/engine_wide_experiments.py
REMOTE
