# AIDP samples: first job, local SLM, online LLM, user onboarding

Starter workloads for a new AIDP user. They run on the SIM lab stack in [labs/env](../labs/env), which stands in for the Dell AI Data Platform. To run them on a real platform, point the same scripts at your AIDP endpoints with environment variables.

| # | Script | What it does | AIDP engines (SIM stand-in) |
|---|---|---|---|
| 1 | [`01_sample_job.py`](01_sample_job.py) | Loads **local** data ([`data/orders_local.csv`](data/orders_local.csv)) into `iceberg.sandbox_<user>.local_orders`, joins it with **federated** data (`postgresql.crm.customers`, queried in place) and writes `iceberg.sandbox_<user>.revenue_by_region` | Data Analytics Engine (Trino), Iceberg on ObjectScale (SeaweedFS), Postgres source |
| 2 | [`02_local_slm.py`](02_local_slm.py) | Asks a **local small language model**, `--no-with-aidp` (model knowledge only) or `--with-aidp` (grounded in governed AIDP data) | NIM (Ollama `qwen2.5:3b`) |
| 3 | [`03_online_llm.py`](03_online_llm.py) | Asks an **online LLM** (OpenAI, Azure OpenAI, Gemini or any OpenAI-compatible API), `--no-with-aidp` or `--with-aidp`; AIDP context is redacted before it leaves the platform | Hosted LLM provider |
| 4 | `--with-aidp` / `--no-with-aidp` on 2 and 3 | AIDP context is read **as the calling user**, so Trino role rules and column masks apply (CRM `email` arrives as `***@example.com`) | Trino access control |
| 5 | [`onboard_user.py`](onboard_user.py) | Onboards a user (group, rules, sandbox schema, LLM entitlements) and runs items 1-3 as that user, with guard-rail checks | Keycloak/AD groups (SIM: `group.txt`), Trino rules |

Shared code: [`aidp.py`](aidp.py) (Trino as user, AIDP context, OpenAI-compatible chat client, redaction, audit log) and [`llm_cli.py`](llm_cli.py) (CLI for items 2 and 3).

For a two-customer demo using AD groups, see [Customer provisioning and model demos](customer-demo.md). It uses the same two model scripts with `--customer-demo`.

## 1. Start the platform (once, as platform admin)

```bash
cd labs/env
make up PROFILES="core ai"
docker compose exec ollama ollama pull qwen2.5:3b
# Trino enforces the sample roles from samples/access (reloaded every 10s, so onboarding needs no restart)
docker compose -f docker-compose.yml -f ../../samples/access/docker-compose.samples.yml --profile core up -d --force-recreate trino
until docker compose --profile core ps trino | grep -q healthy; do sleep 3; done
cd ../..
python3 -m venv ~/.venvs/aif && ~/.venvs/aif/bin/pip install -r pipelines/requirements.txt
```

Restore the default open lab Trino when finished: `docker compose --profile core up -d --force-recreate trino` (from `labs/env`).

## 2. Onboard a new user (item 5)

```bash
~/.venvs/aif/bin/python samples/onboard_user.py add --user alice --display-name "Alice Analyst" --verify
```

`add` does four things:

1. Records the user in [`access/users.yaml`](access/users.yaml): group `aidp-sample-user`, optional extra groups (`--groups dbx-fdl-viewer-staging`), and LLM entitlements (`--no-local-slm`, `--no-online-llm`).
2. Regenerates [`access/trino/rules.json`](access/trino/rules.json) and [`access/trino/group.txt`](access/trino/group.txt) using [`access/build_access.py`](access/build_access.py).
3. Creates `iceberg.sandbox_alice` on `s3://warehouse/sandbox_alice`, running as the platform admin.
4. Waits until Trino enforces the new rules for the user.

`--verify` (or `onboard_user.py verify --user alice` later) runs items 1-3 as the user, then these checks:

| Check | Expected |
|---|---|
| 1 sample job | `revenue_by_region` written to the user's sandbox |
| 2 local SLM, without / with AIDP | both answer; the grounded answer cites the region revenue |
| 3 online LLM, without / with AIDP | both answer; `SKIP` if the user is not entitled or `ONLINE_LLM_API_KEY` is unset |
| CRM email masked | `***@example.com` |
| Federated source read-only | `INSERT INTO postgresql.crm.customers` -> Access Denied |
| Other users' sandboxes | Access Denied |
| Own sandbox | readable/writable |

Other commands: `onboard_user.py list` and `onboard_user.py remove --user alice --drop-data`. Offboarding revokes access within 10 seconds.

What the role `aidp-sample-user` allows:

| Resource | Access |
|---|---|
| `iceberg.sandbox_<user>` | owner: create, replace, insert and drop tables |
| other `iceberg` schemas, including other users' sandboxes | none |
| `postgresql.crm.customers` (federated) | `SELECT`, `email` masked |
| `llm.ai.*` (Trino AI functions, local SLM) | `EXECUTE` |
| `tpch` | read-only |
| local SLM / online LLM | per-user `llm.local` / `llm.online` flags in `users.yaml` |

## 3. Run the samples as the new user (items 1-4)

