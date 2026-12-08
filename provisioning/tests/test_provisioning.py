from pathlib import Path
from urllib.parse import quote

import pytest
import requests

from provisioning.__main__ import main
from provisioning.engine import MemoryClient, RestClient, apply, plan
from provisioning.model import ProvisioningError, compile_domain, load_domain, read_yaml

ROOT = Path(__file__).resolve().parents[1]
IA = ROOT / "domains/ia.yaml"
BA = ROOT / "domains/ba.yaml"
ROUTES = ROOT / "routes.example.yaml"


@pytest.fixture
def spec():
    return read_yaml(IA)


def test_dependency_order_and_ownership(spec):
    resources = compile_domain(spec, "stage")
    assert [item.kind for item in resources] == [
        "domain", "product", "catalog", "schema", "schema", "schema",
        "object_store", "resource_pool", "role", "role", "grant", "grant",
        "grant", "grant", "grant", "spark_job",
    ]
    domain, product, catalog, schema = resources[:4]
    assert product.payload["domain_id"] == domain.id
    assert product.payload["product_key"] == "ia.insights"
    assert catalog.payload["product_id"] == product.id
    assert schema.payload["catalog_id"] == catalog.id
    assert schema.payload["name"] == "stage_ia_raw"
    job = resources[-1]
    assert job.payload["object_store_id"] == "aidp-stage-ia-artifacts"
    assert job.payload["resource_pool_id"] == "stage-ia-batch"
    assert job.payload["role_id"] == "aidp-stage-ia-runner"
    assert job.payload["application"] == "s3://aidp-stage-ia-artifacts/jobs/insights.py"


def test_stage_and_prod_are_isolated_for_both_domains(spec):
    ba = read_yaml(BA)
    groups = [compile_domain(domain, env) for domain in (spec, ba) for env in ("stage", "prod")]
    keys = [resource.key for resources in groups for resource in resources]
    assert len(keys) == len(set(keys))
    assert [
        next(resource.payload["max_cores"] for resource in resources if resource.kind == "resource_pool")
        for resources in groups
    ] == [4, 16, 8, 32]


def test_apply_is_create_only_idempotent_and_refuses_drift(spec):
    resources = compile_domain(spec, "stage")
    client = MemoryClient()
    assert apply(plan(resources, client), client) == len(resources)
    assert list(client.resources) == [resource.key for resource in resources]
    assert {change.action for change in plan(resources, client)} == {"unchanged"}
    assert apply(plan(resources, client), client) == 0

    del client.resources[resources[0].key]
    client.resources[resources[1].key]["name"] = "A different name"
    changes = plan(resources, client)
    assert changes[0].action == "create"
    assert changes[1].action == "conflict"
    assert changes[1].differing_fields == ("name",)
    with pytest.raises(ProvisioningError, match="no changes were made"):
        apply(changes, client)
    assert resources[0].key not in client.resources


def test_concurrent_create_must_match_desired_state(spec):
    resource, *_ = compile_domain(spec, "stage")
    client = MemoryClient()
    changes = plan([resource], client)
    client.create(resource)
    assert apply(changes, client) == 0
    client.resources[resource.key]["name"] = "Different name"
    with pytest.raises(ProvisioningError, match="Concurrent create did not match"):
        apply(changes, client)


@pytest.mark.parametrize(("change", "message"), [
    (lambda spec: spec["environments"].pop("prod"), "environments must contain exactly"),
    (lambda spec: spec["environments"]["prod"]["pool_quotas"]["batch"].update(max_cores=0), "positive integer"),
    (lambda spec: spec["spark_jobs"]["insights"].update(pool="missing"), "spark_job.pool"),
    (lambda spec: spec["spark_jobs"]["insights"].update(role="reader"), "Spark job role needs"),
    (lambda spec: spec["spark_jobs"]["insights"].update(application_key="../outside"), "relative object key"),
    (lambda spec: spec["roles"]["reader"]["permissions"][0].update(target="anotherdomain"), "permission.target"),
    (lambda spec: spec["roles"]["reader"]["permissions"][0].update(action="admin"), "permission.action"),
    (lambda spec: spec["object_stores"]["artifacts"].update(versioning="maybe"), "object_store.versioning must be boolean"),
])
def test_invalid_domains_are_rejected(spec, change, message):
    change(spec)
    with pytest.raises(ProvisioningError, match=message):
        compile_domain(spec, "stage")


def test_duplicate_yaml_keys_are_rejected(tmp_path):
    spec = tmp_path / "duplicate.yaml"
    spec.write_text("domain: first\ndomain: second\n", encoding="utf-8")
    with pytest.raises(ProvisioningError, match="must be unique"):
        read_yaml(spec)


