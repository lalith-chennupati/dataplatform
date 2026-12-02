"""Iceberg snapshot-pinned training, MLflow champion/challenger registration, and safe JSON-artifact batch scoring."""
from __future__ import annotations

import json
import time
from typing import Any

import numpy as np
import requests
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import StandardScaler

from aidp_pipe.clients import MLFLOW_URL, s3_client, trino_cursor, trino_query
from aidp_pipe.config import env_config
from aidp_pipe.iceberg import snapshot_of

REGIONS = ["NA", "EMEA", "APJ", "LATAM"]
SEGMENTS = ["Enterprise", "Mid-market", "SMB"]
MODEL_BUCKET = "model-registry"
MODEL_SCHEMA = "aidp_logistic_regression_v1"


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


def serialize_model_json(scaler: StandardScaler, clf: LogisticRegression) -> dict[str, Any]:
    """Serialize a trained scaler + logistic regression model as pure JSON (no pickle/code execution)."""
    return {
        "schema": MODEL_SCHEMA,
        "n_features": int(len(clf.coef_[0])),
        "scaler_mean": [float(v) for v in scaler.mean_],
        "scaler_scale": [float(v) for v in scaler.scale_],
        "coef": [float(v) for v in clf.coef_[0]],
        "intercept": float(clf.intercept_[0]),
    }


def predict_proba_from_json(payload: dict[str, Any], X: np.ndarray) -> np.ndarray:
    """Validate pure-JSON model weights and compute positive-class churn probabilities."""
    if not isinstance(payload, dict) or payload.get("schema") != MODEL_SCHEMA:
        raise ValueError(f"Unsupported or invalid model artifact schema: {payload.get('schema') if isinstance(payload, dict) else type(payload)}")
    mean = np.asarray(payload["scaler_mean"], dtype=float)
    scale = np.asarray(payload["scaler_scale"], dtype=float)
    coef = np.asarray(payload["coef"], dtype=float)
    intercept = float(payload["intercept"])
    n_features = int(payload["n_features"])
    if X.shape[1] != n_features or coef.shape != (n_features,) or mean.shape != (n_features,) or scale.shape != (n_features,):
        raise ValueError(f"Model feature dimension mismatch: expected {n_features}, got X={X.shape}")
    safe_scale = np.where(scale == 0.0, 1.0, scale)
    X_scaled = (X - mean) / safe_scale
    logits = np.clip(X_scaled @ coef + intercept, -500.0, 500.0)
    return 1.0 / (1.0 + np.exp(-logits))


def _load_model_json_from_s3(artifact_uri: str) -> dict[str, Any]:
    prefix = artifact_uri.removeprefix(f"s3://{MODEL_BUCKET}/").rstrip("/")
    key = f"{prefix}/model.json"
    raw = s3_client().get_object(Bucket=MODEL_BUCKET, Key=key)["Body"].read()
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict) or payload.get("schema") != MODEL_SCHEMA:
        raise RuntimeError(f"Invalid model artifact at s3://{MODEL_BUCKET}/{key}")
    return payload


def _current_champion_info(model_name: str) -> dict[str, Any] | None:
    """Fetch the current champion version's AUC, artifact URI, and version string from MLflow.

    Returns None if no champion exists or if the existing champion uses a legacy non-JSON artifact
    that cannot be safely loaded by `predict_proba_from_json`.
    """
    base = f"{MLFLOW_URL}/api/2.0/mlflow"
    resp = requests.get(
        f"{base}/registered-models/alias",
        params={"name": model_name, "alias": "champion"},
        timeout=15,
    )
    if resp.status_code != 200 or "model_version" not in resp.json():
        return None
    mv = resp.json()["model_version"]
    run_id = mv.get("run_id")
    source = mv.get("source")
    version = str(mv.get("version", ""))
    if not source:
        return None
    try:
        _load_model_json_from_s3(source)
    except (ValueError, json.JSONDecodeError):
        # Incompatible legacy artifact schema cannot be loaded safely; allow replacement
        return None
    except Exception as exc:
        err_code = getattr(exc, "response", {}).get("Error", {}).get("Code")
        if err_code in {"NoSuchKey", "404", "NotFound"}:
            # Legacy pre-JSON (e.g. pickle) champion has no model.json; allow replacement
            return None
        # Propagate transient S3/network read errors so the champion quality gate is never skipped
        raise
    auc = None
    if run_id:
        run_resp = requests.get(f"{base}/runs/get", params={"run_id": run_id}, timeout=15)
        if run_resp.status_code == 200:
            for m in run_resp.json().get("run", {}).get("data", {}).get("metrics", []):
                if m.get("key") == "auc":
                    auc = float(m["value"])
                    break
    return {
        "auc": auc,
        "source": source,
        "version": version,
        "version_label": f"{model_name}@v{version}(champion)",
    }


def set_champion_alias(model_name: str, version: str) -> None:
    """Point the MLflow `champion` alias at `version` (invoked only after all DQ gates pass)."""
    base = f"{MLFLOW_URL}/api/2.0/mlflow"
    requests.post(
        f"{base}/registered-models/alias",
        json={"name": model_name, "alias": "champion", "version": str(version)},
        timeout=15,
    ).raise_for_status()


def delete_champion_alias(model_name: str) -> None:
    base = f"{MLFLOW_URL}/api/2.0/mlflow"
    requests.delete(
        f"{base}/registered-models/alias",
        params={"name": model_name, "alias": "champion"},
        timeout=15,
    )


