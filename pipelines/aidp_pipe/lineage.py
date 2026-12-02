"""Immutable release/lineage records in S3, rollback ancestry, and Prometheus metrics export."""
from __future__ import annotations

import datetime as dt
import json
import pathlib
from typing import Any

from .clients import s3_client
from .config import ENV_CFG


def release_prefix(pipeline: str, env: str) -> str:
    return f"pipelines/{pipeline}/{env}/"


def list_releases(pipeline: str, env: str) -> list[dict[str, Any]]:
    c = s3_client()
    bucket = ENV_CFG["releases_bucket"]
    out: list[dict[str, Any]] = []
    try:
        for page in c.get_paginator("list_objects_v2").paginate(
            Bucket=bucket, Prefix=release_prefix(pipeline, env)
        ):
            for obj in page.get("Contents", []):
                body = c.get_object(Bucket=bucket, Key=obj["Key"])["Body"].read()
                out.append(json.loads(body))
    except c.exceptions.NoSuchBucket:
        return []
    return sorted(out, key=lambda r: r["finished_at"])


def write_release(rec: dict[str, Any]) -> str:
    rec["finished_at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")
    sha_prefix = rec["git_sha"][:12]
    key = f"{release_prefix(rec['pipeline'], rec['env'])}{rec['finished_at']}-{sha_prefix}.json"
    bucket = ENV_CFG["releases_bucket"]
    s3_client().put_object(
        Bucket=bucket,
        Key=key,
        Body=json.dumps(rec, indent=2, default=str).encode("utf-8"),
    )
    uri = f"s3://{bucket}/{key}"
    print(f"release record: {uri}  status={rec['status']}")
    return uri


def live_chain(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return ordered passed releases forming the current live state; rollbacks pop back to their target."""
    chain: list[dict[str, Any]] = []
    for r in records:
        if r["status"] == "passed":
            chain.append(r)
        elif r["status"] == "rolled-back":
            while chain and chain[-1]["finished_at"] != r.get("release_finished_at"):
                chain.pop()
    return chain


def build_openlineage_event(rec: dict[str, Any]) -> dict[str, Any]:
    """Build an OpenLineage-compatible RunEvent summary embedded in each release record."""
    return {
        "eventType": "COMPLETE" if rec.get("status") == "passed" else "FAIL",
        "eventTime": rec.get("finished_at") or rec.get("started_at"),
        "job": {
            "namespace": f"aidp.{rec['env']}",
            "name": rec["pipeline"],
        },
        "run": {
            "runId": f"{rec['pipeline']}-{rec['env']}-{rec['git_sha'][:12]}",
            "facets": {
                "gitSha": rec["git_sha"],
                "serviceAccount": rec.get("service_account"),
                "approvedBy": rec.get("approved_by"),
                "durationSeconds": rec.get("duration_seconds"),
            },
        },
        "outputs": [
            {"namespace": f"iceberg.{rec['env']}", "name": tbl, "snapshotId": sid}
            for tbl, sid in (rec.get("snapshots_after") or {}).items()
        ],
    }


def export_prometheus_metrics(records: list[dict[str, Any]], out_path: pathlib.Path) -> None:
    """Write Prometheus textfile collector metrics for the latest pipeline runs."""
    lines = [
        "# HELP aidp_pipeline_last_status Last run status (1=passed, 0=failed)",
        "# TYPE aidp_pipeline_last_status gauge",
        "# HELP aidp_pipeline_duration_seconds Last run duration in seconds",
        "# TYPE aidp_pipeline_duration_seconds gauge",
        "# HELP aidp_pipeline_dq_checks_passed Number of passed DQ checks in last run",
        "# TYPE aidp_pipeline_dq_checks_passed gauge",
    ]
    for r in records:
        labels = f'pipeline="{r["pipeline"]}",env="{r["env"]}"'
        status_val = 1 if r.get("status") == "passed" else 0
        dur = float(r.get("duration_seconds") or 0.0)
        dq_ok = sum(1 for v in (r.get("dq") or {}).values() if v)
        lines.append(f"aidp_pipeline_last_status{{{labels}}} {status_val}")
        lines.append(f"aidp_pipeline_duration_seconds{{{labels}}} {dur:.3f}")
        lines.append(f"aidp_pipeline_dq_checks_passed{{{labels}}} {dq_ok}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n")
