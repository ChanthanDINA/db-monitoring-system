#!/usr/bin/env python3
"""Verify a running deployment: scrape targets, access control and every dashboard query.

    python scripts/smoke_test.py [--url https://localhost] [--prometheus http://localhost:9090]
Exit code 1 on any error. Queries that succeed without data are listed, not failed: an estate
without, say, replicas legitimately has none.
"""
import argparse
import base64
import json
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
args = argparse.ArgumentParser()
args.add_argument("--url", default="https://localhost")
args.add_argument("--prometheus", default="http://localhost:9090")
args = args.parse_args()
# The default certificate comes from Caddy's private CA, which this machine does not trust.
TLS = ssl.create_default_context()
TLS.check_hostname, TLS.verify_mode = False, ssl.CERT_NONE
password = (ROOT / "secrets/grafana_admin_password").read_text().strip()
BASIC = {"Authorization": "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()}
errors, empty = [], []


def call(url, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data, {"Content-Type": "application/json"} | (headers or {}))
    try:
        with urllib.request.urlopen(request, timeout=30, context=TLS if url.startswith("https") else None) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


targets = json.loads(call(args.prometheus + "/api/v1/targets")[1])["data"]["activeTargets"]
for t in targets:
    if t["health"] != "up":
        errors.append(f"target {t['labels']['job']}/{t['labels']['instance']} is {t['health']}: {t['lastError']}")
for path, expected in {"/control/metrics": 404, "/control/sd/postgres": 404, "/control/webhooks/alertmanager": 404,
                       "/control/api/v1/incidents": 401, "/api/search": 401}.items():
    status = call(args.url + path)[0]
    if status != expected:
        errors.append(f"{path} returned {status}, expected {expected}")

count = 0
for file in sorted((ROOT / "config/grafana/dashboards").glob("*.json")):
    for panel in json.loads(file.read_text(encoding="utf-8"))["panels"]:
        for target in panel["targets"]:
            count += 1
            query = dict(target, intervalMs=60000, maxDataPoints=300)
            if "expr" in query:
                for name in ("$environment", "$instance", "$server"):
                    query["expr"] = query["expr"].replace(name, ".*")
            else:
                query["rawSql"] = query["rawSql"].replace(
                    "($instance)", "(SELECT instance_code FROM monitoring.v_database_inventory)")
            status, raw = call(args.url + "/api/ds/query", {"queries": [query], "from": "now-1h", "to": "now"}, BASIC)
            where = f"{file.stem} / {panel['title']}"
            result = json.loads(raw).get("results", {}).get(target["refId"], {})
            if status != 200 or result.get("error"):
                errors.append(f"{where}: {status} {result.get('error') or raw[:200]}")
            elif not any(f["data"]["values"] and f["data"]["values"][0] for f in result.get("frames", [])):
                empty.append(where)

print(f"{len(targets)} targets, {count} dashboard queries")
print("No data:", *(empty or ["none"]), sep="\n  ")
print("Errors:", *(errors or ["none"]), sep="\n  ")
sys.exit(bool(errors))
