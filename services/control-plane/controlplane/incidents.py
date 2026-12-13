"""Alert ingestion and the incident lifecycle."""
import json
from datetime import datetime, timezone
from typing import Literal

from fastapi import HTTPException
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from . import metrics, settings

SEVERITIES = {"info", "warning", "critical"}
REOPEN_MINUTES = settings.env_int("INCIDENT_REOPEN_MINUTES", 30)


class Alert(BaseModel):
    status: Literal["firing", "resolved"]
    fingerprint: str = Field(min_length=1, max_length=255)
    labels: dict[str, str]
    annotations: dict[str, str] = {}
    startsAt: AwareDatetime
    endsAt: AwareDatetime | None = None


class Webhook(BaseModel):
    alerts: list[Alert]


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["acknowledge", "investigate", "assign", "comment", "resolve", "close"]
    note: str | None = Field(None, max_length=4000)
    assignee: str | None = Field(None, max_length=120)
    root_cause: str | None = Field(None, max_length=4000)


# action -> (statuses it is allowed from, resulting status or None to keep it)
TRANSITIONS = {
    "acknowledge": ({"open"}, "acknowledged"),
    "investigate": ({"open", "acknowledged"}, "investigating"),
    "assign": ({"open", "acknowledged", "investigating"}, None),
    "comment": ({"open", "acknowledged", "investigating", "resolved", "closed"}, None),
    "resolve": ({"open", "acknowledged", "investigating"}, "resolved"),
    "close": ({"resolved"}, "closed"),
}


def _event(conn, incident_id, actor: str, action: str, note: str | None) -> None:
    conn.execute(
        "INSERT INTO monitoring.incident_events(incident_id, actor, action, note) VALUES (%s, %s, %s, %s)",
        (incident_id, actor, action, note),
    )


def ingest(conn, payload: Webhook) -> int:
    """Idempotent: Alertmanager retries and repeats notifications by design."""
    recorded = 0
    # Fixed lock order prevents deadlocks between concurrent deliveries.
    for alert in sorted(payload.alerts, key=lambda a: a.fingerprint):
        if alert.labels.get("alertname") == "Watchdog":
            metrics.watchdog_seen()
            continue
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (alert.fingerprint,))
        _ingest_one(conn, alert)
        recorded += 1
    return recorded


def _ingest_one(conn, alert: Alert) -> None:
    labels, notes = alert.labels, alert.annotations
    firing = alert.status == "firing"
    severity = labels.get("severity") if labels.get("severity") in SEVERITIES else "warning"
    row = {
        "fingerprint": alert.fingerprint,
        "name": labels.get("alertname", "unknown")[:160],
        "severity": severity,
        "status": alert.status,
        "instance": labels.get("instance"),
        "server": labels.get("server"),
        "job": labels.get("job"),
        "summary": notes.get("summary"),
        "description": notes.get("description"),
        "starts": alert.startsAt,
        "ends": None if firing else alert.endsAt or datetime.now(timezone.utc),
        "raw": json.dumps({"labels": labels, "annotations": notes}),
    }
    # A late "firing" retry must not resurrect an episode already resolved.
    conn.execute(
        """INSERT INTO monitoring.alert_events(fingerprint, alert_name, severity, status, instance_label, server_label,
                                               job_label, summary, description, starts_at, ends_at, raw_payload)
           VALUES (%(fingerprint)s, %(name)s, %(severity)s, %(status)s, %(instance)s, %(server)s, %(job)s,
                   %(summary)s, %(description)s, %(starts)s, %(ends)s, %(raw)s)
           ON CONFLICT (fingerprint, starts_at) DO UPDATE
             SET status = EXCLUDED.status, ends_at = EXCLUDED.ends_at, description = EXCLUDED.description,
                 updated_at = now()
           WHERE monitoring.alert_events.status <> 'resolved'""",
        row,
    )
    episode = conn.execute(
        "SELECT status FROM monitoring.alert_events WHERE fingerprint = %s AND starts_at = %s",
        (alert.fingerprint, alert.startsAt),
    ).fetchone()
    active = conn.execute(
        """SELECT incident_id, opened_at FROM monitoring.incidents
           WHERE source_alert_fingerprint = %s AND status NOT IN ('resolved','closed')""",
        (alert.fingerprint,),
    ).fetchone()

    if not firing:
        if active:
            conn.execute(
                "UPDATE monitoring.incidents SET status = 'resolved', resolved_at = now() WHERE incident_id = %s",
                (active["incident_id"],),
            )
            _event(conn, active["incident_id"], "alertmanager", "resolved", "Alert condition cleared")
        return
    if episode["status"] == "resolved" or severity == "info":
        return
    if active:
        conn.execute(
            "UPDATE monitoring.incidents SET last_alert_at = now() WHERE incident_id = %s", (active["incident_id"],)
        )
        return

    # An operator may resolve while the alert still fires; repeats of that same
    # episode stay resolved, whereas a new episode soon after reopens the incident.
    recent = conn.execute(
        """SELECT incident_id, last_alert_at, resolved_at,
                  (resolved_at > now() - make_interval(mins => %s) AND status = 'resolved') AS reopenable
           FROM monitoring.incidents WHERE source_alert_fingerprint = %s
           ORDER BY opened_at DESC LIMIT 1""",
        (REOPEN_MINUTES, alert.fingerprint),
    ).fetchone()
    if recent and recent["resolved_at"] and alert.startsAt <= recent["resolved_at"]:
        return
    if recent and recent["reopenable"]:
        conn.execute(
            """UPDATE monitoring.incidents SET status = 'open', reopen_count = reopen_count + 1, resolved_at = NULL,
                      acknowledged_at = NULL, last_alert_at = now() WHERE incident_id = %s""",
            (recent["incident_id"],),
        )
        _event(conn, recent["incident_id"], "alertmanager", "reopened", "Alert fired again shortly after resolution")
        return
    created = conn.execute(
        """INSERT INTO monitoring.incidents(title, severity, source_alert_fingerprint, alert_name, instance_label,
                                            server_label, last_alert_at)
           VALUES (%s, %s, %s, %s, %s, %s, now()) RETURNING incident_id""",
        ((row["summary"] or row["name"])[:255], severity, alert.fingerprint, row["name"], row["instance"],
         row["server"]),
    ).fetchone()
    _event(conn, created["incident_id"], "alertmanager", "opened", row["description"])


