-- LAB ONLY. Throwaway credentials; never reuse outside docker-compose.lab.yml.
IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name = 'dba_monitor')
  CREATE LOGIN dba_monitor WITH PASSWORD = 'Lab-Only-Passw0rd';
GO
GRANT VIEW SERVER STATE TO dba_monitor;
GRANT VIEW ANY DEFINITION TO dba_monitor;
GO
USE msdb;
GO
IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name = 'dba_monitor')
  CREATE USER dba_monitor FOR LOGIN dba_monitor;
GRANT SELECT ON dbo.backupset TO dba_monitor;
GO
