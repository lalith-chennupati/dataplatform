#!/usr/bin/env python3
"""Item 1: a sample job that combines LOCAL data with FEDERATED data, run as the calling user.

  local     : samples/data/orders_local.csv -> iceberg.sandbox_<user>.local_orders  (lakehouse on ObjectScale/S3)
  federated : postgresql.crm.customers, queried in place through the Data Analytics Engine (Trino)
  output    : iceberg.sandbox_<user>.revenue_by_region

  python samples/01_sample_job.py --user alice
"""
import argparse
import csv
import datetime
import decimal
import pathlib

from aidp import sandbox, sql

CSV = pathlib.Path(__file__).resolve().parent / "data" / "orders_local.csv"
BATCH = 100


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--user", required=True)
    p.add_argument("--csv", type=pathlib.Path, default=CSV)
    a = p.parse_args()
    s = f"iceberg.{sandbox(a.user)}"

    rows = list(csv.DictReader(a.csv.open()))
    for n, r in enumerate(rows, 2):
        try:
            int(r["order_id"]), int(r["customer_id"]), datetime.date.fromisoformat(r["order_date"])
            decimal.Decimal(r["amount"])
        except (KeyError, ValueError, decimal.InvalidOperation) as e:
            raise SystemExit(f"{a.csv}:{n}: bad row ({e}); sandbox left unchanged")
    sql(a.user, f"CREATE OR REPLACE TABLE {s}.local_orders (order_id bigint, customer_id integer, "
                "order_date date, product varchar, amount decimal(12,2))")
    for i in range(0, len(rows), BATCH):
        values = ", ".join(
            f"({int(r['order_id'])}, {int(r['customer_id'])}, DATE '{r['order_date']}', "
            f"'{r['product'].replace(chr(39), chr(39) * 2)}', DECIMAL '{r['amount']}')"
            for r in rows[i:i + BATCH])
        sql(a.user, f"INSERT INTO {s}.local_orders VALUES {values}")
    print(f"[local]     loaded {len(rows)} rows from {a.csv.name} into {s}.local_orders")

    sql(a.user, f"""CREATE OR REPLACE TABLE {s}.revenue_by_region AS
        SELECT c.region, count(*) AS orders, sum(o.amount) AS revenue
        FROM {s}.local_orders o
        JOIN postgresql.crm.customers c ON c.customer_id = o.customer_id
        GROUP BY c.region""")
    print(f"[federated] joined with postgresql.crm.customers -> {s}.revenue_by_region")
    for region, orders, revenue in sql(a.user, f"SELECT region, orders, revenue FROM {s}.revenue_by_region "
                                               "ORDER BY revenue DESC"):
        print(f"  {region:<6} {orders:>4} orders  {revenue:>12}")


if __name__ == "__main__":
    main()
