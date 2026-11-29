#!/usr/bin/env bash
# Run from the Codespace: deploy/vm/deploy.sh <name>.duckdns.org [branch, default main]. Deploys what is PUSHED, not the working tree.
set -euo pipefail
host=${1:?usage: deploy.sh <name>.duckdns.org [branch]}
branch=${2:-main}
vm=${NEXUS_VM:?set NEXUS_VM=user@address}
key=${NEXUS_KEY:-$HOME/.ssh/nexus_vm}
ssh -i "$key" "$vm" "bash -s -- '$branch'" <<'REMOTE'
set -euo pipefail
cd /opt/nexus/repo
git fetch -q origin "$1"
git checkout -q "$1"
git pull -q --ff-only origin "$1"
# services/var is gitignored but the app imports it: the image build fails without it
mkdir -p backend/app/services/var
cp -a /opt/nexus/var/. backend/app/services/var/
c() { docker compose --env-file /opt/nexus/compose.env -f deploy/vm/docker-compose.yml "$@"; }
c build
c up -d
git log -1 --format='deployed %h %s'
REMOTE
for _ in $(seq 36); do
  curl -fsS -m 5 "https://$host/api/v1/healthz" >/dev/null 2>&1 && { echo "healthy: https://$host"; exit 0; }
  sleep 5
done
echo "NOT healthy after 3 minutes: https://$host/api/v1/healthz" >&2
exit 1
