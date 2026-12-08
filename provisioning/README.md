# Provision a business domain on Dell AIDP 1.7

Use one YAML spec per initiative to provision a business domain and its data products, catalogs and Iceberg schemas, workload object stores and resource pools, roles and grants, and Spark job definitions. [IA](domains/ia.yaml) and [BA](domains/ba.yaml) are examples, not production tenant definitions.

> **Validation status:** Offline planning and idempotent creation are tested against in-memory state. The live adapter contract and [example paths](routes.example.yaml) have **not** been verified against Dell AIDP 1.7. Do not point the example routes at a live system. Confirm the API and payload mappings with your Dell administrator before any remote plan or apply.

## Prerequisites

- Python 3.10+ and `python -m pip install -r provisioning/requirements.txt`. Run commands from the repository root.
- For remote operations, a verified HTTPS adapter, route file and environment-specific bearer token. Keep tokens out of specs and version control. Use a read-only identity for remote plans and a separately authorized provisioning identity for apply.

## Steps

### 1. Define the domain

Copy an example to `provisioning/domains/<domain>.yaml` and set its domain key to match the filename without `.yaml`. Set the owner, steward and team; declare products and their catalogs and layers; then declare object stores, pools, roles, grants and Spark job definitions. Include quotas for **every** pool in both `stage` and `prod`. Each job references a declared store, pool and role. Its execution role must have read access to the store and use of its pool. Deploy the application artifact to the job's `application_key` in each environment before running the job; the provisioner does not upload or run applications.

Product keys use `<domain>.<product>`, schemas use `<env>_<domain>_<layer>`, and role groups use `aidp-<env>-<domain>-<role>`, following [architecture conventions](../architecture/data-products.yaml) and the [roles model](../architecture/roles.yaml). Catalogs are named `<env>_<domain>_<product>_<catalog>` and attached to their products. Workload buckets use `aidp-<env>-<domain>-<store>` to isolate each domain's workload. This workflow uses Stage and Prod independently of the sample pipeline's Dev/QA/Prod topology. It creates named roles and scoped grants, not user accounts, group membership or IdP federation.

### 2. Validate and plan without writing

```bash
python -m provisioning validate --spec provisioning/domains/ia.yaml --env stage
python -m provisioning --spec provisioning/domains/ia.yaml --env stage
```

The default command is an offline plan and lists every resource as a proposed create. It does not contact AIDP. Use `plan --remote --routes <verified-file>` for a live comparison after setting `AIDP_URL` and `AIDP_TOKEN` for the selected environment. That plan prints `create`, `unchanged` or `conflict`, and names mismatched fields without printing their remote values.

The REST adapter assumes GET by stable ID returns a flat JSON object containing the desired fields (or 404 when absent), and POST accepts the desired JSON and returns synchronous success (200, 201 or 204), or 409 for an already-created resource. Endpoints are mapped by kind; paths may use `{id}` and `{environment}`. The adapter must expose product-to-domain assignment, catalog/schema relationships, grant targets and Spark job references in that shape. If your Dell API has different authentication, payloads or separate assignment calls, connect an adapter that provides this contract, or implement the client's `get` and `create` methods; changing paths alone will not translate payloads.

### 3. Apply in Stage, then promote the same spec to Prod

```bash
python -m provisioning apply --spec provisioning/domains/ia.yaml --env stage --remote --routes /path/to/verified-stage-routes.yaml
```

Apply reads the plan before writing, refuses existing-resource conflicts, then creates missing resources in this order: domain → products → catalogs and schemas → object stores → pools → roles and grants → Spark jobs. It neither updates nor deletes resources. If a write fails, earlier creates remain; fix the error and rerun to resume. After Stage verification and approval, use the same committed spec with `--env prod`, the Prod route file and Prod credentials.

For CI/CD, copy [the reference workflow](ci/github-actions.yml) into `.github/workflows/`. Configure GitHub environments named `stage` and `prod`, restrict deployment to the protected default branch, and **set required reviewers and prevent self-review on `prod`** before enabling the workflow. The YAML alone does not enforce reviewer approval. In each environment set `AIDP_URL` and `AIDP_ROUTES_FILE` variables and the `AIDP_TOKEN` secret. Make the verified route file available on the corresponding `aidp-stage` or `aidp-prod` runner. The manual dispatch validates the specs and applies to Stage first; Prod uses the same commit and waits for its environment approval.

## Verify

- Run a remote plan after apply. All resources should be `unchanged`.
- In Stage, confirm the domain owns its products and catalogs, bucket and pool quotas match the spec, and the reader cannot write. Confirm the runner can use its assigned pool and read its job artifact, without access to the other domain's resources.
- Run the Spark job in Stage after deploying its artifact. Verify successful execution before approving Prod.
- Local checks: `python -m pip install pytest` and `python -m pytest provisioning/tests -q`.

## Cleanup

There is no automated delete action. Use your deployment's reviewed decommissioning process; check dependencies and preserve any required data before removing resources.
