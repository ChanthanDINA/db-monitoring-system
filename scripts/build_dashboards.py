#!/usr/bin/env python3
"""Generate config/grafana/dashboards/*.json. Standard library only.

    python scripts/build_dashboards.py          write files
    python scripts/build_dashboards.py --check  fail if committed files are out of date (CI)
"""
import json
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "config/grafana/dashboards"
PROM = {"type": "prometheus", "uid": "prometheus"}
SQL = {"type": "grafana-postgresql-datasource", "uid": "management-db"}
BLUE, GOOD, WARN, CRIT = "#338ced", "#0aac23", "#fbb315", "#dc3c3d"
FLEET = 'environment=~"$environment"'
INST = 'instance=~"$instance"'


def steps(*pairs):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for c, v in pairs]}


OK_IS_ZERO = steps((GOOD, None), (CRIT, 1))
HIGH_IS_BAD = steps((GOOD, None), (WARN, 0.85), (CRIT, 0.95))
UP_DOWN = [{"type": "value", "options": {"1": {"text": "UP", "color": GOOD}, "0": {"text": "DOWN", "color": CRIT}}}]


def prom(expr, legend="", ref="A", instant=False, table=False):
    return {"refId": ref, "expr": expr, "legendFormat": legend, "instant": instant, "range": not instant,
            "format": "table" if table else "time_series"}


def panel(kind, title, w, h, targets, unit="short", ds=PROM, description="", options=None, defaults=None, **extra):
    return {"type": kind, "title": title, "_w": w, "_h": h, "datasource": ds, "description": description,
            "targets": [t | {"datasource": ds} for t in targets], "options": options or {},
            "fieldConfig": {"defaults": {"unit": unit} | (defaults or {}), "overrides": extra.pop("overrides", [])},
            **extra}


