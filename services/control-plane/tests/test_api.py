"""API tests against a real PostgreSQL (docker-compose.test.yml)."""
import hashlib
import os
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from fastapi.testclient import TestClient

from controlplane import api, collector, migrate, settings

pytestmark = pytest.mark.skipif("DB_HOST" not in os.environ, reason="needs PostgreSQL; run make test")
NOW = datetime.now(timezone.utc)


@pytest.fixture(scope="session")
def owner():
    with psycopg.connect(**settings.dsn("dba_admin", "management_password"), autocommit=True) as conn:
        assert migrate.run(conn) == ["001_management_schema", "002_control_plane"]
        assert migrate.run(conn) == []
        migrate.provision_roles(conn, {r: settings.secret("app_db_password")
                                       for r in ("cc_app", "cc_grafana", "cc_exporter")})
        migrate.register_self(conn)
        for role in ("viewer", "operator", "admin", "ingest"):
            conn.execute("""INSERT INTO monitoring.api_tokens(token_name, token_sha256, role, expires_at)
                            VALUES (%s, %s, %s, now() + interval '1 day')""",
                         (f"{role}-user", hashlib.sha256(role.encode()).hexdigest(), role))
        conn.execute("""INSERT INTO monitoring.api_tokens(token_name, token_sha256, role, expires_at)
                        VALUES ('old', %s, 'admin', now() - interval '1 day')""",
                     (hashlib.sha256(b"expired").hexdigest(),))
        yield conn


@pytest.fixture(scope="session")
def client(owner):
    with TestClient(api.app) as c:
        yield c


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def alert(fp, status="firing", starts=NOW, severity="critical", name="DatabaseDown"):
    return {"status": status, "fingerprint": fp, "startsAt": starts.isoformat(),
            "endsAt": (starts + timedelta(minutes=1)).isoformat() if status == "resolved" else "0001-01-01T00:00:00Z",
            "labels": {"alertname": name, "severity": severity, "instance": "db1", "server": "s1"},
            "annotations": {"summary": f"{name} on db1"}}


def send(client, *alerts):
    r = client.post("/webhooks/alertmanager", json={"alerts": list(alerts)}, headers=auth("webhook"))
    assert r.status_code == 200, r.text


def incidents_for(owner, fp):
    return owner.execute("""SELECT incident_number, status, reopen_count FROM monitoring.incidents
                            WHERE source_alert_fingerprint = %s ORDER BY opened_at""", (fp,)).fetchall()


def test_authentication_and_roles(client):
    assert client.get("/api/v1/incidents").status_code == 401
    assert client.get("/api/v1/incidents", headers=auth("nope")).status_code == 401
    assert client.get("/api/v1/incidents", headers=auth("expired")).status_code == 401
    assert client.get("/api/v1/incidents", headers=auth("ingest")).status_code == 403
    assert client.get("/api/v1/audit", headers=auth("operator")).status_code == 403
    assert client.get("/api/v1/incidents", headers=auth("viewer")).status_code == 200
    assert client.post("/webhooks/alertmanager", json={"alerts": []}, headers=auth("admin")).status_code == 401
    assert client.get("/sd/postgres", headers=auth("webhook")).status_code == 401


def test_repeated_alert_opens_one_incident_and_resolves_it(client, owner):
    send(client, alert("fp1"))
    send(client, alert("fp1"))
    assert [i[1] for i in incidents_for(owner, "fp1")] == ["open"]
    send(client, alert("fp1", "resolved"))
    assert [i[1] for i in incidents_for(owner, "fp1")] == ["resolved"]
    send(client, alert("fp1"))  # late retry of the old episode
    assert [i[1] for i in incidents_for(owner, "fp1")] == ["resolved"]
    assert owner.execute("SELECT count(*) FROM monitoring.alert_events WHERE fingerprint='fp1'").fetchone()[0] == 1


