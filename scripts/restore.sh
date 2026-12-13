#!/usr/bin/env bash
# Restore the management database from a dump in BACKUP_DIR. DESTRUCTIVE: replaces current data.
#   scripts/restore.sh management-YYYYmmdd-HHMMSS.dump --yes
set -euo pipefail
export MSYS_NO_PATHCONV=1 # Git Bash on Windows must not rewrite container paths
cd "$(dirname "$0")/.."
file="${1:?usage: $0 <dump file name> --yes}"
[ "${2:-}" = --yes ] || { echo "This replaces the live management database. Re-run with --yes." >&2; exit 2; }
docker compose exec -T backup test -f "/backups/$file"
docker compose stop control-plane collector grafana management-db-exporter
docker compose exec -T backup bash -c '
  set -euo pipefail; export PGPASSWORD="$(cat /run/secrets/management_password)"
  psql -qX -d postgres -v ON_ERROR_STOP=1 -v db="$PGDATABASE" <<< "DROP DATABASE IF EXISTS :\"db\" WITH (FORCE);"
  psql -qX -d postgres -v ON_ERROR_STOP=1 -v db="$PGDATABASE" <<< "CREATE DATABASE :\"db\";"
  pg_restore --exit-on-error -d "$PGDATABASE" "/backups/$1"' _ "$file"
docker compose up -d
echo "Restored $file. Newer migrations, if any, were applied by the migrate service."
