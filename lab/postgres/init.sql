-- LAB ONLY. Throwaway credentials; never reuse outside docker-compose.lab.yml.
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;
CREATE USER dba_monitor WITH PASSWORD 'Lab-Only-Passw0rd' CONNECTION LIMIT 5;
GRANT pg_monitor TO dba_monitor;
CREATE TABLE customers (id int PRIMARY KEY, email text, balance numeric);
INSERT INTO customers SELECT g, 'user' || g || '@example.test', g FROM generate_series(1, 20000) g;