def test_flapping_alert_reopens_the_same_incident(client, owner):
    send(client, alert("fp2", starts=NOW - timedelta(minutes=10)))
    send(client, alert("fp2", "resolved", starts=NOW - timedelta(minutes=10)))
    send(client, alert("fp2", starts=datetime.now(timezone.utc) + timedelta(seconds=1)))
    assert [(i[1], i[2]) for i in incidents_for(owner, "fp2")] == [("open", 1)]


def test_manual_resolution_is_not_undone_by_repeat_notifications(client, owner):
    send(client, alert("fp3"))
    number = incidents_for(owner, "fp3")[0][0]
    url = f"/api/v1/incidents/{number}/actions"
    assert client.post(url, json={"action": "acknowledge"}, headers=auth("viewer")).status_code == 403
    r = client.post(url, json={"action": "acknowledge"}, headers=auth("operator"))
    assert r.json()["assigned_to"] == "operator-user" and r.json()["acknowledged_at"]
    assert client.post(url, json={"action": "acknowledge"}, headers=auth("operator")).status_code == 409
    assert client.post(url, json={"action": "resolve"}, headers=auth("operator")).status_code == 422
    r = client.post(url, json={"action": "resolve", "note": "failed over", "root_cause": "disk"}, headers=auth("operator"))
    assert r.json()["status"] == "resolved"
    send(client, alert("fp3"))
    assert [i[1] for i in incidents_for(owner, "fp3")] == ["resolved"]
    r = client.post(url, json={"action": "close"}, headers=auth("operator"))
    assert [e["action"] for e in r.json()["timeline"]] == ["opened", "acknowledge", "resolve", "close"]


def test_info_and_watchdog_do_not_open_incidents(client, owner):
    send(client, alert("fp4", severity="info"), alert("fp5", name="Watchdog"))
    assert incidents_for(owner, "fp4") == [] and incidents_for(owner, "fp5") == []


def test_inventory_drives_discovery_and_is_audited(client):
    server = dict(server_code="srv1", environment="uat", hostname="srv1.corp", operating_system="windows",
                  windows_exporter_port=9182, ip_address="10.0.0.5")
    inst = dict(instance_code="erp", server_code="srv1", engine="SQLSERVER", instance_name="ERP",
                address="srv1.corp", port=1433, exporter_port=9399)
    assert client.put("/api/v1/servers/srv1", json=server, headers=auth("operator")).status_code == 403
    assert client.put("/api/v1/instances/erp", json=inst, headers=auth("admin")).status_code == 404
    assert client.put("/api/v1/servers/srv1", json=server, headers=auth("admin")).status_code == 200
    assert client.put("/api/v1/instances/erp", json=inst, headers=auth("admin")).status_code == 200
    sd = client.get("/sd/sqlserver", headers=auth("discovery")).json()
    assert sd == [{"targets": ["srv1.corp:9399"], "labels": {
        "instance": "erp", "server": "srv1", "engine": "sqlserver", "environment": "uat", "criticality": "medium"}}]
    assert client.get("/sd/windows-nodes", headers=auth("discovery")).json()[0]["targets"] == ["10.0.0.5:9182"]
    client.put("/api/v1/servers/srv1", json=server | {"enabled": False}, headers=auth("admin"))
    assert client.get("/sd/sqlserver", headers=auth("discovery")).json() == []
    actions = [a["action"] for a in client.get("/api/v1/audit", headers=auth("admin")).json()]
    assert actions[:3] == ["server.put", "instance.put", "server.put"]


