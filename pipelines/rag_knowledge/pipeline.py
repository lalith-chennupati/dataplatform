"""Pipeline 6: Unstructured RAG Document Ingestion & Hybrid Vector Indexing (service.knowledge_index)."""
from __future__ import annotations

import pathlib
from typing import Any

from rag_knowledge.indexer import (
    delete_index,
    discard_staging_index,
    evaluate_dq,
    promote_staging_index,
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
        promote_staging_index(env, staging)


def on_failure(env: str, run_meta: dict[str, Any]) -> None:
    staging = (run_meta or {}).get("staging_index")
    if staging:
        discard_staging_index(staging, env=env)
        print(f"  discarded rejected staging index {staging}; live alias unchanged")


def destroy(env: str) -> None:
    delete_index(env)
