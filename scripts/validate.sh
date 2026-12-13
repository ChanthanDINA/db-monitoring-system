#!/usr/bin/env bash
# Static validation and tests; needs only Docker and Python. Used by CI and before every change.
set -euo pipefail
export MSYS_NO_PATHCONV=1
cd "$(dirname "$0")/.."
root="$(pwd -W 2>/dev/null || pwd)" # -W: Windows path under Git Bash
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT

echo "== compose"; docker compose -f docker-compose.yml --env-file .env.example config -q
docker compose -f docker-compose.yml -f docker-compose.lab.yml --profile oracle --env-file .env.example config -q
echo "== dashboards"; python scripts/build_dashboards.py --check
echo "== every alert has a runbook entry"
for alert in $(sed -n 's/^ *- alert: //p' config/prometheus/rules/*.yml); do
  grep -q "^### $alert$" docs/OPERATIONS-RUNBOOK.md || { echo "missing in runbook: $alert"; exit 1; }
done
echo "== prometheus"
promtool() { docker run --rm -v "$root/config/prometheus:/etc/prometheus:ro" --entrypoint promtool prom/prometheus:v3.13.7 "$@"; }
promtool check config --syntax-only /etc/prometheus/prometheus.yml
promtool check rules /etc/prometheus/rules/{database,infra,platform,recording}.yml
promtool test rules /etc/prometheus/tests/rules_test.yml
echo "== caddy"
docker run --rm -e PUBLIC_HOST=localhost -e TLS_CERT=internal -v "$root/config/caddy/Caddyfile:/etc/caddy/Caddyfile:ro" \
  caddy:2.11.9 caddy validate --config /etc/caddy/Caddyfile 2>&1 | tail -1
echo "== control plane tests"
docker compose -f docker-compose.test.yml build --quiet tests
docker compose -f docker-compose.test.yml run --rm tests
docker compose -f docker-compose.test.yml down -v >/dev/null 2>&1
echo "== alertmanager (blank and fully configured)"
render() { docker run --rm --network none "$@" dbacc-test-tests python -c \
  'import json,os; from controlplane.render_alertmanager import build; print(json.dumps(build(dict(os.environ))))'; }
render > "$tmp/blank.yml"
render -e SMTP_SMARTHOST=s:587 -e SMTP_FROM=a@b.c -e ALERT_EMAIL_TO=d@e.f -e SMTP_AUTH_USERNAME=u \
  -e TELEGRAM_CHAT_ID=-100 -e DEADMAN_URL=https://hb.example > "$tmp/full.yml"
for file in blank full; do
  docker run --rm -i --entrypoint sh prom/alertmanager:v0.35.1 -c 'cat > /tmp/a.yml; amtool check-config /tmp/a.yml &&
    test "$(amtool config routes test --config.file=/tmp/a.yml severity=critical environment=prod alertname=X)" = control-plane,critical &&
    test "$(amtool config routes test --config.file=/tmp/a.yml severity=critical environment=dev alertname=X)" = control-plane,warning' < "$tmp/$file.yml"
done
echo "ALL CHECKS PASSED"
