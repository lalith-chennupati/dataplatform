#!/usr/bin/env python3
"""Item 2: run a local small language model (Ollama in the SIM lab, NIM on AIDP), with or without AIDP data.

  python samples/02_local_slm.py --user alice                 # model knowledge only
  python samples/02_local_slm.py --user alice --with-aidp     # grounded in governed AIDP data

Env: LOCAL_SLM_URL (default http://localhost:11434/v1), LOCAL_SLM_MODEL (default qwen2.5:3b),
     LOCAL_SLM_API_KEY (only for a secured NIM endpoint).
Data stays on-prem, so the AIDP context is sent as Trino returns it (column masks already applied).
"""
from aidp import LOCAL_SLM_MODEL, LOCAL_SLM_URL
from llm_cli import env_key, run

if __name__ == "__main__":
    run("local", LOCAL_SLM_URL, LOCAL_SLM_MODEL, env_key("LOCAL_SLM_API_KEY"), "openai", __doc__)