def stat(title, expr, thresholds=None, unit="short", w=4, description=""):
    return panel("stat", title, w, 4, [prom(expr, instant=True)], unit, description=description,
                 options={"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "value", "graphMode": "none"},
                 defaults={"color": {"mode": "thresholds"}, "thresholds": thresholds or steps((BLUE, None))})


def series(title, targets, unit="short", w=12, h=8, limit=None, maximum=None, description=""):
    """Line chart. With several series, colour follows the series name so filtering never repaints it."""
    targets = [prom(targets, "{{instance}}")] if isinstance(targets, str) else targets
    custom = {"lineWidth": 2, "fillOpacity": 0, "showPoints": "never", "spanNulls": False}
    defaults = {"custom": custom, "min": 0, "color": {"mode": "palette-classic-by-name"}}
    if maximum is not None:
        defaults["max"] = maximum
    if limit is not None:
        defaults["thresholds"] = steps(("transparent", None), (CRIT, limit))
        custom["thresholdsStyle"] = {"mode": "line"}
    return panel("timeseries", title, w, h, targets, unit, description=description, defaults=defaults,
                 options={"legend": {"displayMode": "list", "placement": "bottom"},
                          "tooltip": {"mode": "multi", "sort": "desc"}})


def availability(title, expr, legend, w=24, h=7):
    return panel("state-timeline", title, w, h, [prom(expr, legend)],
                 defaults={"mappings": UP_DOWN, "custom": {"fillOpacity": 80, "lineWidth": 0}},
                 options={"showValue": "never", "mergeValues": True, "rowHeight": 0.8,
                          "legend": {"displayMode": "list", "placement": "bottom"}})


def table(title, sql, w=24, h=9, overrides=(), description=""):
    return panel("table", title, w, h, [{"refId": "A", "rawSql": sql, "format": "table", "rawQuery": True,
                                         "editorMode": "code"}],
                 ds=SQL, description=description, overrides=list(overrides),
                 options={"cellHeight": "sm", "showHeader": True})


def column(name, **props):
    return {"matcher": {"id": "byName", "options": name},
            "properties": [{"id": k.replace("__", "."), "value": v} for k, v in props.items()]}


def coloured(name, mapping):
    options = {text: {"text": text, "color": color} for text, color in mapping.items()}
    return column(name, mappings=[{"type": "value", "options": options}],
                  custom__cellOptions={"type": "color-text"})


def variable(name, query, label=None):
    return {"name": name, "label": label or name.title(), "type": "query", "datasource": PROM,
            "query": {"query": query, "refId": "v"}, "definition": query, "refresh": 2, "includeAll": True,
            "multi": True, "allValue": ".*", "current": {"text": ["All"], "value": ["$__all"]}, "sort": 1}


def dashboard(uid, title, panels, variables=(), time="now-6h"):
    x = y = row = 0
    for number, p in enumerate(panels, 1):
        w, h = p.pop("_w"), p.pop("_h")
        if x + w > 24:
            x, y, row = 0, y + row, 0
        p["id"], p["gridPos"] = number, {"x": x, "y": y, "w": w, "h": h}
        x, row = x + w, max(row, h)
    return {"uid": uid, "title": title, "tags": ["dba"], "timezone": "", "schemaVersion": 41, "version": 1,
            "refresh": "1m", "time": {"from": time, "to": "now"}, "editable": False, "graphTooltip": 1,
            "links": [{"type": "dashboards", "tags": ["dba"], "asDropdown": True, "title": "Dashboards",
                       "includeVars": False, "keepTime": True}],
            "templating": {"list": list(variables)}, "annotations": {"list": []}, "panels": panels}


def on_server(metric, where):
    """A server figure repeated for every database on that server, carrying the database's labels."""
    return f"(dba:database_up{{{where}}} >= bool 0) * on (server) group_left () {metric}"


def resource_table(where, h=9):
    """One row per database: total, used and percentage of CPU, memory and disk of its server."""
    queries, names, overrides = [], {}, []

    def add(title, expr, unit, width=92, **props):
        ref = chr(ord("A") + len(queries))
        queries.append(prom(expr, ref=ref, instant=True, table=True))
        names[f"Value #{ref}"] = title
        overrides.append(column(title, unit=unit, custom__width=width, **props))

    for title, metric, unit in (("CPU", "cpu", "cores"), ("RAM", "memory", "bytes"), ("Disk", "disk", "bytes")):
        total = f"dba:server_{metric}_" + ("cores" if metric == "cpu" else "total_bytes")
        used = f"dba:server_{metric}_used_" + ("cores" if metric == "cpu" else "bytes")
        shown = {"unit": "suffix: cores"} if unit == "cores" else {"unit": unit}
        add(f"{title} total", on_server(total, where), shown["unit"], decimals=0 if unit == "cores" else 1)
        add(f"{title} used", on_server(used, where), shown["unit"], decimals=1)
        add(f"{title} used %", on_server(f"({used} / {total})", where), "percentunit", 115, min=0, max=1, decimals=0,
            thresholds=steps((GOOD, None), (WARN, 0.85), (CRIT, 0.93)), color={"mode": "thresholds"},
            custom__cellOptions={"type": "gauge", "mode": "basic", "valueDisplayMode": "text"})
    add("Database size", f"dba:size_bytes{{{where}}}", "bytes", 110, decimals=1)
    order = ["instance", "engine", "server", *names]
    hidden = {k: True for k in ("Time", "environment", "criticality", "team", "__name__")}
    return panel("table", "CPU, RAM and disk by database", 24, h, queries,
                 description="Totals and usage of the server each database runs on. Databases sharing a server show the "
                             "same figures. Database size is the space taken by the database itself.",
                 options={"cellHeight": "sm", "showHeader": True},
                 overrides=[column("Database", custom__width=145), column("Engine", custom__width=95),
                            column("Server", custom__width=150), *overrides],
                 transformations=[{"id": "merge", "options": {}}, {"id": "organize", "options": {
                     "excludeByName": hidden, "indexByName": {n: i for i, n in enumerate(order)},
                     "renameByName": {"instance": "Database", "engine": "Engine", "server": "Server"} | names}}])


def used_and_total(title, used, total, unit, h=8):
    """Usage over time against the total, one pair of lines per server."""
    chart = series(title, [prom(used + '{server=~"$server"}', "{{server}} used"),
                           prom(total + '{server=~"$server"}', "{{server}} total", "B")], unit, h=h)
    chart["fieldConfig"]["overrides"] = [{"matcher": {"id": "byFrameRefID", "options": "B"}, "properties": [
        {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [8, 6]}},
        {"id": "custom.lineWidth", "value": 1}]}]
    return chart


