"""Slow-query collector: samples cumulative engine statistics and stores masked per-interval deltas."""
import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import oracledb
import psycopg
import pymssql
import pymysql
from psycopg.rows import dict_row

from . import settings
from .masking import mask_sql

log = logging.getLogger("collector")
INTERVAL = settings.env_int("SLOW_QUERY_INTERVAL_SECONDS", 300)
TOP_N = settings.env_int("SLOW_QUERY_TOP_N", 25)
RETENTION_DAYS = settings.env_int("SLOW_QUERY_RETENTION_DAYS", 30)
ALERT_RETENTION_DAYS = settings.env_int("ALERT_RETENTION_DAYS", 400)
CREDENTIALS = Path(os.environ.get("DB_CREDENTIALS_DIR", "/run/db-credentials"))
HEARTBEAT = Path("/tmp/collector-heartbeat")
CAP = 1000  # statements read per sample
TIMEOUT = 15
LEADER_LOCK = 728_002


@dataclass(frozen=True)
class Stat:
    fingerprint: str
    database: str | None
    user: str | None
    text: str | None
    calls: int
    total_ms: float
    max_ms: float | None
    rows: int | None

    @property
    def key(self):
        return self.fingerprint, self.database, self.user


def load_credential(reference: str) -> dict:
    """JSON file: username, password, optional database and engine-specific TLS options."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", reference):
        raise ValueError("invalid credential_reference")
    data = json.loads((CREDENTIALS / f"{reference}.json").read_text(encoding="utf-8-sig"))
    if not data.get("username") or not data.get("password"):
        raise ValueError(f"credential {reference} needs username and password")
    return data


# TLS is on by default for every engine; a credential file must opt out explicitly.

def read_postgres(target: dict, cred: dict) -> list[Stat]:
    with psycopg.connect(
        host=target["address"], port=target["port"], dbname=cred.get("database", "postgres"),
        user=cred["username"], password=cred["password"], sslmode=cred.get("sslmode", "require"),
        sslrootcert=cred.get("ca_file"), connect_timeout=5, application_name="dbacc-collector",
        options=f"-c statement_timeout={TIMEOUT * 1000} -c default_transaction_read_only=on",
    ) as conn:
        rows = conn.execute(
            """SELECT s.queryid::text, d.datname, r.rolname, left(s.query, 8000), s.calls,
                      s.total_exec_time, s.max_exec_time, s.rows
               FROM pg_stat_statements s
               LEFT JOIN pg_database d ON d.oid = s.dbid LEFT JOIN pg_roles r ON r.oid = s.userid
               WHERE s.queryid IS NOT NULL AND s.toplevel AND r.rolname IS DISTINCT FROM current_user
               ORDER BY s.total_exec_time DESC LIMIT %s""", (CAP,)
        ).fetchall()
    return [Stat(*r) for r in rows]


def read_mysql(target: dict, cred: dict) -> list[Stat]:
    tls = {"ssl_disabled": True}
    if cred.get("tls", True):
        tls = ({"ssl_ca": cred["ca_file"], "ssl_verify_cert": True, "ssl_verify_identity": True}
               if cred.get("ca_file") else {"ssl": {"check_hostname": False, "verify_mode": "none"}})
    conn = pymysql.connect(host=target["address"], port=target["port"], user=cred["username"],
                           password=cred["password"], database="performance_schema", connect_timeout=5,
                           read_timeout=TIMEOUT, write_timeout=TIMEOUT, **tls)
    try:
        with conn.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
            # Timers are picoseconds.
            cur.execute(
                """SELECT DIGEST, SCHEMA_NAME, NULL, LEFT(DIGEST_TEXT, 8000), COUNT_STAR, SUM_TIMER_WAIT / 1e9,
                          MAX_TIMER_WAIT / 1e9, SUM_ROWS_SENT + SUM_ROWS_AFFECTED
                   FROM events_statements_summary_by_digest
                   WHERE DIGEST IS NOT NULL ORDER BY SUM_TIMER_WAIT DESC LIMIT %s""", (CAP,))
            return [Stat(r[0], r[1], r[2], r[3], int(r[4]), float(r[5]), float(r[6]), int(r[7])) for r in cur]
    finally:
        conn.close()


def read_sqlserver(target: dict, cred: dict) -> list[Stat]:
    with pymssql.connect(server=target["address"], port=str(target["port"]), user=cred["username"],
                         password=cred["password"], database="master", login_timeout=5, timeout=TIMEOUT,
                         encryption="require" if cred.get("tls", True) else "off",
                         appname="dbacc-collector", read_only=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED; SET LOCK_TIMEOUT 2000;")
            # Aggregate first, then resolve text once per hash: sql_text per plan is expensive.
            cur.execute(
                f"""WITH q AS (
                      SELECT TOP ({CAP}) query_hash, SUM(execution_count) AS calls,
                             SUM(total_elapsed_time) / 1000.0 AS total_ms, MAX(max_elapsed_time) / 1000.0 AS max_ms,
                             SUM(total_rows) AS total_rows, MAX(sql_handle) AS sql_handle,
                             MAX(statement_start_offset) AS s, MAX(statement_end_offset) AS e
                      FROM sys.dm_exec_query_stats WHERE query_hash <> 0x0
                      GROUP BY query_hash ORDER BY SUM(total_elapsed_time) DESC)
                    SELECT CONVERT(varchar(34), q.query_hash, 1), DB_NAME(t.dbid), NULL,
                           CASE WHEN q.e >= q.s OR q.e = -1 THEN
                             SUBSTRING(t.text, q.s / 2 + 1,
                               CASE WHEN q.e = -1 THEN 8000 ELSE (q.e - q.s) / 2 + 1 END)
                           ELSE LEFT(t.text, 8000) END,
                           q.calls, q.total_ms, q.max_ms, q.total_rows
                    FROM q OUTER APPLY sys.dm_exec_sql_text(q.sql_handle) t""")
            return [Stat(r[0], r[1], r[2], r[3], int(r[4]), float(r[5]), float(r[6]), int(r[7] or 0)) for r in cur]


def read_oracle(target: dict, cred: dict) -> list[Stat]:
    # V$SQLSTATS is not part of the separately licensed Diagnostics Pack (unlike AWR/ASH).
    service = target["service_name"]
    if not service:
        raise ValueError("Oracle instances need service_name in the inventory")
    conn = oracledb.connect(user=cred["username"], password=cred["password"], host=target["address"],
                            port=target["port"], service_name=service, tcp_connect_timeout=5,
                            protocol="tcps" if cred.get("tls", True) else "tcp",
                            wallet_location=cred.get("wallet_dir"))
    try:
        conn.call_timeout = TIMEOUT * 1000
        with conn.cursor() as cur:
            cur.execute(
                """SELECT * FROM (
                     SELECT sql_id, SYS_CONTEXT('USERENV', 'CON_NAME') AS db, NULL AS username, sql_text, executions,
                            elapsed_time / 1000 AS total_ms, NULL AS max_ms, rows_processed
                     FROM v$sqlstats WHERE executions > 0 ORDER BY elapsed_time DESC)
                   WHERE ROWNUM <= :cap""", cap=CAP)
            return [Stat(r[0], r[1], r[2], r[3], int(r[4]), float(r[5]), None, int(r[7])) for r in cur]
    finally:
        conn.close()


READERS = {"POSTGRESQL": read_postgres, "MYSQL": read_mysql, "SQLSERVER": read_sqlserver, "ORACLE": read_oracle}


def interval_deltas(previous: dict, current: list[Stat], truncated: bool) -> list[tuple[Stat, int, float, int | None]]:
    """Activity since the previous sample: (stat, calls, total_ms, rows), slowest total first."""
    out = []
    for stat in current:
        before = previous.get(stat.key)
        if before is None:
            if truncated:
                # It may have existed just below the cap, so its lifetime total is not this interval's.
                continue
            calls, total, rows = stat.calls, stat.total_ms, stat.rows
        elif stat.calls < before.calls or stat.total_ms < before.total_ms:  # statistics reset or plan evicted
            calls, total, rows = stat.calls, stat.total_ms, stat.rows
        else:
            calls, total = stat.calls - before.calls, stat.total_ms - before.total_ms
            rows = None if stat.rows is None else max(stat.rows - (before.rows or 0), 0)
        if calls > 0:
            out.append((stat, calls, total, rows))
    return sorted(out, key=lambda d: d[2], reverse=True)[:TOP_N]


class Collector:
    def __init__(self):
        # Baselines are in memory: after a restart the first cycle only re-baselines.
        self.baseline: dict = {}

    def collect(self, target: dict) -> None:
        """One broken target must never stop the others, so every failure ends up in collector_status."""
        error = None
        try:
            self._sample(target)
        except Exception as exc:
            # Type and first line only: driver messages can echo connection details.
            error = f"{type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}"[:500].replace("\0", " ")
            log.warning("%s: %s", target["instance_code"], error)
        try:
            with psycopg.connect(**settings.app_dsn()) as conn:
                conn.execute(
                    """INSERT INTO monitoring.collector_status(instance_id, last_attempt_at, last_success_at, last_error)
                       VALUES (%(id)s, now(), CASE WHEN %(error)s::text IS NULL THEN now() END, %(error)s)
                       ON CONFLICT (instance_id) DO UPDATE SET last_attempt_at = now(), last_error = EXCLUDED.last_error,
                         last_success_at = coalesce(EXCLUDED.last_success_at, monitoring.collector_status.last_success_at)
                    """, {"id": target["instance_id"], "error": error})
        except psycopg.Error as exc:
            log.error("%s: cannot record status: %s", target["instance_code"], exc)

    def _sample(self, target: dict) -> None:
        instance_id, engine = target["instance_id"], target["engine_code"]
        stats = READERS[engine](target, load_credential(target["credential_reference"]))
        current = {s.key: s for s in stats}
        previous = self.baseline.get(instance_id)
        self.baseline[instance_id] = current
        if previous is None:
            return
        rows = [(instance_id, stat.database, stat.user, stat.fingerprint, mask_sql(stat.text, engine), calls,
                 total / calls, stat.max_ms, total, count)
                for stat, calls, total, count in interval_deltas(previous, list(current.values()), len(stats) >= CAP)]
        with psycopg.connect(**settings.app_dsn()) as conn, conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO monitoring.slow_queries(instance_id, observed_at, database_name, database_user,
                     query_fingerprint, query_text_masked, calls, mean_duration_ms, max_duration_ms,
                     total_duration_ms, rows_processed, source_system)
                   VALUES (%s, now(), %s, %s, %s, %s, %s, %s, %s, %s, %s, 'control-plane')""", rows)


