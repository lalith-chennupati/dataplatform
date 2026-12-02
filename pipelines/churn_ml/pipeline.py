"""Pipeline 5: Customer Churn Feature Store, Snapshot-Pinned MLflow Training & Batch Scoring."""
from __future__ import annotations

import pathlib
from typing import Any

from aidp_pipe.clients import run_spark_sql
from aidp_pipe.config import env_config, render_template
from churn_ml.train_and_score import train_and_score

HERE = pathlib.Path(__file__).resolve().parent


def seed(env: str, inject_bad: int = 0) -> None:
    # Consumes upstream customer_360 and sales_medallion tables; no separate raw seed required.
    print(f"churn_ml ({env}): uses upstream customer_360 and sales_medallion outputs")


def run(env: str) -> dict[str, Any]:
    sql_parts = [
        render_template(f.read_text(), env)
        for f in sorted((HERE / "transforms").glob("*.sql"))
    ]
    run_spark_sql(env, "\n".join(sql_parts))
    return train_and_score(env)


def dq(env: str, run_meta: dict[str, Any]) -> dict[str, bool]:
    if not run_meta:
        return {}
    dq_cfg = env_config(env)["dq"]
    return {
        "ml_auc_above_threshold": float(run_meta.get("auc", 0.0)) >= float(dq_cfg["min_auc"]),
        "ml_fairness_gap_within_threshold": float(run_meta.get("fairness_gap", 1.0)) <= float(dq_cfg["max_fairness_gap"]),
        "mlflow_model_registered": bool(run_meta.get("mlflow_registered", False)),
    }
