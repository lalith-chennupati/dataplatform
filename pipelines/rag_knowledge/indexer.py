"""Unstructured RAG document ingestion: S3 -> chunk -> Ollama embeddings -> Elasticsearch hybrid index + ACLs."""
from __future__ import annotations

import hashlib
import json
import math
import os
import pathlib
from typing import Any

import requests
from elasticsearch import Elasticsearch

from aidp_pipe.clients import ES_URL, OLLAMA_URL, s3_client
from aidp_pipe.config import env_config

EMBED_MODEL = os.environ.get("AIDP_EMBED_MODEL", "nomic-embed-text")
FALLBACK_DIMS = 128


def index_name(env: str) -> str:
    return f"{env}-service-knowledge-index"


def docs_prefix() -> str:
    return "service/documents/"


def _fallback_embed(text: str, dims: int = FALLBACK_DIMS) -> list[float]:
    vec = [0.0] * dims
    for tok in text.lower().split():
        h = int(hashlib.sha256(tok.encode("utf-8")).hexdigest()[:8], 16)
        vec[h % dims] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(v / norm, 6) for v in vec]


def embed_text(text: str) -> tuple[list[float], str]:
    try:
        r = requests.post(
            f"{OLLAMA_URL}/api/embeddings",
            json={"model": EMBED_MODEL, "prompt": text},
            timeout=60,
        )
        if r.status_code == 200 and "embedding" in r.json():
            return r.json()["embedding"], f"ollama:{EMBED_MODEL}"
    except Exception:
        pass
    return _fallback_embed(text), f"fallback:hash-{FALLBACK_DIMS}"


def chunk_text(text: str, size: int = 45, overlap: int = 10) -> list[str]:
    words = text.split()
    if len(words) <= size:
        return [text]
    step = max(size - overlap, 1)
    return [" ".join(words[i : i + size]) for i in range(0, len(words), step) if words[i : i + size]]


def upload_sample_docs(env: str, docs_json: pathlib.Path) -> int:
    bucket = env_config(env)["bucket"]
    c = s3_client()
    payload = json.loads(docs_json.read_text())
    docs = payload["documents"]
    for doc in docs:
        key = f"{docs_prefix()}{doc['doc_id']}.json"
        c.put_object(Bucket=bucket, Key=key, Body=json.dumps(doc, indent=2).encode("utf-8"))
    print(f"s3://{bucket}/{docs_prefix()}: uploaded {len(docs)} documents (incl. tombstones)")
    return len(docs)


def sync_index(env: str) -> dict[str, Any]:
    bucket = env_config(env)["bucket"]
    c = s3_client()
    es = Elasticsearch(ES_URL)
    idx = index_name(env)

    active_chunks: list[tuple[str, dict[str, Any]]] = []
    deleted_ids: list[str] = []
    model_used = ""

    for page in c.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=docs_prefix()):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if not key.endswith(".json"):
                continue
            doc = json.loads(c.get_object(Bucket=bucket, Key=key)["Body"].read())
            if doc.get("deleted"):
                deleted_ids.append(doc["doc_id"])
                continue
            sha = hashlib.sha256(doc["text"].encode("utf-8")).hexdigest()[:16]
            source_uri = f"s3://{bucket}/{key}"
            for ci, ch in enumerate(chunk_text(doc["text"])):
                vec, model_used = embed_text(f"{doc['title']}. {ch}")
                active_chunks.append((
                    f"{doc['doc_id']}#{ci}",
                    {
                        "doc_id": doc["doc_id"],
                        "title": doc["title"],
                        "domain": doc["domain"],
                        "source_uri": source_uri,
                        "acl": doc["acl"],
                        "content_sha256": sha,
                        "embedding_model": model_used,
                        "text": ch,
                        "vector": vec,
                    },
                ))

    if not active_chunks:
        raise RuntimeError(f"No active documents found in s3://{bucket}/{docs_prefix()}")

    dims = len(active_chunks[0][1]["vector"])
    if es.indices.exists(index=idx):
        es.indices.delete(index=idx)
    es.indices.create(
        index=idx,
        mappings={
            "properties": {
                "doc_id": {"type": "keyword"},
                "title": {"type": "text"},
                "domain": {"type": "keyword"},
                "source_uri": {"type": "keyword"},
                "acl": {"type": "keyword"},
                "content_sha256": {"type": "keyword"},
                "embedding_model": {"type": "keyword"},
                "text": {"type": "text"},
                "vector": {
                    "type": "dense_vector",
                    "dims": dims,
                    "index": True,
                    "similarity": "cosine",
                },
            }
        },
    )

    for cid, body in active_chunks:
        es.index(index=idx, id=cid, document=body)
    es.indices.refresh(index=idx)

    # Propagate tombstones via delete_by_query (RAG-07)
    purged = 0
    for did in deleted_ids:
        res = es.delete_by_query(index=idx, query={"term": {"doc_id": did}}, refresh=True)
        purged += int(res.get("deleted", 0))

    return {
        "index": idx,
        "chunks_indexed": len(active_chunks),
        "embedding_model": model_used,
        "vector_dims": dims,
        "tombstones_processed": len(deleted_ids),
        "chunks_purged": purged,
    }


