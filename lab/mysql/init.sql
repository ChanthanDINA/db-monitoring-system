-- LAB ONLY. Throwaway credentials; never reuse outside docker-compose.lab.yml.
CREATE USER 'dba_monitor'@'%' IDENTIFIED BY 'Lab-Only-Passw0rd' WITH MAX_USER_CONNECTIONS 5;
GRANT PROCESS, REPLICATION CLIENT ON *.* TO 'dba_monitor'@'%';
GRANT SELECT ON performance_schema.* TO 'dba_monitor'@'%';
CREATE TABLE labdb.customers (id int PRIMARY KEY, email varchar(200));
INSERT INTO labdb.customers VALUES (1,'alice@example.test'),(2,'bob@example.test');
