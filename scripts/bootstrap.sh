#!/usr/bin/env bash
# Create .env and random secrets. Safe to re-run: existing files are never overwritten.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f .env ] || cp .env.example .env
chmod 600 .env
mkdir -p secrets/db secrets/tls backups
# The directory is private; files are world-readable because each container runs as its own
# unprivileged UID and receives only the files granted to it in docker-compose.yml.
chmod 700 secrets backups; chmod 755 secrets/db secrets/tls
for name in management_password app_db_password grafana_db_password exporter_db_password \
            grafana_admin_password grafana_secret_key webhook_token discovery_token; do
  [ -s "secrets/$name" ] || { head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > "secrets/$name"; echo "created secrets/$name"; }
done
for name in smtp_password telegram_bot_token; do [ -f "secrets/$name" ] || printf unset > "secrets/$name"; done
chmod 644 secrets/*_* 
echo "Review .env, then: docker compose up -d --build"
echo "Grafana admin password: secrets/grafana_admin_password"
