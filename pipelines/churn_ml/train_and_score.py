"""Iceberg snapshot-pinned training, MLflow champion/challenger registration, and batch scoring."""
from __future__ import annotations

import json
import pickle
import time
from typing import Any

import numpy as np
import requests
from sklearn.ensemble import GradientBoostingClassifier
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import train_test_split

from aidp_pipe.clients import MLFLOW_URL, s3_client, trino_cursor, trino_query
from aidp_pipe.config import env_config
from aidp_pipe.iceberg import snapshot_of

REGIONS = ["NA", "EMEA", "APJ", "LATAM"]
SEGMENTS = ["Enterprise", "Mid-market", "SMB"]
MODEL_BUCKET = "model-registry"


def _featurize(rows: list[Any]) -> tuple[np.ndarray, np.ndarray, list[int], list[str]]:
    X_list, y_list, cids, regions = [], [], [], []
    for r in rows:
        cid, region, segment, order_cnt, spend, aov, recency, cases, open_c, res_h, label = r
        reg_oh = [1.0 if region == rg else 0.0 for rg in REGIONS]
        seg_oh = [1.0 if segment == sg else 0.0 for sg in SEGMENTS]
        feats = [
            float(order_cnt or 0),
            float(spend or 0.0),
            float(aov or 0.0),
            float(recency or 0),
            float(cases or 0),
            float(open_c or 0),
            float(res_h or 0.0),
            *reg_oh,
            *seg_oh,
        ]
        X_list.append(feats)
        y_list.append(int(label))
        cids.append(int(cid))
        regions.append(str(region))
    return np.array(X_list, dtype=float), np.array(y_list, dtype=int), cids, regions


def _current_champion_auc(model_name: str) -> float | None:
    """Fetch the current champion version's AUC from MLflow, or None if no champion exists yet."""
    base = f"{MLFLOW_URL}/api/2.0/mlflow"
    resp = requests.get(
        f"{base}/registered-models/alias",
        params={"name": model_name, "alias": "champion"},
        timeout=15,
    )
    if resp.status_code != 200 or "model_version" not in resp.json():
        return None
    run_id = resp.json()["model_version"].get("run_id")
    if not run_id:
        return None
    run_resp = requests.get(f"{base}/runs/get", params={"run_id": run_id}, timeout=15)
    if run_resp.status_code != 200:
        return None
    metrics = run_resp.json().get("run", {}).get("data", {}).get("metrics", [])
    for m in metrics:
        if m.get("key") == "auc":
            return float(m["value"])
    return None


def _upload_and_verify_artifact(clf: Any, exp_id: str, run_id: str, metadata: dict[str, Any]) -> str:
    """Persist serialized model + metadata to S3 model-registry and verify it loads back cleanly."""
    c = s3_client()
    have = {b["Name"] for b in c.list_buckets().get("Buckets", [])}
    if MODEL_BUCKET not in have:
        c.create_bucket(Bucket=MODEL_BUCKET)

    prefix = f"mlflow/{exp_id}/{run_id}/artifacts/model"
    pkl_key = f"{prefix}/model.pkl"
    meta_key = f"{prefix}/metadata.json"

    c.put_object(Bucket=MODEL_BUCKET, Key=pkl_key, Body=pickle.dumps(clf))
    c.put_object(Bucket=MODEL_BUCKET, Key=meta_key, Body=json.dumps(metadata, indent=2).encode("utf-8"))

    # Read back from S3 to verify the registered artifact is loadable before registration
    loaded = pickle.loads(c.get_object(Bucket=MODEL_BUCKET, Key=pkl_key)["Body"].read())
    if not hasattr(loaded, "predict_proba"):
        raise RuntimeError(f"Uploaded model artifact s3://{MODEL_BUCKET}/{pkl_key} is not a valid classifier")
    return f"s3://{MODEL_BUCKET}/{prefix}"


def _mlflow_log_and_register(
    env: str,
    clf: Any,
    snapshot_id: int,
    auc: float,
    fairness_gap: float,
    n_rows: int,
    promote: bool,
) -> tuple[str, str, bool]:
    """Log run metrics/params, persist model artifact to S3, and register model version + alias."""
    exp_name = f"aidp-{env}-churn"
    model_name = f"{env}.customer.churn_model"
    base = f"{MLFLOW_URL}/api/2.0/mlflow"

    # 1. Get or create experiment
    r = requests.get(f"{base}/experiments/get-by-name", params={"experiment_name": exp_name}, timeout=15)
    if r.status_code == 200 and "experiment" in r.json():
        exp_id = r.json()["experiment"]["experiment_id"]
    else:
        cr = requests.post(f"{base}/experiments/create", json={"name": exp_name}, timeout=15)
        cr.raise_for_status()
        exp_id = cr.json()["experiment_id"]

    # 2. Create run and log params + metrics
    run_resp = requests.post(
        f"{base}/runs/create",
        json={"experiment_id": exp_id, "start_time": int(time.time() * 1000)},
        timeout=15,
    )
    run_resp.raise_for_status()
    run_id = run_resp.json()["run"]["info"]["run_id"]

    artifact_uri = _upload_and_verify_artifact(
        clf,
        exp_id,
        run_id,
        {"env": env, "feature_snapshot_id": snapshot_id, "auc": auc, "fairness_gap": fairness_gap},
    )

    requests.post(
        f"{base}/runs/log-batch",
        json={
            "run_id": run_id,
            "params": [
                {"key": "env", "value": env},
                {"key": "feature_snapshot_id", "value": str(snapshot_id)},
                {"key": "n_rows", "value": str(n_rows)},
                {"key": "algorithm", "value": "GradientBoostingClassifier"},
            ],
            "metrics": [
                {"key": "auc", "value": float(auc), "timestamp": int(time.time() * 1000), "step": 0},
                {"key": "fairness_gap", "value": float(fairness_gap), "timestamp": int(time.time() * 1000), "step": 0},
            ],
        },
        timeout=15,
    ).raise_for_status()

    requests.post(
        f"{base}/runs/update",
        json={"run_id": run_id, "status": "FINISHED", "end_time": int(time.time() * 1000)},
        timeout=15,
    ).raise_for_status()

    # 3. Ensure registered model exists and create version pointing at the verified S3 artifact
    requests.post(f"{base}/registered-models/create", json={"name": model_name}, timeout=15)
    mv_resp = requests.post(
        f"{base}/model-versions/create",
        json={"name": model_name, "source": artifact_uri, "run_id": run_id},
        timeout=15,
    )
    mv_resp.raise_for_status()
    version = str(mv_resp.json()["model_version"]["version"])

    # 4. Set alias (champion only if gate + champion comparison pass; challenger otherwise)
    alias = "champion" if promote else "challenger"
    requests.post(
        f"{base}/registered-models/alias",
        json={"name": model_name, "alias": alias, "version": version},
        timeout=15,
    )
    return f"{model_name}@v{version}({alias})", artifact_uri, True


