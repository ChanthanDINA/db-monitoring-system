# PostgreSQL exporter

1. Run [monitoring-user.sql](monitoring-user.sql) as an administrator.
2. For slow-query collection, set `shared_preload_libraries = 'pg_stat_statements'`, restart PostgreSQL, and run
   `CREATE EXTENSION pg_stat_statements;` in the database named in the credential file (default `postgres`).
3. Run `postgres_exporter` v0.21.1 on the database host. `/etc/postgres_exporter.env`, mode `0600`:

```ini
DATA_SOURCE_URI=127.0.0.1:5432/postgres?sslmode=disable
DATA_SOURCE_USER=dba_monitor
DATA_SOURCE_PASS_FILE=/etc/postgres_exporter.pass
```

`sslmode=disable` is only acceptable because the connection is loopback; use `verify-full` for a remote exporter.

```ini
[Service]
User=postgres_exporter
EnvironmentFile=/etc/postgres_exporter.env
ExecStart=/usr/local/bin/postgres_exporter --web.listen-address=:9187 --collector.database_wraparound --collector.long_running_transactions
Restart=on-failure
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
```

`--collector.database_wraparound` is off by default and required by the `PostgreSQLWraparoundRisk` alert.
