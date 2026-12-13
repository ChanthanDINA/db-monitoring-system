"""Administrative commands: token lifecycle and inventory CSV import."""
import argparse
import csv
import hashlib
import json
import os
import secrets
import sys

import psycopg
from psycopg.rows import dict_row

from . import settings
from .inventory import InstanceIn, ServerIn, upsert_instance, upsert_server


def audit(conn, action: str, target: str, detail: dict) -> None:
    conn.execute(
        "INSERT INTO monitoring.operator_audit(actor, action, target, detail) VALUES ('cli', %s, %s, %s)",
        (action, target, json.dumps(detail)),
    )


def import_csv(conn, kind: str) -> int:
    """All rows share the caller's transaction, so one bad row rejects the whole file."""
    model, upsert = (ServerIn, upsert_server) if kind == "servers" else (InstanceIn, upsert_instance)
    count = 0
    # utf-8-sig: spreadsheets save CSV with a byte-order mark.
    text = sys.stdin.buffer.read().decode("utf-8-sig").splitlines()
    for line, row in enumerate(csv.DictReader(text), start=2):
        try:
            if None in row or None in row.values():
                raise ValueError("wrong number of columns")
            upsert(conn, model(**{k.strip(): v.strip() for k, v in row.items() if v.strip()}))
        except (ValueError, LookupError, psycopg.Error) as exc:
            raise SystemExit(f"line {line}: {exc}\nnothing imported")
        count += 1
    audit(conn, f"inventory.import.{kind}", f"{count} rows", {})
    return count


def main() -> None:
    parser = argparse.ArgumentParser(prog="controlplane.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("token-create")
    create.add_argument("--name", required=True, help="person or system; recorded as the actor in the audit trail")
    create.add_argument("--role", required=True, choices=["viewer", "operator", "admin", "ingest"])
    create.add_argument("--days", type=int, default=90)
    revoke = sub.add_parser("token-revoke")
    revoke.add_argument("--name", required=True)
    sub.add_parser("token-list")
    load = sub.add_parser("import", help="read inventory CSV from stdin (idempotent)")
    load.add_argument("kind", choices=["servers", "instances"])
    args = parser.parse_args()

    owner = os.environ.get("MANAGEMENT_USER", "dba_admin")
    with psycopg.connect(**settings.dsn(owner, "management_password"), row_factory=dict_row) as conn:
        if args.command == "token-create":
            token = "dbacc_" + secrets.token_urlsafe(32)
            conn.execute(
                """INSERT INTO monitoring.api_tokens(token_name, token_sha256, role, expires_at)
                   VALUES (%s, %s, %s, now() + make_interval(days => %s))""",
                (args.name, hashlib.sha256(token.encode()).hexdigest(), args.role, args.days),
            )
            audit(conn, "token.create", args.name, {"role": args.role, "days": args.days})
            print(token)
            print("Shown once; store it in your secret manager.", file=sys.stderr)
        elif args.command == "token-revoke":
            count = conn.execute(
                "UPDATE monitoring.api_tokens SET revoked_at = now() WHERE token_name = %s AND revoked_at IS NULL",
                (args.name,),
            ).rowcount
            if not count:
                sys.exit(f"no active token named {args.name}")
            audit(conn, "token.revoke", args.name, {})
            print("revoked")
        elif args.command == "token-list":
            for row in conn.execute("SELECT * FROM monitoring.api_tokens ORDER BY token_name"):
                state = "revoked" if row["revoked_at"] else f"expires {row['expires_at']:%Y-%m-%d}"
                print(f"{row['token_name']:30} {row['role']:10} {state}")
        else:
            print(f"{import_csv(conn, args.kind)} {args.kind} imported")


if __name__ == "__main__":
    main()
