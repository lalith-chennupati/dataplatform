"""Unified CLI for the Dell AIDP comprehensive data pipelines suite."""
from __future__ import annotations

import argparse
import datetime as dt
import importlib
import pathlib
import sys
import time
from typing import Any

from .clients import ensure_buckets, s3_client, trino_cursor, trino_query
from .config import (
    ENV_CFG,
    MANIFEST,
    PIPELINES_DIR,
    current_sha,
    env_config,
    git_cmd,
    pipeline_config,
    short_sha,
    topo_order,
)
from .dq import print_dq_results, run_sql_dq
from .iceberg import (
    apply_migrations,
    capture_snapshots,
    maintain_table,
    restore_snapshots,
    row_counts,
    snapshot_exists,
)
from .lineage import (
    build_openlineage_event,
    export_prometheus_metrics,
    list_releases,
    live_chain,
    write_release,
)


def load_pipeline_module(name: str):
    if str(PIPELINES_DIR) not in sys.path:
        sys.path.insert(0, str(PIPELINES_DIR))
    return importlib.import_module(f"{name}.pipeline")


def output_tables_for(name: str, env: str) -> list[str]:
    cfg = pipeline_config(name)
    return [t.format(env=env) for t in cfg.get("output_tables", [])]


def cmd_list(_args) -> None:
    order = topo_order()
    print(f"{'ORDER':5} {'PIPELINE':18} {'DOMAIN':10} {'PATTERN':32} {'DEPENDS_ON':26} {'ENGINES'}")
    for idx, name in enumerate(order, 1):
        c = pipeline_config(name)
        deps = ",".join(c.get("depends_on", [])) or "-"
        engines = ",".join(c.get("engines", []))
        print(f"{idx:<5} {name:18} {c['domain']:10} {c['pattern']:32} {deps:26} {engines}")


def cmd_seed(args) -> None:
    names = topo_order([args.pipeline]) if args.pipeline != "all" else topo_order()
    ensure_buckets()
    sha = current_sha(allow_dirty=True)
    for name in names:
        print(f"\n=== seed: {name} ({args.env}) ===")
        cfg = pipeline_config(name)
        mod = load_pipeline_module(name)
        mig_dir = PIPELINES_DIR / name / "migrations"
        if mig_dir.exists():
            cur = trino_cursor(user=env_config(args.env)["service_account"])
            meta_schema = cfg.get("schemas", {}).get("meta", f"{{env}}_{cfg['domain']}_meta").format(env=args.env)
            applied = apply_migrations(cur, args.env, cfg["domain"], mig_dir, sha, meta_schema=meta_schema)
            print(f"migrations: {', '.join(applied) if applied else 'none pending'}")
        mod.seed(args.env, inject_bad=args.inject_bad)


def _check_promotion_gates(name: str, env: str, sha: str, approved_by: str | None) -> None:
    e = env_config(env)
    prev = e.get("requires_passed_in")
    if prev:
        passed_prev = any(
            r["git_sha"] == sha and r["status"] == "passed" for r in list_releases(name, prev)
        )
        if not passed_prev:
            raise SystemExit(
                f"REFUSED: {name} commit {short_sha(sha)} has no passed release in {prev}; "
                f"promote through {prev} first."
            )
    if e.get("requires_approval"):
        authors = {git_cmd("log", "-1", "--format=%ae"), git_cmd("log", "-1", "--format=%an")}
        if not approved_by:
            raise SystemExit(
                f"REFUSED: {env} requires --approved-by (reviewer who approved the release)."
            )
        if approved_by in authors:
            raise SystemExit(
                f"REFUSED: {approved_by} authored commit {short_sha(sha)}; "
                f"a different person must approve {env} (four-eyes rule)."
            )


