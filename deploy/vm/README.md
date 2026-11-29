# Nexus on one Ubuntu VM

Four containers: `caddy` (HTTPS, built frontend, `/api` proxy), `api`, `lab`, `postgres`. **Safe by default**: unless `compose.env` says otherwise,
the API starts no background job and arms no order path (`jobs-off.env`) and the lab sits idle.

Shorthand used below (on the VM):

    cd /opt/nexus/repo
    c() { docker compose --env-file /opt/nexus/compose.env -f deploy/vm/docker-compose.yml "$@"; }

## Setup (once)
1. Ubuntu 24.04: updates, Docker Engine + compose plugin, `unattended-upgrades`, `rclone`, `postgresql-client-17`; SSH password login off.
   Ports 22/80/443 only (GCP: the VPC firewall rule; Contabo: `ufw`). Under 8 GB RAM add a 4 GB swapfile, swappiness 10.
2. `/opt/nexus/{pgdata,labdata,var,backups}`; `git clone` this repo to `/opt/nexus/repo`.
3. Copy `backend/app/services/var` (gitignored, required) to `/opt/nexus/var`.
4. Create `/opt/nexus/{.env,postgres.env,compose.env}`, mode 600: see `.env.example`.
5. Cron for the `nexus` user (`crontab -e`; the VM clock is UTC):

       */5 * * * * /opt/nexus/repo/deploy/vm/duckdns.sh
       0 21 * * *  /opt/nexus/repo/deploy/vm/backup.sh >> /opt/nexus/backups/backup.log 2>&1

## Deploy
From the Codespace, after pushing: `NEXUS_VM=nexus@<VM address> deploy/vm/deploy.sh <name>.duckdns.org [branch]` (SSH key `~/.ssh/nexus_vm`, or `NEXUS_KEY`).

## Backup and restore
`backup.sh` keeps 7 daily and 4 weekly dumps plus 2 weekly lab tars, and copies them to R2 once `~/.config/rclone/rclone.conf` exists (see
`rclone.conf.template`). Restore (this REPLACES the VM database):

    c stop api
    c exec -T postgres sh -c 'dropdb --force -U "$POSTGRES_USER" "$POSTGRES_DB" && createdb -U "$POSTGRES_USER" "$POSTGRES_DB"'
    c exec -T postgres sh -c 'pg_restore --no-owner --no-privileges --exit-on-error -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < nexus.dump
    c up -d api

## Cutover (only on the owner's OK, outside market hours)
Rule: never two copies running jobs. Each database has its own leader lock, so the lock does NOT protect against that.

Before: the VM IP is Dhan's secondary static IP (and on the Delta key whitelist); pages checked on the VM URL; speed gate passed.
Do not "reconnect Dhan" on the VM before cutover: a new token can end the session Fly is using.

1. Owner confirms no live Delta position or open order is held.
2. `fly scale count 0 -a finbyte-nexus-api` and `fly scale count 0 -a finbyte-delta-lab`. Destroy nothing. (The lab volume cannot be read while its machine is stopped: copy `/data` BEFORE stopping the lab.)
3. Fresh `pg_dump -Fc` from Managed Postgres and fresh lab `/data`; restore on the VM; compare row counts.
4. Put the production settings in `/opt/nexus/.env` (Fly's values, including `DELTA_API_KEY` / `DELTA_API_SECRET`, the live flags and every `*_ENABLED` flag).
5. In `/opt/nexus/compose.env` set `JOBS_ENV=/dev/null` and `LAB_COMMAND=python -m app.delta_lab.lab_service`, then `c up -d`.
6. Check healthz, login with 2FA, daily report, Dhan sync, Market watch websockets, and `select * from pg_locks where locktype='advisory'` (one lock, held by the VM).

## Rollback (5 minutes)
`c stop api lab` on the VM, then `fly scale count 1 -a finbyte-nexus-api` and `fly scale count 1 -a finbyte-delta-lab`. Fly's database was not
touched, so it resumes from its pre-cutover state. Anything written on the VM after cutover is lost unless dumped back first: decide within a day.

## After 7 clean days
Destroying the Fly apps, volume, egress IP and (last, after a final dump) Managed Postgres needs the owner's OK for each.
