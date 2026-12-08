#!/usr/bin/env python3
"""Item 5: onboard a new user so they can run items 1-3 (sample job, local SLM, online LLM).

  python samples/onboard_user.py add    --user bob [--no-online-llm] [--no-local-slm] [--verify]
  python samples/onboard_user.py verify --user bob          # runs items 1-3 (+ with/without AIDP) as bob
  python samples/onboard_user.py list
  python samples/onboard_user.py remove --user bob [--drop-data]

`add` does, in order:
  1. records the user in access/users.yaml (group aidp-sample-user + LLM entitlements)
  2. regenerates access/trino/{rules.json,group.txt}; Trino reloads them within 10s
  3. provisions iceberg.sandbox_<user> on s3://warehouse/sandbox_<user> (as the platform admin)
  4. waits until Trino enforces the new rules for the user
On real AIDP, steps 1-2 map to adding the user to the AD/Keycloak group and the Data Analytics Engine
(Starburst) role; see samples/README.md "Onboarding on AIDP".
"""
from __future__ import annotations

import argparse
import os
import pathlib
import re
import subprocess
import sys
import time

import yaml

from aidp import USERS_FILE, TrinoError, sandbox, sql

HERE = pathlib.Path(__file__).resolve().parent
ADMIN = os.environ.get("AIDP_ADMIN_USER", "admin")
sys.path.insert(0, str(HERE / "access"))
import build_access  # noqa: E402


HEADER = ("# AIDP sample users. Managed by samples/onboard_user.py; build_access.py turns it into Trino rules + groups.\n"
          "# groups stand in for AD / Keycloak groups. llm = per-user model entitlements checked by 02/03.\n")


def save(cfg: dict) -> None:
    USERS_FILE.write_text(HEADER + yaml.safe_dump(cfg, sort_keys=False))
    for path, text in build_access.render(cfg).items():
        path.write_text(text)


def wait_for(user: str, present: bool, timeout: int = 60) -> None:
    probe = f"SHOW TABLES FROM iceberg.{sandbox(user)}"
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            sql(user, probe)
            ok = True
        except TrinoError:
            ok = False
        if ok == present:
            return
        time.sleep(2)
    raise SystemExit(f"Trino did not {'grant' if present else 'revoke'} access for {user} within {timeout}s; "
                     "is it running with samples/access/docker-compose.samples.yml?")


def add(a) -> None:
    if not re.fullmatch(r"[a-z][a-z0-9_-]{1,30}", a.user):
        raise SystemExit("user names are lower-case letters, digits, '-' or '_' (2-31 chars)")
    cfg = build_access.load()
    cfg["users"] = cfg.get("users") or {}
    clash = [u for u in cfg["users"] if u != a.user and sandbox(u) == sandbox(a.user)]
    if clash:
        raise SystemExit(f"{a.user} would share iceberg.{sandbox(a.user)} with {clash[0]}; pick another name")
    cfg["users"][a.user] = {
        "display_name": a.display_name or a.user,
        "groups": a.groups or [],
        "llm": {"local": a.local_slm, "online": a.online_llm},
        "onboarded": time.strftime("%Y-%m-%d"),
    }
    save(cfg)
    print(f"[1-2] {a.user}: added to aidp-sample-user, rules regenerated "
          f"(local SLM={a.local_slm}, online LLM={a.online_llm})")
    s = sandbox(a.user)
    sql(ADMIN, f"CREATE SCHEMA IF NOT EXISTS iceberg.{s} WITH (location = 's3://warehouse/{s}')")
    print(f"[3]   provisioned iceberg.{s}")
    wait_for(a.user, present=True)
    print(f"[4]   Trino enforces the new rules for {a.user}")
    if a.verify:
        sys.exit(verify(a))
    print(f"next: python samples/onboard_user.py verify --user {a.user}")


def remove(a) -> None:
    cfg = build_access.load()
    if a.user not in (cfg.get("users") or {}):
        raise SystemExit(f"{a.user} is not onboarded")
    if a.drop_data:
        s = sandbox(a.user)
        for (t,) in sql(ADMIN, f"SHOW TABLES FROM iceberg.{s}"):
            sql(ADMIN, 'DROP TABLE iceberg.{}."{}"'.format(s, t.replace('"', '""')))
        sql(ADMIN, f"DROP SCHEMA IF EXISTS iceberg.{s}")
        print(f"dropped iceberg.{s}")
    del cfg["users"][a.user]
    save(cfg)
    wait_for(a.user, present=False)
    print(f"{a.user}: removed and access revoked")


