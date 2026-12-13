"""Business metrics derived from the management database at scrape time."""
import time

from prometheus_client import REGISTRY, Counter, Gauge, generate_latest
from prometheus_client.core import CollectorRegistry, GaugeMetricFamily

_webhooks = Counter("dbacc_alertmanager_webhooks_total", "Alertmanager notifications recorded.")
_watchdog = Gauge("dbacc_watchdog_last_received_timestamp_seconds", "Last Watchdog heartbeat through Alertmanager.")
# Startup grace: the heartbeat alert must not fire just because the service restarted.
_watchdog.set(time.time())


def webhook_received() -> None:
    _webhooks.inc()


def watchdog_seen() -> None:
    _watchdog.set(time.time())


class _Snapshot:
    def __init__(self, families):
        self.families = families

    def collect(self):
        return self.families


def render(conn) -> bytes:
    labels = ["instance", "server", "engine", "environment"]
    rpo = GaugeMetricFamily("dbacc_backup_rpo_seconds", "Maximum tolerated backup age.", labels=labels)
    last = GaugeMetricFamily("dbacc_backup_last_success_timestamp_seconds",
                             "Completion of the newest successful backup; 0 when none exists.", labels=labels)
    for r in conn.execute("SELECT * FROM monitoring.v_backup_status WHERE backup_rpo_hours IS NOT NULL"):
        key = [r["instance_code"], r["server_code"], r["engine_code"].lower(), r["environment_code"].lower()]
        rpo.add_metric(key, r["backup_rpo_hours"] * 3600)
        last.add_metric(key, r["last_success_at"].timestamp() if r["last_success_at"] else 0)

    collected = GaugeMetricFamily("dbacc_slow_query_last_success_timestamp_seconds",
                                  "Last successful slow-query collection (inventory time if never).", labels=labels)
    for r in conn.execute(
        """SELECT d.instance_code, s.server_code, lower(g.engine_code) AS engine, lower(e.environment_code) AS env,
                  coalesce(c.last_success_at, d.updated_at) AS ts
           FROM monitoring.database_instances d
           JOIN monitoring.servers s USING (server_id)
           JOIN monitoring.environments e USING (environment_id)
           JOIN monitoring.database_engines g USING (engine_id)
           LEFT JOIN monitoring.collector_status c USING (instance_id)
           WHERE d.enabled AND s.enabled AND d.collect_slow_queries"""
    ):
        collected.add_metric([r["instance_code"], r["server_code"], r["engine"], r["env"]], r["ts"].timestamp())

    incidents = GaugeMetricFamily("dbacc_incidents_active", "Incidents not yet resolved.", labels=["severity"])
    unacked = GaugeMetricFamily("dbacc_incident_oldest_unacknowledged_seconds",
                                "Age of the oldest open, unacknowledged incident.", labels=["severity"])
    for r in conn.execute(
        """SELECT v.severity, count(i.*) AS active,
                  coalesce(extract(epoch FROM now() - min(i.opened_at) FILTER (WHERE i.status = 'open')), 0) AS age
           FROM (VALUES ('critical'), ('warning')) v(severity)
           LEFT JOIN monitoring.incidents i ON i.severity = v.severity AND i.status NOT IN ('resolved','closed')
           GROUP BY v.severity"""
    ):
        incidents.add_metric([r["severity"]], r["active"])
        unacked.add_metric([r["severity"]], float(r["age"]))

    snapshot = CollectorRegistry()
    snapshot.register(_Snapshot([rpo, last, collected, incidents, unacked]))
    return generate_latest(REGISTRY) + generate_latest(snapshot)