def run_single(
    name: str,
    env: str,
    approved_by: str | None = None,
    skip_promotion_gate: bool = False,
) -> dict[str, Any]:
    e = env_config(env)
    cfg = pipeline_config(name)
    sha = current_sha(allow_dirty=bool(e.get("allow_dirty")))
    if skip_promotion_gate:
        if e.get("requires_approval"):
            raise SystemExit(
                f"REFUSED: --skip-promotion-gate is not permitted for {env} (approval-gated environment)."
            )
    else:
        _check_promotion_gates(name, env, sha, approved_by)

    ensure_buckets()
    mod = load_pipeline_module(name)
    account = e["service_account"]
    out_tables = output_tables_for(name, env)

    started = time.monotonic()
    rel: dict[str, Any] = {
        "pipeline": name,
        "domain": cfg["domain"],
        "pattern": cfg["pattern"],
        "products": cfg.get("products", []),
        "env": env,
        "git_sha": sha,
        "approved_by": approved_by,
        "service_account": account,
        "started_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "dq": {},
        "metrics": {},
    }

    print(f"\n=== run: {name} ({env}) commit={short_sha(sha)} account={account} ===")
    cur = trino_cursor(user=account) if out_tables or (PIPELINES_DIR / name / "migrations").exists() else None

    mig_dir = PIPELINES_DIR / name / "migrations"
    if cur and mig_dir.exists():
        meta_schema = cfg.get("schemas", {}).get("meta", f"{{env}}_{cfg['domain']}_meta").format(env=env)
        applied = apply_migrations(cur, env, cfg["domain"], mig_dir, sha, meta_schema=meta_schema)
        rel["migrations_applied"] = applied
        print(f"migrations: {', '.join(applied) if applied else 'none pending'}")

    rel["snapshots_before"] = capture_snapshots(cur, out_tables) if cur and out_tables else {}

    ok = False
    try:
        run_meta = mod.run(env) or {}
        rel["metrics"] = run_meta
        print("transforms: ok")

        dq_results: dict[str, bool] = {}
        dq_sql = PIPELINES_DIR / name / "dq.sql"
        if cur and dq_sql.exists():
            dq_results.update(run_sql_dq(cur, dq_sql, env))
        if hasattr(mod, "dq"):
            dq_results.update(mod.dq(env, run_meta) or {})
        rel["dq"] = dq_results
        ok = print_dq_results(dq_results)
    except Exception as exc:
        print(f"pipeline error: {exc}", file=sys.stderr)
        rel["error"] = str(exc)[:500]
        ok = False

    rel["duration_seconds"] = round(time.monotonic() - started, 3)

    if not ok:
        if cur and rel["snapshots_before"]:
            print(f"gate failed: rolling back {name} ({env}) Iceberg outputs to pre-run snapshots")
            restore_snapshots(cur, rel["snapshots_before"])
        if hasattr(mod, "on_failure"):
            mod.on_failure(env, rel["metrics"])
        rel["status"] = "failed"
        rel["openlineage"] = build_openlineage_event(rel)
        write_release(rel)
        raise SystemExit(1)

    if hasattr(mod, "on_success"):
        try:
            mod.on_success(env, rel["metrics"])
        except Exception as exc:
            print(f"publish hook failed ({exc}); rolling back pre-run state", file=sys.stderr)
            if cur and rel["snapshots_before"]:
                restore_snapshots(cur, rel["snapshots_before"])
            if hasattr(mod, "on_failure"):
                mod.on_failure(env, rel["metrics"])
            rel["status"] = "failed"
            rel["openlineage"] = build_openlineage_event(rel)
            write_release(rel)
            raise SystemExit(1)

    rel["snapshots_after"] = capture_snapshots(cur, out_tables) if cur and out_tables else {}
    rel["rows"] = row_counts(cur, out_tables) if cur and out_tables else {}
    rel["status"] = "passed"
    rel["openlineage"] = build_openlineage_event(rel)
    try:
        write_release(rel)
    except Exception as exc:
        print(f"failed to write release record ({exc}); restoring pre-run state", file=sys.stderr)
        if cur and rel["snapshots_before"]:
            restore_snapshots(cur, rel["snapshots_before"])
        if hasattr(mod, "on_failure"):
            mod.on_failure(env, rel["metrics"])
        raise SystemExit(1)

    if hasattr(mod, "on_finalize"):
        mod.on_finalize(env, rel["metrics"])
    return rel


def cmd_run(args) -> None:
    rel = run_single(
        args.pipeline,
        args.env,
        approved_by=args.approved_by,
        skip_promotion_gate=args.skip_promotion_gate,
    )
    if args.metrics_out:
        export_prometheus_metrics([rel], pathlib.Path(args.metrics_out))


def cmd_run_all(args) -> None:
    order = topo_order(args.only.split(",") if args.only else None)
    records = []
    if args.seed:
        ensure_buckets()
        sha = current_sha(allow_dirty=True)
        for name in order:
            print(f"\n=== seed: {name} ({args.env}) ===")
            cfg = pipeline_config(name)
            mod = load_pipeline_module(name)
            mig_dir = PIPELINES_DIR / name / "migrations"
            if mig_dir.exists():
                cur = trino_cursor(user=env_config(args.env)["service_account"])
                meta_schema = cfg.get("schemas", {}).get("meta", f"{{env}}_{cfg['domain']}_meta").format(env=args.env)
                apply_migrations(cur, args.env, cfg["domain"], mig_dir, sha, meta_schema=meta_schema)
            mod.seed(args.env, inject_bad=0)

    for name in order:
        rel = run_single(
            name,
            args.env,
            approved_by=args.approved_by,
            skip_promotion_gate=args.skip_promotion_gate,
        )
        records.append(rel)

    if args.metrics_out:
        export_prometheus_metrics(records, pathlib.Path(args.metrics_out))
    print(f"\nAll {len(records)} pipelines passed in {args.env}.")


