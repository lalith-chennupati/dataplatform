"""Clients for AIDP engines: Trino, S3 (ObjectScale/SeaweedFS), Spark, Elasticsearch, MLflow, Ollama."""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import uuid
from typing import Any

import boto3
import trino

from .config import ENV_CFG, LAB_ENV_DIR, env_config, service_account_secret, setting

TRINO_HOST = setting("TRINO_HOST", "localhost") or "localhost"
TRINO_PORT = int(setting("TRINO_PORT", "8080") or "8080")
S3_ENDPOINT = setting("S3_ENDPOINT", "http://localhost:8333") or "http://localhost:8333"
ES_URL = setting("ES_URL", "http://localhost:9200") or "http://localhost:9200"
OLLAMA_URL = setting("OLLAMA_URL", "http://localhost:11434") or "http://localhost:11434"
MLFLOW_URL = setting("MLFLOW_URL", "http://localhost:5000") or "http://localhost:5000"


def s3_client(account: str | None = None):
    if account:
        ak, sk = account, service_account_secret(account)
    else:
        ak = setting("S3_ACCESS_KEY", "labadmin")
        sk = setting("S3_SECRET_KEY", "labadmin-secret")
    return boto3.client(
        "s3",
        endpoint_url=S3_ENDPOINT,
        region_name=setting("S3_REGION", "us-east-1"),
        aws_access_key_id=ak,
        aws_secret_access_key=sk,
    )


def ensure_buckets() -> None:
    c = s3_client()
    have = {b["Name"] for b in c.list_buckets().get("Buckets", [])}
    needed = [e["bucket"] for e in ENV_CFG["environments"].values()] + [ENV_CFG["releases_bucket"]]
    for b in needed:
        if b not in have:
            c.create_bucket(Bucket=b)


def trino_cursor(user: str = "admin", catalog: str = "iceberg"):
    conn = trino.dbapi.connect(host=TRINO_HOST, port=TRINO_PORT, user=user, catalog=catalog)
    return conn.cursor()


def trino_query(cur, sql: str) -> list[Any]:
    cur.execute(sql)
    return cur.fetchall()


