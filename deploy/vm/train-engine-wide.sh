#!/usr/bin/env bash
# Run from the Codespace after deploying: NEXUS_VM=user@address deploy/vm/train-engine-wide.sh
# Trains the engine v4 wider model on the server from the stored daily bars (read-only against the database), saves it to /opt/nexus/var (where the app
# reads it, and which every deploy copies into the image), then restarts the API so the next research report uses it. Places no orders, calls no broker.
set -euo pipefail
vm=${NEXUS_VM:?set NEXUS_VM=user@address}
key=${NEXUS_KEY:-$HOME/.ssh/nexus_vm}
ssh -i "$key" "$vm" 'bash -s' <<'REMOTE'
set -euo pipefail
cd /opt/nexus/repo
c() { docker compose --env-file /opt/nexus/compose.env -f deploy/vm/docker-compose.yml "$@"; }
c run --rm -T --user "$(id -u nexus):$(id -g nexus)" -v /opt/nexus/var:/out api python scripts/train_engine_v4_wide.py --out /out/engine_v4_wide_model.json
c restart api
echo "API restarted with the new model"
REMOTE
