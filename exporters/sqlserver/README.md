# SQL Server exporter

Run `burningalchemist/sql_exporter` (tested: 0.25.0 against SQL Server 2022), one service per instance, with
[sql_exporter.yml.example](sql_exporter.yml.example) and the collector in [collectors/](collectors/).

```sql
CREATE LOGIN dba_monitor WITH PASSWORD = 'REPLACE_WITH_UNIQUE_SECRET';
GRANT VIEW SERVER STATE TO dba_monitor;
GRANT VIEW ANY DEFINITION TO dba_monitor;
USE msdb;
CREATE USER dba_monitor FOR LOGIN dba_monitor;
GRANT SELECT ON dbo.backupset TO dba_monitor;
```

The exporter fails the whole scrape when the instance is down, so a stopped SQL Server raises `DatabaseExporterDown`
rather than `DatabaseDown`. Both are critical.
