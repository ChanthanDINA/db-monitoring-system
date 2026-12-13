-- Turns the metadata schema into an operational store: DNS-capable inventory,
-- idempotent alert ingestion, incident lifecycle, API tokens and audit trail.

-- Inventory: hosts are commonly addressed by DNS name, which inet cannot hold.
DROP VIEW monitoring.v_database_inventory;
ALTER TABLE monitoring.servers ALTER COLUMN ip_address DROP NOT NULL;
ALTER TABLE monitoring.servers ADD CONSTRAINT servers_one_node_exporter
  CHECK (node_exporter_port IS NULL OR windows_exporter_port IS NULL);
ALTER TABLE monitoring.database_instances
  ALTER COLUMN address TYPE varchar(255) USING host(address),
  ALTER COLUMN exporter_address TYPE varchar(255) USING host(exporter_address),
  ADD COLUMN backup_rpo_hours integer CHECK (backup_rpo_hours > 0),
  ADD COLUMN collect_slow_queries boolean NOT NULL DEFAULT false,
  ADD CONSTRAINT slow_queries_need_credential
    CHECK (NOT collect_slow_queries OR credential_reference IS NOT NULL);
COMMENT ON COLUMN monitoring.database_instances.credential_reference IS
  'Name of a credential file in the collector secrets directory. Never a secret value.';
COMMENT ON TABLE monitoring.metrics_catalog IS 'Reserved. Thresholds live in config/prometheus/rules.';
COMMENT ON TABLE monitoring.alert_rules IS 'Reserved. Rules live in config/prometheus/rules.';

CREATE FUNCTION monitoring.touch_updated_at() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN NEW.updated_at := now(); RETURN NEW; END $$;
CREATE TRIGGER servers_touch BEFORE UPDATE ON monitoring.servers
  FOR EACH ROW EXECUTE FUNCTION monitoring.touch_updated_at();
CREATE TRIGGER instances_touch BEFORE UPDATE ON monitoring.database_instances
  FOR EACH ROW EXECUTE FUNCTION monitoring.touch_updated_at();

CREATE VIEW monitoring.v_database_inventory AS
SELECT s.server_code, s.hostname, host(s.ip_address) AS ip_address, s.operating_system,
       s.criticality, s.owner_team, s.location, e.environment_code,
       di.instance_code, di.instance_name, de.engine_code, de.engine_name,
       di.address, di.port, di.version, di.role,
       di.backup_rpo_hours, di.collect_slow_queries, (di.enabled AND s.enabled) AS enabled
FROM monitoring.database_instances di
JOIN monitoring.servers s USING (server_id)
JOIN monitoring.environments e USING (environment_id)
JOIN monitoring.database_engines de USING (engine_id);

-- Alerts: Alertmanager re-sends the same alert; (fingerprint, starts_at) is one episode.
ALTER TABLE monitoring.alert_events
  ADD COLUMN server_label varchar(80),
  ADD COLUMN updated_at timestamptz NOT NULL DEFAULT now(),
  ADD CONSTRAINT alert_events_episode UNIQUE (fingerprint, starts_at);

ALTER TABLE monitoring.incidents
  ADD COLUMN alert_name varchar(160),
  ADD COLUMN instance_label varchar(255),
  ADD COLUMN server_label varchar(80),
  ADD COLUMN reopen_count integer NOT NULL DEFAULT 0,
  ADD COLUMN last_alert_at timestamptz,
  ADD COLUMN closed_at timestamptz;
CREATE UNIQUE INDEX ux_incidents_active_fingerprint ON monitoring.incidents(source_alert_fingerprint)
  WHERE status NOT IN ('resolved','closed');

CREATE TABLE monitoring.incident_events (
  incident_event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  incident_id uuid NOT NULL REFERENCES monitoring.incidents ON DELETE CASCADE,
  occurred_at timestamptz NOT NULL DEFAULT now(),
  actor varchar(120) NOT NULL,
  action varchar(30) NOT NULL,
  note text
);
CREATE INDEX ix_incident_events_incident ON monitoring.incident_events(incident_id, occurred_at);

-- Maintenance windows drive Alertmanager silences.
ALTER TABLE monitoring.maintenance_jobs
  ADD COLUMN server_id uuid REFERENCES monitoring.servers,
  ADD COLUMN silence_id varchar(80),
  ADD CONSTRAINT maintenance_window_order CHECK (planned_end > planned_start);