def cmd_dq(args) -> None:
    names = [args.pipeline] if args.pipeline != "all" else topo_order()
    all_ok = True
    for name in names:
        print(f"\n=== dq: {name} ({args.env}) ===")
        mod = load_pipeline_module(name)
        dq_results: dict[str, bool] = {}
        dq_sql = PIPELINES_DIR / name / "dq.sql"
        if dq_sql.exists():
            cur = trino_cursor(user=env_config(args.env)["service_account"])
            dq_results.update(run_sql_dq(cur, dq_sql, args.env))
        if hasattr(mod, "dq"):
            dq_results.update(mod.dq(args.env, {}) or {})
        if not print_dq_results(dq_results):
            all_ok = False
    if not all_ok:
        raise SystemExit(1)


def cmd_rollback(args) -> None:
    name, env = args.pipeline, args.env
    chain = live_chain(list_releases(name, env))
    if not chain:
        raise SystemExit(f"Nothing deployed for {name} in {env}")
    current = chain[-1]
    targets = [r for r in chain[:-1] if not args.to or r["git_sha"].startswith(args.to)]
    if not targets:
        raise SystemExit(f"No earlier passed release for {name} in {env} to roll back to")
    target = targets[-1]
    cur = trino_cursor(user=env_config(env)["service_account"])
    missing = [
        f"{t}@{sid}"
        for t, sid in (target.get("snapshots_after") or {}).items()
        if sid is not None and not snapshot_exists(cur, t, sid)
    ]
    if missing:
        raise SystemExit(
            f"REFUSED: rollback target {short_sha(target['git_sha'])} references expired snapshots: "
            f"{', '.join(missing)}"
        )
    print(f"rolling {name} ({env}) back from {short_sha(current['git_sha'])} to {short_sha(target['git_sha'])}")
    restore_snapshots(cur, target.get("snapshots_after", {}))
    rec = {
        **target,
        "status": "rolled-back",
        "rolled_back_from": current["git_sha"],
        "approved_by": args.approved_by,
        "release_finished_at": target["finished_at"],
    }
    write_release(rec)


def cmd_maintain(args) -> None:
    names = [args.pipeline] if args.pipeline != "all" else topo_order()
    cur = trino_cursor(user=env_config(args.env)["service_account"])
    for name in names:
        tables = output_tables_for(name, args.env)
        if not tables:
            continue
        # Collect snapshots referenced by live_chain() so maintenance never erases active rollback targets
        chain = live_chain(list_releases(name, args.env))
        protected_by_table: dict[str, set[int]] = {}
        for rel in chain:
            for t, sid in (rel.get("snapshots_after") or {}).items():
                if sid is not None:
                    protected_by_table.setdefault(t, set()).add(int(sid))
        print(f"\n=== maintain: {name} ({args.env}) retention={args.retention} ===")
        for t in tables:
            res = maintain_table(
                cur, t, retention=args.retention, protected_snapshots=protected_by_table.get(t)
            )
            if res["status"] == "missing":
                print(f"  {t}: skipped (not created)")
            else:
                note = " (expiry skipped to preserve rollback targets)" if res.get("skipped_expiry") else ""
                print(
                    f"  {t}: files {res['files_before']}->{res['files_after']}, "
                    f"snapshots {res['snapshots_before']}->{res['snapshots_after']}{note}"
                )


def cmd_status(args) -> None:
    names = [args.pipeline] if args.pipeline != "all" else topo_order()
    print(f"{'PIPELINE':18} {'ENV':5} {'COMMIT':18} {'STATUS':11} {'DUR(s)':7} {'FINISHED (UTC)':30} APPROVED_BY")
    for name in names:
        for env in ENV_CFG["order"]:
            rs = list_releases(name, env)
            if not rs:
                print(f"{name:18} {env:5} {'(never deployed)':18}")
                continue
            for r in rs[-2:]:
                dur = f"{r.get('duration_seconds', 0):.1f}"
                print(
                    f"{name:18} {env:5} {short_sha(r['git_sha']):18} "
                    f"{r['status']:11} {dur:7} {r['finished_at'][:29]:30} {r.get('approved_by') or '-'}"
                )