def _spark_container_id() -> str:
    cid = subprocess.run(
        ["docker", "compose", "--profile", "spark", "ps", "-q", "spark"],
        cwd=LAB_ENV_DIR,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    if not cid:
        raise RuntimeError("Spark container is not running (run `make up PROFILES='core spark'` in labs/env)")
    return cid


def _write_spark_props(cid: str, props: dict[str, str]) -> str:
    """Write sensitive Spark properties to a 0600 temp file inside the container (never on argv)."""
    remote_path = f"/tmp/aidp-spark-{uuid.uuid4().hex}.conf"
    body = "\n".join(f"{k} {v}" for k, v in props.items()) + "\n"
    subprocess.run(
        ["docker", "exec", "-i", cid, "sh", "-c", f"umask 077 && cat > {remote_path}"],
        input=body,
        text=True,
        check=True,
    )
    return remote_path


def run_spark_sql(env: str, sql: str) -> None:
    """Execute Spark SQL against the Iceberg REST catalog using the environment's service account."""
    account = env_config(env)["service_account"]
    cid = _spark_container_id()
    props_path = _write_spark_props(
        cid,
        {
            "spark.sql.catalog.lake.s3.access-key-id": account,
            "spark.sql.catalog.lake.s3.secret-access-key": service_account_secret(account),
        },
    )
    try:
        cmd = [
            str(LAB_ENV_DIR / "bin" / "spark-sql"),
            "--properties-file", props_path,
            "-e", sql,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            print(res.stderr[-2500:], file=sys.stderr)
            raise RuntimeError(f"Spark SQL failed for env={env} (exit {res.returncode})")
    finally:
        subprocess.run(["docker", "exec", cid, "rm", "-f", props_path], check=False)


def run_spark_submit(env: str, script_path: pathlib.Path, script_args: list[str] | None = None) -> str:
    """Copy a PySpark script into the Spark container and execute via spark-submit with Iceberg + S3 config."""
    account = env_config(env)["service_account"]
    secret = service_account_secret(account)
    region = setting("S3_REGION", "us-east-1") or "us-east-1"
    maven_mirror = setting("MAVEN_MIRROR", "https://repo1.maven.org/maven2") or "https://repo1.maven.org/maven2"
    pkgs = "org.apache.iceberg:iceberg-spark-runtime-3.5_2.12:1.9.2,org.apache.iceberg:iceberg-aws-bundle:1.9.2"
    container_script = f"/tmp/{script_path.name}"

    cid = _spark_container_id()
    subprocess.run(["docker", "cp", str(script_path), f"{cid}:{container_script}"], check=True)
    props_path = _write_spark_props(
        cid,
        {
            "spark.sql.catalog.lake.s3.access-key-id": account,
            "spark.sql.catalog.lake.s3.secret-access-key": secret,
            "spark.hadoop.fs.s3a.access.key": account,
            "spark.hadoop.fs.s3a.secret.key": secret,
        },
    )

    try:
        cmd = [
            "docker", "compose", "--profile", "spark", "exec", "-T", "spark",
            "/opt/spark/bin/spark-submit",
            "--packages", pkgs,
            "--repositories", maven_mirror,
            "--properties-file", props_path,
            "--conf", "spark.jars.ivy=/root/.ivy2",
            "--conf", "spark.sql.extensions=org.apache.iceberg.spark.extensions.IcebergSparkSessionExtensions",
            "--conf", "spark.sql.catalog.lake=org.apache.iceberg.spark.SparkCatalog",
            "--conf", "spark.sql.catalog.lake.type=rest",
            "--conf", "spark.sql.catalog.lake.uri=http://iceberg-rest:8181",
            "--conf", "spark.sql.catalog.lake.warehouse=s3://warehouse/",
            "--conf", "spark.sql.catalog.lake.io-impl=org.apache.iceberg.aws.s3.S3FileIO",
            "--conf", "spark.sql.catalog.lake.s3.endpoint=http://s3:8333",
            "--conf", "spark.sql.catalog.lake.s3.path-style-access=true",
            "--conf", f"spark.sql.catalog.lake.client.region={region}",
            "--conf", "spark.sql.defaultCatalog=lake",
            "--conf", "spark.hadoop.fs.s3a.endpoint=http://s3:8333",
            "--conf", "spark.hadoop.fs.s3a.path.style.access=true",
            "--conf", "spark.hadoop.fs.s3a.impl=org.apache.hadoop.fs.s3a.S3AFileSystem",
            container_script,
            *(script_args or []),
        ]
        res = subprocess.run(cmd, cwd=LAB_ENV_DIR, capture_output=True, text=True)
        if res.returncode != 0:
            print(res.stderr[-3000:], file=sys.stderr)
            raise RuntimeError(f"spark-submit failed for {script_path.name} (exit {res.returncode})")
        return res.stdout
    finally:
        subprocess.run(["docker", "exec", cid, "rm", "-f", props_path], check=False)


def es_client(env: str = "dev"):
    """Return an Elasticsearch client.

    Uses ES_API_KEY or ES_USER/ES_PASSWORD when configured. In approval-gated
    environments (prod), refuses to connect to an unauthenticated Elasticsearch
    endpoint unless AIDP_ALLOW_UNAUTH_ES=1 is explicitly set for local lab testing.
    """
    from elasticsearch import Elasticsearch

    api_key = os.environ.get("ES_API_KEY")
    user = os.environ.get("ES_USER")
    password = os.environ.get("ES_PASSWORD")

    if api_key:
        return Elasticsearch(ES_URL, api_key=api_key)
    if user and password:
        return Elasticsearch(ES_URL, basic_auth=(user, password))

    if env_config(env).get("requires_approval") and os.environ.get("AIDP_ALLOW_UNAUTH_ES") != "1":
        raise RuntimeError(
            f"REFUSED: Elasticsearch authentication (ES_API_KEY or ES_USER/ES_PASSWORD) is required "
            f"for {env} to prevent direct search from bypassing document ACLs."
        )
    return Elasticsearch(ES_URL)
