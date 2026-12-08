"""Shared customer manifest, resource names, and endpoint settings for the AIDP demo."""
from __future__ import annotations

import json
import os
import pathlib
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

MANIFEST = pathlib.Path(__file__).parent / "access" / "customers.json"
DOC_ID = "support-window"


@dataclass(frozen=True)
class Customer:
    name: str
    ad_group: str
    sim_user: str
    fact: str

    @property
    def resource(self) -> str:
        return f"aidp-demo-{self.name}"

    @property
    def schema(self) -> str:
        return self.resource.replace("-", "_")

    @property
    def document(self) -> dict:
        return {"title": "Demo support window", "text": self.fact, "acl": [self.ad_group]}


def load_customers(path: pathlib.Path = MANIFEST) -> list[Customer]:
    cfg = json.loads(path.read_text())
    if not isinstance(cfg, dict) or not cfg:
        raise ValueError("expected a non-empty customer map")
    customers = []
    for name, spec in cfg.items():
        if not re.fullmatch(r"[a-z][a-z0-9-]{1,30}", name):
            raise ValueError("invalid customer name")
        customer = Customer(name, **spec)
        if not all(isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_-]{1,62}", value)
                   for value in (customer.ad_group, customer.sim_user)):
            raise ValueError("invalid AD group or SIM user")
        if not isinstance(customer.fact, str) or not customer.fact.strip():
            raise ValueError("expected a synthetic fact")
        customers.append(customer)
    for attr in ("ad_group", "sim_user"):
        if len({getattr(c, attr) for c in customers}) != len(customers):
            raise ValueError(f"customers must have distinct {attr} values")
    return customers


def required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise ValueError(f"set {name}")
    return value


def endpoint(name: str, sim: bool, default: str = "") -> str:
    url = os.environ.get(name, default).rstrip("/")
    parts = urlsplit(url)
    allowed = ("https", "http") if sim else ("https",)
    if (parts.scheme not in allowed or not parts.hostname or parts.username or parts.password
            or parts.query or parts.fragment):
        raise ValueError(f"set {name} to a valid {'HTTP(S)' if sim else 'HTTPS'} URL without credentials")
    return url
