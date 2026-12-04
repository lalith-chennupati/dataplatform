# FDL Staging Roles & AD Group Mapping (`roles/fdl-staging`)

Self-contained role definitions, per-role permission files, AIDP UI setup guide, and live Trino verification suite mapping three Active Directory groups:

| AD Group | AIDP Role | Permissions Folder | Trino Access (`iceberg.staging_fdl_*`) | ObjectScale S3 | Kubernetes (`fdl-staging`) |
|---|---|---|---|---|---|
| `dbx-fdl-admin-staging` | `fdl-admin-staging` | [`permissions/fdl-admin-staging/`](permissions/fdl-admin-staging/) | Owner on `raw`, `curated` (unmasked), `consumption` + `system` catalog (`view`/`kill`) | Bucket policy + full object control on `aidp-staging/fdl/*` | Namespace `admin` |
| `dbx-fdl-engineer-staging` | `fdl-engineer-staging` | [`permissions/fdl-engineer-staging/`](permissions/fdl-engineer-staging/) | RW on `raw`, `curated` (**PII masked** on `accounts.email` & `ssn_last4`), `consumption`; no `system` | RW objects on `aidp-staging/fdl/*` (no bucket policy changes) | `edit` workloads/logs (no Secrets) |
| `dbx-fdl-viewer-staging` | `fdl-viewer-staging` | [`permissions/fdl-viewer-staging/`](permissions/fdl-viewer-staging/) | **`SELECT` only** on `consumption`; denied `raw`, `curated`, writes, and `system` | Explicit `Deny` (query via Trino only) | `view` pods/jobs/logs (no Secrets) |

## Files

- [`aidp-ui-setup-guide.md`](aidp-ui-setup-guide.md) — Step-by-step procedures to create and map these roles in the AIDP UI (Keycloak, Data Analytics Engine / Starburst, ObjectScale, Kubernetes, Grafana).
- `permissions/<role>/` — Separate folder per role containing `role.yaml`, `trino-grants.json`, `objectscale-policy.json`, and `k8s-rbac.yaml`.
- `sample-dataset/` — `seed_dataset.sql` (`transactions_raw`, `accounts` with PII, `daily_summary`), `group.txt`, compiled `trino-rules.json`, and `docker-compose.fdl-roles.yml`.
- `scripts/build_policy.py` — Validates per-role configs and compiles `sample-dataset/trino-rules.json`.
- `scripts/test_roles.py` — Seeds the sample dataset and runs 14 live allow/deny/masking checks against `labs/env` Trino.

## Run Locally on `labs/env`

```bash
# 1. Compile and validate Trino policy from permissions/*
python3 roles/fdl-staging/scripts/build_policy.py

# 2. Start lab Trino with the fdl-staging AD groups and policy mounted
cd labs/env
docker compose -f docker-compose.yml -f ../../roles/fdl-staging/sample-dataset/docker-compose.fdl-roles.yml --profile core up -d --force-recreate trino
until docker compose ps trino | grep -q healthy; do sleep 3; done

# 3. Seed sample dataset and verify all 3 AD groups
~/.venvs/aif/bin/python ../../roles/fdl-staging/scripts/test_roles.py --setup

# 4. Restore default open lab Trino when finished
docker compose --profile core up -d --force-recreate trino
```
