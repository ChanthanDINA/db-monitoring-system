"""HTTP API: alert ingestion, service discovery, inventory, incidents, backups, maintenance."""
import hashlib
import hmac
import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

import httpx
import psycopg
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from . import incidents, inventory, metrics, settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
ALERTMANAGER = os.environ.get("ALERTMANAGER_URL", "http://alertmanager:9093")


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.service_tokens = {
        "webhook": settings.secret("webhook_token"),
        "discovery": settings.secret("discovery_token"),
    }
    with ConnectionPool(
        kwargs=settings.app_dsn() | {"row_factory": dict_row, "options": "-c statement_timeout=15000"},
        min_size=1, max_size=10, timeout=5, check=ConnectionPool.check_connection, open=False,
    ) as pool:
        app.state.pool = pool
        yield


app = FastAPI(title="DBA Command Center control plane", version="1.0.0", lifespan=lifespan,
              docs_url=None, redoc_url=None)


def db(request: Request):
    """One transaction per request; an exception rolls everything back, audit row included."""
    with request.app.state.pool.connection() as conn:
        yield conn


# scope="function" commits before the response is sent, so a 2xx always means durable.
Db = Annotated[psycopg.Connection, Depends(db, scope="function")]


def bearer(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "bearer token required", {"WWW-Authenticate": "Bearer"})
    return token


def service(name: str):
    def check(request: Request, token: Annotated[str, Depends(bearer)]) -> None:
        if not hmac.compare_digest(token.encode(), request.app.state.service_tokens[name].encode()):
            raise HTTPException(401, "invalid token", {"WWW-Authenticate": "Bearer"})
    return Depends(check)


def role(*allowed: str):
    def check(conn: Db, token: Annotated[str, Depends(bearer)]) -> str:
        row = conn.execute(
            """SELECT token_name, role FROM monitoring.api_tokens
               WHERE token_sha256 = %s AND revoked_at IS NULL AND expires_at > now()""",
            (hashlib.sha256(token.encode()).hexdigest(),),
        ).fetchone()
        if not row:
            raise HTTPException(401, "invalid token", {"WWW-Authenticate": "Bearer"})
        if row["role"] not in allowed:
            raise HTTPException(403, f"requires role: {' or '.join(allowed)}")
        return row["token_name"]
    return Depends(check)


Viewer = Annotated[str, role("viewer", "operator", "admin")]
Operator = Annotated[str, role("operator", "admin")]
Admin = Annotated[str, role("admin")]
Ingest = Annotated[str, role("ingest", "admin")]


def audit(conn, actor: str, action: str, target: str, detail: dict) -> None:
    conn.execute(
        "INSERT INTO monitoring.operator_audit(actor, action, target, detail) VALUES (%s, %s, %s, %s)",
        (actor, action, target, json.dumps(detail, default=str)),
    )


@app.exception_handler(LookupError)
async def not_found(_: Request, exc: LookupError):
    return JSONResponse({"detail": str(exc.args[0]) if exc.args else "not found"}, 404)


@app.exception_handler(psycopg.OperationalError)
async def database_unavailable(_: Request, exc: psycopg.OperationalError):
    logging.getLogger("api").error("database error: %s", exc)
    return JSONResponse({"detail": "management database unavailable"}, 503)


@app.exception_handler(psycopg.IntegrityError)
async def conflict(_: Request, exc: psycopg.IntegrityError):
    return JSONResponse({"detail": exc.diag.message_primary}, 409)


# --- platform endpoints -------------------------------------------------------

@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
def readyz(conn: Db):
    conn.execute("SELECT 1")
    return {"status": "ready"}


@app.get("/metrics", include_in_schema=False)
def prometheus_metrics(conn: Db):
    return Response(metrics.render(conn), media_type=CONTENT_TYPE_LATEST)


@app.get("/sd/{job}", include_in_schema=False, dependencies=[service("discovery")])
def service_discovery(job: str, conn: Db):
    return inventory.discovery(conn, job)


