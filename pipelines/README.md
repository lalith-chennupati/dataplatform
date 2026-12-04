# AIDP Comprehensive Data Pipelines

End-to-end reference data pipelines for the **Dell AI Data Platform (AIDP)** and **Dell AI Factory**, aligned to the 5 enterprise domains and data products defined in [architecture/data-products.yaml](../architecture/data-products.yaml) and runnable against the SIM lab stack in [labs/env](../labs/env).

## Pipeline Suite

| # | Pipeline | Pattern | Data Products | AIDP Engines | Standards |
|---|---|---|---|---|---|
| 1 | `sales_medallion` | Incremental CDC `MERGE`, quarantine, additive schema evolution (`V002`), reconciliation | `sales.orders`, `sales.daily_revenue`, `sales.customer_ltv` | Spark, Iceberg, Trino | LAK-05, DAT-08, DAT-11, ING-07 |
| 2 | `customer_360` | Federated ingest from Postgres CRM, SCD Type 2 versioning, PII masking/hashing, cross-domain join | `customer.customer_master`, `customer.customer_360`, `finance.revenue_by_region_month` | Trino, Spark, Iceberg | DAT-01, DAT-07, LAK-04, LAK-09, ING-08 |
| 3 | `supply_streaming` | PySpark Structured Streaming (`availableNow` micro-batch), watermarking, late/future event quarantine, inventory batch | `supply.shipments`, `supply.inventory` | Spark Streaming, ObjectScale (S3), Iceberg, Trino | ING-01, ING-04, DAT-08 |
| 4 | `finance_ledger` | Double-entry balance validation (debits = credits), closed-period immutability, cross-domain margin join | `finance.gl_journal`, `finance.margin_by_product` | Spark, Iceberg, Trino | STO-09, DAT-08, DAT-09, DAT-11 |
| 5 | `churn_ml` | Point-in-time feature table, Iceberg snapshot-pinned training (`FOR VERSION AS OF`), MLflow champion/challenger gate + fairness check, batch scoring | `customer.churn_features`, `customer.churn_model` | Spark, Iceberg, Trino, MLflow | LAK-10, DAT-07, MLO-03, MLO-04, MLO-07, GOV-09 |
| 6 | `rag_knowledge` | Unstructured S3 document drop, chunking, embeddings (Ollama `nomic-embed-text` / fallback), hybrid BM25+kNN vector index, per-doc ACLs & tombstone deletion sync | `service.knowledge_index`, `finance.treasury_policy_assistant` | ObjectScale (S3), Ollama/NIM, Elasticsearch | ING-05, RAG-03, RAG-04, RAG-07, GOV-03 |

## Dependency DAG

```mermaid
flowchart LR
    sales_medallion["1. sales_medallion<br/>(CDC Medallion)"] --> customer_360["2. customer_360<br/>(Federation + SCD2 + PII)"]
    sales_medallion --> churn_ml["5. churn_ml<br/>(Features + MLflow + Scoring)"]
    customer_360 --> churn_ml
    supply_streaming["3. supply_streaming<br/>(Structured Streaming)"] --> finance_ledger["4. finance_ledger<br/>(Ledger + Immutability)"]
    rag_knowledge["6. rag_knowledge<br/>(S3 + Embeddings + Hybrid Vector)"]
```

## Shared Framework (`aidp_pipe/`)

- **Declarative DAG & Config**: `manifest.yaml` defines pipeline dependencies, schemas, output tables, and products; `environments.yaml` isolates `dev`, `qa`, and `prod` buckets (`aidp-<env>`), service accounts (`svc-<env>`), and DQ thresholds.
- **Versioned Iceberg Migrations**: `V###__*.sql` checksummed in `<env>_<domain>_meta.schema_migrations`; modifying an applied migration is refused.
- **Automated DQ Gates & Snapshot Rollback**: every run captures pre-run Iceberg snapshots (`$history`), executes transforms, evaluates SQL + Python DQ gates, and automatically rolls back Iceberg tables if any gate fails.
- **Promotion & Four-Eyes Governance**: `qa` requires the same Git SHA to have passed in `dev`; `prod` requires `qa` pass plus `--approved-by` different from the commit author.
- **Lineage & Observability**: immutable JSON release records (with OpenLineage-compatible `RunEvent` payloads) are written to `s3://aidp-releases/pipelines/<pipeline>/<env>/`; `--metrics-out` writes Prometheus textfile metrics.
- **Iceberg Maintenance**: `maintain` runs `optimize` (compaction), `expire_snapshots`, and `remove_orphan_files` across all output tables.

## Quick Start (SIM Lab Stack)

1. Start the SIM stack (core + Spark + AI profiles):
   ```bash
   cd labs/env
   make up PROFILES="core spark ai"
   docker exec aifactory-lab-ollama-1 ollama pull nomic-embed-text
   ```

2. Install runner dependencies:
   ```bash
   python3 -m venv ~/.venvs/aif
   ~/.venvs/aif/bin/pip install -r pipelines/requirements.txt
   ```

3. Seed and run all 6 pipelines in topological order in `dev`:
   ```bash
   ~/.venvs/aif/bin/python3 pipelines/runner.py list
   ~/.venvs/aif/bin/python3 pipelines/runner.py run-all --env dev --seed
   ```

4. Common operations:
   ```bash
   # Run DQ gates only
   ~/.venvs/aif/bin/python3 pipelines/runner.py dq all --env dev

   # Run Iceberg compaction + snapshot expiration + orphan cleanup
   ~/.venvs/aif/bin/python3 pipelines/runner.py maintain all --env dev --retention 0s

   # View release history across dev / qa / prod
   ~/.venvs/aif/bin/python3 pipelines/runner.py status all

   # Roll back a pipeline to the previous passed release
   ~/.venvs/aif/bin/python3 pipelines/runner.py rollback sales_medallion --env dev

   # Test failure + automatic rollback by injecting bad rows
   ~/.venvs/aif/bin/python3 pipelines/runner.py seed sales_medallion --env dev --inject-bad 100
   ~/.venvs/aif/bin/python3 pipelines/runner.py run sales_medallion --env dev
   ```

## CI/CD & Tests

- Unit tests (no Docker stack required): `pytest pipelines/tests -v`
- Reference GitHub Actions workflow: [ci/github-actions.yml](ci/github-actions.yml)
