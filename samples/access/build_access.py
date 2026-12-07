#!/usr/bin/env python3
"""Compile samples/access/users.yaml into Trino file-based access rules and a group file (access/trino/).

  python samples/access/build_access.py            # write trino-rules.json + group.txt
  python samples/access/build_access.py --check    # fail if the generated files are stale

Role `aidp-sample-user` (every onboarded user):
  iceberg     owner of their own schema sandbox_<user> (create/replace/insert/drop tables)
  postgresql  SELECT on crm.customers, email column masked (federated source, read-only)
  llm         EXECUTE on llm.ai.* (Trino AI functions backed by the local SLM)
  tpch        read-only sample data
Role `aidp-sample-admin`: everything in iceberg/postgresql/llm/tpch/system, unmasked.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys

import yaml

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from aidp import sandbox  # noqa: E402

USER_GROUP = "aidp-sample-user"
ADMIN_GROUP = "aidp-sample-admin"
ALL = ["SELECT", "INSERT", "DELETE", "UPDATE", "OWNERSHIP", "GRANT_SELECT"]
EMAIL_MASK = "regexp_replace(email, '^[^@]+', '***')"


def load(path: pathlib.Path = HERE / "users.yaml") -> dict:
    return yaml.safe_load(path.read_text()) or {}


def groups(cfg: dict) -> dict[str, list[str]]:
    out = {g: list(m or []) for g, m in (cfg.get("groups") or {}).items()}
    for user, prof in (cfg.get("users") or {}).items():
        for g in [USER_GROUP, *(prof or {}).get("groups", [])]:
            out.setdefault(g, [])
            if user not in out[g]:
                out[g].append(user)
    return out


def rules(cfg: dict) -> dict:
    users = sorted(cfg.get("users") or {})
    seen: dict[str, str] = {}
    for u in users:
        if sandbox(u) in seen:
            raise SystemExit(f"users {seen[sandbox(u)]} and {u} map to the same schema {sandbox(u)}")
        seen[sandbox(u)] = u
    catalogs = [
        {"group": "aidp-break-glass", "catalog": ".*", "allow": "all"},
        {"group": ADMIN_GROUP, "catalog": "(iceberg|postgresql|llm|tpch|system)", "allow": "all"},
        {"group": USER_GROUP, "catalog": "iceberg", "allow": "all"},
        {"group": USER_GROUP, "catalog": "(postgresql|llm|tpch)", "allow": "read-only"},
        {"allow": "none"},
    ]
    schemas = [{"group": "aidp-break-glass", "catalog": ".*", "schema": ".*", "owner": True},
               {"group": ADMIN_GROUP, "catalog": ".*", "schema": ".*", "owner": True}]
    schemas += [{"user": u, "catalog": "iceberg", "schema": sandbox(u), "owner": True} for u in users]
    schemas.append({"owner": False})
    tables = [{"group": "aidp-break-glass", "catalog": ".*", "schema": ".*", "table": ".*", "privileges": ALL},
              {"group": ADMIN_GROUP, "catalog": ".*", "schema": ".*", "table": ".*", "privileges": ALL}]
    tables += [{"user": u, "catalog": "iceberg", "schema": sandbox(u), "table": ".*", "privileges": ALL}
               for u in users]
    tables += [
        {"group": USER_GROUP, "catalog": "postgresql", "schema": "crm", "table": "customers",
         "privileges": ["SELECT"], "columns": [{"name": "email", "mask": EMAIL_MASK}]},
        {"group": USER_GROUP, "catalog": "tpch", "schema": ".*", "table": ".*", "privileges": ["SELECT"]},
        {"privileges": []},
    ]
    functions = [
        {"catalog": "system", "schema": "builtin", "function": ".*", "privileges": ["EXECUTE", "GRANT_EXECUTE"]},
        {"group": f"(aidp-break-glass|{ADMIN_GROUP}|{USER_GROUP})", "catalog": "llm", "schema": "ai",
         "function": ".*", "privileges": ["EXECUTE"]},
    ]
    queries = [{"group": f"(aidp-break-glass|{ADMIN_GROUP})", "allow": ["execute", "kill", "view"]},
               {"allow": ["execute"]}]
    return {"catalogs": catalogs, "schemas": schemas, "tables": tables, "functions": functions,
            "queries": queries}


def render(cfg: dict) -> dict[pathlib.Path, str]:
    group_txt = "".join(f"{g}:{','.join(m)}\n" for g, m in sorted(groups(cfg).items()) if m)
    return {HERE / "trino" / "rules.json": json.dumps(rules(cfg), indent=2) + "\n", HERE / "trino" / "group.txt": group_txt}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--check", action="store_true")
    a = p.parse_args()
    stale = []
    for path, text in render(load()).items():
        if a.check:
            if not path.exists() or path.read_text() != text:
                stale.append(path.name)
        else:
            path.write_text(text)
            print(f"wrote {path.relative_to(HERE.parent.parent)}")
    if stale:
        print("stale: " + ", ".join(stale) + " (run samples/access/build_access.py)")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
