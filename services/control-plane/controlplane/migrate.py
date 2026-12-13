"""Versioned, checksummed schema migrations plus service-role provisioning."""
import hashlib
import os
from pathlib import Path

import psycopg
from psycopg import sql

from . import settings

MIGRATIONS = Path(os.environ.get("MIGRATIONS_DIR", "/app/migrations"))
LOCK_KEY = 728_001

# Grafana never sees api_tokens; the app cannot create tokens or rewrite the audit trail.
GRANTS = """
GRANT USAGE ON SCHEMA monitoring TO cc_app, cc_grafana;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA monitoring TO cc_app;
REVOKE INSERT, UPDATE ON monitoring.schema_migrations, monitoring.api_tokens FROM cc_app;
REVOKE UPDATE ON monitoring.operator_audit FROM cc_app;
GRANT DELETE ON monitoring.slow_queries, monitoring.alert_events TO cc_app;
GRANT SELECT ON monitoring.v_database_inventory, monitoring.v_slow_queries, monitoring.v_backup_status,
  monitoring.incidents, monitoring.incident_events, monitoring.alert_events, monitoring.backup_history,
  monitoring.v_maintenance, monitoring.v_collector_status, monitoring.operator_audit TO cc_grafana;
GRANT pg_monitor TO cc_exporter;
ALTER ROLE cc_grafana SET statement_timeout = '15s';
ALTER ROLE cc_grafana SET default_transaction_read_only = on;
"""


def run(conn: psycopg.Connection) -> list[str]:
    applied = []
    conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_KEY,))
    with conn.transaction():
        conn.execute("CREATE SCHEMA IF NOT EXISTS monitoring")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS monitoring.schema_migrations (
                 version text PRIMARY KEY, checksum char(64) NOT NULL,
                 applied_at timestamptz NOT NULL DEFAULT now())"""
        )
    done = dict(conn.execute("SELECT version, checksum FROM monitoring.schema_migrations").fetchall())
    for path in sorted(MIGRATIONS.glob("*.sql")):
        body = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        checksum = hashlib.sha256(body.encode()).hexdigest()
        if path.stem in done:
            if done[path.stem] != checksum:
                raise RuntimeError(f"{path.name} was modified after being applied; add a new migration instead")
            continue
        with conn.transaction():
            # Volumes created by the first release already contain 001 via initdb.
            legacy = path.stem.startswith("001_") and conn.execute(
                "SELECT to_regclass('monitoring.servers') IS NOT NULL"
            ).fetchone()[0]
            if not legacy:
                conn.execute(body)
            conn.execute(
                "INSERT INTO monitoring.schema_migrations(version, checksum) VALUES (%s, %s)",
                (path.stem, checksum),
            )
        applied.append(path.stem)
    return applied


def provision_roles(conn: psycopg.Connection, passwords: dict[str, str]) -> None:
    with conn.transaction():
        for role, password in passwords.items():
            exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
            conn.execute(
                sql.SQL("{} ROLE {} LOGIN PASSWORD {}").format(
                    sql.SQL("ALTER" if exists else "CREATE"), sql.Identifier(role), sql.Literal(password)
                )
            )
        conn.execute(GRANTS)


def register_self(conn: psycopg.Connection) -> None:
    """The platform monitors its own host and management database like any other target."""
    with conn.transaction():
        conn.execute(
            """INSERT INTO monitoring.servers(environment_id, server_code, hostname, fqdn, operating_system,
                                              criticality, owner_team, node_exporter_port)
               SELECT environment_id, 'dba-command-center', 'node-exporter', 'node-exporter', 'linux',
                      'high', 'DBA', 9100
               FROM monitoring.environments WHERE environment_code = 'PROD'
               ON CONFLICT (server_code) DO NOTHING"""
        )
        conn.execute(
            """INSERT INTO monitoring.database_instances(server_id, engine_id, instance_code, instance_name, address,
                                              port, exporter_address, exporter_port, backup_rpo_hours)
               SELECT s.server_id, e.engine_id, 'cc-management-db', 'Management database', 'management-db',
                      5432, 'management-db-exporter', 9187, 26
               FROM monitoring.servers s, monitoring.database_engines e
               WHERE s.server_code = 'dba-command-center' AND e.engine_code = 'POSTGRESQL'
               ON CONFLICT (instance_code) DO NOTHING"""
        )


def main() -> None:
    owner = os.environ.get("MANAGEMENT_USER", "dba_admin")
    with psycopg.connect(**settings.dsn(owner, "management_password"), autocommit=True) as conn:
        applied = run(conn)
        provision_roles(
            conn,
            {
                "cc_app": settings.secret("app_db_password"),
                "cc_grafana": settings.secret("grafana_db_password"),
                "cc_exporter": settings.secret("exporter_db_password"),
            },
        )
        register_self(conn)
    print("migrations applied:", ", ".join(applied) or "none (up to date)")


if __name__ == "__main__":
    main()