def cmd_destroy(args) -> None:
    names = [args.pipeline] if args.pipeline != "all" else list(reversed(topo_order()))
    cur = trino_cursor(user="admin")
    c = s3_client()
    for name in names:
        cfg = pipeline_config(name)
        for schema_tmpl in cfg.get("schemas", {}).values():
            schema = schema_tmpl.format(env=args.env)
            if not trino_query(
                cur, f"SELECT 1 FROM information_schema.schemata WHERE schema_name = '{schema}'"
            ):
                continue
            for (tbl,) in trino_query(
                cur, f"SELECT table_name FROM information_schema.tables WHERE table_schema = '{schema}'"
            ):
                trino_query(cur, f"DROP TABLE {schema}.{tbl}")
            trino_query(cur, f"DROP SCHEMA {schema}")
        mod = load_pipeline_module(name)
        if hasattr(mod, "destroy"):
            mod.destroy(args.env)
        # Clear release records for this pipeline/env
        try:
            for page in c.get_paginator("list_objects_v2").paginate(
                Bucket=ENV_CFG["releases_bucket"], Prefix=f"pipelines/{name}/{args.env}/"
            ):
                for obj in page.get("Contents", []):
                    c.delete_object(Bucket=ENV_CFG["releases_bucket"], Key=obj["Key"])
        except c.exceptions.NoSuchBucket:
            pass
        print(f"destroyed {name} ({args.env})")


def build_parser() -> argparse.ArgumentParser:
    envs = list(ENV_CFG["environments"].keys())
    pipes = list(MANIFEST["pipelines"].keys())
    pipes_or_all = pipes + ["all"]

    p = argparse.ArgumentParser(
        prog="pipelines/runner.py",
        description="Unified DAG runner for the Dell AIDP comprehensive data pipelines suite.",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="List pipelines in topological DAG order").set_defaults(fn=cmd_list)

    s = sub.add_parser("seed", help="Seed source data for one pipeline or all pipelines")
    s.add_argument("pipeline", choices=pipes_or_all)
    s.add_argument("--env", choices=envs, default="dev")
    s.add_argument("--inject-bad", type=int, default=0, help="Inject N bad records to test quarantine/DQ")
    s.set_defaults(fn=cmd_seed)

    s = sub.add_parser("run", help="Run a single pipeline (migrations + transforms + DQ + lineage)")
    s.add_argument("pipeline", choices=pipes)
    s.add_argument("--env", choices=envs, default="dev")
    s.add_argument("--approved-by", help="Reviewer identity (required for prod four-eyes gate)")
    s.add_argument("--skip-promotion-gate", action="store_true", help="Bypass dev->qa->prod check (lab testing)")
    s.add_argument("--metrics-out", help="Optional path to write Prometheus textfile metrics")
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("run-all", help="Run all pipelines in topological DAG order")
    s.add_argument("--env", choices=envs, default="dev")
    s.add_argument("--only", help="Comma-separated subset of pipelines (dependencies included automatically)")
    s.add_argument("--seed", action="store_true", help="Seed all pipelines before running")
    s.add_argument("--approved-by", help="Reviewer identity (required for prod)")
    s.add_argument("--skip-promotion-gate", action="store_true")
    s.add_argument("--metrics-out", help="Optional path to write Prometheus textfile metrics")
    s.set_defaults(fn=cmd_run_all)

    s = sub.add_parser("dq", help="Run DQ gates without re-running transforms")
    s.add_argument("pipeline", choices=pipes_or_all, default="all", nargs="?")
    s.add_argument("--env", choices=envs, default="dev")
    s.set_defaults(fn=cmd_dq)

    s = sub.add_parser("rollback", help="Roll back Iceberg output tables to the previous passed release")
    s.add_argument("pipeline", choices=pipes)
    s.add_argument("--env", choices=envs, required=True)
    s.add_argument("--to", help="Optional git SHA prefix to roll back to")
    s.add_argument("--approved-by")
    s.set_defaults(fn=cmd_rollback)

    s = sub.add_parser("maintain", help="Run Iceberg optimize, expire_snapshots, and remove_orphan_files")
    s.add_argument("pipeline", choices=pipes_or_all, default="all", nargs="?")
    s.add_argument("--env", choices=envs, default="dev")
    s.add_argument("--retention", default="0s", help="Snapshot/orphan retention threshold (e.g. 7d, 0s)")
    s.set_defaults(fn=cmd_maintain)

    s = sub.add_parser("status", help="Show recent release records across environments")
    s.add_argument("pipeline", choices=pipes_or_all, default="all", nargs="?")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("destroy", help="Drop schemas, tables, and release records for an environment")
    s.add_argument("pipeline", choices=pipes_or_all, default="all", nargs="?")
    s.add_argument("--env", choices=envs, required=True)
    s.set_defaults(fn=cmd_destroy)

    return p


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.fn(args)
