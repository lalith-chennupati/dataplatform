"""Pipeline 2: Customer Federated Ingest (Postgres CRM via Trino), SCD Type 2 & PII Governance."""
from __future__ import annotations

import pathlib

from aidp_pipe.clients import run_spark_sql, trino_cursor, trino_query
from aidp_pipe.config import env_config, render_template

HERE = pathlib.Path(__file__).resolve().parent


def seed(env: str, inject_bad: int = 0) -> None:
    cur = trino_cursor(user="admin")
    crm_raw = f"{env}_customer_raw.crm_snapshot"
    cases_raw = f"{env}_customer_raw.service_cases_raw"

    # Federated ingest from operational PostgreSQL CRM via Trino's postgresql catalog
    trino_query(cur, f"DELETE FROM {crm_raw}")
    trino_query(
        cur,
        f"INSERT INTO {crm_raw} "
        f"SELECT CAST(customer_id AS BIGINT), name, region, segment, email, current_timestamp "
        f"FROM postgresql.crm.customers",
    )

    if inject_bad > 0:
        # Inject invalid email / null region rows to exercise filtering
        trino_query(
            cur,
            f"INSERT INTO {crm_raw} "
            f"SELECT 900000 + i, 'Bad User', NULL, 'SMB', 'not-an-email', current_timestamp "
            f"FROM UNNEST(sequence(1, {inject_bad})) AS t(i)",
        )

    # Seed realistic support cases aligned to customers 1..1000
    trino_query(cur, f"DELETE FROM {cases_raw}")
    trino_query(
        cur,
        f"INSERT INTO {cases_raw} "
        f"SELECT "
        f"  i AS case_id, "
        f"  1 + ((i * 7) % 1000) AS customer_id, "
        f"  element_at(ARRAY['Billing', 'Delivery', 'Technical', 'Account'], 1 + (i % 4)) AS category, "
        f"  element_at(ARRAY['P1', 'P2', 'P3'], 1 + (i % 3)) AS priority, "
        f"  CASE WHEN i % 5 = 0 THEN 'OPEN' ELSE 'CLOSED' END AS status, "
        f"  date_add('day', -cast(i % 120 AS integer), current_date) AS opened_date, "
        f"  CASE WHEN i % 5 = 0 THEN NULL ELSE CAST(2 + (i % 48) AS DOUBLE) END AS resolution_hours, "
        f"  current_timestamp AS ingested_at "
        f"FROM UNNEST(sequence(1, 600)) AS t(i)",
    )

    crm_cnt = trino_query(cur, f"SELECT count(*) FROM {crm_raw}")[0][0]
    cases_cnt = trino_query(cur, f"SELECT count(*) FROM {cases_raw}")[0][0]
    print(f"{crm_raw}: federated {crm_cnt} CRM rows from postgresql.crm.customers")
    print(f"{cases_raw}: seeded {cases_cnt} service cases")


def run(env: str) -> dict:
    sql_parts = [
        render_template(f.read_text(), env)
        for f in sorted((HERE / "transforms").glob("*.sql"))
    ]
    run_spark_sql(env, "\n".join(sql_parts))
    cur = trino_cursor(user=env_config(env)["service_account"])
    active = trino_query(
        cur, f"SELECT count(*) FROM {env}_customer_curated.customer_master WHERE is_current = true"
    )[0][0]
    c360 = trino_query(cur, f"SELECT count(*) FROM {env}_customer_consumption.customer_360")[0][0]
    return {"active_customers": int(active), "customer_360_rows": int(c360)}