```bash
export U=alice PY=~/.venvs/aif/bin/python

# 1. Sample job: local CSV + federated CRM -> Iceberg
$PY samples/01_sample_job.py --user $U

# 2. Local SLM, without and with AIDP data
$PY samples/02_local_slm.py --user $U --no-with-aidp
$PY samples/02_local_slm.py --user $U --with-aidp

# 3. Online LLM, without and with AIDP data
export ONLINE_LLM_API_KEY=...        # from the team's secret store; never commit it
$PY samples/03_online_llm.py --user $U --no-with-aidp
$PY samples/03_online_llm.py --user $U --with-aidp "Which segment drives LATAM revenue?"
```

Without AIDP data, the model gives a generic answer ("analyse recent sales data, market trends..."). With `--with-aidp`, it answers from the user's own job output, for example "focus on LATAM: 53 orders, 132,605.93 revenue". The script prints the exact context it sent.

Each LLM call appends one line to `~/.aidp/llm-audit.jsonl` (set `AIDP_AUDIT_LOG` to change the path). The line records user, target, model, endpoint, `with_aidp`, prompt size, redaction count and latency. The prompt text is not logged.

### Trino endpoint

The scripts call `TRINO_URL` (default `http://localhost:8080`) as `--user`. The SIM lab Trino has no authentication, so anyone who can reach the port can claim any user, including `admin`; keep it on a private network. For an authenticated AIDP Trino, set `TRINO_URL` to its HTTPS endpoint and `TRINO_PASSWORD` to the user's password (sent as HTTP basic auth, HTTPS only). When users have different passwords, set `TRINO_PASSWORD_<USER>` per user, e.g. `TRINO_PASSWORD_ADMIN` for the onboarding admin and `TRINO_PASSWORD_BOB` for `bob`.

### Online LLM providers

| Provider | `ONLINE_LLM_URL` | `ONLINE_LLM_PROVIDER` | `ONLINE_LLM_MODEL` |
|---|---|---|---|
| OpenAI (default) | `https://api.openai.com/v1` | `openai` | `gpt-4o-mini` |
| Azure OpenAI | `https://<resource>.openai.azure.com/openai/deployments/<deployment>` | `azure` (`AZURE_OPENAI_API_VERSION`, default `2024-10-21`) | deployment's model |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai` | `openai` | e.g. `gemini-2.0-flash` |
| SIM stand-in (no key needed) | `http://localhost:11434/v1` | `openai` | `qwen2.5:3b` (set `ONLINE_LLM_API_KEY` to any value) |

### Local SLM

`LOCAL_SLM_URL` defaults to `http://localhost:11434/v1` (Ollama). `LOCAL_SLM_MODEL` defaults to `qwen2.5:3b`. On AIDP, set `LOCAL_SLM_URL` to the NIM endpoint, for example `http://<nim-host>:8000/v1` with `LOCAL_SLM_MODEL=meta/llama-3.1-8b-instruct`. Set `LOCAL_SLM_API_KEY` if the endpoint is secured.

`qwen2.5:1.5b` is faster but often misreads the numbers in the context (in testing it picked EMEA instead of LATAM). Use at least the 3B model for grounded answers.

## Data handling: local vs online

| | Local SLM (`02`) | Online LLM (`03`) |
|---|---|---|
| Where data goes | stays on-prem (NIM / Ollama) | leaves the platform to the provider |
| AIDP context | Trino result as the user sees it (role rules + column masks) | the same, **plus** client-side redaction of emails, SSNs and card numbers |
| Entitlement | `llm.local` in `users.yaml` | `llm.online` in `users.yaml` + the user's own API key |
| Audit | `~/.aidp/llm-audit.jsonl` | `~/.aidp/llm-audit.jsonl` |

The entitlement flags and redaction run in the client, which is enough for a SIM lab. In production, enforce them on the server side: route online LLM traffic through an AI gateway (for example agentgateway) that holds the provider key, checks the user's group, and applies the PII guardrails ([labs/guides/D-ai-software/D05-guardrails-evaluation.md](../labs/guides/D-ai-software/D05-guardrails-evaluation.md)).

## Onboarding on AIDP

| SIM step (`onboard_user.py add`) | On AIDP |
|---|---|
| user added to `aidp-sample-user` in `users.yaml` / `group.txt` | add the user to the AD group synced into Keycloak (pattern in [architecture/identity-keycloak.md](../architecture/identity-keycloak.md)) |
| `build_access.py` writes Trino `rules.json` | map the group to a Data Analytics Engine (Starburst) role with the same grants and `email` mask ([roles/fdl-staging/aidp-ui-setup-guide.md](../roles/fdl-staging/aidp-ui-setup-guide.md)) |
| `iceberg.sandbox_<user>` on `s3://warehouse/` | create the sandbox schema on an ObjectScale bucket prefix with a per-user or per-team quota |
| `llm.local` / `llm.online` flags | grant NIM endpoint access; issue the online LLM key from the secret store or AI gateway, never by email |
| `onboard_user.py verify` | run the same checks as the new user before sign-off |

## Tests

```bash
~/.venvs/aif/bin/python -m pytest samples/tests -q            # no Docker needed
~/.venvs/aif/bin/python samples/access/build_access.py --check  # generated rules up to date
```
