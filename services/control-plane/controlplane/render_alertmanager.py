"""Render alertmanager.yml from the environment.

Channels are enabled only when configured, so an incomplete .env degrades to
fewer channels instead of crash-looping Alertmanager. Credentials are referenced
by file path and never written into the rendered configuration.
"""
import json
import os
from pathlib import Path

SECRET_DIR = "/run/secrets"


def build(env: dict) -> dict:
    def get(name: str) -> str:
        return (env.get(name) or "").strip()

    config: dict = {"global": {"resolve_timeout": "5m"}}
    warning: dict = {"name": "warning"}
    critical: dict = {"name": "critical"}

    if get("SMTP_SMARTHOST"):
        if not (get("ALERT_EMAIL_TO") and get("SMTP_FROM")):
            raise ValueError("SMTP_SMARTHOST is set, so ALERT_EMAIL_TO and SMTP_FROM are required")
        config["global"] |= {
            "smtp_smarthost": get("SMTP_SMARTHOST"),
            "smtp_from": get("SMTP_FROM"),
            "smtp_require_tls": get("SMTP_REQUIRE_TLS").lower() != "false",
        }
        if get("SMTP_AUTH_USERNAME"):
            config["global"] |= {
                "smtp_auth_username": get("SMTP_AUTH_USERNAME"),
                "smtp_auth_password_file": f"{SECRET_DIR}/smtp_password",
            }
        email = [{"to": get("ALERT_EMAIL_TO"), "send_resolved": True}]
        warning["email_configs"] = critical["email_configs"] = email

    if get("TELEGRAM_CHAT_ID") not in ("", "0"):
        critical["telegram_configs"] = [{
            "bot_token_file": f"{SECRET_DIR}/telegram_bot_token",
            "chat_id": int(get("TELEGRAM_CHAT_ID")),
            "send_resolved": True,
        }]

    control_plane = {"name": "control-plane", "webhook_configs": [{
        "url": "http://control-plane:8000/webhooks/alertmanager",
        "send_resolved": True,
        "http_config": {"authorization": {"credentials_file": f"{SECRET_DIR}/webhook_token"}},
    }]}
    deadman: dict = {"name": "deadman"}
    if get("DEADMAN_URL"):
        deadman["webhook_configs"] = [{"url": get("DEADMAN_URL"), "send_resolved": False}]

    config["route"] = {
        "receiver": "warning",
        "group_by": ["alertname", "environment", "severity"],
        "group_wait": "30s",
        "group_interval": "5m",
        "repeat_interval": "4h",
        "routes": [
            # Every alert, including the watchdog heartbeat, is recorded by the control plane.
            {"receiver": "control-plane", "continue": True, "matchers": ['alertname=~".+"'],
             "group_by": ["alertname"], "group_wait": "5s", "group_interval": "1m", "repeat_interval": "5m"},
            {"receiver": "deadman", "matchers": ['alertname="Watchdog"'],
             "group_wait": "0s", "group_interval": "1m", "repeat_interval": "1m"},
            # Non-production never pages: its critical alerts use the warning channel.
            {"receiver": "warning", "matchers": ['environment=~"dev|uat"']},
            {"receiver": "critical", "matchers": ['severity="critical"'], "repeat_interval": "1h"},
        ],
    }
    config["receivers"] = [control_plane, deadman, warning, critical]
    config["inhibit_rules"] = [
        # An unreachable host explains its exporters being unreachable. DatabaseDown is never
        # suppressed: the exporter still answers, so it is independent evidence.
        {"source_matchers": ['alertname="HostUnreachable"'],
         "target_matchers": ['alertname="DatabaseExporterDown"', 'server=~".+"'], "equal": ["server"]},
        # A dead database makes its own performance warnings redundant.
        {"source_matchers": ['alertname=~"DatabaseDown|DatabaseExporterDown"'],
         "target_matchers": ['severity="warning"', 'instance=~".+"'], "equal": ["instance"]},
        {"source_matchers": ['alertname="FilesystemSpaceCritical"'],
         "target_matchers": ['alertname="FilesystemSpaceLow"'], "equal": ["instance", "mountpoint", "volume"]},
    ]
    return config


def main() -> None:
    config = build(dict(os.environ))
    # JSON is valid YAML, which avoids the quoting bugs of text templating.
    Path("/rendered/alertmanager.yml").write_text(json.dumps(config, indent=2), encoding="utf-8")
    channels = {k for r in config["receivers"] for k in r if k.endswith("_configs")}
    print("rendered alertmanager.yml; channels:", ", ".join(sorted(channels)))
    if not channels & {"email_configs", "telegram_configs"}:
        print("WARNING: no email or Telegram channel configured; alerts are recorded but nobody is notified")


if __name__ == "__main__":
    main()