def purge(conn) -> None:
    for table, column, days in (("slow_queries", "observed_at", RETENTION_DAYS),
                                ("alert_events", "received_at", ALERT_RETENTION_DAYS)):
        extra = "AND status = 'resolved'" if table == "alert_events" else ""
        while conn.execute(
            f"""DELETE FROM monitoring.{table} WHERE ctid = ANY(ARRAY(
                  SELECT ctid FROM monitoring.{table}
                  WHERE {column} < now() - make_interval(days => %s) {extra} LIMIT 5000))""", (days,)
        ).rowcount:
            pass


def targets(conn) -> list[dict]:
    return conn.execute(
        """SELECT d.instance_id, d.instance_code, d.address, d.port, d.service_name, d.credential_reference, g.engine_code
           FROM monitoring.database_instances d
           JOIN monitoring.servers s USING (server_id) JOIN monitoring.database_engines g USING (engine_id)
           WHERE d.enabled AND s.enabled AND d.collect_slow_queries"""
    ).fetchall()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    collector, stop = Collector(), threading.Event()
    last_purge = 0.0
    with psycopg.connect(**settings.app_dsn(), row_factory=dict_row, autocommit=True) as conn:
        # A second replica waits here as a hot standby instead of double-collecting.
        while not conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (LEADER_LOCK,)).fetchone()["ok"]:
            HEARTBEAT.touch()
            stop.wait(10)
        log.info("leader; interval=%ss top_n=%s", INTERVAL, TOP_N)
        with ThreadPoolExecutor(max_workers=8) as pool:
            while True:
                started = time.monotonic()
                due = targets(conn)
                list(pool.map(collector.collect, due))
                if started - last_purge > 86400 or not last_purge:
                    purge(conn)
                    last_purge = started
                HEARTBEAT.touch()
                log.info("collected %d instance(s) in %.1fs", len(due), time.monotonic() - started)
                stop.wait(max(INTERVAL - (time.monotonic() - started), 1))


if __name__ == "__main__":
    main()