SEVERITY = coloured("severity", {"critical": CRIT, "warning": WARN})
ENV_VAR = variable("environment", "label_values(dba:database_up, environment)")


def engine_dashboard(uid, title, engine, panels):
    where = f'engine="{engine}",{INST}'
    common = [
        availability("Availability", f"dba:database_up{{{where}}}", "{{instance}}", h=5),
        series("Connections used", f"dba:connections_used:ratio{{{where}}}", "percentunit", limit=0.95, maximum=1),
    ]
    return dashboard(uid, title, common + panels,
                     [variable("instance", f'label_values(dba:database_up{{engine="{engine}"}}, instance)')])


BY = "sum by (instance)"
DASHBOARDS = {
    "fleet-overview": dashboard("dba-fleet", "Fleet overview", [
        stat("Databases monitored", f"count(dba:database_up{{{FLEET}}})"),
        stat("Databases down", f"count(dba:database_up{{{FLEET}}} == 0) or vector(0)", OK_IS_ZERO),
        stat("Hosts unreachable", f'count(up{{job=~"linux-nodes|windows-nodes",{FLEET}}} == 0) or vector(0)', OK_IS_ZERO),
        stat("Critical alerts firing", f'count(ALERTS{{alertstate="firing",severity="critical",{FLEET}}}) or vector(0)',
             OK_IS_ZERO),
        stat("Unresolved incidents", "sum(dbacc_incidents_active)", steps((GOOD, None), (WARN, 1)),
             description="All environments."),
        stat("Backups past RPO", f"count(time() - dbacc_backup_last_success_timestamp_seconds{{{FLEET}}}"
             f" > dbacc_backup_rpo_seconds{{{FLEET}}}) or vector(0)", OK_IS_ZERO),
        availability("Database availability", f"dba:database_up{{{FLEET}}}", "{{instance}} ({{engine}})", h=10),
        resource_table(FLEET),
        series("Connections used, ten highest", [prom(f"topk(10, dba:connections_used:ratio{{{FLEET}}})", "{{instance}}")],
               "percentunit", limit=0.95, maximum=1),
        series("Replication lag", f"dba:replication_lag_seconds{{{FLEET}}}", "s",
               description="Replicas only. Empty when no replica is registered."),
        series("Transaction rate", f"dba:transactions:rate5m{{{FLEET}}}", "ops",
               description="Commits for PostgreSQL and Oracle, explicit commits and rollbacks for MySQL, batch requests for "
                           "SQL Server. Compare an instance with itself, not with another engine."),
        series("Database size", f"dba:size_bytes{{{FLEET}}}", "bytes",
               description="MySQL needs the exporter flag --collect.info_schema.innodb_tablespaces."),
    ], [ENV_VAR]),

    "resources": dashboard("dba-resources", "CPU, RAM and disk", [
        resource_table('server=~"$server"', h=10),
        used_and_total("CPU cores", "dba:server_cpu_used_cores", "dba:server_cpu_cores", "short"),
        used_and_total("RAM", "dba:server_memory_used_bytes", "dba:server_memory_total_bytes", "bytes"),
        used_and_total("Disk", "dba:server_disk_used_bytes", "dba:server_disk_total_bytes", "bytes"),
        series("Database size", 'dba:size_bytes{server=~"$server"}', "bytes"),
    ], [variable("server", "label_values(dba:database_up, server)")]),

    "postgresql": engine_dashboard("dba-postgresql", "PostgreSQL", "postgresql", [
        series("Cache hit ratio", [prom(
            f"{BY} (rate(pg_stat_database_blks_hit{{{INST}}}[5m])) / ({BY} (rate(pg_stat_database_blks_hit{{{INST}}}[5m])"
            f" + rate(pg_stat_database_blks_read{{{INST}}}[5m])) > 0)", "{{instance}}")], "percentunit", maximum=1),
        series("Commits", f"{BY} (rate(pg_stat_database_xact_commit{{{INST}}}[5m]))", "ops"),
        series("Rollbacks", f"{BY} (rate(pg_stat_database_xact_rollback{{{INST}}}[5m]))", "ops"),
        series("Longest open transaction",
               f'max by (instance) (pg_stat_activity_max_tx_duration{{{INST},state=~"active|idle in transaction.*"}})', "s"),
        series("Temporary file writes", f"{BY} (rate(pg_stat_database_temp_bytes{{{INST}}}[5m]))", "Bps",
               description="Sorts and hashes spilling to disk: work_mem is too small or a query needs tuning."),
        series("Oldest unfrozen transaction age",
               f"max by (instance) (pg_database_wraparound_age_datfrozenxid_seconds{{{INST}}})", limit=1e9),
        series("Deadlocks in 10 minutes", f'dba:deadlocks:increase10m{{engine="postgresql",{INST}}}'),
        series("WAL on disk", f"pg_wal_size_bytes{{{INST}}}", "bytes"),
    ]),
    "mysql": engine_dashboard("dba-mysql", "MySQL", "mysql", [
        series("Queries", f"rate(mysql_global_status_queries{{{INST}}}[5m])", "ops"),
        series("Slow queries", f"rate(mysql_global_status_slow_queries{{{INST}}}[5m])", "ops",
               description="Statements longer than long_query_time."),
        series("InnoDB buffer pool hit ratio", [prom(
            f"1 - rate(mysql_global_status_innodb_buffer_pool_reads{{{INST}}}[5m])"
            f" / (rate(mysql_global_status_innodb_buffer_pool_read_requests{{{INST}}}[5m]) > 0)", "{{instance}}")],
            "percentunit", maximum=1),
        series("Running threads", f"mysql_global_status_threads_running{{{INST}}}"),
        series("Row lock waits", f"rate(mysql_global_status_innodb_row_lock_waits{{{INST}}}[5m])", "ops"),
        series("Aborted connections", f"rate(mysql_global_status_aborted_connects{{{INST}}}[5m])", "ops"),
        series("Temporary tables on disk", f"rate(mysql_global_status_created_tmp_disk_tables{{{INST}}}[5m])", "ops"),
    ]),
    "sqlserver": engine_dashboard("dba-sqlserver", "SQL Server", "sqlserver", [
        series("Batch requests", f"rate(sqlserver_batch_requests_total{{{INST}}}[5m])", "ops"),
        series("Blocked sessions", f"sqlserver_blocked_sessions{{{INST}}}"),
        series("Page life expectancy", f"sqlserver_page_life_expectancy_seconds{{{INST}}}", "s"),
        series("Top waits", [prom(f"topk(8, rate(sqlserver_wait_seconds_total{{{INST}}}[5m]))",
                                  "{{instance}} {{wait_type}}")], "s", description="Seconds waited per second."),
        series("Deadlocks in 10 minutes", f'dba:deadlocks:increase10m{{engine="sqlserver",{INST}}}'),
        series("Database size", [prom(f"sqlserver_database_size_bytes{{{INST}}}", "{{instance}} {{database_name}}")], "bytes"),
        series("Hours since last full backup", [prom(
            f"(time() - (sqlserver_last_full_backup_timestamp_seconds{{{INST}}} > 0)) / 3600",
            "{{instance}} {{database_name}}")], "h", description="Databases never backed up are not shown."),
    ]),
    "oracle": engine_dashboard("dba-oracle", "Oracle", "oracle", [
        series("Sessions by state", [prom(
            f'sum by (instance, status) (oracledb_sessions_value{{{INST},type="USER"}})', "{{instance}} {{status}}")]),
        series("Tablespace used", [prom(f"oracledb_tablespace_used_percent{{{INST}}}", "{{instance}} {{tablespace}}")],
               "percent", limit=97, maximum=100),
        series("Wait time by class", [
            prom(f"sum by (instance) (oracledb_wait_time_{c}{{{INST}}})", f"{{{{instance}}}} {c.replace('_', ' ')}", ref)
            for ref, c in zip("ABCDEF", ("user_io", "system_io", "concurrency", "application", "commit", "network"))],
            description="Wait time per wait class as reported by the Oracle exporter."),
        series("Commits", f"rate(oracledb_activity_user_commits{{{INST}}}[5m])", "ops"),
        series("Rollbacks", f"rate(oracledb_activity_user_rollbacks{{{INST}}}[5m])", "ops"),
        series("Data Guard apply lag", f"oracledb_dataguard_lag_seconds{{{INST}}}", "s", description="Standby databases only."),
    ]),

    "hosts": dashboard("dba-hosts", "Hosts", [
        availability("Availability", f'up{{job=~"linux-nodes|windows-nodes",{INST}}}', "{{instance}}", h=6),
        series("CPU used", f"dba:host_cpu_used:ratio{{{INST}}}", "percentunit", limit=0.85, maximum=1),
        series("Memory used", f"dba:host_memory_used:ratio{{{INST}}}", "percentunit", limit=0.9, maximum=1),
        series("Filesystems with least free space", [prom(
            f"bottomk(10, dba:filesystem_free:ratio{{{INST}}})", "{{instance}} {{mountpoint}}{{volume}}")],
            "percentunit", maximum=1),
        series("Disk I/O time", [prom(
            f"max by (instance) (rate(node_disk_io_time_seconds_total{{{INST}}}[5m]))", "{{instance}}")],
            "percentunit", description="Busiest disk per Linux host."),
        series("Network received", [prom(
            f'{BY} (rate(node_network_receive_bytes_total{{{INST},device!="lo"}}[5m])'
            f" or rate(windows_net_bytes_received_total{{{INST}}}[5m]))", "{{instance}}")], "Bps"),
        series("Network sent", [prom(
            f'{BY} (rate(node_network_transmit_bytes_total{{{INST},device!="lo"}}[5m])'
            f" or rate(windows_net_bytes_sent_total{{{INST}}}[5m]))", "{{instance}}")], "Bps"),
    ], [variable("instance", 'label_values(up{job=~"linux-nodes|windows-nodes"}, instance)', "Host")]),

    "incidents": dashboard("dba-incidents", "Incidents and backups", [
        table("Unresolved incidents", """SELECT incident_number AS "#", severity, status, title, server_label AS server,
  assigned_to AS "assigned to", opened_at AS opened, reopen_count AS reopened
FROM monitoring.incidents WHERE status NOT IN ('resolved','closed')
ORDER BY array_position(ARRAY['critical','warning'], severity::text), opened_at DESC LIMIT 200""", overrides=[
            SEVERITY, column("#", custom__width=60), column("title", custom__width=400)]),
        table("Resolved in the selected period", """SELECT incident_number AS "#", severity, title, opened_at AS opened,
  resolved_at AS resolved, extract(epoch FROM acknowledged_at - opened_at) AS "time to acknowledge",
  extract(epoch FROM resolved_at - opened_at) AS "time to resolve", root_cause AS "root cause"
FROM monitoring.incidents WHERE status IN ('resolved','closed') AND $__timeFilter(resolved_at)
ORDER BY resolved_at DESC LIMIT 200""", overrides=[
            SEVERITY, column("#", custom__width=60), column("title", custom__width=420),
            column("time to acknowledge", unit="s"), column("time to resolve", unit="s")]),
        table("Backup status", """SELECT instance_code AS instance, engine_code AS engine, environment_code AS environment,
  CASE WHEN backup_rpo_hours IS NULL THEN 'no RPO set' WHEN rpo_breached THEN 'BREACHED' ELSE 'within RPO' END AS rpo,
  backup_rpo_hours AS "RPO hours", last_success_at AS "last success", last_status AS "last run",
  backup_size_bytes AS size, last_restore_test_at AS "last restore test", last_restore_test_status AS "restore result"
FROM monitoring.v_backup_status ORDER BY rpo_breached DESC, instance_code""", overrides=[
            coloured("rpo", {"BREACHED": CRIT, "within RPO": GOOD, "no RPO set": "text"}), column("size", unit="bytes"),
            coloured("last run", {"failed": CRIT, "success": GOOD}),
            coloured("restore result", {"failed": CRIT, "success": GOOD})]),
        table("Maintenance windows", """SELECT job_name AS job, target, planned_start AS starts, planned_end AS ends, status, owner
FROM monitoring.v_maintenance WHERE planned_end > now() - interval '7 days' ORDER BY planned_start DESC LIMIT 100""", w=12),
        table("Operator audit trail", """SELECT occurred_at AS time, actor, action, target FROM monitoring.operator_audit
WHERE $__timeFilter(occurred_at) ORDER BY audit_id DESC LIMIT 200""", w=12),
    ], time="now-7d"),

    "slow-queries": dashboard("dba-slow-queries", "Slow queries", [
        table("Statements by total time in the selected period", """SELECT instance_code AS instance, database_name AS database,
  query_text_masked AS statement, sum(calls) AS calls, sum(total_duration_ms) AS "total time",
  sum(total_duration_ms) / nullif(sum(calls), 0) AS "mean time", sum(rows_processed) AS rows, query_fingerprint AS fingerprint
FROM monitoring.v_slow_queries WHERE $__timeFilter(observed_at) AND instance_code IN ($instance)
GROUP BY 1, 2, 3, query_fingerprint ORDER BY sum(total_duration_ms) DESC LIMIT 100""", h=14, overrides=[
            column("statement", custom__width=560), column("total time", unit="ms"), column("mean time", unit="ms")],
            description="Literals are masked before storage. Each sample covers one collection interval."),
        panel("timeseries", "Database time spent in sampled statements", 24, 8, [{
            "refId": "A", "format": "time_series", "rawQuery": True, "editorMode": "code",
            "rawSql": """SELECT $__timeGroupAlias(observed_at, '5m'), instance_code AS metric, sum(total_duration_ms) AS value
FROM monitoring.v_slow_queries WHERE $__timeFilter(observed_at) AND instance_code IN ($instance) GROUP BY 1, 2 ORDER BY 1"""}],
              "ms", ds=SQL, defaults={"color": {"mode": "palette-classic-by-name"}, "min": 0,
                                      "custom": {"lineWidth": 2, "fillOpacity": 0, "showPoints": "auto"}},
              options={"legend": {"displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "multi"}}),
        table("Collection status", """SELECT instance_code AS instance, last_attempt_at AS "last attempt",
  last_success_at AS "last success", coalesce(last_error, 'none') AS "last error"
FROM monitoring.v_collector_status ORDER BY 1""", h=7,
              overrides=[column("last error", custom__width=700)]),
    ], [{"name": "instance", "label": "Instance", "type": "query", "datasource": SQL, "refresh": 2, "includeAll": True,
         "multi": True, "current": {"text": ["All"], "value": ["$__all"]},
         "query": "SELECT instance_code FROM monitoring.v_database_inventory WHERE collect_slow_queries ORDER BY 1"}]),

    "platform": dashboard("dba-platform", "Monitoring platform health", [
        stat("Components down", 'count(up{job=~"prometheus|alertmanager|grafana|control-plane"} == 0) or vector(0)', OK_IS_ZERO, w=6),
        stat("Since last alert heartbeat", "time() - dbacc_watchdog_last_received_timestamp_seconds",
             steps((GOOD, None), (WARN, 600), (CRIT, 900)), "s", w=6),
        stat("Active time series", "prometheus_tsdb_head_series", w=6),
        stat("Metrics storage", "prometheus_tsdb_storage_blocks_bytes + prometheus_tsdb_wal_storage_size_bytes", unit="bytes", w=6),
        series("Slowest scrapes", [prom("topk(10, scrape_duration_seconds)", "{{job}} {{instance}}")], "s", limit=15),
        series("Samples ingested", [prom("rate(prometheus_tsdb_head_samples_appended_total[5m])", "{{type}}")], "ops"),
        series("Failed notifications", [prom("sum by (integration) (rate(alertmanager_notifications_failed_total[5m]))",
                                             "{{integration}}")], "ops"),
        series("Failed rule evaluations and discovery requests", [
            prom("sum(rate(prometheus_rule_evaluation_failures_total[5m]))", "rule evaluation"),
            prom("sum(rate(prometheus_sd_http_failures_total[5m]))", "inventory discovery", "B")], "ops"),
    ]),
}


def main() -> None:
    stale = []
    for name, body in DASHBOARDS.items():
        path, text = OUT / f"{name}.json", json.dumps(body, indent=1) + "\n"
        if "--check" in sys.argv:
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                stale.append(path.name)
        else:
            path.write_text(text, encoding="utf-8", newline="\n")
    if stale:
        sys.exit(f"out of date, run scripts/build_dashboards.py: {', '.join(stale)}")
    print(f"{len(DASHBOARDS)} dashboards", "checked" if "--check" in sys.argv else "written")


if __name__ == "__main__":
    main()