@app.post("/webhooks/alertmanager", include_in_schema=False, dependencies=[service("webhook")])
def alertmanager_webhook(payload: incidents.Webhook, conn: Db):
    recorded = incidents.ingest(conn, payload)
    metrics.webhook_received()
    return {"recorded": recorded}


# --- inventory ----------------------------------------------------------------

@app.get("/api/v1/servers")
def list_servers(conn: Db, _: Viewer):
    return conn.execute(
        """SELECT s.server_code, e.environment_code AS environment, s.hostname, s.fqdn,
                  host(s.ip_address) AS ip_address, s.operating_system, s.criticality, s.owner_team,
                  s.node_exporter_port, s.windows_exporter_port, s.enabled
           FROM monitoring.servers s JOIN monitoring.environments e USING (environment_id)
           ORDER BY s.server_code"""
    ).fetchall()


@app.put("/api/v1/servers/{code}")
def put_server(code: str, item: inventory.ServerIn, conn: Db, actor: Admin):
    if code != item.server_code:
        raise HTTPException(422, "server_code must match the URL")
    inventory.upsert_server(conn, item)
    audit(conn, actor, "server.put", code, item.model_dump(mode="json"))
    return item


@app.get("/api/v1/instances")
def list_instances(conn: Db, _: Viewer):
    return conn.execute("SELECT * FROM monitoring.v_database_inventory ORDER BY instance_code").fetchall()


@app.put("/api/v1/instances/{code}")
def put_instance(code: str, item: inventory.InstanceIn, conn: Db, actor: Admin):
    if code != item.instance_code:
        raise HTTPException(422, "instance_code must match the URL")
    inventory.upsert_instance(conn, item)
    audit(conn, actor, "instance.put", code, item.model_dump(mode="json"))
    return item


# --- incidents ----------------------------------------------------------------

@app.get("/api/v1/incidents")
def list_incidents(conn: Db, _: Viewer,
                   status: Literal["active", "open", "acknowledged", "investigating", "resolved", "closed"] = "active",
                   limit: Annotated[int, Query(ge=1, le=500)] = 100):
    return incidents.listing(conn, status, limit)


@app.get("/api/v1/incidents/{number}")
def get_incident(number: int, conn: Db, _: Viewer):
    return incidents.detail(conn, number)


@app.post("/api/v1/incidents/{number}/actions")
def incident_action(number: int, body: incidents.Action, conn: Db, actor: Operator):
    result = incidents.act(conn, number, body, actor)
    audit(conn, actor, f"incident.{body.action}", str(number), body.model_dump(exclude_none=True))
    return result


# --- backups ------------------------------------------------------------------

class BackupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instance_code: str
    backup_type: Literal["full", "differential", "incremental", "log", "logical", "snapshot", "restore-test"]
    status: Literal["running", "success", "failed", "warning"]
    started_at: AwareDatetime
    completed_at: AwareDatetime | None = None
    backup_size_bytes: int | None = Field(None, ge=0)
    backup_location: str | None = Field(None, max_length=1000)
    error_message: str | None = Field(None, max_length=4000)

    @model_validator(mode="after")
    def times(self):
        if self.status == "success" and not self.completed_at:
            raise ValueError("completed_at is required for a successful backup")
        if self.completed_at and self.completed_at < self.started_at:
            raise ValueError("completed_at is before started_at")
        # A future timestamp would hide an RPO breach.
        latest = self.completed_at or self.started_at
        if (latest - datetime.now(latest.tzinfo)).total_seconds() > 300:
            raise ValueError("timestamps may not be in the future")
        return self


@app.post("/api/v1/backups", status_code=201)
def record_backup(item: BackupIn, conn: Db, _: Ingest):
    values = item.model_dump()
    values["instance_id"] = inventory.lookup(
        conn, "instance_id", "database_instances", "instance_code", values.pop("instance_code"))
    return conn.execute(
        """INSERT INTO monitoring.backup_history(instance_id, backup_type, status, started_at, completed_at,
                                                 backup_size_bytes, backup_location, error_message)
           VALUES (%(instance_id)s, %(backup_type)s, %(status)s, %(started_at)s, %(completed_at)s,
                   %(backup_size_bytes)s, %(backup_location)s, %(error_message)s) RETURNING backup_id""",
        values,
    ).fetchone()


