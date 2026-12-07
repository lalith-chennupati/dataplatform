"""Common CLI for items 2 and 3: ask a question with or without AIDP data."""
import argparse
import os
import time

from aidp import aidp_context, audit, chat, messages, redact, user_profile

DEFAULT_Q = "Which region should the sales team focus on next quarter, and why?"


def run(target: str, url: str, model: str, api_key: str | None, provider: str, doc: str) -> None:
    p = argparse.ArgumentParser(description=doc, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--user", required=True)
    p.add_argument("--with-aidp", action=argparse.BooleanOptionalAction, default=False,
                   help="ground the answer in AIDP data read as --user (default: --no-with-aidp)")
    p.add_argument("question", nargs="?", default=DEFAULT_Q)
    a = p.parse_args()

    if not user_profile(a.user).get("llm", {}).get(target):
        raise SystemExit(f"user {a.user!r} is not entitled to the {target} LLM (see samples/access/users.yaml)")
    context, redactions = None, 0
    if a.with_aidp:
        context = aidp_context(a.user)
        if target == "online":            # nothing un-redacted leaves the platform
            context, redactions = redact(context)
    msgs = messages(a.question, context)
    t0 = time.time()
    answer = chat(url, model, msgs, api_key=api_key, provider=provider)
    secs = round(time.time() - t0, 1)
    audit(user=a.user, target=target, model=model, endpoint=url, with_aidp=a.with_aidp,
          prompt_chars=sum(len(m["content"]) for m in msgs), redactions=redactions, seconds=secs)
    print(f"[{target} {model}] user={a.user} with_aidp={a.with_aidp} redactions={redactions} {secs}s")
    if context:
        print("--- AIDP context sent ---\n" + context + "\n-------------------------")
    print(f"Q: {a.question}\nA: {answer}")


def env_key(name: str) -> str | None:
    return os.environ.get(name) or None
