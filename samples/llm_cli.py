"""Common CLI for items 2 and 3: ask a question with or without AIDP data."""
import argparse
import os
import time

from aidp import aidp_context, audit, chat, messages, redact, user_profile

DEFAULT_Q = "Which region should the sales team focus on next quarter, and why?"


def run(target: str, url: str, model: str, api_key: str | None, provider: str, doc: str) -> None:
    p = argparse.ArgumentParser(description=doc, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--user")
    p.add_argument("--with-aidp", action=argparse.BooleanOptionalAction,
                   help="ground the answer in AIDP data read as --user (default: --no-with-aidp)")
    p.add_argument("--customer-demo", action="store_true", help="ground in the caller's customer demo data")
    p.add_argument("--sim", action="store_true", help="simulate AD membership from --user in customer demo mode")
    p.add_argument("question", nargs="?")
    a = p.parse_args()

    question, user = DEFAULT_Q if a.question is None else a.question, a.user
    with_aidp = bool(a.with_aidp)
    context, redactions = None, 0
    if a.customer_demo:
        from customer_demo import QUESTION, demo_context
        from customers import endpoint

        if a.sim != bool(a.user) or a.with_aidp is False:
            p.error("customer demo always uses AIDP data; pass --user only together with --sim")
        try:
            if target == "online" and not a.sim:
                url = endpoint("ONLINE_LLM_URL", False, default=url)
            customer, context = demo_context(a.sim, a.user)
        except ValueError as exc:
            p.error(str(exc))
        user = f"customer:{customer}"
        question = a.question or QUESTION
        with_aidp = True
        if target == "online":
            question, redactions = redact(question)
    else:
        if a.sim or not a.user:
            p.error("--user is required outside customer demo mode; --sim is only for customer demos")
        if not user_profile(a.user).get("llm", {}).get(target):
            raise SystemExit(f"user {a.user!r} is not entitled to the {target} LLM (see samples/access/users.yaml)")
        if with_aidp:
            context = aidp_context(a.user)
    if context and target == "online":
        context, count = redact(context)
        redactions += count
    msgs = messages(question, context)
    t0 = time.time()
    answer = chat(url, model, msgs, api_key=api_key, provider=provider)
    secs = round(time.time() - t0, 1)
    audit(user=user, target=target, model=model, endpoint=url, with_aidp=with_aidp,
          prompt_chars=sum(len(m["content"]) for m in msgs), redactions=redactions, seconds=secs)
    print(f"[{target} {model}] user={user} with_aidp={with_aidp} redactions={redactions} {secs}s")
    if context:
        print("--- AIDP context sent ---\n" + context + "\n-------------------------")
    print(f"Q: {question}\nA: {answer}")


def env_key(name: str) -> str | None:
    return os.environ.get(name) or None