def test_backup_reporting_drives_rpo(client):
    body = dict(instance_code="cc-management-db", backup_type="full", status="success",
                started_at=(NOW - timedelta(hours=2)).isoformat(), completed_at=(NOW - timedelta(hours=1)).isoformat())
    status = lambda: next(b for b in client.get("/api/v1/backups/status", headers=auth("viewer")).json()
                          if b["instance_code"] == "cc-management-db")
    assert status()["rpo_breached"] is True
    # A restore test and a failure are evidence of something else, not of a usable new backup.
    client.post("/api/v1/backups", json=body | {"backup_type": "restore-test"}, headers=auth("ingest"))
    client.post("/api/v1/backups", json=body | {"status": "failed"}, headers=auth("ingest"))
    assert status()["rpo_breached"] is True
    future = body | {"completed_at": (NOW + timedelta(days=9)).isoformat()}
    assert client.post("/api/v1/backups", json=future, headers=auth("ingest")).status_code == 422
    assert client.post("/api/v1/backups", json=body, headers=auth("ingest")).status_code == 201
    assert status()["rpo_breached"] is False
    assert 'dbacc_backup_rpo_seconds{engine="postgresql",environment="prod",instance="cc-management-db"' \
        in client.get("/metrics").text


def test_maintenance_rolls_back_when_alertmanager_is_unreachable(client, owner, monkeypatch):
    monkeypatch.setattr(api, "ALERTMANAGER", "http://127.0.0.1:1")
    body = dict(job_name="patching", instance_code="cc-management-db",
                starts_at=NOW.isoformat(), ends_at=(NOW + timedelta(hours=1)).isoformat())
    assert client.post("/api/v1/maintenance", json=body, headers=auth("operator")).status_code == 502
    assert owner.execute("SELECT count(*) FROM monitoring.maintenance_jobs").fetchone()[0] == 0


def test_database_privileges(owner):
    with psycopg.connect(**settings.dsn("cc_app", "app_db_password"), autocommit=True) as app:
        for stmt in ("DELETE FROM monitoring.operator_audit", "UPDATE monitoring.operator_audit SET actor='x'",
                     "INSERT INTO monitoring.api_tokens(token_name,token_sha256,role,expires_at) VALUES('x','y','admin',now())"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                app.execute(stmt)
    with psycopg.connect(**settings.dsn("cc_grafana", "app_db_password"), autocommit=True) as ro:
        ro.execute("SELECT * FROM monitoring.v_slow_queries")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            ro.execute("SELECT * FROM monitoring.api_tokens")
    with pytest.raises(psycopg.errors.RaiseException):
        owner.execute("DELETE FROM monitoring.operator_audit")


def test_collector_stores_deltas_and_survives_a_bad_target(owner, monkeypatch):
    iid = owner.execute("SELECT instance_id FROM monitoring.database_instances WHERE instance_code='cc-management-db'").fetchone()[0]
    target = dict(instance_id=iid, instance_code="cc-management-db", engine_code="POSTGRESQL", credential_reference="x")
    samples = iter([
        [collector.Stat("q1", "db", "u", "SELECT 'a\0b'", 1, 10.0, 10.0, 1)],
        [collector.Stat("q1", "db", "u", "SELECT 'a\0b'", 3, 30.0, 12.0, 3)],
        [collector.Stat("q1", "bad\0name", "u", "SELECT 1", 9, 90.0, 12.0, 3)],
    ])
    monkeypatch.setattr(collector, "load_credential", lambda ref: {})
    monkeypatch.setitem(collector.READERS, "POSTGRESQL", lambda t, c: next(samples))
    status = lambda: owner.execute("SELECT last_success_at, last_error FROM monitoring.collector_status").fetchone()
    worker = collector.Collector()
    worker.collect(target)
    worker.collect(target)
    assert owner.execute("SELECT query_text_masked, calls, mean_duration_ms FROM monitoring.slow_queries").fetchall() \
        == [("SELECT ?", 2, 10)]
    succeeded, error = status()
    assert succeeded and error is None
    worker.collect(target)  # cannot be stored: recorded, not raised
    assert status()[0] == succeeded and "DataError" in status()[1]


def test_modified_migration_is_refused(owner, tmp_path, monkeypatch):
    (tmp_path / "001_management_schema.sql").write_text("SELECT 1")
    monkeypatch.setattr(migrate, "MIGRATIONS", tmp_path)
    with pytest.raises(RuntimeError, match="modified after being applied"):
        migrate.run(owner)