def listing(conn, status: str, limit: int) -> list[dict]:
    wanted = ["open", "acknowledged", "investigating"] if status == "active" else [status]
    return conn.execute(
        """SELECT incident_number, title, severity, status, assigned_to, alert_name, instance_label AS instance,
                  server_label AS server, opened_at, acknowledged_at, resolved_at, reopen_count
           FROM monitoring.incidents WHERE status = ANY(%s)
           ORDER BY array_position(ARRAY['critical','warning','info'], severity::text), opened_at DESC LIMIT %s""",
        (wanted, limit),
    ).fetchall()


def detail(conn, number: int) -> dict:
    row = conn.execute("SELECT * FROM monitoring.incidents WHERE incident_number = %s", (number,)).fetchone()
    if not row:
        raise LookupError(f"unknown incident: {number}")
    row["timeline"] = conn.execute(
        """SELECT occurred_at, actor, action, note FROM monitoring.incident_events
           WHERE incident_id = %s ORDER BY incident_event_id""", (row["incident_id"],)
    ).fetchall()
    return row


def act(conn, number: int, body: Action, actor: str) -> dict:
    row = conn.execute(
        "SELECT incident_id, status FROM monitoring.incidents WHERE incident_number = %s FOR UPDATE", (number,)
    ).fetchone()
    if not row:
        raise LookupError(f"unknown incident: {number}")
    allowed, target = TRANSITIONS[body.action]
    if row["status"] not in allowed:
        raise HTTPException(409, f"cannot {body.action} an incident that is {row['status']}")
    if body.action == "assign" and not body.assignee:
        raise HTTPException(422, "assignee is required")
    if body.action in ("comment", "resolve") and not body.note:
        raise HTTPException(422, "note is required")
    conn.execute(
        """UPDATE monitoring.incidents SET
             status = coalesce(%(target)s, status),
             assigned_to = coalesce(%(assignee)s, assigned_to,
                                    CASE WHEN %(action)s IN ('acknowledge','investigate') THEN %(actor)s END),
             acknowledged_at = CASE WHEN %(action)s IN ('acknowledge','investigate')
                                    THEN coalesce(acknowledged_at, now()) ELSE acknowledged_at END,
             resolved_at = CASE WHEN %(action)s = 'resolve' THEN now() ELSE resolved_at END,
             closed_at = CASE WHEN %(action)s = 'close' THEN now() ELSE closed_at END,
             resolution_notes = CASE WHEN %(action)s = 'resolve' THEN %(note)s ELSE resolution_notes END,
             root_cause = coalesce(%(root_cause)s, root_cause)
           WHERE incident_id = %(id)s""",
        {"target": target, "assignee": body.assignee, "action": body.action, "actor": actor, "note": body.note,
         "root_cause": body.root_cause, "id": row["incident_id"]},
    )
    note = body.note or (f"assigned to {body.assignee}" if body.assignee else None)
    _event(conn, row["incident_id"], actor, body.action, note)
    return detail(conn, number)