def _upload_and_verify_artifact(
    model_payload: dict[str, Any],
    exp_id: str,
    run_id: str,
    metadata: dict[str, Any],
) -> str:
    """Persist pure-JSON model weights + metadata to S3 model-registry and verify before registration."""
    c = s3_client()
    have = {b["Name"] for b in c.list_buckets().get("Buckets", [])}
    if MODEL_BUCKET not in have:
        c.create_bucket(Bucket=MODEL_BUCKET)

    prefix = f"mlflow/{exp_id}/{run_id}/artifacts/model"
    model_key = f"{prefix}/model.json"
    meta_key = f"{prefix}/metadata.json"

    c.put_object(Bucket=MODEL_BUCKET, Key=model_key, Body=json.dumps(model_payload, indent=2).encode("utf-8"))
    c.put_object(Bucket=MODEL_BUCKET, Key=meta_key, Body=json.dumps(metadata, indent=2).encode("utf-8"))

    uri = f"s3://{MODEL_BUCKET}/{prefix}"
    # Read back and validate JSON schema before registering in MLflow
    _load_model_json_from_s3(uri)
    return uri


def _mlflow_log_and_register(
    env: str,
    model_payload: dict[str, Any],
    snapshot_id: int,
    auc: float,
    fairness_gap: float,
    n_rows: int,
    promote: bool,
) -> tuple[str, str, bool]:
    """Log run metrics/params, persist JSON model artifact to S3, and register model version + alias."""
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
        model_payload,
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
                {"key": "algorithm", "value": "LogisticRegression"},
                {"key": "artifact_format", "value": MODEL_SCHEMA},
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

    # 3. Ensure registered model exists and create version pointing at the verified S3 JSON artifact
    requests.post(f"{base}/registered-models/create", json={"name": model_name}, timeout=15)
    mv_resp = requests.post(
        f"{base}/model-versions/create",
        json={"name": model_name, "source": artifact_uri, "run_id": run_id},
        timeout=15,
    )
    mv_resp.raise_for_status()
    version = str(mv_resp.json()["model_version"]["version"])

    # 4. Always tag as challenger during run(); promotion to champion is deferred to on_success() after DQ passes
    requests.post(
        f"{base}/registered-models/alias",
        json={"name": model_name, "alias": "challenger", "version": version},
        timeout=15,
    )
    label = f"{model_name}@v{version}({'champion' if promote else 'challenger'})"
    return label, version, artifact_uri, True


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
    scaler = StandardScaler()
    X_tr = scaler.fit_transform(X[tr_idx])
    X_te = scaler.transform(X[te_idx])
    clf = LogisticRegression(max_iter=500, random_state=42)
    clf.fit(X_tr, y[tr_idx])
    model_payload = serialize_model_json(scaler, clf)

    te_probs = predict_proba_from_json(model_payload, X[te_idx])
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
    champ = _current_champion_info(model_name)
    champ_auc = champ["auc"] if champ else None
    beats_champion = (champ_auc is None) or (auc >= champ_auc - 0.01)
    promote = (
        auc >= e["dq"]["min_auc"]
        and fairness_gap <= e["dq"]["max_fairness_gap"]
        and beats_champion
    )
    candidate_version, version_num, candidate_uri, registered = _mlflow_log_and_register(
        env, model_payload, snap_id, auc, fairness_gap, len(rows), promote=promote
    )

    # Never overwrite live scores with a rejected challenger: score with the active champion
    if promote:
        scoring_uri = candidate_uri
        scoring_version = candidate_version
    elif champ and champ.get("source"):
        scoring_uri = champ["source"]
        scoring_version = champ["version_label"]
    else:
        # First model failed standalone DQ thresholds; leave score_tbl untouched so DQ fails cleanly
        return {
            "feature_snapshot_id": snap_id,
            "auc": round(auc, 4),
            "champion_auc": None,
            "fairness_gap": fairness_gap,
            "model_name": model_name,
            "model_version": candidate_version,
            "candidate_version_num": version_num,
            "previous_champion_version": champ["version"] if champ else None,
            "scoring_model_version": None,
            "artifact_uri": candidate_uri,
            "promoted": False,
            "mlflow_registered": registered,
            "scored_customers": 0,
        }

    scoring_payload = _load_model_json_from_s3(scoring_uri)
    all_probs = predict_proba_from_json(scoring_payload, X)
    trino_query(cur, f"DELETE FROM {score_tbl}")
    batch_size = 200
    for start in range(0, len(cids), batch_size):
        vals = []
        for cid, prob in zip(cids[start : start + batch_size], all_probs[start : start + batch_size]):
            p = round(float(prob), 4)
            tier = "HIGH" if p >= 0.7 else ("MEDIUM" if p >= 0.4 else "LOW")
            vals.append(f"({cid}, {p}, '{tier}', '{scoring_version}', {snap_id}, current_timestamp)")
        trino_query(cur, f"INSERT INTO {score_tbl} VALUES " + ", ".join(vals))

    return {
        "feature_snapshot_id": snap_id,
        "auc": round(auc, 4),
        "champion_auc": round(champ_auc, 4) if champ_auc is not None else None,
        "fairness_gap": fairness_gap,
        "model_name": model_name,
        "model_version": candidate_version,
        "candidate_version_num": version_num,
        "previous_champion_version": champ["version"] if champ else None,
        "scoring_model_version": scoring_version,
        "artifact_uri": candidate_uri,
        "promoted": promote,
        "mlflow_registered": registered,
        "scored_customers": len(cids),
    }
