# Oracle Database metrics exporter

Use Oracle's `oracle/oracle-db-appdev-monitoring` (tested: 2.5.3). `iamseth/oracledb_exporter` is archived.

```sql
-- In the PDB being monitored. Not SYS or SYSDBA.
CREATE USER dba_monitor IDENTIFIED BY "REPLACE_WITH_UNIQUE_SECRET";
GRANT CREATE SESSION, SELECT_CATALOG_ROLE TO dba_monitor;
```

`config.yaml` (values come from the service's environment, not the file):

```yaml
databases:
  default:
    username: ${DB_USERNAME}
    password: ${DB_PASSWORD}
    url: ${DB_CONNECT_STRING}   # dbhost:1521/PRODPDB, or a tcps descriptor
metrics:
  scrapeInterval: 30s
  custom: [/exporter/custom-metrics.toml]
```

Deploy [custom-metrics.toml](custom-metrics.toml) as well: the connection and Data Guard alerts use it.

- The default `top_sql` metric puts SQL text in labels. Prometheus drops it on ingestion, but it is still visible on
  the exporter's own `/metrics`, so restrict port 9161 to the monitoring server.
- Slow-query collection reads `V$SQLSTATS`, not AWR or ASH, which need the Diagnostics Pack licence. Confirm with your
  Oracle licence owner.
