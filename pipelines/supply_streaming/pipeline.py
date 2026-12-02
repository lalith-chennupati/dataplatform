"""Pipeline 3: Supply Chain Near-Real-Time Event Streaming (Spark Structured Streaming) & Inventory."""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import subprocess
import tempfile

from aidp_pipe.clients import run_spark_submit, s3_client, trino_cursor, trino_query
from aidp_pipe.config import LAB_ENV_DIR, env_config

HERE = pathlib.Path(__file__).resolve().parent
CARRIERS = ["ApexFreight", "GlobalAir", "FastParcel", "OceanLine"]
WAREHOUSES = ["WH-EAST", "WH-WEST", "WH-EU", "WH-APJ"]
STATUSES = ["CREATED", "PICKED", "IN_TRANSIT", "DELIVERED", "DELAYED"]


def _landing_prefix(env: str) -> str:
    return "supply/landing/shipments/"


def seed(env: str, inject_bad: int = 0) -> None:
    e = env_config(env)
    bucket = e["bucket"]
    c = s3_client()
    now = dt.datetime.now(dt.timezone.utc)

    # Generate JSONL telematics micro-batch in S3 (ObjectScale stand-in)
    events = []
    n_events = 120 if e["source_mode"] == "sample" else 240
    for i in range(1, n_events + 1):
        # 4% genuinely late events (> 2h old) to exercise watermark/late tracking
        age_mins = 180 if (i % 25 == 0) else (i % 90)
        ev_ts = (now - dt.timedelta(minutes=age_mins)).strftime("%Y-%m-%dT%H:%M:%SZ")
        events.append({
            "event_id": f"EVT-{env}-{i:05d}",
            "shipment_id": f"SHP-{1000 + (i % 60)}",
            "order_id": i * 20,
            "carrier": CARRIERS[i % len(CARRIERS)],
            "status": STATUSES[i % len(STATUSES)],
            "origin_warehouse": WAREHOUSES[i % len(WAREHOUSES)],
            "event_time": ev_ts,
        })

    # Add 2 duplicate event_ids (dedup check) + 2 quarantine events (future timestamp + bad status)
    events.append(dict(events[0]))
    events.append({
        "event_id": f"EVT-{env}-BAD-FUTURE",
        "shipment_id": "SHP-9999",
        "order_id": 9999,
        "carrier": "ApexFreight",
        "status": "IN_TRANSIT",
        "origin_warehouse": "WH-EAST",
        "event_time": (now + dt.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    })
    events.append({
        "event_id": f"EVT-{env}-BAD-STATUS",
        "shipment_id": "SHP-9998",
        "order_id": 9998,
        "carrier": "GlobalAir",
        "status": "TELEPORTED",
        "origin_warehouse": "WH-WEST",
        "event_time": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    })
    for b in range(inject_bad):
        events.append({
            "event_id": f"EVT-{env}-INJECT-{b}",
            "shipment_id": f"SHP-INJ-{b}",
            "order_id": 80000 + b,
            "carrier": "ApexFreight",
            "status": "IN_TRANSIT",
            "origin_warehouse": "WH-EAST",
            "event_time": (now - dt.timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        })

    batch_key = f"{_landing_prefix(env)}batch-{now.strftime('%Y%m%dT%H%M%S')}.jsonl"
    body = "\n".join(json.dumps(ev) for ev in events).encode("utf-8")
    c.put_object(Bucket=bucket, Key=batch_key, Body=body)
    print(f"s3://{bucket}/{batch_key}: uploaded {len(events)} telematics events")

    # Seed hourly inventory snapshot (20 SKUs x 4 warehouses = 80 rows)
    cur = trino_cursor(user="admin")
    inv_raw = f"{env}_supply_raw.inventory_raw"
    trino_query(cur, f"DELETE FROM {inv_raw}")
    rows = []
    for s in range(1, 21):
        sku = f"SKU-{s:03d}"
        unit_cost = round(12.5 + s * 3.25, 2)
        for w_idx, wh in enumerate(WAREHOUSES):
            on_hand = 100 + (s * 17 + w_idx * 31) % 400
            allocated = (on_hand // 4)
            rows.append(f"('{sku}', '{wh}', {on_hand}, {allocated}, {unit_cost}, current_timestamp)")
    trino_query(cur, f"INSERT INTO {inv_raw} VALUES " + ", ".join(rows))
    print(f"{inv_raw}: seeded {len(rows)} inventory rows across {len(WAREHOUSES)} warehouses")


def _stage_landing_to_spark(env: str) -> tuple[str, str]:
    """Download S3 landing JSONL files and stage them into the Spark container for Structured Streaming."""
    bucket = env_config(env)["bucket"]
    c = s3_client()
    cid = subprocess.run(
        ["docker", "compose", "--profile", "spark", "ps", "-q", "spark"],
        cwd=LAB_ENV_DIR,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if not cid:
        raise RuntimeError("Spark container is not running")

    landing_dir = f"/tmp/aidp_stream/{env}/landing"
    ckpt_dir = f"/tmp/aidp_stream/{env}/checkpoint"
    subprocess.run(["docker", "exec", cid, "mkdir", "-p", landing_dir, ckpt_dir], check=True)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = pathlib.Path(tmp)
        count = 0
        for page in c.get_paginator("list_objects_v2").paginate(
            Bucket=bucket, Prefix=_landing_prefix(env)
        ):
            for obj in page.get("Contents", []):
                fname = pathlib.Path(obj["Key"]).name
                if not fname.endswith(".jsonl"):
                    continue
                local_file = tmp_path / fname
                c.download_file(bucket, obj["Key"], str(local_file))
                subprocess.run(
                    ["docker", "cp", str(local_file), f"{cid}:{landing_dir}/{fname}"],
                    check=True,
                )
                count += 1
        if count == 0:
            raise RuntimeError(f"No JSONL batches found in s3://{bucket}/{_landing_prefix(env)}; run seed first")
    return landing_dir, ckpt_dir


def _backup_checkpoint(env: str) -> None:
    cid = subprocess.run(
        ["docker", "compose", "--profile", "spark", "ps", "-q", "spark"],
        cwd=LAB_ENV_DIR,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if cid:
        ckpt = f"/tmp/aidp_stream/{env}/checkpoint"
        bak = f"/tmp/aidp_stream/{env}/checkpoint.bak"
        subprocess.run(
            ["docker", "exec", cid, "sh", "-c", f"rm -rf {bak} && ([ -d {ckpt} ] && cp -a {ckpt} {bak} || true)"],
            check=True,
        )


def on_failure(env: str, _meta: dict) -> None:
    """Restore pre-run Spark streaming checkpoint so rolled-back batches replay cleanly on retry."""
    cid = subprocess.run(
        ["docker", "compose", "--profile", "spark", "ps", "-q", "spark"],
        cwd=LAB_ENV_DIR,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if cid:
        ckpt = f"/tmp/aidp_stream/{env}/checkpoint"
        bak = f"/tmp/aidp_stream/{env}/checkpoint.bak"
        subprocess.run(
            ["docker", "exec", cid, "sh", "-c", f"rm -rf {ckpt} && ([ -d {bak} ] && mv {bak} {ckpt} || true)"],
            check=False,
        )
        print(f"  restored Spark streaming checkpoint for supply_streaming ({env})")


def on_finalize(env: str, _meta: dict) -> None:
    """Remove checkpoint backup only after the release record is durably written."""
    cid = subprocess.run(
        ["docker", "compose", "--profile", "spark", "ps", "-q", "spark"],
        cwd=LAB_ENV_DIR,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if cid:
        subprocess.run(["docker", "exec", cid, "rm", "-rf", f"/tmp/aidp_stream/{env}/checkpoint.bak"], check=False)


def run(env: str) -> dict:
    landing_dir, ckpt_dir = _stage_landing_to_spark(env)
    _backup_checkpoint(env)
    run_spark_submit(env, HERE / "stream_shipments.py", [env, landing_dir, ckpt_dir])
    cur = trino_cursor(user=env_config(env)["service_account"])
    ships = trino_query(cur, f"SELECT count(*) FROM {env}_supply_curated.shipments")[0][0]
    quar = trino_query(cur, f"SELECT count(*) FROM {env}_supply_curated.shipments_quarantine")[0][0]
    inv = trino_query(cur, f"SELECT count(*) FROM {env}_supply_curated.inventory")[0][0]
    return {"shipments": int(ships), "shipments_quarantined": int(quar), "inventory_rows": int(inv)}


def destroy(env: str) -> None:
    cid = subprocess.run(
        ["docker", "compose", "--profile", "spark", "ps", "-q", "spark"],
        cwd=LAB_ENV_DIR,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if cid:
        subprocess.run(["docker", "exec", cid, "rm", "-rf", f"/tmp/aidp_stream/{env}"], check=False)