def list_users(_a) -> None:
    for user, prof in (build_access.load().get("users") or {}).items():
        llm = prof.get("llm", {})
        print(f"{user:<20} local_slm={llm.get('local')} online_llm={llm.get('online')} "
              f"onboarded={prof.get('onboarded')} sandbox=iceberg.{sandbox(user)}")


def verify(a) -> int:
    """Run items 1-3 as the user, plus the guard-rail checks, and print a pass/fail table."""
    py, user, s = sys.executable, a.user, sandbox(a.user)
    prof = (build_access.load().get("users") or {}).get(user)
    if not prof:
        raise SystemExit(f"{user} is not onboarded")
    results = []

    def step(name: str, cmd: list[str] | None = None, check=None, skip: str | None = None) -> None:
        if skip:
            results.append((name, "SKIP", skip))
            return
        if cmd:
            r = subprocess.run([py, *cmd], capture_output=True, text=True, cwd=HERE.parent)
            ok, detail = r.returncode == 0, (r.stdout if r.returncode == 0 else r.stderr or r.stdout).strip()
        else:
            try:
                ok, detail = check()
            except TrinoError as e:
                ok, detail = False, str(e)
        results.append((name, "PASS" if ok else "FAIL", detail.splitlines()[-1][:110] if detail else ""))

    step("1  sample job (local CSV + federated CRM)", ["samples/01_sample_job.py", "--user", user])
    for flag in ("--no-with-aidp", "--with-aidp"):
        step(f"2  local SLM {flag}", ["samples/02_local_slm.py", "--user", user, flag],
             skip=None if prof["llm"].get("local") else "not entitled")
    online_skip = ("not entitled" if not prof["llm"].get("online")
                   else None if os.environ.get("ONLINE_LLM_API_KEY") else "ONLINE_LLM_API_KEY not set")
    for flag in ("--no-with-aidp", "--with-aidp"):
        step(f"3  online LLM {flag}", ["samples/03_online_llm.py", "--user", user, flag], skip=online_skip)

    def masked():
        rows = sql(user, "SELECT email FROM postgresql.crm.customers LIMIT 3")
        return all(r[0].startswith("***@") for r in rows), f"emails seen as {rows[0][0]}"

    def denied(query: str):
        def check():
            try:
                sql(user, query)
                return False, "allowed"
            except TrinoError as e:
                return "Access Denied" in str(e), str(e)[:100]
        return check

    others = [u for u in (build_access.load().get("users") or {}) if u != user]
    step("guard: CRM email masked", check=masked)
    step("guard: federated source is read-only", check=denied(
        "INSERT INTO postgresql.crm.customers SELECT * FROM postgresql.crm.customers WHERE false"))
    step("guard: other users' sandboxes denied",
         check=denied(f"SHOW TABLES FROM iceberg.{sandbox(others[0])}") if others else None,
         skip=None if others else "no other user")
    step("guard: own sandbox writable", check=lambda: (
        bool(sql(user, f"SELECT count(*) FROM iceberg.{s}.revenue_by_region")), "revenue_by_region readable"))

    print(f"\nverification for {user}")
    for name, status, detail in results:
        print(f"  {status:<4}  {name:<42} {detail}")
    failed = [r for r in results if r[1] == "FAIL"]
    print(f"{len(results) - len(failed)}/{len(results)} passed or skipped")
    return 1 if failed else 0


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    pa = sub.add_parser("add")
    pa.add_argument("--user", required=True)
    pa.add_argument("--display-name")
    pa.add_argument("--groups", nargs="*", help="extra AD/Keycloak groups, e.g. dbx-fdl-viewer-staging")
    pa.add_argument("--local-slm", action=argparse.BooleanOptionalAction, default=True)
    pa.add_argument("--online-llm", action=argparse.BooleanOptionalAction, default=True)
    pa.add_argument("--verify", action="store_true")
    pa.set_defaults(fn=add)
    pv = sub.add_parser("verify")
    pv.add_argument("--user", required=True)
    pv.set_defaults(fn=lambda a: sys.exit(verify(a)))
    pr = sub.add_parser("remove")
    pr.add_argument("--user", required=True)
    pr.add_argument("--drop-data", action="store_true")
    pr.set_defaults(fn=remove)
    sub.add_parser("list").set_defaults(fn=list_users)
    a = p.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
