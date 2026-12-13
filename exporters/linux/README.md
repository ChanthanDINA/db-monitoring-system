# Linux Node Exporter

Install the official Prometheus Node Exporter on each Linux database host. Run as an unprivileged dedicated service account and listen on TCP 9100. Restrict inbound access to the monitoring server only. Enable collectors only where needed; do not expose the endpoint to public networks.

Example systemd service (adjust binary path/version):

```ini
[Unit]
Description=Prometheus Node Exporter
After=network-online.target

[Service]
User=node_exporter
Group=node_exporter
ExecStart=/usr/local/bin/node_exporter --web.listen-address=:9100
Restart=on-failure
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true

[Install]
WantedBy=multi-user.target
```
