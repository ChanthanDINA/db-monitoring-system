# Security and network

## Before production

- [ ] `PUBLIC_HOST` is a real DNS name and `TLS_CERT` points to a corporate certificate (`secrets/tls/tls.crt`, `tls.key`).
- [ ] `HTTPS_BIND` is the management-network address, and the firewall allows only DBA workstations.
- [ ] `PROMETHEUS_BIND` and `ALERTMANAGER_BIND` are still `127.0.0.1`. Both have no login; use an SSH tunnel.
- [ ] Exporter ports accept connections only from the monitoring server.
- [ ] `secrets/` is readable only by administrators and is backed up in your secret manager.
- [ ] `BACKUP_DIR` is storage off this host, encrypted at rest.
- [ ] `DEADMAN_URL` is set and you have seen it alert after stopping Alertmanager.
- [ ] A test alert reached both email and Telegram.
- [ ] Grafana uses SSO, and the `admin` password is kept for emergencies only.
- [ ] Every database credential file verifies the server certificate.
- [ ] The host runs NTP.

## Network flows

| From | To | Port |
|---|---|---|
| DBA workstations, backup jobs | Monitoring host (Caddy) | 443 |
| Monitoring host | Linux / Windows exporter | 9100 / 9182 |
| Monitoring host | PostgreSQL / MySQL / Oracle / SQL Server exporter | 9187 / 9104 / 9161 / 9399 |
| Monitoring host | Databases with slow-query collection | 5432 / 3306 / 1521 or 2484 / 1433 |
| Monitoring host | SMTP relay, `api.telegram.org`, heartbeat service | as approved |

Exporter traffic is plain HTTP. Across untrusted networks use a VPN, or enable exporter TLS and add `scheme: https` and
`tls_config` to the job in `config/prometheus/prometheus.yml`.

## Controls in place

- The management database is on an internal Docker network with no published port and no outbound route.
- Containers drop Linux capabilities and cannot gain privileges. Exceptions: both PostgreSQL containers keep Docker's
  default capabilities, and Caddy keeps the one needed for port 443.
- Passwords are files, not environment variables. Each container receives only its own.
- The application database role cannot create API tokens or change the audit trail. Grafana's role is read-only and cannot
  read tokens. The database owner can still bypass both, so guard `secrets/management_password`.
- API tokens are stored as SHA-256 hashes and expire.
- The proxy publishes only `/control/api/v1`. Metrics, discovery and the webhook stay internal.
- Prometheus drops any database metric that carries SQL text.

## Known limits

- SQL masking removes literals, not identifiers. Table and column names stay visible to every Grafana user.
- All Grafana viewers see all environments. Separate instances if teams must not see each other.
- MySQL without `ca_file` and SQL Server connections are encrypted, but the server's identity is not verified.

## Single sign-on

Create `secrets/grafana-sso.env` and restart Grafana. Example for an OIDC provider:

```ini
GF_AUTH_GENERIC_OAUTH_ENABLED=true
GF_AUTH_GENERIC_OAUTH_NAME=Corporate SSO
GF_AUTH_GENERIC_OAUTH_CLIENT_ID=dba-command-center
GF_AUTH_GENERIC_OAUTH_CLIENT_SECRET=...
GF_AUTH_GENERIC_OAUTH_SCOPES=openid profile email groups
GF_AUTH_GENERIC_OAUTH_AUTH_URL=https://sso.corp.example/authorize
GF_AUTH_GENERIC_OAUTH_TOKEN_URL=https://sso.corp.example/token
GF_AUTH_GENERIC_OAUTH_API_URL=https://sso.corp.example/userinfo
GF_AUTH_GENERIC_OAUTH_ROLE_ATTRIBUTE_PATH=contains(groups[*], 'dba-admins') && 'Admin' || 'Viewer'
```

SSO covers Grafana only; the API uses its own tokens.

## Rotating secrets

| Secret | Procedure |
|---|---|
| `app_db_password`, `grafana_db_password`, `exporter_db_password` | Replace the file, then `docker compose up -d --force-recreate`. The migrate step updates the role. |
| `webhook_token`, `discovery_token` | Replace the file, then recreate `control-plane`, `alertmanager` and `prometheus` together. |
| `management_password` | Run `ALTER ROLE dba_admin PASSWORD '...'` first, then replace the file and recreate. |
| `grafana_admin_password` | The file applies to a new installation only. Change it in Grafana, then update the file. |
| `grafana_secret_key` | Do not change: it encrypts data already stored by Grafana. |
