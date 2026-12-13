CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE SCHEMA IF NOT EXISTS monitoring;

CREATE TABLE monitoring.environments (
  environment_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  environment_code varchar(30) NOT NULL UNIQUE,
  environment_name varchar(100) NOT NULL,
  description text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE monitoring.database_engines (
  engine_id smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  engine_code varchar(30) NOT NULL UNIQUE,
  engine_name varchar(100) NOT NULL
);
CREATE TABLE monitoring.servers (
  server_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  environment_id bigint NOT NULL REFERENCES monitoring.environments,
  server_code varchar(80) NOT NULL UNIQUE,
  hostname varchar(255) NOT NULL,
  fqdn varchar(255),
  ip_address inet NOT NULL,
  operating_system varchar(30) NOT NULL CHECK (operating_system IN ('linux','windows','other')),
  os_version varchar(120),
  location varchar(120),
  owner_team varchar(120),
  criticality varchar(20) NOT NULL DEFAULT 'medium' CHECK (criticality IN ('low','medium','high','critical')),
  node_exporter_port integer,
  windows_exporter_port integer,
  enabled boolean NOT NULL DEFAULT true,
  notes text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK (node_exporter_port IS NULL OR node_exporter_port BETWEEN 1 AND 65535),
  CHECK (windows_exporter_port IS NULL OR windows_exporter_port BETWEEN 1 AND 65535)
);
CREATE INDEX ix_servers_environment ON monitoring.servers(environment_id);
CREATE INDEX ix_servers_enabled ON monitoring.servers(enabled);

CREATE TABLE monitoring.database_instances (
  instance_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  server_id uuid NOT NULL REFERENCES monitoring.servers ON DELETE RESTRICT,
  engine_id smallint NOT NULL REFERENCES monitoring.database_engines,
  instance_code varchar(100) NOT NULL UNIQUE,
  instance_name varchar(255) NOT NULL,
  address inet NOT NULL,
  port integer NOT NULL CHECK (port BETWEEN 1 AND 65535),
  service_name varchar(255),
  version varchar(120),
  role varchar(30),
  exporter_address inet,
  exporter_port integer NOT NULL CHECK (exporter_port BETWEEN 1 AND 65535),
  monitoring_user varchar(120),
  credential_reference varchar(255),
  enabled boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(address, port, instance_name)
);
CREATE INDEX ix_db_instances_server ON monitoring.database_instances(server_id);
CREATE INDEX ix_db_instances_engine ON monitoring.database_instances(engine_id);

CREATE TABLE monitoring.metrics_catalog (
  metric_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  metric_name varchar(160) NOT NULL UNIQUE,
  metric_category varchar(60) NOT NULL,
  description text,
  unit varchar(30),
  warning_threshold numeric(20,4),
  critical_threshold numeric(20,4),
  enabled boolean NOT NULL DEFAULT true
);
CREATE TABLE monitoring.alert_rules (
  rule_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  rule_name varchar(160) NOT NULL UNIQUE,
  metric_name varchar(160),
  expression text NOT NULL,
  duration interval NOT NULL DEFAULT interval '5 minutes',
  severity varchar(20) NOT NULL CHECK (severity IN ('info','warning','critical')),
  enabled boolean NOT NULL DEFAULT true,
  description text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE monitoring.alert_events (
  alert_event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  fingerprint varchar(255) NOT NULL,
  alert_name varchar(160) NOT NULL,
  severity varchar(20) NOT NULL CHECK (severity IN ('info','warning','critical')),
  status varchar(20) NOT NULL CHECK (status IN ('firing','resolved','silenced')),
  instance_label varchar(255),
  job_label varchar(100),
  summary text,
  description text,
  starts_at timestamptz NOT NULL,
  ends_at timestamptz,
  received_at timestamptz NOT NULL DEFAULT now(),
  raw_payload jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX ix_alert_events_received ON monitoring.alert_events(received_at DESC);
CREATE INDEX ix_alert_events_status_severity ON monitoring.alert_events(status, severity);

CREATE TABLE monitoring.incidents (
  incident_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  incident_number bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
  title varchar(255) NOT NULL,
  severity varchar(20) NOT NULL CHECK (severity IN ('info','warning','critical')),
  status varchar(30) NOT NULL DEFAULT 'open' CHECK (status IN ('open','acknowledged','investigating','resolved','closed')),
  assigned_to varchar(120),
  source_alert_fingerprint varchar(255),
  opened_at timestamptz NOT NULL DEFAULT now(),
  acknowledged_at timestamptz,
  resolved_at timestamptz,
  resolution_notes text,
  root_cause text
);
CREATE INDEX ix_incidents_status ON monitoring.incidents(status, opened_at DESC);

CREATE TABLE monitoring.audit_events (
  audit_event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  server_id uuid REFERENCES monitoring.servers,
  instance_id uuid REFERENCES monitoring.database_instances,
  event_time timestamptz NOT NULL,
  database_user varchar(255),
  client_address inet,
  application_name varchar(255),
  operation_type varchar(40),
  object_name text,
  statement_fingerprint varchar(128),
  statement_masked text,
  success boolean,
  source_system varchar(60),
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
  ingested_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_audit_events_time ON monitoring.audit_events(event_time DESC);
CREATE INDEX ix_audit_events_instance_time ON monitoring.audit_events(instance_id, event_time DESC);
CREATE INDEX ix_audit_events_user_time ON monitoring.audit_events(database_user, event_time DESC);

CREATE TABLE monitoring.slow_queries (
  slow_query_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  instance_id uuid NOT NULL REFERENCES monitoring.database_instances,
  observed_at timestamptz NOT NULL,
  database_name varchar(255),
  database_user varchar(255),
  query_fingerprint varchar(128),
  query_text_masked text,
  calls bigint,
  mean_duration_ms numeric(20,4),
  max_duration_ms numeric(20,4),
  total_duration_ms numeric(24,4),
  rows_processed bigint,
  source_system varchar(60),
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX ix_slow_queries_observed ON monitoring.slow_queries(observed_at DESC);
CREATE INDEX ix_slow_queries_instance_fingerprint ON monitoring.slow_queries(instance_id, query_fingerprint);

CREATE TABLE monitoring.backup_history (
  backup_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  instance_id uuid NOT NULL REFERENCES monitoring.database_instances,
  backup_type varchar(30) NOT NULL,
  started_at timestamptz NOT NULL,
  completed_at timestamptz,
  status varchar(20) NOT NULL CHECK (status IN ('running','success','failed','warning')),
  backup_size_bytes bigint,
  backup_location text,
  error_message text,
  metadata jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX ix_backup_history_instance_started ON monitoring.backup_history(instance_id, started_at DESC);

CREATE TABLE monitoring.maintenance_jobs (
  job_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  instance_id uuid REFERENCES monitoring.database_instances,
  job_name varchar(160) NOT NULL,
  job_type varchar(60) NOT NULL,
  planned_start timestamptz,
  planned_end timestamptz,
  actual_start timestamptz,
  actual_end timestamptz,
  status varchar(20) NOT NULL DEFAULT 'planned' CHECK (status IN ('planned','running','success','failed','cancelled')),
  owner varchar(120),
  notes text
);

CREATE TABLE monitoring.notifications (
  notification_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  alert_event_id uuid REFERENCES monitoring.alert_events,
  channel varchar(30) NOT NULL CHECK (channel IN ('email','telegram','other')),
  recipient varchar(255),
  status varchar(20) NOT NULL CHECK (status IN ('queued','sent','failed')),
  sent_at timestamptz,
  error_message text,
  created_at timestamptz NOT NULL DEFAULT now()
);

INSERT INTO monitoring.environments(environment_code, environment_name) VALUES
 ('PROD','Production'), ('UAT','User Acceptance Testing'), ('DEV','Development')
ON CONFLICT (environment_code) DO NOTHING;
INSERT INTO monitoring.database_engines(engine_code, engine_name) VALUES
 ('POSTGRESQL','PostgreSQL'), ('MYSQL','MySQL'), ('ORACLE','Oracle Database'), ('SQLSERVER','Microsoft SQL Server')
ON CONFLICT (engine_code) DO NOTHING;

CREATE OR REPLACE VIEW monitoring.v_database_inventory AS
SELECT s.server_code, s.hostname, s.ip_address, s.operating_system,
       e.environment_code, di.instance_code, di.instance_name,
       de.engine_code, de.engine_name, di.address, di.port,
       di.version, di.role, di.enabled
FROM monitoring.database_instances di
JOIN monitoring.servers s ON s.server_id = di.server_id
JOIN monitoring.environments e ON e.environment_id = s.environment_id
JOIN monitoring.database_engines de ON de.engine_id = di.engine_id;
