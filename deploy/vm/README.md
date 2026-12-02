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
       0 */6 * * * /opt/nexus/repo/deploy/vm/disk-alert.sh >> /opt/nexus/backups/disk-alert.log 2>&1

## Deploy
From the Codespace, after pushing: `NEXUS_VM=nexus@<VM address> deploy/vm/deploy.sh <name>.duckdns.org [branch, default main]` (SSH key `~/.ssh/nexus_vm`, or `NEXUS_KEY`).

## Backup and restore
`backup.sh` keeps 7 daily and 4 weekly dumps plus 2 weekly lab tars, and copies them to R2 once `~/.config/rclone/rclone.conf` exists (see
`rclone.conf.template`). Restore (this REPLACES the VM database):

    c stop api
    c exec -T postgres sh -c 'dropdb --force -U "$POSTGRES_USER" "$POSTGRES_DB" && createdb -U "$POSTGRES_USER" "$POSTGRES_DB"'
    c exec -T postgres sh -c 'pg_restore --no-owner --no-privileges --exit-on-error -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < nexus.dump
    c up -d api

## Production
Since 30 Nov 2026 this VM IS production (Fly.io was deleted). `compose.env` sets `JOBS_ENV=/dev/null` and the lab command, so every job runs.
Never start a second copy with jobs on: each database has its own leader lock, so the lock does NOT protect against that.

## Moving to another VM
1. Set up the new VM as above, with jobs off (leave `JOBS_ENV` and `LAB_COMMAND` unset). Add its IP to Dhan and to the Delta API key whitelist.
2. Check that no live position or order is open, then on the old VM: `c stop api lab`.
3. Run `backup.sh`; copy the dump, `/opt/nexus/labdata`, `/opt/nexus/var` and the env files across; restore as above; compare row counts.
4. Point DuckDNS at the new VM, set `JOBS_ENV` and `LAB_COMMAND`, then `c up -d`. Check healthz, login, Dhan sync, and one advisory lock.
Rollback: stop `api lab` on the new VM and start them on the old one.
