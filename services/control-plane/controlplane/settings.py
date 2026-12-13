"""Configuration from environment variables and mounted secret files."""
import os
from pathlib import Path

SECRETS = Path(os.environ.get("SECRETS_DIR", "/run/secrets"))


def secret(name: str) -> str:
    """Read a required secret; an empty secret is a deployment error, not a default."""
    value = (SECRETS / name).read_text(encoding="utf-8").strip()
    if not value:
        raise RuntimeError(f"secret {name} is empty")
    return value


def env_int(name: str, default: int) -> int:
    return int(os.environ.get(name) or default)


def dsn(user: str, password_secret: str) -> dict:
    return {
        "host": os.environ.get("DB_HOST", "management-db"),
        "port": env_int("DB_PORT", 5432),
        "dbname": os.environ.get("DB_NAME", "dba_monitoring"),
        "user": user,
        "password": secret(password_secret),
        "connect_timeout": 5,
    }


def app_dsn() -> dict:
    return dsn("cc_app", "app_db_password")
