#!/usr/bin/env python3
"""Seed the FDL staging sample dataset and verify allow/deny/masking for all 3 AD groups."""
from __future__ import annotations

import argparse
import os
import pathlib
import sys
import requests

TRINO_URL = os.environ.get("TRINO_URL", "http://localhost:8080")
SEED_SQL = pathlib.Path(__file__).resolve().parent.parent / "sample-dataset" / "seed_dataset.sql"


def run_sql(user: str, query: str) -> list:
    r = requests.post(
        f"{TRINO_URL}/v1/statement",
        data=query.encode("utf-8"),
        headers={"X-Trino-User": user},
        timeout=30,
    ).json()
    rows = r.get("data", [])
    while "nextUri" in r:
        r = requests.get(r["nextUri"], headers={"X-Trino-User": user}, timeout=30).json()
        rows += r.get("data", [])
    if "error" in r:
        raise PermissionError(r["error"]["message"])
    return rows


def try_sql(user: str, query: str) -> tuple[bool, object]:
    try:
        return True, run_sql(user, query)
    except PermissionError as exc:
        return False, str(exc)


def seed() -> None:
    stmts = [
        s.strip()
        for s in SEED_SQL.read_text().split(";")
        if s.strip() and not all(line.strip().startswith("--") or not line.strip() for line in s.splitlines())
    ]
    for stmt in stmts:
        run_sql("admin", stmt)
    print(f"Seeded FDL staging sample dataset ({len(stmts)} statements) as admin.")


def verify() -> int:
    checks = [
        # dbx-fdl-admin-staging (alice-fdl-admin): full control + system catalog + unmasked PII
        ("dbx-fdl-admin-staging", "alice-fdl-admin", "system catalog read",
         "SELECT count(*) FROM system.runtime.queries", True, None),
        ("dbx-fdl-admin-staging", "alice-fdl-admin", "kill_query procedure auth",
         "CALL system.runtime.kill_query(query_id => '00000000_000000_00000_nonexistent', message => 'test')",
         False, lambda msg: "Access Denied" not in str(msg)),
        ("dbx-fdl-admin-staging", "alice-fdl-admin", "raw SELECT",
         "SELECT count(*) FROM iceberg.staging_fdl_raw.transactions_raw", True, None),
        ("dbx-fdl-admin-staging", "alice-fdl-admin", "raw INSERT",
         "INSERT INTO iceberg.staging_fdl_raw.transactions_raw VALUES (1004, 101, 10.0, 'USD', DATE '2026-12-03')", True, None),
        ("dbx-fdl-admin-staging", "alice-fdl-admin", "curated PII unmasked",
         "SELECT email, ssn_last4 FROM iceberg.staging_fdl_curated.accounts WHERE account_id = 101", True,
         lambda rows: rows == [["jordan.rivera@example.com", "4821"]]),
        ("dbx-fdl-admin-staging", "alice-fdl-admin", "consumption SELECT",
         "SELECT count(*) FROM iceberg.staging_fdl_consumption.daily_summary", True, None),

        # dbx-fdl-engineer-staging (bob-fdl-eng): RW raw/curated/consumption, PII masked, NO system catalog
        ("dbx-fdl-engineer-staging", "bob-fdl-eng", "system catalog denied",
         "SELECT count(*) FROM system.runtime.queries", False, None),
        ("dbx-fdl-engineer-staging", "bob-fdl-eng", "raw INSERT",
         "INSERT INTO iceberg.staging_fdl_raw.transactions_raw VALUES (1005, 102, 55.0, 'USD', DATE '2026-12-03')", True, None),
        ("dbx-fdl-engineer-staging", "bob-fdl-eng", "curated PII masked",
         "SELECT email, ssn_last4 FROM iceberg.staging_fdl_curated.accounts WHERE account_id = 101", True,
         lambda rows: rows == [["***@masked.invalid", "XXXX"]]),
        ("dbx-fdl-engineer-staging", "bob-fdl-eng", "curated PII write denied",
         "INSERT INTO iceberg.staging_fdl_curated.accounts VALUES (103, 'Test', 'a@b.com', '0000', 'SMB')", False, None),
        ("dbx-fdl-engineer-staging", "bob-fdl-eng", "consumption INSERT",
         "INSERT INTO iceberg.staging_fdl_consumption.daily_summary VALUES (DATE '2026-12-03', 'Enterprise', 1, 55.0)", True, None),

        # dbx-fdl-viewer-staging (carol-fdl-viewer): SELECT consumption ONLY; denied system/raw/curated/writes
        ("dbx-fdl-viewer-staging", "carol-fdl-viewer", "system catalog denied",
         "SELECT count(*) FROM system.runtime.queries", False, None),
        ("dbx-fdl-viewer-staging", "carol-fdl-viewer", "raw SELECT denied",
         "SELECT count(*) FROM iceberg.staging_fdl_raw.transactions_raw", False, None),
        ("dbx-fdl-viewer-staging", "carol-fdl-viewer", "curated SELECT denied",
         "SELECT count(*) FROM iceberg.staging_fdl_curated.accounts", False, None),
        ("dbx-fdl-viewer-staging", "carol-fdl-viewer", "consumption SELECT allowed",
         "SELECT count(*) FROM iceberg.staging_fdl_consumption.daily_summary", True, None),
        ("dbx-fdl-viewer-staging", "carol-fdl-viewer", "consumption INSERT denied",
         "INSERT INTO iceberg.staging_fdl_consumption.daily_summary VALUES (DATE '2026-12-03', 'SMB', 1, 1.0)", False, None),
    ]

    failures = 0
    for ad_group, user, label, sql, want_allow, validator in checks:
        ok, res = try_sql(user, sql)
        passed = (ok == want_allow) and (validator(res) if validator else True)
        tag = "PASS" if passed else "FAIL"
        if not passed:
            failures += 1
        outcome = f"ALLOWED {res}" if ok else f"DENIED ({str(res)[:70]})"
        print(f"[{tag}] {ad_group:25s} | {user:17s} | {label:26s} | {outcome}")

    print(f"\nSummary: {len(checks) - failures}/{len(checks)} checks passed, {failures} failed.")
    return 1 if failures else 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--setup", action="store_true", help="Seed the sample dataset before running checks")
    args = ap.parse_args()
    if args.setup:
        seed()
    sys.exit(verify())


if __name__ == "__main__":
    main()
