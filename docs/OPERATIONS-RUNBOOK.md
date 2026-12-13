# Operations runbook

## Routine

| When | Do |
|---|---|
| Daily | Review *Fleet overview* and unresolved incidents. Check *Backups past RPO*. |
| Weekly | Review *Slow queries* and *Monitoring platform health* (storage, slow scrapes). |
| Monthly | List API tokens (`token-list`) and revoke unused ones. Compare the inventory with the real estate. |
| Quarterly | Restore a dump on a separate host. Stop Alertmanager and confirm the external heartbeat alerts you. |

## Planned maintenance

Open a window first so nobody is paged. Use `server_code` for a whole host or `instance_code` for one database:

```bash
curl -fsS -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  https://monitoring.corp.example/control/api/v1/maintenance \
  -d '{"job_name":"Monthly patching","server_code":"db-linux-01","starts_at":"2026-12-20T22:00:00+07:00","ends_at":"2026-12-21T02:00:00+07:00"}'
```

## Back up and restore the platform

A dump is taken daily after `BACKUP_HOUR`, restored into a scratch database to prove it works, and kept for
`BACKUP_RETENTION_DAYS`. Run one now with `docker compose exec -T backup bash /backup.sh once`.

Restore, replacing current data:

```bash
bash scripts/restore.sh management-20261213-010000.dump --yes
```

To rebuild on a new host: copy the repository, `.env`, `secrets/` and the dump into `BACKUP_DIR`, run
`docker compose up -d --build`, then restore. Prometheus history is not in the dump; it is lost unless you also copy the
`prometheus-data` volume. Grafana users and preferences live in `grafana-data`; dashboards are in Git.

## Upgrade

1. Take a backup. Change image versions in `docker-compose.yml`.
2. Run `bash scripts/validate.sh`, then start the lab with the new versions and run `python3 scripts/smoke_test.py`.
3. In production, run `docker compose up -d --build` and the smoke test again.

PostgreSQL major versions need a dump and restore, not only an image change.

## Alerts

### DatabaseDown
The exporter answers but cannot log in to the database. Check the database service and its error log, then whether the
monitoring password expired or the connection limit is reached.

### DatabaseExporterDown
Nothing can be scraped. From the monitoring host, request `http://HOST:PORT/metrics`. Refused: start the exporter. Timeout:
check the firewall. For SQL Server, check the instance first, because the exporter fails when it is down.

### SQLServerDatabaseNotOnline
Check `state_desc` in `sys.databases` and the error log. RESTORING is normal on a log-shipping or mirroring secondary; open a
maintenance window or exclude the database. SUSPECT needs an immediate restore decision.

### DatabaseConnectionsHigh
Find which application holds the connections and whether they are idle. A connection leak or a missing pool is more common
than real demand.

### DatabaseConnectionsExhausted
New connections are about to fail. Keep an administrative session open. Stop the leaking application or end its idle
sessions before raising the limit, which costs memory and may need a restart.

### DatabaseDeadlocks
Get the deadlock graph from the database log. Usually two transactions update the same rows in a different order.

### SQLServerBlockedSessions
Find the head blocker through `blocking_session_id` in `sys.dm_exec_requests`. Contact its owner before ending it.

### OracleTablespaceLow
Add a datafile or raise autoextend limits. Check the growth rate to see how much time you have.

### OracleTablespaceCritical
Extend the tablespace now. Also check the filesystem or ASM disk group beneath it.

### PostgreSQLWraparoundRisk
Autovacuum cannot freeze old rows. Look for long transactions, abandoned replication slots and prepared transactions, then
run `VACUUM FREEZE` on the tables with the oldest `relfrozenxid`.

### PostgreSQLLongTransaction
Find it with `SELECT pid, usename, state, xact_start FROM pg_stat_activity ORDER BY xact_start`. `idle in transaction` usually
means the application forgot to commit.

### ReplicationLagHigh
Compare write volume on the primary with I/O and CPU on the replica. Look for one large transaction. Do not fail over to
this replica until it catches up.

### MySQLReplicationStopped
Run `SHOW REPLICA STATUS` and read `Last_IO_Error` and `Last_SQL_Error`. Do not skip events without understanding them: the
replica will diverge.

### PostgreSQLArchivingFailing
Read `pg_stat_archiver` and the server log. Usually the destination is full or unreachable. Watch free space in `pg_wal`.

### BackupRPOBreached
The *Incidents and backups* dashboard shows the last run and error. If the backup did succeed, the job is not reporting:
check its token and call to `/api/v1/backups`. Take a backup now.

### HostUnreachable
Check the host console, then the network, then the exporter service. While this fires, exporter alerts for the same server
are suppressed, but DatabaseDown is not.

### HostCpuHigh
Identify the process. If it is the database, use *Slow queries* for the same period.

### HostMemoryHigh
Databases use memory deliberately. Act if the host is also swapping or the trend keeps rising.

### FilesystemSpaceLow
Find what is growing: data, logs, archived WAL or redo, dumps.

### FilesystemSpaceCritical
Extend the volume or remove old dumps and logs. Never delete WAL, redo or binary log files by hand.

### FilesystemFullIn4Days
Order capacity or fix the growth. A one-off load can trigger this; it clears when growth stops.

### Watchdog
Always firing by design and never opens an incident. Its absence is the problem; see AlertPipelineBroken.

### PlatformComponentDown
Run `docker compose ps -a` and `docker compose logs --tail=100 SERVICE`.

### AlertPipelineBroken
Alertmanager is not reaching the control plane. Check both logs. A 401 means the webhook token differs: recreate both
containers.

### AlertNotificationsFailing
Read the Alertmanager log for the channel named in the alert. Check the SMTP relay, credentials or bot token. Use another
channel for on-call until fixed.

### ServiceDiscoveryFailing
Check that `control-plane` is healthy and that the discovery token matches. Existing targets keep being scraped until
Prometheus restarts, so do not restart Prometheus first.

### PrometheusConfigInvalid
Run `make reload` to see the error. The old configuration stays active until a container restart.

### RuleEvaluationFailing
Open the Prometheus rules page; the failing rule shows its error. Often an exporter upgrade duplicated a series.

### SlowQueryCollectionStale
The *Slow queries* dashboard shows the last error per instance: missing credential file, login failure, TLS, or
`pg_stat_statements` not installed.

### CriticalIncidentUnacknowledged
Acknowledge or assign the incident. If nobody saw it, find out why the notification was missed.