def hybrid_search(env: str, query: str, groups: list[str], k: int = 3) -> list[dict[str, Any]]:
    es = Elasticsearch(ES_URL)
    idx = index_name(env)
    qvec, _ = embed_text(query)
    acl_filter = {"terms": {"acl": groups}}
    resp = es.search(
        index=idx,
        size=k * 3,
        _source=["doc_id", "title", "acl", "source_uri", "embedding_model"],
        query={
            "bool": {
                "must": {"multi_match": {"query": query, "fields": ["title^2", "text"]}},
                "filter": acl_filter,
                "boost": 0.2,
            }
        },
        knn={
            "field": "vector",
            "query_vector": qvec,
            "k": k * 3,
            "num_candidates": 50,
            "filter": acl_filter,
        },
    )
    hits, seen = [], set()
    for h in resp["hits"]["hits"]:
        did = h["_source"]["doc_id"]
        if did not in seen:
            seen.add(did)
            hits.append(dict(h["_source"], score=round(float(h["_score"]), 4)))
    return hits[:k]


def evaluate_dq(env: str, docs_json: pathlib.Path) -> dict[str, bool]:
    es = Elasticsearch(ES_URL)
    idx = index_name(env)
    dq_cfg = env_config(env)["dq"]
    payload = json.loads(docs_json.read_text())

    total = int(es.count(index=idx)["count"])
    missing_meta = int(
        es.count(
            index=idx,
            query={
                "bool": {
                    "should": [
                        {"bool": {"must_not": {"exists": {"field": "source_uri"}}}},
                        {"bool": {"must_not": {"exists": {"field": "acl"}}}},
                        {"bool": {"must_not": {"exists": {"field": "embedding_model"}}}},
                    ],
                    "minimum_should_match": 1,
                }
            },
        )["count"]
    )

    deleted_ids = [d["doc_id"] for d in payload["documents"] if d.get("deleted")]
    deleted_found = int(
        es.count(index=idx, query={"terms": {"doc_id": deleted_ids}})["count"]
    ) if deleted_ids else 0

    # ACL leak check: support group must NEVER see finance-treasury documents
    unauth_hits = hybrid_search(env, "treasury liquidity reserve wire approval", ["support"], k=5)
    no_leak = all("finance-treasury" not in h["acl"] for h in unauth_hits)

    # Authorized treasury check: finance-treasury group MUST see FIN-001
    auth_hits = hybrid_search(env, "treasury liquidity reserve wire approval", ["finance-treasury"], k=3)
    auth_ok = any(h["doc_id"] == "FIN-001" for h in auth_hits)

    # Hybrid retrieval recall@3 on qrels
    qrels = payload["qrels"]
    recalled = 0
    for q in qrels:
        got = [h["doc_id"] for h in hybrid_search(env, q["query"], q["groups"], k=3)]
        if q["relevant_doc_id"] in got:
            recalled += 1
    recall = recalled / len(qrels) if qrels else 0.0

    return {
        "index_has_chunks": total > 0,
        "every_chunk_has_source_acl_and_model": missing_meta == 0,
        "deleted_tombstones_purged": deleted_found == 0,
        "acl_enforced_no_treasury_leak": no_leak,
        "acl_allows_authorized_treasury_hit": auth_ok,
        "hybrid_retrieval_recall_above_threshold": recall >= float(dq_cfg["min_rag_recall"]),
    }


def delete_index(env: str) -> None:
    es = Elasticsearch(ES_URL)
    idx = index_name(env)
    if es.indices.exists(index=idx):
        es.indices.delete(index=idx)
