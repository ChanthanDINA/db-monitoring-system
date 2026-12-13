"""Inventory models, persistence and Prometheus HTTP service discovery."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, IPvAnyAddress, StringConstraints, model_validator

Code = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")]
Host = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9]([A-Za-z0-9.:_-]{0,253}[A-Za-z0-9])?$")]
Port = Annotated[int, Field(ge=1, le=65535)]
EngineCode = Literal["POSTGRESQL", "MYSQL", "ORACLE", "SQLSERVER"]

JOBS = {"postgres": "POSTGRESQL", "mysql": "MYSQL", "oracle": "ORACLE", "sqlserver": "SQLSERVER"}


class ServerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    server_code: Code
    environment: str = Field(max_length=30)
    hostname: Host
    fqdn: Host | None = None
    ip_address: IPvAnyAddress | None = None
    operating_system: Literal["linux", "windows", "other"]
    os_version: str | None = Field(None, max_length=120)
    location: str | None = Field(None, max_length=120)
    owner_team: str | None = Field(None, max_length=120)
    criticality: Literal["low", "medium", "high", "critical"] = "medium"
    node_exporter_port: Port | None = None
    windows_exporter_port: Port | None = None
    enabled: bool = True

    @model_validator(mode="after")
    def one_exporter(self):
        if self.node_exporter_port and self.windows_exporter_port:
            raise ValueError("set node_exporter_port or windows_exporter_port, not both")
        return self


class InstanceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instance_code: Code
    server_code: Code
    engine: EngineCode
    instance_name: str = Field(max_length=255)
    address: Host
    port: Port
    service_name: str | None = Field(None, max_length=255)
    version: str | None = Field(None, max_length=120)
    role: str | None = Field(None, max_length=30)
    exporter_address: Host | None = None
    exporter_port: Port
    credential_reference: Code | None = None
    collect_slow_queries: bool = False
    backup_rpo_hours: int | None = Field(None, gt=0)
    enabled: bool = True

    @model_validator(mode="after")
    def credential_for_collection(self):
        if self.collect_slow_queries and not self.credential_reference:
            raise ValueError("collect_slow_queries requires credential_reference")
        return self


def _upsert(conn, table: str, key: str, values: dict) -> None:
    # Column names come from the models above, never from request data.
    columns = ", ".join(values)
    marks = ", ".join(f"%({c})s" for c in values)
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in values if c != key)
    conn.execute(
        f"INSERT INTO monitoring.{table}({columns}) VALUES ({marks}) ON CONFLICT ({key}) DO UPDATE SET {updates}",
        values,
    )


def lookup(conn, column: str, table: str, key: str, value: str):
    row = conn.execute(f"SELECT {column} AS id FROM monitoring.{table} WHERE {key} = %s", (value,)).fetchone()
    if not row:
        raise LookupError(f"unknown {key}: {value}")
    return row["id"]


def upsert_server(conn, item: ServerIn) -> None:
    values = item.model_dump(mode="json")
    values["environment_id"] = lookup(
        conn, "environment_id", "environments", "environment_code", values.pop("environment").upper()
    )
    _upsert(conn, "servers", "server_code", values)


def upsert_instance(conn, item: InstanceIn) -> None:
    values = item.model_dump(mode="json")
    values["server_id"] = lookup(conn, "server_id", "servers", "server_code", values.pop("server_code"))
    values["engine_id"] = lookup(conn, "engine_id", "database_engines", "engine_code", values.pop("engine"))
    _upsert(conn, "database_instances", "instance_code", values)


def _target(host: str, port: int, labels: dict) -> dict:
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    return {"targets": [f"{host}:{port}"], "labels": {k: str(v) for k, v in labels.items() if v}}


def discovery(conn, job: str) -> list[dict]:
    if job in ("linux-nodes", "windows-nodes"):
        column = "node_exporter_port" if job == "linux-nodes" else "windows_exporter_port"
        rows = conn.execute(
            f"""SELECT s.server_code AS instance, s.server_code,
                       coalesce(host(s.ip_address), s.fqdn, s.hostname) AS host, s.{column} AS port,
                       lower(e.environment_code) AS environment, s.criticality, s.owner_team
                FROM monitoring.servers s JOIN monitoring.environments e USING (environment_id)
                WHERE s.enabled AND s.{column} IS NOT NULL ORDER BY s.server_code"""
        )
    elif job in JOBS:
        rows = conn.execute(
            """SELECT d.instance_code AS instance, s.server_code, lower(g.engine_code) AS engine,
                      coalesce(d.exporter_address, d.address) AS host, d.exporter_port AS port,
                      lower(e.environment_code) AS environment, s.criticality, s.owner_team
               FROM monitoring.database_instances d
               JOIN monitoring.servers s USING (server_id)
               JOIN monitoring.environments e USING (environment_id)
               JOIN monitoring.database_engines g USING (engine_id)
               WHERE d.enabled AND s.enabled AND g.engine_code = %s ORDER BY d.instance_code""",
            (JOBS[job],),
        )
    else:
        raise LookupError(f"unknown job: {job}")
    return [
        _target(r["host"], r["port"], {
            "instance": r["instance"], "server": r["server_code"], "engine": r.get("engine"),
            "environment": r["environment"], "criticality": r["criticality"], "team": r["owner_team"],
        }) for r in rows
    ]