@app.get("/api/v1/backups/status")
def backup_status(conn: Db, _: Viewer):
    return conn.execute("SELECT * FROM monitoring.v_backup_status ORDER BY rpo_breached DESC, instance_code").fetchall()


# --- maintenance windows ------------------------------------------------------

class MaintenanceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_name: str = Field(min_length=3, max_length=160)
    job_type: str = Field("maintenance", max_length=60)
    server_code: str | None = None
    instance_code: str | None = None
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    notes: str | None = Field(None, max_length=2000)

    @model_validator(mode="after")
    def window(self):
        if bool(self.server_code) == bool(self.instance_code):
            raise ValueError("set exactly one of server_code or instance_code")
        duration = (self.ends_at - self.starts_at).total_seconds()
        if not 0 < duration <= 7 * 86400:
            raise ValueError("window must be longer than zero and at most 7 days")
        if self.ends_at <= datetime.now(self.ends_at.tzinfo):
            raise ValueError("window is already over")
        return self


def alertmanager(method: str, path: str, **kwargs) -> httpx.Response:
    try:
        response = httpx.request(method, ALERTMANAGER + path, timeout=5, **kwargs)
        response.raise_for_status()
        return response
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Alertmanager request failed: {exc}") from exc


@app.post("/api/v1/maintenance", status_code=201)
def schedule_maintenance(item: MaintenanceIn, conn: Db, actor: Operator):
    if item.server_code:
        label, code = "server", item.server_code
        server_id, instance_id = inventory.lookup(conn, "server_id", "servers", "server_code", code), None
    else:
        label, code = "instance", item.instance_code
        server_id, instance_id = None, inventory.lookup(
            conn, "instance_id", "database_instances", "instance_code", code)
    job = conn.execute(
        """INSERT INTO monitoring.maintenance_jobs(server_id, instance_id, job_name, job_type, planned_start,
                                                   planned_end, owner, notes)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING job_id""",
        (server_id, instance_id, item.job_name, item.job_type, item.starts_at, item.ends_at, actor, item.notes),
    ).fetchone()
    audit(conn, actor, "maintenance.create", code, item.model_dump())
    # Last step: if Alertmanager refuses, the database work rolls back.
    silence = alertmanager("POST", "/api/v2/silences", json={
        "matchers": [{"name": label, "value": code, "isRegex": False, "isEqual": True}],
        "startsAt": item.starts_at.isoformat(), "endsAt": item.ends_at.isoformat(),
        "createdBy": actor, "comment": f"{item.job_name} (job {job['job_id']})",
    }).json()["silenceID"]
    conn.execute("UPDATE monitoring.maintenance_jobs SET silence_id = %s WHERE job_id = %s", (silence, job["job_id"]))
    return {"job_id": job["job_id"], "silence_id": silence}


@app.delete("/api/v1/maintenance/{job_id}", status_code=204)
def cancel_maintenance(job_id: UUID, conn: Db, actor: Operator):
    row = conn.execute(
        """UPDATE monitoring.maintenance_jobs SET status = 'cancelled'
           WHERE job_id = %s AND status = 'planned' RETURNING silence_id, planned_end""", (job_id,)
    ).fetchone()
    if not row:
        raise LookupError("no planned maintenance with that id")
    audit(conn, actor, "maintenance.cancel", str(job_id), {})
    if row["silence_id"] and row["planned_end"] > datetime.now(row["planned_end"].tzinfo):
        alertmanager("DELETE", f"/api/v2/silence/{row['silence_id']}")


@app.get("/api/v1/audit")
def audit_trail(conn: Db, _: Admin, limit: Annotated[int, Query(ge=1, le=1000)] = 200):
    return conn.execute(
        "SELECT * FROM monitoring.operator_audit ORDER BY audit_id DESC LIMIT %s", (limit,)
    ).fetchall()
