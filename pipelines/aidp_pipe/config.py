"""Configuration loader, DAG topological sort, and SQL template rendering."""
from __future__ import annotations

import json
import os
import pathlib
import string
import subprocess
from typing import Any

import yaml

PIPELINES_DIR = pathlib.Path(__file__).resolve().parent.parent
REPO_ROOT = PIPELINES_DIR.parent
LAB_ENV_DIR = REPO_ROOT / "labs" / "env"


def load_dotenv(path: pathlib.Path | None = None) -> dict[str, str]:
    p = path or (LAB_ENV_DIR / ".env")
    if not p.exists():
        return {}
    out: dict[str, str] = {}
    for line in p.read_text().splitlines():
        line = line.strip()
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


DOTENV = load_dotenv()
ENV_CFG: dict[str, Any] = yaml.safe_load((PIPELINES_DIR / "environments.yaml").read_text())
MANIFEST: dict[str, Any] = yaml.safe_load((PIPELINES_DIR / "manifest.yaml").read_text())


def setting(key: str, default: str | None = None) -> str | None:
    return os.environ.get(f"AIDP_{key}", os.environ.get(key, DOTENV.get(key, default)))


def env_config(env: str) -> dict[str, Any]:
    if env not in ENV_CFG["environments"]:
        raise KeyError(f"Unknown environment: {env}")
    return ENV_CFG["environments"][env]


def pipeline_config(name: str) -> dict[str, Any]:
    if name not in MANIFEST["pipelines"]:
        raise KeyError(f"Unknown pipeline: {name}")
    return MANIFEST["pipelines"][name]


def service_account_secret(account: str) -> str:
    env_var = f"AIDP_{account.upper().replace('-', '_')}_SECRET"
    if env_var in os.environ:
        return os.environ[env_var]
    s3_json = LAB_ENV_DIR / "seaweedfs" / "s3.json"
    ids = json.loads(s3_json.read_text())["identities"]
    for ident in ids:
        if ident["name"] == account:
            return ident["credentials"][0]["secretKey"]
    raise KeyError(f"No S3 credentials found for account {account}")


def render_template(text: str, env: str, extra: dict[str, Any] | None = None) -> str:
    e = env_config(env)
    ctx: dict[str, Any] = {"env": env, "bucket": e["bucket"], **e.get("dq", {})}
    if extra:
        ctx.update(extra)
    return string.Template(text).substitute(ctx)


def split_sql_statements(text: str) -> list[str]:
    body = "\n".join(line for line in text.splitlines() if not line.strip().startswith("--"))
    return [stmt.strip() for stmt in body.split(";") if stmt.strip()]


def topo_order(selected: list[str] | None = None) -> list[str]:
    """Return pipelines in topological dependency order (Kahn's algorithm)."""
    all_pipes = MANIFEST["pipelines"]
    if selected is None:
        wanted = set(all_pipes.keys())
    else:
        wanted = set()
        stack = list(selected)
        while stack:
            p = stack.pop()
            if p not in all_pipes:
                raise KeyError(f"Unknown pipeline: {p}")
            if p not in wanted:
                wanted.add(p)
                stack.extend(all_pipes[p].get("depends_on", []))

    in_deg = {p: 0 for p in wanted}
    children: dict[str, list[str]] = {p: [] for p in wanted}
    for p in wanted:
        for dep in all_pipes[p].get("depends_on", []):
            if dep in wanted:
                in_deg[p] += 1
                children[dep].append(p)

    # Preserve manifest declaration order for deterministic tie-breaking
    decl_order = list(all_pipes.keys())
    ready = [p for p in decl_order if p in wanted and in_deg[p] == 0]
    order: list[str] = []
    while ready:
        cur = ready.pop(0)
        order.append(cur)
        for ch in children[cur]:
            in_deg[ch] -= 1
            if in_deg[ch] == 0:
                ready.append(ch)
        ready.sort(key=lambda x: decl_order.index(x))

    if len(order) != len(wanted):
        raise ValueError("Cycle detected in pipelines/manifest.yaml depends_on graph")
    return order


def git_cmd(*args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=PIPELINES_DIR,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def current_sha(allow_dirty: bool) -> str:
    sha = git_cmd("rev-parse", "HEAD")
    dirty = git_cmd("status", "--porcelain", "--", ".")
    if dirty:
        if not allow_dirty:
            raise SystemExit(
                "REFUSED: uncommitted changes in pipelines/; only dev accepts uncommitted work. "
                "Commit and deploy the commit."
            )
        sha += "-dirty"
    return sha


def short_sha(sha: str) -> str:
    return sha[:12] + ("-dirty" if sha.endswith("-dirty") else "")
