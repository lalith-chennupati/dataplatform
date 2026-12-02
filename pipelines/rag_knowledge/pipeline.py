"""Pipeline 6: Unstructured RAG Document Ingestion & Hybrid Vector Indexing (service.knowledge_index)."""
from __future__ import annotations

import pathlib
from typing import Any

from rag_knowledge.indexer import (
    cleanup_previous_indices,
    current_alias_indices,
    delete_index,
    evaluate_dq,
    promote_staging_index,
    rollback_staging_index,
    sync_index,
    upload_sample_docs,
)

HERE = pathlib.Path(__file__).resolve().parent
DOCS_JSON = HERE / "sample_docs" / "docs.json"


def seed(env: str, inject_bad: int = 0) -> None:
    upload_sample_docs(env, DOCS_JSON)


def run(env: str) -> dict[str, Any]:
    return sync_index(env)


def dq(env: str, run_meta: dict[str, Any]) -> dict[str, bool]:
    # Evaluate DQ against the staging index when invoked during `run`, or the live alias for standalone `dq`
    staging = (run_meta or {}).get("staging_index")
    return evaluate_dq(env, DOCS_JSON, index_override=staging)


def on_success(env: str, run_meta: dict[str, Any]) -> None:
    staging = (run_meta or {}).get("staging_index")
    if staging:
        # Record previous backing indices BEFORE update_aliases so a timeout after remote swap can still restore them
        prev = [idx for idx in current_alias_indices(env) if idx != staging]
        run_meta["previous_indices"] = prev
        promote_staging_index(env, staging, old_indices=prev)


def on_finalize(env: str, run_meta: dict[str, Any]) -> None:
    old = (run_meta or {}).get("previous_indices") or []
    if old:
        cleanup_previous_indices(old, env=env)


def on_failure(env: str, run_meta: dict[str, Any]) -> None:
    staging = (run_meta or {}).get("staging_index")
    previous = (run_meta or {}).get("previous_indices") or []
    if staging or previous:
        rollback_staging_index(env, staging, previous_indices=previous)
        print(f"  discarded rejected staging index {staging}; live alias restored")


def destroy(env: str) -> None:
    delete_index(env)
