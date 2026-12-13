-- Run as a PostgreSQL administrator on each monitored instance. One unique password per instance.
-- The same account serves postgres_exporter and the slow-query collector.
CREATE USER dba_monitor WITH PASSWORD 'REPLACE_WITH_UNIQUE_SECRET' CONNECTION LIMIT 5;
GRANT pg_monitor TO dba_monitor;
ALTER ROLE dba_monitor SET statement_timeout = '15s';
