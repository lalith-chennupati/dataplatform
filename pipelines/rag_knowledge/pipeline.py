"""Pipeline 6: Unstructured RAG Document Ingestion & Hybrid Vector Indexing (service.knowledge_index)."""
from __future__ import annotations

import pathlib
from typing import Any

from rag_knowledge.indexer import delete_index, evaluate_dq, sync_index, upload_sample_docs

HERE = pathlib.Path(__file__).resolve().parent
DOCS_JSON = HERE / "sample_docs" / "docs.json"


def seed(env: str, inject_bad: int = 0) -> None:
    upload_sample_docs(env, DOCS_JSON)


def run(env: str) -> dict[str, Any]:
    return sync_index(env)


def dq(env: str, run_meta: dict[str, Any]) -> dict[str, bool]:
    return evaluate_dq(env, DOCS_JSON)


def destroy(env: str) -> None:
    delete_index(env)
