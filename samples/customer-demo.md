# AIDP demo: two customers, two models

Use one synthetic support-window fact per customer. The local SLM and external model use the same customer lookup, so either demo can run with either customer. Neither app can choose a customer's index or supply a group on the command line.

| Customer | AD group | ObjectScale bucket / ES index | Iceberg schema (catalog `iceberg`) | SIM caller |
|---|---|---|---|---|
| customer-a | `aidp-demo-customer-a` | `aidp-demo-customer-a` | `aidp_demo_customer_a` | `demo-alice` |
| customer-b | `aidp-demo-customer-b` | `aidp-demo-customer-b` | `aidp_demo_customer_b` | `demo-bob` |

## Plan and provision

From the repo root, review [the customer manifest](access/customers.json) and generate the plan. This does not connect to anything or write any files unless you redirect the output.

```bash
python3 samples/provision_customers.py --dry-run > customer-plan.json
python3 -m venv ~/.venvs/aif
~/.venvs/aif/bin/pip install -r pipelines/requirements.txt
```

On AIDP, use a dedicated demo environment with a configured `iceberg` catalog. Confirm neither demo resource name is in use and that the Iceberg catalog's S3 identity can write to both buckets. Supply `S3_ENDPOINT`, `TRINO_URL` (origin), and `ES_URL` as HTTPS URLs, plus `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` for ObjectScale, `AIDP_ADMIN_USER` and `AIDP_TRINO_ADMIN_TOKEN` for Trino JWT auth, and `AIDP_ES_ADMIN_API_KEY` for Elasticsearch. Load secrets from your approved secret store; don't put them in the plan or commit them. Set `S3_REGION` if needed (default `us-east-1`).

```bash
~/.venvs/aif/bin/python samples/provision_customers.py --apply-data
```

This creates missing buckets, schemas, tables and indexes, and writes the same S3 key and Elasticsearch document ID on every run. It does not delete resources, reconcile existing table data or push identity changes. Reruns expect the same synthetic manifest; use fresh demo names if you need different seed data.

## Bind the groups on AIDP

Use the [AIDP role setup guide](../roles/fdl-staging/aidp-ui-setup-guide.md) for UI navigation; apply the values from each entry of `customer-plan.json` instead of the FDL values:

1. In AD, create or choose the two groups. Sync them into Keycloak via the read-only AD group mapper. In the demo client scope, emit the plain group names in the `groups` claim (full paths off), including in access tokens and token introspection. Use a confidential demo client with token introspection enabled and ensure the user access token's audience contains its client ID as well as the audience accepted by Elasticsearch.
2. In the Data Analytics Engine, create the role named in `role`, bind `ad_group`, and grant only the `trino_grants` table privilege. In ObjectScale, attach `objectscale_policy` only to the matching group. It allows reading the `documents/` prefix, not the underlying Iceberg files.
3. Configure Elasticsearch JWT authentication for the same issuer. For each customer, apply `search_role` via `PUT /_security/role/<role>` and `search_role_mapping` via `PUT /_security/role_mapping/<role>` as a search admin; use your JWT realm's name in the mapping instead of `aidp-jwt` if different. The realm must map the token's `groups` claim to Elasticsearch groups. This requires support for JWT realms and document-level security; the client also filters on the exact index and group ACL. If your realm requires its own shared secret, supply `AIDP_ES_JWT_SHARED_SECRET` to the app.
4. If using AIDP's Kubernetes environment, apply the generated namespace and read-only RoleBinding (the two objects under `kubernetes` for each customer) with `kubectl apply` as a cluster admin. Adjust the subject name if the OIDC authenticator prefixes the group.

Use test identities with no broad engine grants; these allow rules do not override existing broader roles. Verify each identity can read its own S3 document, Iceberg table and search document, and cannot read the other customer's resources, before running the apps.

## Run the two apps

On AIDP, set `AIDP_OIDC_ISSUER` to the HTTPS realm URL and configure `AIDP_OIDC_CLIENT_ID` and `AIDP_OIDC_CLIENT_SECRET` for introspection. Load each demo user's short-lived **access token** into `AIDP_USER_ACCESS_TOKEN` for that run, separately from the model credentials. Both apps reject callers with zero or multiple configured customer groups.

```bash
# Run with the customer-a user's access token.
# Ollama defaults to http://localhost:11434/v1 and qwen2.5:3b.
~/.venvs/aif/bin/python samples/02_local_slm.py --customer-demo

# Switch AIDP_USER_ACCESS_TOKEN to the customer-b user's access token.
# Set ONLINE_LLM_API_KEY from the secret store; optionally set ONLINE_LLM_URL
# (HTTPS, including the /v1 base path if applicable) and ONLINE_LLM_MODEL.
~/.venvs/aif/bin/python samples/03_online_llm.py --customer-demo
```

The displayed context should contain only the applicable fact: weekday 09:00–17:00 UTC for customer-a and daily 12:00–20:00 UTC for customer-b. To swap model/customer pairings, change the caller token. The external model receives the synthetic fact and the question (with pattern-based redaction); use only demo questions, not sensitive data. The access token is only sent to Keycloak and Elasticsearch, never to either model.

### Local SIM rehearsal (no AD or AIDP credentials)

```bash
make -C labs/env up PROFILES="core ai"
docker compose --project-directory labs/env exec ollama ollama pull qwen2.5:3b
# Wait until S3, Trino and Elasticsearch are ready.
~/.venvs/aif/bin/python samples/provision_customers.py --apply-data --sim
~/.venvs/aif/bin/python samples/02_local_slm.py --customer-demo --sim --user demo-alice
~/.venvs/aif/bin/python samples/03_online_llm.py --customer-demo --sim --user demo-bob
```

SIM provisioning reads `S3_ACCESS_KEY` and `S3_SECRET_KEY` from the process environment first, then `labs/env/.env`, then the lab defaults. Set the external API key before running the last line. For a rehearsal without external traffic, use the same Ollama endpoint as an OpenAI-compatible stand-in by setting `ONLINE_LLM_URL=http://localhost:11434/v1`, `ONLINE_LLM_MODEL=qwen2.5:3b`, and a dummy `ONLINE_LLM_API_KEY` for that invocation. SIM uses local user-to-group fixtures and unsecured engine endpoints. It tests the app routing, **not** AD sign-in or engine-level RBAC; never use `--sim` on a shared AIDP endpoint.

```bash
~/.venvs/aif/bin/python -m pytest samples/tests -q
```
