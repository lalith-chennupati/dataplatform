"""Retrieve one customer's approved synthetic fact using AD group membership."""
from __future__ import annotations

import os

import requests
from elasticsearch import Elasticsearch

from customers import DOC_ID, Customer, endpoint, load_customers, required_env

QUESTION = "What is my demo support window?"


def caller_groups(token: str) -> list[str]:
    issuer = endpoint("AIDP_OIDC_ISSUER", False)
    client = required_env("AIDP_OIDC_CLIENT_ID")
    secret = required_env("AIDP_OIDC_CLIENT_SECRET")
    r = requests.post(f"{issuer}/protocol/openid-connect/token/introspect",
                      data={"token": token, "token_type_hint": "access_token"},
                      auth=(client, secret), timeout=15, allow_redirects=False)
    if r.status_code != 200:
        raise ValueError(f"OIDC token introspection failed (HTTP {r.status_code})")
    claims = r.json()
    audience = claims.get("aud")
    if not (claims.get("active") is True and claims.get("iss") == issuer
            and (audience == client or isinstance(audience, list) and client in audience)):
        raise ValueError("token is inactive or not issued for this demo")
    groups = claims.get("groups")
    if not isinstance(groups, list) or not all(isinstance(g, str) for g in groups):
        raise ValueError("token introspection must return a groups list")
    return groups


def selected_customer(customers: list[Customer], groups: list[str]) -> Customer:
    allowed = [c for c in customers if c.ad_group in groups]
    if len(allowed) != 1:
        raise ValueError("caller must belong to exactly one configured customer group")
    return allowed[0]


def demo_context(sim: bool, sim_user: str | None) -> tuple[str, str]:
    customers = load_customers()
    if sim:
        groups = [c.ad_group for c in customers if c.sim_user == sim_user]
        token = None
    else:
        token = required_env("AIDP_USER_ACCESS_TOKEN")
        groups = caller_groups(token)
    customer = selected_customer(customers, groups)

    headers = {}
    if not sim and (secret := os.environ.get("AIDP_ES_JWT_SHARED_SECRET")):
        headers["ES-Client-Authentication"] = f"SharedSecret {secret}"
    with Elasticsearch(endpoint("ES_URL", sim, "http://localhost:9200"),
                       bearer_auth=token, headers=headers) as es:
        hits = es.search(index=customer.resource, size=1, query={"bool": {"filter": [
            {"ids": {"values": [DOC_ID]}}, {"term": {"acl": customer.ad_group}},
        ]}})["hits"]["hits"]
    if not hits:
        raise ValueError("no demo context found; ask the administrator to seed the customer resources")
    hit = hits[0]
    if (hit.get("_index") != customer.resource or hit.get("_id") != DOC_ID
            or hit.get("_source") != customer.document):
        raise ValueError("search did not return the approved synthetic customer document")
    return customer.name, f"{DOC_ID}: {hit['_source']['text']}"
