import pytest
from pydantic import ValidationError

from controlplane.collector import Stat, interval_deltas, load_credential
from controlplane.inventory import InstanceIn, ServerIn
from controlplane.masking import mask_sql
from controlplane.render_alertmanager import build


@pytest.mark.parametrize("sql,engine,expected", [
    ("SELECT * FROM t WHERE email = 'a@b.c' AND n = 42", "POSTGRESQL", "SELECT * FROM t WHERE email = ? AND n = ?"),
    ("SELECT 'it''s' , 'x'", "SQLSERVER", "SELECT ? , ?"),
    ("SELECT N'secret', 0xDEADBEEF, 1.5e3", "SQLSERVER", "SELECT ?, ?, ?"),
    ('SELECT "secret"', "MYSQL", "SELECT ?"),
    ('SELECT "Col1" FROM "T"', "ORACLE", 'SELECT "Col1" FROM "T"'),
    ("SELECT 1 /* user 'bob */ , 'x'", "ORACLE", "SELECT ? , ?"),
    ("SELECT 1 -- it's bob\n, 'x'", "ORACLE", "SELECT ? , ?"),
    ("SELECT * FROM t WHERE a = 'truncated secr", "SQLSERVER", "SELECT * FROM t WHERE a = ?"),
    ("DO $x$ secret $x$", "POSTGRESQL", "DO ?"),
    ("SELECT col1, t2.id3 FROM t2 WHERE a = $1", "POSTGRESQL", "SELECT col1, t2.id3 FROM t2 WHERE a = $1"),
    ("CREATE USER u IDENTIFIED BY hunter2", "ORACLE", "CREATE USER u IDENTIFIED BY ?"),
    ('ALTER USER u IDENTIFIED BY "hunter two"', "ORACLE", "ALTER USER u IDENTIFIED BY ?"),
    ("CREATE LOGIN x WITH PASSWORD = 'hunter2'", "SQLSERVER", "CREATE LOGIN x WITH PASSWORD = ?"),
    (None, "MYSQL", ""),
    ("SELECT a\0 FROM t WHERE b = 'x\0y'", "SQLSERVER", "SELECT a FROM t WHERE b = ?"),
])
def test_masking(sql, engine, expected):
    assert mask_sql(sql, engine) == expected


def stat(fp, calls, total, rows=0):
    return Stat(fp, "db", "u", "q", calls, total, 1.0, rows)


def index(*stats):
    return {s.key: s for s in stats}


def test_delta_is_activity_since_previous_sample():
    [(_, calls, total, rows)] = interval_deltas(index(stat("a", 10, 100, 5)), [stat("a", 14, 180, 9)], False)
    assert (calls, total, rows) == (4, 80, 4)


def test_idle_statement_is_omitted():
    assert interval_deltas(index(stat("a", 10, 100)), [stat("a", 10, 100)], False) == []


def test_counter_reset_uses_the_new_value():
    [(_, calls, total, _)] = interval_deltas(index(stat("a", 10, 100)), [stat("a", 2, 7)], False)
    assert (calls, total) == (2, 7)


def test_unseen_statement_is_not_attributed_when_the_sample_was_truncated():
    assert len(interval_deltas({}, [stat("new", 3, 30)], False)) == 1
    assert interval_deltas({}, [stat("new", 3, 30)], True) == []


def test_credential_reference_cannot_escape_directory():
    for bad in ("../app_db_password", "a/b", "", ".hidden"):
        with pytest.raises(ValueError):
            load_credential(bad)


def receivers(config):
    return {r["name"]: r for r in config["receivers"]}


def test_blank_environment_still_renders_valid_channels():
    config = receivers(build({"TELEGRAM_CHAT_ID": "0"}))
    assert "telegram_configs" not in config["critical"]
    assert "email_configs" not in config["warning"]
    assert config["control-plane"]["webhook_configs"]


def test_configured_channels_never_embed_secrets():
    config = build({"SMTP_SMARTHOST": "s:587", "SMTP_FROM": "a@b", "ALERT_EMAIL_TO": "c@d", "SMTP_AUTH_USERNAME": "u",
                    "TELEGRAM_CHAT_ID": "-100123", "DEADMAN_URL": "https://hb.example"})
    by_name = receivers(config)
    assert by_name["critical"]["telegram_configs"][0]["chat_id"] == -100123
    assert by_name["critical"]["email_configs"] and by_name["deadman"]["webhook_configs"]
    assert "smtp_auth_password" not in config["global"]


def test_half_configured_email_is_rejected():
    with pytest.raises(ValueError):
        build({"SMTP_SMARTHOST": "s:587"})


def test_inventory_validation():
    base = dict(server_code="a", environment="prod", hostname="h", operating_system="linux")
    ServerIn(**base)
    with pytest.raises(ValidationError):
        ServerIn(**base, node_exporter_port=9100, windows_exporter_port=9182)
    with pytest.raises(ValidationError):
        ServerIn(**base | {"hostname": "h/path?x"})
    with pytest.raises(ValidationError):
        InstanceIn(instance_code="i", server_code="a", engine="MYSQL", instance_name="i", address="h", port=3306,
                   exporter_port=9104, collect_slow_queries=True)