-- API access and append-only operator audit trail.
CREATE TABLE monitoring.api_tokens (
  token_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  token_name varchar(120) NOT NULL UNIQUE,
  token_sha256 char(64) NOT NULL UNIQUE,
  role varchar(20) NOT NULL CHECK (role IN ('viewer','operator','admin','ingest')),
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  revoked_at timestamptz
);
CREATE TABLE monitoring.operator_audit (
  audit_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  occurred_at timestamptz NOT NULL DEFAULT now(),
  actor varchar(120) NOT NULL,
  action varchar(60) NOT NULL,
  target varchar(255),
  detail jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX ix_operator_audit_time ON monitoring.operator_audit(occurred_at DESC);
CREATE FUNCTION monitoring.reject_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'operator_audit is append-only'; END $$;
CREATE TRIGGER operator_audit_append_only BEFORE UPDATE OR DELETE OR TRUNCATE ON monitoring.operator_audit
  FOR EACH STATEMENT EXECUTE FUNCTION monitoring.reject_change();

-- Collection bookkeeping.
CREATE TABLE monitoring.collector_status (
  instance_id uuid PRIMARY KEY REFERENCES monitoring.database_instances ON DELETE CASCADE,
  last_attempt_at timestamptz NOT NULL,
  last_success_at timestamptz,
  last_error text
);
CREATE INDEX ix_slow_queries_instance_time ON monitoring.slow_queries(instance_id, observed_at DESC);
COMMENT ON COLUMN monitoring.slow_queries.calls IS 'Executions during the collection interval (delta), not cumulative.';
COMMENT ON COLUMN monitoring.slow_queries.max_duration_ms IS 'Maximum since the engine last reset its statistics.';

CREATE VIEW monitoring.v_slow_queries AS
SELECT q.observed_at, di.instance_code, de.engine_code, q.database_name, q.database_user,
       q.query_fingerprint, q.query_text_masked, q.calls, q.mean_duration_ms, q.max_duration_ms,
       q.total_duration_ms, q.rows_processed
FROM monitoring.slow_queries q
JOIN monitoring.database_instances di USING (instance_id)
JOIN monitoring.database_engines de USING (engine_id);

ALTER TABLE monitoring.backup_history
  ADD CONSTRAINT backup_success_has_completion CHECK (status <> 'success' OR completed_at IS NOT NULL);

CREATE VIEW monitoring.v_backup_status AS
SELECT di.instance_code, de.engine_code, s.server_code, e.environment_code, di.backup_rpo_hours,
       ok.completed_at AS last_success_at, last.status AS last_status, last.started_at AS last_started_at,
       ok.backup_size_bytes, last.error_message,
       rt.completed_at AS last_restore_test_at, rt.status AS last_restore_test_status,
       (di.backup_rpo_hours IS NOT NULL AND
        coalesce(ok.completed_at, '-infinity') < now() - make_interval(hours => di.backup_rpo_hours)) AS rpo_breached
FROM monitoring.database_instances di
JOIN monitoring.servers s USING (server_id)
JOIN monitoring.environments e USING (environment_id)
JOIN monitoring.database_engines de USING (engine_id)
LEFT JOIN LATERAL (SELECT * FROM monitoring.backup_history b
  WHERE b.instance_id = di.instance_id AND b.status = 'success' AND b.backup_type <> 'restore-test'
  ORDER BY completed_at DESC LIMIT 1) ok ON true
LEFT JOIN LATERAL (SELECT * FROM monitoring.backup_history b
  WHERE b.instance_id = di.instance_id AND b.backup_type <> 'restore-test'
  ORDER BY started_at DESC LIMIT 1) last ON true
LEFT JOIN LATERAL (SELECT * FROM monitoring.backup_history b
  WHERE b.instance_id = di.instance_id AND b.backup_type = 'restore-test'
  ORDER BY started_at DESC LIMIT 1) rt ON true
WHERE di.enabled AND s.enabled;

CREATE VIEW monitoring.v_collector_status AS
SELECT di.instance_code, c.last_attempt_at, c.last_success_at, c.last_error
FROM monitoring.collector_status c JOIN monitoring.database_instances di USING (instance_id);

CREATE VIEW monitoring.v_maintenance AS
SELECT m.job_id, m.job_name, coalesce(di.instance_code, s.server_code) AS target, m.planned_start, m.planned_end,
       m.status, m.owner, m.notes
FROM monitoring.maintenance_jobs m
LEFT JOIN monitoring.database_instances di USING (instance_id)
LEFT JOIN monitoring.servers s ON s.server_id = m.server_id;
