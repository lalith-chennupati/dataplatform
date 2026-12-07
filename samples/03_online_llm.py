#!/usr/bin/env python3
"""Item 3: call an online (hosted) LLM through its OpenAI-compatible API, with or without AIDP data.

  export ONLINE_LLM_API_KEY=...                               # your key, from the team's secret store
  python samples/03_online_llm.py --user alice
  python samples/03_online_llm.py --user alice --with-aidp

Env: ONLINE_LLM_URL      default https://api.openai.com/v1
                         Gemini: https://generativelanguage.googleapis.com/v1beta/openai
                         Azure:  https://<resource>.openai.azure.com/openai/deployments/<deployment>
     ONLINE_LLM_MODEL    default gpt-4o-mini
     ONLINE_LLM_PROVIDER openai (Bearer token) | azure (api-key header, AZURE_OPENAI_API_VERSION)
     ONLINE_LLM_API_KEY  required
With --with-aidp the context is redacted (emails, SSNs, card numbers) on top of the Trino masks before it
leaves the platform, and every call is logged to ~/.aidp/llm-audit.jsonl (AIDP_AUDIT_LOG).
"""
from aidp import ONLINE_LLM_MODEL, ONLINE_LLM_PROVIDER, ONLINE_LLM_URL
from llm_cli import env_key, run

if __name__ == "__main__":
    key = env_key("ONLINE_LLM_API_KEY")
    if not key:
        raise SystemExit("set ONLINE_LLM_API_KEY (see the docstring of samples/03_online_llm.py)")
    run("online", ONLINE_LLM_URL, ONLINE_LLM_MODEL, key, ONLINE_LLM_PROVIDER, __doc__)
