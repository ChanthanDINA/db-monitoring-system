# MySQL exporter

Two accounts, because the exporter connects over loopback and the slow-query collector from the monitoring server:

```sql
CREATE USER 'dba_monitor'@'127.0.0.1' IDENTIFIED BY 'REPLACE_WITH_UNIQUE_SECRET' WITH MAX_USER_CONNECTIONS 5;
GRANT PROCESS, REPLICATION CLIENT ON *.* TO 'dba_monitor'@'127.0.0.1';
GRANT SELECT ON performance_schema.* TO 'dba_monitor'@'127.0.0.1';

-- Only when collect_slow_queries is true. Replace with the monitoring server's address.
CREATE USER 'dba_monitor'@'10.10.10.5' IDENTIFIED BY 'REPLACE_WITH_UNIQUE_SECRET' REQUIRE SSL WITH MAX_USER_CONNECTIONS 3;
GRANT SELECT ON performance_schema.* TO 'dba_monitor'@'10.10.10.5';
```

Neither account can read application tables. Copy [my.cnf.example](my.cnf.example) to `/etc/.mysqld_exporter.cnf`,
mode `0600`, owned by the service account, then run v0.21.0:

```bash
mysqld_exporter --config.my-cnf=/etc/.mysqld_exporter.cnf --web.listen-address=:9104 --collect.info_schema.innodb_tablespaces
```

The last flag supplies database size. It creates two series per table, so omit it on instances with many thousands of
tables.
