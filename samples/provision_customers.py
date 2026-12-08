#!/usr/bin/env python3
"""Plan two isolated demo customers, or create/seed their data resources as an admin."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from customers import DOC_ID, Customer, endpoint, load_customers, required_env

LAB_ENV = Path(__file__).resolve().parents[1] / "labs" / "env" / ".env"


def sim_s3_credentials() -> dict[str, str]:
    dotenv = {}
    if LAB_ENV.is_file():
        for line in LAB_ENV.read_text().splitlines():
            key, _, value = line.partition("=")
            if key.strip() in {"S3_ACCESS_KEY", "S3_SECRET_KEY"}:
                dotenv[key.strip()] = value.strip()
    return {
        "aws_access_key_id": os.environ.get("S3_ACCESS_KEY", dotenv.get("S3_ACCESS_KEY", "labadmin")),
        "aws_secret_access_key": os.environ.get("S3_SECRET_KEY", dotenv.get("S3_SECRET_KEY", "labadmin-secret")),
    }


def sql_string(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def plan(customer: Customer) -> dict:
    name, group, schema = customer.resource, customer.ad_group, customer.schema
    bucket = f"arn:aws:s3:::{name}"
    table = f"iceberg.{schema}.demo_facts"
    return {
        "customer": customer.name,
        "ad_group": group,
        "sim_user": customer.sim_user,
        "role": name,
        "bucket": name,
        "objectscale_policy": {
            "Version": "2012-10-17",
            "Statement": [
                {"Effect": "Allow", "Action": ["s3:GetBucketLocation"], "Resource": bucket},
                {"Effect": "Allow", "Action": ["s3:ListBucket"], "Resource": bucket,
                 "Condition": {"StringLike": {"s3:prefix": ["documents", "documents/*"]}}},
                {"Effect": "Allow", "Action": ["s3:GetObject"], "Resource": f"{bucket}/documents/*"},
            ],
        },
        "trino_grants": {"catalog": "iceberg", "schema": schema, "table": "demo_facts", "privileges": ["SELECT"]},
        "trino_sql": [
            f"CREATE SCHEMA IF NOT EXISTS iceberg.{schema} WITH (location = 's3://{name}/iceberg/')",
            f"CREATE TABLE IF NOT EXISTS {table} AS SELECT {sql_string(DOC_ID)} AS doc_id, "
            f"{sql_string(customer.fact)} AS fact",
        ],
        "search_index": name,
        "search_role": {"indices": [{
            "names": [name], "privileges": ["read"], "query": {"term": {"acl": group}},
        }]},
        "search_role_mapping": {"enabled": True, "roles": [name], "rules": {"all": [
            {"field": {"realm.name": "aidp-jwt"}}, {"field": {"groups": group}},
        ]}},
        "kubernetes": [
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": name}},
            {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "RoleBinding",
             "metadata": {"name": name, "namespace": name},
             "subjects": [{"kind": "Group", "name": group, "apiGroup": "rbac.authorization.k8s.io"}],
             "roleRef": {"kind": "ClusterRole", "name": "view", "apiGroup": "rbac.authorization.k8s.io"}},
        ],
    }


def provision(customer: Customer, s3, cursor, es) -> None:
    from botocore.exceptions import ClientError

    spec = plan(customer)
    bucket, index = spec["bucket"], spec["search_index"]
    try:
        s3.head_bucket(Bucket=bucket)
    except ClientError as exc:
        if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
            raise
        s3.create_bucket(Bucket=bucket)
    s3.put_object(Bucket=bucket, Key=f"documents/{DOC_ID}.json",
                  Body=json.dumps(customer.document).encode(), ContentType="application/json")
    for statement in spec["trino_sql"]:
        cursor.execute(statement)
        cursor.fetchall()
    if not es.indices.exists(index=index):
        es.indices.create(index=index, mappings={"properties": {
            "title": {"type": "text"}, "text": {"type": "text"}, "acl": {"type": "keyword"},
        }})
    es.index(index=index, id=DOC_ID, document=customer.document, refresh="wait_for")


def apply_data(customers: list[Customer], sim: bool) -> None:
    import boto3
    import trino
    from botocore.config import Config
    from elasticsearch import Elasticsearch
    from trino.auth import JWTAuthentication

    s3_url = endpoint("S3_ENDPOINT", sim, "http://localhost:8333")
    trino_url = urlsplit(endpoint("TRINO_URL", sim, "http://localhost:8080"))
    if trino_url.path:
        raise ValueError("set TRINO_URL to the Trino origin (without a path)")
    es_url = endpoint("ES_URL", sim, "http://localhost:9200")
    user = os.environ.get("AIDP_ADMIN_USER", "admin") if sim else required_env("AIDP_ADMIN_USER")
    trino_auth = None if sim else JWTAuthentication(required_env("AIDP_TRINO_ADMIN_TOKEN"))
    es_key = None if sim else required_env("AIDP_ES_ADMIN_API_KEY")
    s3 = boto3.client("s3", endpoint_url=s3_url, region_name=os.environ.get("S3_REGION", "us-east-1"),
                      config=Config(s3={"addressing_style": "path"}),
                      **(sim_s3_credentials() if sim else {}))
    with trino.dbapi.connect(host=trino_url.hostname, port=trino_url.port or (443 if trino_url.scheme == "https" else 80),
                            http_scheme=trino_url.scheme, user=user, catalog="iceberg", auth=trino_auth) as con:
        with Elasticsearch(es_url, api_key=es_key) as es:
            cursor = con.cursor()
            for customer in customers:
                provision(customer, s3, cursor, es)
                print(f"Created or refreshed demo data for {customer.name}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print the plan (default); no network calls")
    mode.add_argument("--apply-data", action="store_true", help="create and seed S3, Iceberg, and search data")
    parser.add_argument("--sim", action="store_true", help="use the unsecured local lab endpoints and identities")
    args = parser.parse_args()
    try:
        customers = load_customers()
        if args.apply_data:
            apply_data(customers, args.sim)
        else:
            print(json.dumps([plan(c) for c in customers], indent=2))
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