@pytest.mark.parametrize(("literal", "versioning"), [
    ("true", True), ("false", False), ("yEs", True), ("nO", False), ("oN", True), ("OfF", False),
])
def test_yaml_boolean_aliases_are_plain_domain_names_and_refs(tmp_path, literal, versioning):
    spec = tmp_path / "yes.yaml"
    source = (IA.read_text(encoding="utf-8").replace("  ia:", "  yes:")
              .replace("artifacts", "no").replace("batch", "on").replace("runner", "off")
              .replace("versioning: true", f"versioning: {literal}"))
    spec.write_text(source, encoding="utf-8")
    resources = load_domain(spec, "stage")
    assert resources[0].id == "stage-yes"
    store = next(item for item in resources if item.kind == "object_store")
    assert store.payload["versioning"] is versioning
    job = resources[-1].payload
    assert job["object_store_id"] == "aidp-stage-yes-no"
    assert job["resource_pool_id"] == "stage-yes-on"
    assert job["role_id"] == "aidp-stage-yes-off"


@pytest.mark.parametrize("command", ["validate", "plan", "apply"])
def test_cli_rejects_copied_spec_with_wrong_domain_key(tmp_path, capsys, command):
    copied = tmp_path / "newdomain.yaml"
    copied.write_bytes(IA.read_bytes())
    flags = ["--spec", str(copied), "--env", "stage"]
    if command == "apply":
        flags.extend(["--remote", "--routes", str(tmp_path / "missing-routes.yaml")])
    assert main([command, *flags]) == 1
    assert "Domain key 'ia' must match the spec filename stem 'newdomain'" in capsys.readouterr().err


def test_cli_defaults_to_offline_plan(monkeypatch, capsys):
    def no_request(*args, **kwargs):
        pytest.fail("offline plan attempted an HTTP request")

    monkeypatch.setattr(requests.Session, "request", no_request)
    assert main(["--spec", str(IA), "--env", "stage"]) == 0
    out = capsys.readouterr().out
    assert "stage offline plan:" in out and "stage-ia-insights" in out
    with pytest.raises(SystemExit) as exc:
        main(["apply", "--spec", str(IA), "--env", "stage"])
    assert exc.value.code == 2


def test_remote_plan_only_reads_and_apply_posts_missing_resources(monkeypatch, capsys):
    resources = compile_domain(read_yaml(IA), "stage")
    routes = read_yaml(ROUTES)
    base = "https://stage.example.test"

    def url(resource, action):
        return base + routes[resource.kind][action].format(id=quote(resource.id, safe=""), environment="stage")

    stored = {url(resources[0], "get"): resources[0].payload}
    posts = []
    reads = []

    class Response:
        def __init__(self, status, payload=None):
            self.status_code = status
            self.payload = payload

        def json(self):
            return self.payload

    def request(session, method, address, *, timeout, allow_redirects, json=None):
        assert session.prepare_request(requests.Request(method, address)).headers["Authorization"] == "Bearer demo-token"
        assert not allow_redirects
        if method == "GET":
            reads.append(address)
            return Response(200, stored[address]) if address in stored else Response(404)
        expected = resources[len(posts) + 1]
        assert method == "POST" and address == url(expected, "create") and json == expected.payload
        stored[url(expected, "get")] = json
        posts.append(address)
        return Response(201)

    monkeypatch.setenv("AIDP_URL", base)
    monkeypatch.setenv("AIDP_TOKEN", "demo-token")
    monkeypatch.setattr(requests.Session, "request", request)
    flags = ["--spec", str(IA), "--env", "stage", "--remote", "--routes", str(ROUTES)]
    assert main(["plan", *flags]) == 0
    assert reads == [url(resource, "get") for resource in resources]
    assert not posts
    assert main(["apply", *flags]) == 0
    assert len(posts) == len(resources) - 1
    assert main(["apply", *flags]) == 0
    assert "Created 0 resources" in capsys.readouterr().out


def test_rest_bearer_token_takes_precedence_over_netrc(tmp_path, monkeypatch):
    base = "https://stage.example.test"
    netrc = tmp_path / "netrc"
    netrc.write_text("machine stage.example.test login netrc-user password netrc-password\n", encoding="utf-8")
    netrc.chmod(0o600)
    monkeypatch.setenv("NETRC", str(netrc))
    request = requests.Request("GET", base)
    with requests.Session() as session:
        assert session.prepare_request(request).headers["Authorization"].startswith("Basic ")

    client = RestClient(base, "demo-token", read_yaml(ROUTES))
    assert client.session.prepare_request(request).headers["Authorization"] == "Bearer demo-token"


def test_rest_errors_do_not_look_like_missing_resources(monkeypatch, spec):
    client = RestClient("https://stage.example.test", "demo-token", read_yaml(ROUTES))

    def unauthorized(*args, **kwargs):
        return type("Response", (), {"status_code": 401})()

    monkeypatch.setattr(requests.Session, "request", unauthorized)
    with pytest.raises(ProvisioningError, match="GET domain stage-ia: HTTP 401"):
        plan(compile_domain(spec, "stage"), client)