def train_and_score(env: str) -> dict[str, Any]:
    e = env_config(env)
    cur = trino_cursor(user=e["service_account"])
    feat_tbl = f"{env}_ml_consumption.churn_features"
    score_tbl = f"{env}_ml_consumption.churn_scores"

    snap_id = snapshot_of(cur, feat_tbl)
    if snap_id is None:
        raise RuntimeError(f"No Iceberg snapshot found for {feat_tbl}")

    # Pin training read to the exact Iceberg snapshot (LAK-10 reproducibility)
    rows = trino_query(
        cur,
        f"SELECT customer_id, region, segment, order_count, total_spend, avg_order_value, "
        f"days_since_last_order, total_cases, open_cases, avg_resolution_hours, churn_label "
        f"FROM {feat_tbl} FOR VERSION AS OF {snap_id}",
    )
    X, y, cids, regions = _featurize(rows)
    if len(set(y)) < 2:
        raise RuntimeError("churn_features has only one label class; cannot train binary classifier")

    idx = np.arange(len(y))
    tr_idx, te_idx = train_test_split(idx, test_size=0.25, random_state=42, stratify=y)
    clf = GradientBoostingClassifier(n_estimators=40, max_depth=3, random_state=42)
    clf.fit(X[tr_idx], y[tr_idx])

    te_probs = clf.predict_proba(X[te_idx])[:, 1]
    auc = float(roc_auc_score(y[te_idx], te_probs))

    # Regional fairness gap: max difference in test accuracy across regions (GOV-09)
    te_preds = (te_probs >= 0.5).astype(int)
    reg_acc = {}
    for rg in REGIONS:
        mask = np.array([regions[i] == rg for i in te_idx])
        if mask.sum() > 0:
            reg_acc[rg] = float((te_preds[mask] == y[te_idx][mask]).mean())
    fairness_gap = round(max(reg_acc.values()) - min(reg_acc.values()), 4) if len(reg_acc) >= 2 else 0.0

    # Compare candidate against existing champion (architecture/data-products.yaml: AUC >= champion - 0.01)
    model_name = f"{env}.customer.churn_model"
    champ_auc = _current_champion_auc(model_name)
    beats_champion = (champ_auc is None) or (auc >= champ_auc - 0.01)
    promote = (
        auc >= e["dq"]["min_auc"]
        and fairness_gap <= e["dq"]["max_fairness_gap"]
        and beats_champion
    )
    model_version, artifact_uri, registered = _mlflow_log_and_register(
        env, clf, snap_id, auc, fairness_gap, len(rows), promote=promote
    )

    # Load model back from the persisted S3 artifact for scoring to guarantee parity
    key = artifact_uri.replace(f"s3://{MODEL_BUCKET}/", "") + "/model.pkl"
    scoring_clf = pickle.loads(s3_client().get_object(Bucket=MODEL_BUCKET, Key=key)["Body"].read())

    # Batch score all active customers and write back to Iceberg
    all_probs = scoring_clf.predict_proba(X)[:, 1]
    trino_query(cur, f"DELETE FROM {score_tbl}")
    batch_size = 200
    for start in range(0, len(cids), batch_size):
        vals = []
        for cid, prob in zip(cids[start : start + batch_size], all_probs[start : start + batch_size]):
            p = round(float(prob), 4)
            tier = "HIGH" if p >= 0.7 else ("MEDIUM" if p >= 0.4 else "LOW")
            vals.append(f"({cid}, {p}, '{tier}', '{model_version}', {snap_id}, current_timestamp)")
        trino_query(cur, f"INSERT INTO {score_tbl} VALUES " + ", ".join(vals))

    return {
        "feature_snapshot_id": snap_id,
        "auc": round(auc, 4),
        "champion_auc": round(champ_auc, 4) if champ_auc is not None else None,
        "fairness_gap": fairness_gap,
        "model_version": model_version,
        "artifact_uri": artifact_uri,
        "mlflow_registered": registered,
        "scored_customers": len(cids),
    }
