"""Pipeline 4: Finance Ledger Reconciliation & Closed-Period Immutability (gl_journal, margin_by_product)."""
from __future__ import annotations

import pathlib

from aidp_pipe.clients import run_spark_sql, trino_cursor, trino_query
from aidp_pipe.config import env_config, render_template

HERE = pathlib.Path(__file__).resolve().parent


def seed(env: str, inject_bad: int = 0) -> None:
    cur = trino_cursor(user="admin")
    periods_tbl = f"{env}_finance_raw.accounting_periods"
    raw_tbl = f"{env}_finance_raw.gl_journal_raw"

    trino_query(cur, f"DELETE FROM {periods_tbl}")
    trino_query(
        cur,
        f"INSERT INTO {periods_tbl} VALUES "
        f"('2026-10', 'CLOSED', TIMESTAMP '2026-11-02 00:00:00 UTC'), "
        f"('2026-11', 'CLOSED', TIMESTAMP '2026-12-01 00:00:00 UTC'), "
        f"('2026-12', 'OPEN', NULL)",
    )

    trino_query(cur, f"DELETE FROM {raw_tbl}")
    rows = []
    jid = 1
    for period in ("2026-10", "2026-11", "2026-12"):
        for s in range(1, 21):
            sku = f"SKU-{s:03d}"
            rev = round(2500.0 + s * 420.0 + (150.0 if period == "2026-12" else 0.0), 2)
            cogs = round(rev * (0.52 + (s % 5) * 0.04), 2)
            # Balanced revenue entry: DR Accounts Receivable (1100), CR Revenue (4000)
            rows.append(f"('JE-{jid:05d}', 1, '{period}', '1100', 'ASSET', '{sku}', {rev}, 0.0, current_timestamp)")
            rows.append(f"('JE-{jid:05d}', 2, '{period}', '4000', 'REVENUE', '{sku}', 0.0, {rev}, current_timestamp)")
            jid += 1
            # Balanced COGS entry: DR COGS (5000), CR Inventory (1200)
            rows.append(f"('JE-{jid:05d}', 1, '{period}', '5000', 'COGS', '{sku}', {cogs}, 0.0, current_timestamp)")
            rows.append(f"('JE-{jid:05d}', 2, '{period}', '1200', 'ASSET', '{sku}', 0.0, {cogs}, current_timestamp)")
            jid += 1

    # Add 1 intentionally unbalanced journal to verify quarantine routing
    rows.append(f"('JE-UNBAL-1', 1, '2026-12', '1100', 'ASSET', 'SKU-001', 500.0, 0.0, current_timestamp)")
    rows.append(f"('JE-UNBAL-1', 2, '2026-12', '4000', 'REVENUE', 'SKU-001', 0.0, 450.0, current_timestamp)")

    for b in range(inject_bad):
        rows.append(f"('JE-BAD-{b}', 1, '2026-12', '1100', 'ASSET', 'SKU-001', 100.0, 0.0, current_timestamp)")
        rows.append(f"('JE-BAD-{b}', 2, '2026-12', '4000', 'REVENUE', 'SKU-001', 0.0, 50.0, current_timestamp)")

    trino_query(cur, f"INSERT INTO {raw_tbl} VALUES " + ", ".join(rows))
    print(f"{raw_tbl}: seeded {len(rows)} journal lines across 3 accounting periods (2 CLOSED, 1 OPEN)")


def run(env: str) -> dict:
    sql_parts = [
        render_template(f.read_text(), env)
        for f in sorted((HERE / "transforms").glob("*.sql"))
    ]
    run_spark_sql(env, "\n".join(sql_parts))
    cur = trino_cursor(user=env_config(env)["service_account"])
    gl_cnt = trino_query(cur, f"SELECT count(*) FROM {env}_finance_curated.gl_journal")[0][0]
    quar_cnt = trino_query(cur, f"SELECT count(*) FROM {env}_finance_curated.gl_journal_quarantine")[0][0]
    margin_cnt = trino_query(cur, f"SELECT count(*) FROM {env}_finance_consumption.margin_by_product")[0][0]
    return {"gl_lines": int(gl_cnt), "gl_quarantined": int(quar_cnt), "margin_rows": int(margin_cnt)}
