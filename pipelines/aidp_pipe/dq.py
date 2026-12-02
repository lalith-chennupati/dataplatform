"""Data quality gate evaluation for SQL (dq.sql) and Python checks."""
from __future__ import annotations

import pathlib

from .clients import trino_query
from .config import render_template


def run_sql_dq(cur, dq_sql_path: pathlib.Path, env: str, extra: dict | None = None) -> dict[str, bool]:
    """Execute a dq.sql query returning (check_name VARCHAR, passed BOOLEAN) rows."""
    sql = render_template(dq_sql_path.read_text(), env, extra=extra)
    rows = trino_query(cur, sql)
    results: dict[str, bool] = {}
    for check_name, passed in rows:
        results[str(check_name)] = bool(passed)
    return results


def print_dq_results(results: dict[str, bool]) -> bool:
    for check, passed in results.items():
        print(f"  [{'PASS' if passed else 'FAIL'}] {check}")
    return bool(results) and all(results.values())
