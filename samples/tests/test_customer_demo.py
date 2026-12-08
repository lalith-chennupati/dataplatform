"""Customer demo provisioning, authorization, and model routing (no live services)."""
import json
import pathlib
import runpy
import sys
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import customer_demo  # noqa: E402
import llm_cli  # noqa: E402
import provision_customers  # noqa: E402
from customers import DOC_ID, load_customers  # noqa: E402

CUSTOMERS = load_customers()


@pytest.mark.parametrize("source", ["environment", "dotenv", "defaults"])
def test_sim_s3_client_uses_configured_lab_credentials(monkeypatch, tmp_path, source):
    dotenv = tmp_path / ".env"
    monkeypatch.setattr(provision_customers, "LAB_ENV", dotenv)
    monkeypatch.delenv("S3_ACCESS_KEY", raising=False)
    monkeypatch.delenv("S3_SECRET_KEY", raising=False)
    if source != "defaults":
        dotenv.write_text("# SIM credentials\nS3_ACCESS_KEY=file-key\nS3_SECRET_KEY=file=secret\n")
    if source == "environment":
        monkeypatch.setenv("S3_ACCESS_KEY", "env-key")
        monkeypatch.setenv("S3_SECRET_KEY", "env-secret")
    s3 = MagicMock()
    monkeypatch.setattr("boto3.client", s3)
    monkeypatch.setattr("trino.dbapi.connect", MagicMock())
    monkeypatch.setattr("elasticsearch.Elasticsearch", MagicMock())
    provision_customers.apply_data([], sim=True)
    key, secret = {
        "environment": ("env-key", "env-secret"),
        "dotenv": ("file-key", "file=secret"),
        "defaults": ("labadmin", "labadmin-secret"),
    }[source]
    assert s3.call_args.kwargs["aws_access_key_id"] == key
    assert s3.call_args.kwargs["aws_secret_access_key"] == secret


def test_dry_run_emits_isolated_resources_without_applying(monkeypatch, capsys):
    apply = MagicMock()
    monkeypatch.setattr(provision_customers, "apply_data", apply)
    monkeypatch.setattr(sys, "argv", ["provision_customers.py", "--dry-run"])
    provision_customers.main()
    apply.assert_not_called()
    specs = json.loads(capsys.readouterr().out)
    assert [p["customer"] for p in specs] == ["customer-a", "customer-b"]
    for spec, own, other in zip(specs, CUSTOMERS, reversed(CUSTOMERS)):
        assert spec["ad_group"] == own.ad_group
        assert spec["trino_grants"]["schema"] == own.schema
        assert spec["trino_grants"]["privileges"] == ["SELECT"]
        assert spec["search_role"]["indices"] == [{
            "names": [own.resource], "privileges": ["read"], "query": {"term": {"acl": own.ad_group}},
        }]
        assert spec["kubernetes"][1]["subjects"][0]["name"] == own.ad_group
        assert spec["kubernetes"][1]["metadata"]["namespace"] == own.resource
        assert spec["objectscale_policy"]["Statement"][-1]["Resource"] == f"arn:aws:s3:::{own.resource}/documents/*"
        assert other.resource not in json.dumps(spec)


def test_provision_can_be_repeated_without_recreating_bucket_or_index():
    s3, trino, es = MagicMock(), MagicMock(), MagicMock()
    s3.head_bucket.side_effect = [ClientError({"ResponseMetadata": {"HTTPStatusCode": 404}}, "HeadBucket"), {}]
    es.indices.exists.side_effect = [False, True]
    customer = CUSTOMERS[0]
    for _ in range(2):
        provision_customers.provision(customer, s3, trino, es)
    s3.create_bucket.assert_called_once_with(Bucket=customer.resource)
    es.indices.create.assert_called_once()
    assert [c.kwargs["id"] for c in es.index.call_args_list] == [DOC_ID, DOC_ID]
    assert [c.kwargs["Key"] for c in s3.put_object.call_args_list] == [f"documents/{DOC_ID}.json"] * 2
    sql = [c.args[0] for c in trino.execute.call_args_list]
    assert sql[:2] == sql[2:]
    assert all("IF NOT EXISTS" in stmt for stmt in sql)


