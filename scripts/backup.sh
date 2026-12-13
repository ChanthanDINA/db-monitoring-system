#!/usr/bin/env bash
# Daily dump of the management database with a real restore test. Every outcome is written
# to monitoring.backup_history, so a missed backup raises the same RPO alert as any database.
#   backup.sh        run forever on the schedule
#   backup.sh once   run now and exit
set -uo pipefail
export PGPASSWORD; PGPASSWORD="$(cat /run/secrets/management_password)"
STATE=/backups/.last-success-day

record() { # type status started size location error
  psql -qX -v ON_ERROR_STOP=1 -v t="$1" -v st="$2" -v s="$3" -v z="$4" -v l="$5" -v e="$6" <<'SQL'
INSERT INTO monitoring.backup_history(instance_id, backup_type, status, started_at, completed_at,
                                      backup_size_bytes, backup_location, error_message)
SELECT instance_id, :'t', :'st', to_timestamp(:'s'), now(), nullif(:'z','')::bigint, :'l', nullif(:'e','')
FROM monitoring.database_instances WHERE instance_code = 'cc-management-db';
SQL
}

run_backup() {
  local started file err size
  started="$(date +%s)"; file="/backups/management-$(date +%Y%m%d-%H%M%S).dump"
  if ! err="$(pg_dump -Fc -f "$file.partial" 2>&1)"; then
    rm -f "$file.partial"; echo "backup failed: $err" >&2
    record logical failed "$started" "" "$file" "${err:0:2000}"; return 1
  fi
  mv "$file.partial" "$file"; chmod 600 "$file"; size="$(stat -c %s "$file")"
  record logical success "$started" "$size" "$file" "" || return 1
  echo "backup ok: $file ($size bytes)"

  started="$(date +%s)"
  if err="$( { dropdb --if-exists restore_verify && createdb restore_verify \
      && pg_restore --exit-on-error --no-owner -d restore_verify "$file" \
      && [ "$(psql -XAt -d restore_verify -c 'SELECT count(*) FROM monitoring.schema_migrations')" \
         = "$(psql -XAt -c 'SELECT count(*) FROM monitoring.schema_migrations')" ]; } 2>&1 )"; then
    record restore-test success "$started" "$size" "$file" ""; echo "restore test ok"
  else
    record restore-test failed "$started" "$size" "$file" "${err:-verification mismatch}"
    echo "restore test FAILED: $err" >&2
  fi
  dropdb --if-exists restore_verify
  find /backups -maxdepth 1 -name 'management-*.dump' -mtime "+${BACKUP_RETENTION_DAYS:-14}" -delete
  date +%Y%m%d > "$STATE"
}

[ "${1:-}" = once ] && { run_backup; exit; }
trap 'exit 0' TERM INT
while true; do
  today="$(date +%Y%m%d)"
  if [ ! -f "$STATE" ] || { [ "$(cat "$STATE")" != "$today" ] && [ "$(date +%-H)" -ge "${BACKUP_HOUR:-1}" ]; }; then
    run_backup || { sleep 900 & wait $!; continue; }
  fi
  sleep 300 & wait $!
done
