# DBA Command Center

Central monitoring for PostgreSQL, MySQL, Oracle and SQL Server on Linux and Windows hosts. Sized for roughly 10–30
servers on one monitoring host.

| Capability | How |
|---|---|
| Inventory | One record per server and instance. Prometheus discovers targets from it. |
| Health and alerting | Engine-neutral rules, unit tested. Email for warnings, email and Telegram for production criticals. |
| Incidents | Alerts open, deduplicate, reopen and resolve incidents. Operators acknowledge, assign and close them through an API. |
| Slow queries | Top statements per interval from all four engines, literals masked before storage. |
| Backups | Any backup tool reports results; instances past their RPO raise a critical alert. |
| Maintenance | A window silences alerts for one server or instance and expires by itself. |
| Audit | Append-only record of every operator and inventory change. |
| Self-monitoring | Heartbeat through the whole alert path, daily backup of its own database with a real restore test. |

```
 exporters ──► Prometheus ──► Alertmanager ──► email / Telegram / external heartbeat
                 ▲   │               │
       discovery │   │               ▼ webhook
                 │   │         control-plane API ◄── backup jobs, operators
                 └───┼───────────────┤
                     ▼               ▼
 users ─HTTPS─► Caddy ─► Grafana ◄── PostgreSQL (management DB) ◄── slow-query collector ◄── databases
```

## Not included

- **Database audit-log shipping** (pgAudit, Oracle Unified Auditing, SQL Server Audit). The `audit_events` table exists
  but nothing writes to it. Use a log platform.
- **High availability.** This is a single host. Configure `DEADMAN_URL` so an outside service tells you when it goes dark.
- **Automated remediation.** The platform never changes a monitored database.
- **An incident web form.** Grafana shows incidents; changing them goes through the API.

## Install

Requires Docker Engine with Compose v2.24 or newer. Start with 4–8 vCPU, 16 GB RAM and 200 GB SSD, then adjust from the
*Monitoring platform health* dashboard.

```bash
bash scripts/bootstrap.sh        # Windows: powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1
# edit .env: PUBLIC_HOST, GRAFANA_ROOT_URL, HTTPS_BIND, SMTP_*, TELEGRAM_CHAT_ID, DEADMAN_URL, BACKUP_DIR
docker compose up -d --build
python3 scripts/smoke_test.py
```

Bootstrap creates `.env` and random passwords in `secrets/`. Put the SMTP password in `secrets/smtp_password` and the bot
token in `secrets/telegram_bot_token`. Sign in to Grafana at `GRAFANA_ROOT_URL` as `admin` with the password in
`secrets/grafana_admin_password`.

Before production, work through [docs/SECURITY-AND-NETWORK.md](docs/SECURITY-AND-NETWORK.md).

**Upgrading from the first release:** before the first start, put the existing `MANAGEMENT_PASSWORD` value in
`secrets/management_password`. PostgreSQL keeps its old password, and migrations adopt the existing schema. Back up the
volume first. Grafana now listens only behind HTTPS, not on port 3000.

## Add databases

1. Install an exporter on the host: [PostgreSQL](exporters/postgres/README.md), [MySQL](exporters/mysql/README.md),
   [Oracle](exporters/oracle/README.md), [SQL Server](exporters/sqlserver/README.md),
   [Linux](exporters/linux/README.md), [Windows](exporters/windows/README.md).
2. Copy the `inventory/*.example.csv` files, fill them in and import. Re-importing updates existing rows; one invalid row
   rejects the whole file. Windows PowerShell has no `<` redirection, so use Git Bash there.

   ```bash
   cli="docker compose run --rm -T --no-deps migrate python -m controlplane.cli"
   $cli import servers   < inventory/servers.csv
   $cli import instances < inventory/instances.csv
   ```

   Targets appear in Prometheus within a minute. Set `enabled` to `false` to retire one; history is kept.
3. For slow queries, set `collect_slow_queries` to `true` and create `secrets/db/<credential_reference>.json`:

   ```json
   {"username": "dba_monitor", "password": "..."}
   ```

   | Engine | Optional keys |
   |---|---|
   | PostgreSQL | `database`, `sslmode` (default `require`), `ca_file` |
   | MySQL | `ca_file` (verifies the server), `tls: false` |
   | SQL Server | `tls: false` |
   | Oracle | `wallet_dir`, `tls: false`. The default is TCPS; `service_name` is required in the inventory. |

   Connections are encrypted by default, but the server's identity is verified only with a CA. For PostgreSQL set
   `sslmode` to `verify-full` and `ca_file`. Put CA files in `secrets/db/`, which the collector sees as
   `/run/db-credentials/`.

## API

Served at `https://PUBLIC_HOST/control/api/v1`. Tokens are per person or system, expire, and are shown once:

```bash
$cli token-create --name alice --role operator --days 90   # viewer | operator | admin | ingest
$cli token-revoke --name alice
```

| Request | Role |
|---|---|
| `GET /incidents?status=active`, `GET /incidents/{n}` | viewer |
| `POST /incidents/{n}/actions` `{"action": "acknowledge"}` | operator |
| `POST /maintenance`, `DELETE /maintenance/{id}` | operator |
| `GET /servers`, `GET /instances`, `GET /backups/status` | viewer |
| `PUT /servers/{code}`, `PUT /instances/{code}`, `GET /audit` | admin |
| `POST /backups` | ingest |

Incident actions are `acknowledge`, `investigate`, `assign` (needs `assignee`), `comment` and `resolve` (need `note`), and
`close`. A backup job reports like this:

```bash
curl -fsS -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  https://monitoring.corp.example/control/api/v1/backups -d '{"instance_code":"erp-pg-prod","backup_type":"full",
  "status":"success","started_at":"2026-12-13T01:00:00+07:00","completed_at":"2026-12-13T01:20:00+07:00","backup_size_bytes":52428800}'
```

## Try it in a lab

Runs real databases and a mail catcher on one machine (about 8 GB RAM; more with Oracle):

```bash
make lab      # add COMPOSE_PROFILES=oracle for Oracle
docker compose -f docker-compose.yml -f docker-compose.lab.yml stop lab-mysql   # watch the incident open
```

Captured email is at http://localhost:8025. Lab passwords are public; never use the lab file in production.

## Change it

Run `bash scripts/validate.sh` before every change; CI runs the same script.

- **Alerts:** `config/prometheus/rules/`, with tests in `config/prometheus/tests/` and an entry in the
  [runbook](docs/OPERATIONS-RUNBOOK.md). Apply with `make reload`.
- **Dashboards:** edit `scripts/build_dashboards.py`, run it, commit the JSON.
- **Schema:** add a new file to `db/migrations/`. Applied migrations are checksummed and must not be edited.