@pytest.mark.parametrize("groups", [[], ["aidp-demo-customer"], [c.ad_group for c in CUSTOMERS]])
def test_rejects_unmapped_or_ambiguous_groups_before_search(monkeypatch, groups):
    monkeypatch.setenv("AIDP_USER_ACCESS_TOKEN", "user-token")
    monkeypatch.setattr(customer_demo, "caller_groups", lambda token: groups)
    search = MagicMock()
    monkeypatch.setattr(customer_demo, "Elasticsearch", search)
    with pytest.raises(ValueError, match="exactly one"):
        customer_demo.demo_context(sim=False, sim_user=None)
    search.assert_not_called()


@pytest.mark.parametrize("claims,accepted", [
    ({"active": True, "aud": ["demo", "search"], "iss": "https://id.example/realms/aidp"}, True),
    ({"active": False, "aud": "demo", "iss": "https://id.example/realms/aidp"}, False),
    ({"active": True, "aud": "other", "iss": "https://id.example/realms/aidp"}, False),
    ({"active": True, "aud": "demo", "iss": "https://other.example"}, False),
])
def test_oidc_introspection_checks_token_and_audience(monkeypatch, claims, accepted):
    issuer = "https://id.example/realms/aidp"
    monkeypatch.setenv("AIDP_OIDC_ISSUER", issuer)
    monkeypatch.setenv("AIDP_OIDC_CLIENT_ID", "demo")
    monkeypatch.setenv("AIDP_OIDC_CLIENT_SECRET", "test-secret")
    post = MagicMock()
    post.return_value.status_code = 200
    post.return_value.json.return_value = {**claims, "groups": [CUSTOMERS[0].ad_group]}
    monkeypatch.setattr(customer_demo.requests, "post", post)
    if accepted:
        assert customer_demo.caller_groups("user-token") == [CUSTOMERS[0].ad_group]
    else:
        with pytest.raises(ValueError, match="inactive or not issued"):
            customer_demo.caller_groups("user-token")
    assert post.call_args.args == (f"{issuer}/protocol/openid-connect/token/introspect",)
    assert post.call_args.kwargs["data"]["token"] == "user-token"
    assert post.call_args.kwargs["allow_redirects"] is False


@pytest.mark.parametrize("target,script,index", [
    ("local", "02_local_slm.py", 0), ("online", "03_online_llm.py", 1),
])
def test_model_app_uses_only_the_callers_approved_fact(monkeypatch, target, script, index):
    own, other = CUSTOMERS[index], CUSTOMERS[1 - index]
    chat, audit, client = MagicMock(return_value="test answer"), MagicMock(), MagicMock()
    search = client.return_value.__enter__.return_value.search
    search.return_value = {"hits": {"hits": [{"_index": own.resource, "_id": DOC_ID, "_source": own.document}]}}
    monkeypatch.setenv("AIDP_USER_ACCESS_TOKEN", "user-token")
    monkeypatch.setenv("ES_URL", "https://search.example")
    monkeypatch.setenv("ONLINE_LLM_API_KEY", "model-key")
    monkeypatch.setattr(customer_demo, "caller_groups", lambda token: [own.ad_group])
    monkeypatch.setattr(customer_demo, "Elasticsearch", client)
    monkeypatch.setattr(llm_cli, "chat", chat)
    monkeypatch.setattr(llm_cli, "audit", audit)
    monkeypatch.setattr(sys, "argv", [script, "--customer-demo", "When can demo@example.org request support?"])
    runpy.run_path(str(ROOT / script), run_name="__main__")
    assert client.call_args.kwargs["bearer_auth"] == "user-token"
    search.assert_called_once_with(index=own.resource, size=1, query={"bool": {"filter": [
        {"ids": {"values": [DOC_ID]}}, {"term": {"acl": own.ad_group}},
    ]}})
    prompt = json.dumps(chat.call_args.args[2], ensure_ascii=False)
    assert own.fact in prompt and other.fact not in prompt and "user-token" not in prompt
    assert ("demo@example.org" in prompt) == (target == "local")
    assert audit.call_args.kwargs["user"] == f"customer:{own.name}"


def test_mismatched_search_result_is_not_forwarded(monkeypatch):
    own, other = CUSTOMERS
    client = MagicMock()
    search = client.return_value.__enter__.return_value.search
    search.return_value = {"hits": {"hits": [{"_index": own.resource, "_id": DOC_ID, "_source": other.document}]}}
    monkeypatch.setattr(customer_demo, "Elasticsearch", client)
    with pytest.raises(ValueError, match="approved synthetic"):
        customer_demo.demo_context(sim=True, sim_user=own.sim_user)
