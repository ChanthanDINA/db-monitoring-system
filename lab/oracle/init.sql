-- LAB ONLY. Throwaway credentials; never reuse outside docker-compose.lab.yml.
ALTER SESSION SET CONTAINER = FREEPDB1;
CREATE USER dba_monitor IDENTIFIED BY "Lab-Only-Passw0rd";
GRANT CREATE SESSION, SELECT_CATALOG_ROLE TO dba_monitor;
