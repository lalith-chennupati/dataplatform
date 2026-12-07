"""Shared helpers for the AIDP samples: Trino as the calling user, AIDP context, LLM clients, redaction.

Everything talks to the SIM lab stack in labs/env by default. Point the env vars at real AIDP endpoints
(Data Analytics Engine, NIM, your online LLM provider) to run the same code there.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import time

import requests

TRINO_URL = os.environ.get("TRINO_URL", "http://localhost:8080")
LOCAL_SLM_URL = os.environ.get("LOCAL_SLM_URL", "http://localhost:11434/v1")   # Ollama / NIM (OpenAI API)
LOCAL_SLM_MODEL = os.environ.get("LOCAL_SLM_MODEL", "qwen2.5:3b")
ONLINE_LLM_URL = os.environ.get("ONLINE_LLM_URL", "https://api.openai.com/v1")
ONLINE_LLM_MODEL = os.environ.get("ONLINE_LLM_MODEL", "gpt-4o-mini")
ONLINE_LLM_PROVIDER = os.environ.get("ONLINE_LLM_PROVIDER", "openai")         # openai | azure
AUDIT_LOG = pathlib.Path(os.environ.get("AIDP_AUDIT_LOG", pathlib.Path.home() / ".aidp" / "llm-audit.jsonl"))
USERS_FILE = pathlib.Path(__file__).resolve().parent / "access" / "users.yaml"


def sandbox(user: str) -> str:
    return "sandbox_" + re.sub(r"[^a-z0-9_]", "_", user.lower())


class TrinoError(RuntimeError):
    pass


def _trino_auth(user: str) -> tuple[str, str] | None:
    """Basic auth from TRINO_PASSWORD_<USER> (e.g. TRINO_PASSWORD_ADMIN), else TRINO_PASSWORD. HTTPS only."""
    pw = os.environ.get("TRINO_PASSWORD_" + re.sub(r"[^A-Z0-9]", "_", user.upper())) or os.environ.get("TRINO_PASSWORD")
    if not pw:
        return None
    if not TRINO_URL.lower().startswith("https://"):
        raise SystemExit("refusing to send a Trino password over plain HTTP; set TRINO_URL to an https:// endpoint")
    return user, pw


def sql(user: str, query: str) -> list[list]:
    """Run one statement on Trino as `user`, so the AIDP role rules and column masks apply."""
    headers = {"X-Trino-User": user}
    auth = _trino_auth(user)
    r = requests.post(f"{TRINO_URL}/v1/statement", data=query.encode(), headers=headers, auth=auth,
                      timeout=60).json()
    rows = r.get("data", [])
    while "nextUri" in r:
        if auth and not r["nextUri"].lower().startswith("https://"):
            raise SystemExit(f"Trino returned a non-HTTPS nextUri; not sending the password to {r['nextUri']}")
        r = requests.get(r["nextUri"], headers=headers, auth=auth, timeout=300).json()
        rows += r.get("data", [])
    if "error" in r:
        raise TrinoError(r["error"]["message"])
    return rows


def user_profile(user: str) -> dict:
    """Per-user LLM entitlements from access/users.yaml (written by onboard_user.py)."""
    import yaml
    users = (yaml.safe_load(USERS_FILE.read_text()) or {}).get("users", {}) if USERS_FILE.exists() else {}
    if user not in users:
        raise SystemExit(f"user {user!r} is not onboarded; run: python samples/onboard_user.py add --user {user}")
    return users[user]


def aidp_context(user: str) -> str:
    """Governed AIDP data for the prompt, read as the user: their job output plus a CRM sample (email masked)."""
    parts = []
    try:
        rows = sql(user, f"SELECT region, orders, revenue FROM iceberg.{sandbox(user)}.revenue_by_region "
                         "ORDER BY revenue DESC")
        parts.append("Revenue by region (from the user's sample job, Iceberg + federated CRM):\n" +
                     "\n".join(f"- {r[0]}: {r[1]} orders, revenue {r[2]}" for r in rows))
    except TrinoError as e:
        parts.append(f"(revenue_by_region not available: {e}. Run 01_sample_job.py first.)")
    rows = sql(user, "SELECT customer_id, segment, region, email FROM postgresql.crm.customers "
                     "ORDER BY customer_id LIMIT 5")
    parts.append("CRM customer sample (federated Postgres, as seen by this user):\n" +
                 "\n".join(f"- id {r[0]}, {r[1]}, {r[2]}, {r[3]}" for r in rows))
    return "\n\n".join(parts)


_REDACT = [
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "<email>"),
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "<ssn>"),
    (re.compile(r"\b(?:\d[ -]?){13,16}\b"), "<card>"),
]


def redact(text: str) -> tuple[str, int]:
    """Strip PII patterns before data leaves the platform. Returns (text, number of redactions)."""
    total = 0
    for pattern, repl in _REDACT:
        text, n = pattern.subn(repl, text)
        total += n
    return text, total


def messages(question: str, context: str | None) -> list[dict]:
    system = "You are a concise enterprise data assistant. Answer in at most 5 sentences."
    if context:
        system += (" Answer only from the AIDP data below; say so if the data does not contain the answer."
                   f"\n\nAIDP data:\n{context}")
    return [{"role": "system", "content": system}, {"role": "user", "content": question}]


def chat(base_url: str, model: str, msgs: list[dict], api_key: str | None = None,
         provider: str = "openai", timeout: int = 300) -> str:
    """OpenAI-compatible chat completion (OpenAI, Azure OpenAI, Gemini, NIM, Ollama, vLLM)."""
    headers = {"Content-Type": "application/json"}
    url = f"{base_url.rstrip('/')}/chat/completions"
    if provider == "azure":   # base_url = https://<res>.openai.azure.com/openai/deployments/<deployment>
        headers["api-key"] = api_key or ""
        url += "?api-version=" + os.environ.get("AZURE_OPENAI_API_VERSION", "2024-10-21")
    elif api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    body = {"model": model, "messages": msgs, "temperature": 0}
    r = requests.post(url, json=body, headers=headers, timeout=timeout)
    if r.status_code >= 400:
        raise SystemExit(f"LLM call failed: HTTP {r.status_code} {r.text[:300]}")
    return r.json()["choices"][0]["message"]["content"].strip()


def audit(**event) -> None:
    AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
    event["ts"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with AUDIT_LOG.open("a") as f:
        f.write(json.dumps(event) + "\n")
