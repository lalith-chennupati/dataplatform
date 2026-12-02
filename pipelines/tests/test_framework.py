"""Unit tests for the AIDP data pipelines framework, DAG manifest, SQL templates, and rollback ancestry."""
from __future__ import annotations

import pathlib
import re
import sys

import yaml

PIPELINES_DIR = pathlib.Path(__file__).resolve().parent.parent
REPO_ROOT = PIPELINES_DIR.parent
if str(PIPELINES_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINES_DIR))

from aidp_pipe.config import ENV_CFG, MANIFEST, render_template, split_sql_statements, topo_order
from aidp_pipe.lineage import build_openlineage_event, export_prometheus_metrics, live_chain
from rag_knowledge.indexer import _fallback_embed, chunk_text


def test_topo_order_respects_dependencies():
    order = topo_order()
    assert set(order) == set(MANIFEST["pipelines"].keys())
    pos = {name: i for i, name in enumerate(order)}
    for name, cfg in MANIFEST["pipelines"].items():
        for dep in cfg.get("depends_on", []):
            assert pos[dep] < pos[name], f"{dep} must precede {name}"


def test_topo_order_subset_pulls_dependencies():
    sub = topo_order(["churn_ml"])
    assert sub == ["sales_medallion", "customer_360", "churn_ml"]
    sub_fin = topo_order(["finance_ledger"])
    assert sub_fin == ["supply_streaming", "finance_ledger"]


def test_environments_promotion_chain():
    assert ENV_CFG["order"] == ["dev", "qa", "prod"]
    envs = ENV_CFG["environments"]
    assert envs["qa"]["requires_passed_in"] == "dev"
    assert envs["prod"]["requires_passed_in"] == "qa"
    assert envs["prod"]["requires_approval"] is True
    assert not envs["prod"].get("allow_dirty", False)


def test_all_sql_templates_render_cleanly():
    sql_files = list(PIPELINES_DIR.glob("*/migrations/*.sql"))
    sql_files += list(PIPELINES_DIR.glob("*/transforms/*.sql"))
    sql_files += list(PIPELINES_DIR.glob("*/dq.sql"))
    assert len(sql_files) >= 12
    for env in ENV_CFG["order"]:
        for path in sql_files:
            rendered = render_template(path.read_text(), env)
            unresolved = re.findall(r"\$\{[^}]+\}", rendered)
            assert not unresolved, f"Unresolved template vars {unresolved} in {path}"
            stmts = split_sql_statements(rendered)
            assert len(stmts) >= 1, f"No SQL statements parsed from {path}"


def test_manifest_products_exist_in_data_products_catalog():
    catalog = yaml.safe_load((REPO_ROOT / "architecture" / "data-products.yaml").read_text())
    known_ids = {p["id"] for p in catalog["products"]}
    for name, cfg in MANIFEST["pipelines"].items():
        for prod in cfg.get("products", []):
            assert prod in known_ids, f"Pipeline {name} references unknown data product {prod}"


def test_live_chain_rollback_ancestry():
    history = [
        {"git_sha": "aaa", "status": "passed", "finished_at": "2026-12-01T00:00:01Z"},
        {"git_sha": "bbb", "status": "failed", "finished_at": "2026-12-01T00:00:02Z"},
        {"git_sha": "ccc", "status": "passed", "finished_at": "2026-12-01T00:00:03Z"},
        {"git_sha": "ddd", "status": "passed", "finished_at": "2026-12-01T00:00:04Z"},
        {
            "git_sha": "ccc",
            "status": "rolled-back",
            "finished_at": "2026-12-01T00:00:05Z",
            "release_finished_at": "2026-12-01T00:00:03Z",
        },
    ]
    chain = live_chain(history)
    assert [r["git_sha"] for r in chain] == ["aaa", "ccc"]


def test_openlineage_and_prometheus_export(tmp_path):
    rec = {
        "pipeline": "sales_medallion",
        "env": "dev",
        "git_sha": "1234567890abcdef",
        "status": "passed",
        "service_account": "svc-dev",
        "started_at": "2026-12-02T10:00:00Z",
        "finished_at": "2026-12-02T10:00:12Z",
        "duration_seconds": 12.3,
        "dq": {"check_a": True, "check_b": True},
        "snapshots_after": {"dev_sales_curated.orders": 999},
    }
    evt = build_openlineage_event(rec)
    assert evt["eventType"] == "COMPLETE"
    assert evt["outputs"][0]["snapshotId"] == 999

    out = tmp_path / "metrics.prom"
    export_prometheus_metrics([rec], out)
    text = out.read_text()
    assert 'aidp_pipeline_last_status{pipeline="sales_medallion",env="dev"} 1' in text
    assert 'aidp_pipeline_dq_checks_passed{pipeline="sales_medallion",env="dev"} 2' in text


def test_rag_chunking_and_fallback_embed():
    text = " ".join(f"word{i}" for i in range(100))
    chunks = chunk_text(text, size=40, overlap=10)
    assert len(chunks) >= 3
    vec = _fallback_embed("treasury liquidity reserve")
    assert len(vec) == 128
    norm = sum(v * v for v in vec) ** 0.5
    assert abs(norm - 1.0) < 1e-4


def test_prod_refuses_skip_promotion_gate(monkeypatch):
    import pytest
    from aidp_pipe import cli

    monkeypatch.setattr(cli, "current_sha", lambda allow_dirty=False: "deadbeef12345678")
    with pytest.raises(SystemExit, match="not permitted for prod"):
        cli.run_single("sales_medallion", "prod", skip_promotion_gate=True)


def test_prod_refuses_unauthenticated_elasticsearch(monkeypatch):
    import pytest
    from aidp_pipe.clients import es_client

    monkeypatch.delenv("ES_API_KEY", raising=False)
    monkeypatch.delenv("ES_USER", raising=False)
    monkeypatch.delenv("ES_PASSWORD", raising=False)
    monkeypatch.delenv("AIDP_ALLOW_UNAUTH_ES", raising=False)

    with pytest.raises(RuntimeError, match="Elasticsearch authentication"):
        es_client("prod")


def test_hybrid_search_rejects_empty_groups():
    import pytest
    from rag_knowledge.indexer import hybrid_search

    with pytest.raises(ValueError, match="non-empty"):
        hybrid_search("dev", "treasury", [])


def test_maintain_table_preserves_protected_rollback_snapshots(monkeypatch):
    from aidp_pipe import iceberg

    executed: list[str] = []

    def fake_table_exists(_cur, _tbl):
        return True

    def fake_trino_query(_cur, sql):
        executed.append(sql)
        if "$files" in sql or "$snapshots" in sql:
            return [(3,)]
        return []

    monkeypatch.setattr(iceberg, "table_exists", fake_table_exists)
    monkeypatch.setattr(iceberg, "trino_query", fake_trino_query)
    monkeypatch.setattr(iceberg, "snapshot_of", lambda _cur, _tbl: 200)

    res = iceberg.maintain_table(None, "dev_sales_curated.orders", retention="0s", protected_snapshots={100, 200})
    assert res["skipped_expiry"] is True
    assert any("EXECUTE optimize" in s for s in executed)
    assert not any("expire_snapshots" in s for s in executed)
