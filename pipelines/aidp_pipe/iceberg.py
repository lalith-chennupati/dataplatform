"""Iceberg DDL migrations, snapshot capture/rollback, and table maintenance (compaction + expiry)."""
from __future__ import annotations

import hashlib
import pathlib
from typing import Any

from .clients import trino_query
from .config import env_config, render_template, split_sql_statements


def apply_migrations(
    cur,
    env: str,
    domain: str,
    migrations_dir: pathlib.Path,
    sha: str,
    meta_schema: str | None = None,
) -> list[str]:
    """Apply versioned V###__*.sql migrations idempotently, recording checksums in the meta schema."""
    e = env_config(env)
    meta_schema = meta_schema or f"{env}_{domain}_meta"
    trino_query(
        cur,
        f"CREATE SCHEMA IF NOT EXISTS {meta_schema} WITH (location = 's3://{e['bucket']}/{meta_schema}')",
    )
    trino_query(
        cur,
        f"CREATE TABLE IF NOT EXISTS {meta_schema}.schema_migrations ("
        f"version VARCHAR, checksum VARCHAR, git_sha VARCHAR, applied_at TIMESTAMP(6) WITH TIME ZONE)",
    )
    applied = dict(trino_query(cur, f"SELECT version, checksum FROM {meta_schema}.schema_migrations"))
    newly_applied: list[str] = []
    if not migrations_dir.exists():
        return newly_applied

    for f in sorted(migrations_dir.glob("V*.sql")):
        version = f.name.split("__")[0]
        checksum = hashlib.sha256(f.read_bytes()).hexdigest()[:16]
        if version in applied:
            if applied[version] != checksum:
                raise SystemExit(
                    f"Migration {f.name} was modified after being applied to {env}; "
                    f"add a new V### file instead."
                )
            continue
        for stmt in split_sql_statements(render_template(f.read_text(), env)):
            trino_query(cur, stmt)
        trino_query(
            cur,
            f"INSERT INTO {meta_schema}.schema_migrations VALUES "
            f"('{version}', '{checksum}', '{sha}', current_timestamp)",
        )
        newly_applied.append(f.name)
    return newly_applied


def table_exists(cur, full_table: str) -> bool:
    schema, table = full_table.split(".")
    rows = trino_query(
        cur,
        f"SELECT 1 FROM information_schema.tables "
        f"WHERE table_schema = '{schema}' AND table_name = '{table}'",
    )
    return bool(rows)


def snapshot_of(cur, full_table: str) -> int | None:
    if not table_exists(cur, full_table):
        return None
    schema, table = full_table.split(".")
    rows = trino_query(
        cur,
        f'SELECT snapshot_id FROM {schema}."{table}$history" '
        f"WHERE is_current_ancestor ORDER BY made_current_at DESC LIMIT 1",
    )
    return int(rows[0][0]) if rows else None


def capture_snapshots(cur, tables: list[str]) -> dict[str, int | None]:
    return {t: snapshot_of(cur, t) for t in tables if table_exists(cur, t)}


def restore_snapshots(cur, snaps: dict[str, int | None]) -> None:
    for table, sid in snaps.items():
        if not table_exists(cur, table):
            continue
        if sid is None:
            trino_query(cur, f"DELETE FROM {table}")
        else:
            trino_query(cur, f"ALTER TABLE {table} EXECUTE rollback_to_snapshot({sid})")
        print(f"  restored {table} -> {sid if sid is not None else 'empty'}")


def row_counts(cur, tables: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for t in tables:
        if table_exists(cur, t):
            out[t] = int(trino_query(cur, f"SELECT count(*) FROM {t}")[0][0])
    return out


def snapshot_exists(cur, full_table: str, sid: int) -> bool:
    if not table_exists(cur, full_table):
        return False
    schema, table = full_table.split(".")
    rows = trino_query(
        cur,
        f'SELECT 1 FROM {schema}."{table}$snapshots" WHERE snapshot_id = {int(sid)} LIMIT 1',
    )
    return bool(rows)


def maintain_table(
    cur,
    full_table: str,
    retention: str = "0s",
    protected_snapshots: set[int] | None = None,
) -> dict[str, Any]:
    """Run Iceberg compaction (optimize), snapshot expiration, and orphan file cleanup via Trino.

    If `protected_snapshots` contains rollback targets from active release history (`live_chain`),
    snapshot expiration is skipped so rollback targets are never erased.
    """
    if not table_exists(cur, full_table):
        return {"table": full_table, "status": "missing"}
    schema, table = full_table.split(".")
    files_before = int(trino_query(cur, f'SELECT count(*) FROM {schema}."{table}$files"')[0][0])
    snaps_before = int(trino_query(cur, f'SELECT count(*) FROM {schema}."{table}$snapshots"')[0][0])

    trino_query(cur, f"ALTER TABLE {full_table} EXECUTE optimize")

    current_sid = snapshot_of(cur, full_table)
    non_current_protected = {
        sid for sid in (protected_snapshots or set()) if sid is not None and sid != current_sid
    }
    skipped_expiry = False
    if non_current_protected:
        # Preserve snapshots referenced by live_chain() rollback targets
        skipped_expiry = True
    else:
        trino_query(cur, f"ALTER TABLE {full_table} EXECUTE expire_snapshots(retention_threshold => '{retention}')")
        trino_query(cur, f"ALTER TABLE {full_table} EXECUTE remove_orphan_files(retention_threshold => '{retention}')")

    files_after = int(trino_query(cur, f'SELECT count(*) FROM {schema}."{table}$files"')[0][0])
    snaps_after = int(trino_query(cur, f'SELECT count(*) FROM {schema}."{table}$snapshots"')[0][0])
    return {
        "table": full_table,
        "files_before": files_before,
        "files_after": files_after,
        "snapshots_before": snaps_before,
        "snapshots_after": snaps_after,
        "skipped_expiry": skipped_expiry,
        "status": "ok",
    }
