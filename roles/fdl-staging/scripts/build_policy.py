#!/usr/bin/env python3
"""Validate roles/fdl-staging/permissions/* and compile sample-dataset/trino-rules.json."""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
PERMS_DIR = ROOT / "permissions"
OUT_RULES = ROOT / "sample-dataset" / "trino-rules.json"

REQUIRED_ROLE_KEYS = {"id", "ad_group", "environment", "domain", "keycloak_realm", "privileges"}


def load_role_dirs() -> list[pathlib.Path]:
    return sorted(p for p in PERMS_DIR.iterdir() if p.is_dir())


def build_rules() -> dict:
    catalogs = [{"group": "aidp-break-glass", "catalog": ".*", "allow": "all"}]
    schemas = [{"group": "aidp-break-glass", "catalog": ".*", "schema": ".*", "owner": True}]
    tables = [
        {
            "group": "aidp-break-glass",
            "catalog": ".*",
            "schema": ".*",
            "table": ".*",
            "privileges": ["SELECT", "INSERT", "DELETE", "UPDATE", "OWNERSHIP", "GRANT_SELECT"],
        }
    ]
    queries = [{"group": "aidp-break-glass", "allow": ["execute", "view", "kill"]}]
    procedures = [
        {
            "group": "aidp-break-glass",
            "catalog": ".*",
            "schema": ".*",
            "procedure": ".*",
            "privileges": ["EXECUTE"],
        }
    ]

    seen_groups = set()
    for role_dir in load_role_dirs():
        role_yaml = yaml.safe_load((role_dir / "role.yaml").read_text())
        missing = REQUIRED_ROLE_KEYS - set(role_yaml.keys())
        if missing:
            raise SystemExit(f"{role_dir.name}/role.yaml missing keys: {sorted(missing)}")
        grants = json.loads((role_dir / "trino-grants.json").read_text())
        if grants["role"] != role_yaml["id"] or grants["ad_group"] != role_yaml["ad_group"]:
            raise SystemExit(f"{role_dir.name}: mismatch between role.yaml and trino-grants.json")
        if grants["ad_group"] in seen_groups:
            raise SystemExit(f"Duplicate ad_group: {grants['ad_group']}")
        seen_groups.add(grants["ad_group"])

        catalogs.extend(grants.get("catalogs", []))
        schemas.extend(grants.get("schemas", []))
        tables.extend(grants.get("tables", []))
        queries.extend(grants.get("queries", []))
        procedures.extend(grants.get("procedures", []))

    # Deny-by-default trailing rules
    catalogs.append({"allow": "none"})
    schemas.append({"owner": False})
    tables.append({"privileges": []})
    queries.append({"allow": []})
    procedures.append({"privileges": []})

    return {
        "catalogs": catalogs,
        "schemas": schemas,
        "tables": tables,
        "queries": queries,
        "procedures": procedures,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="Fail if trino-rules.json is stale")
    args = ap.parse_args()

    rendered = json.dumps(build_rules(), indent=2) + "\n"
    if args.check:
        if not OUT_RULES.exists() or OUT_RULES.read_text() != rendered:
            sys.exit(f"stale: {OUT_RULES} (run python3 roles/fdl-staging/scripts/build_policy.py)")
        print(f"fdl-staging roles OK: {len(load_role_dirs())} roles compiled")
        return

    OUT_RULES.write_text(rendered)
    print(f"wrote {OUT_RULES}")


if __name__ == "__main__":
    main()
