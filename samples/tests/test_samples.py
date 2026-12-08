"""Unit tests for the AIDP samples (no Docker stack needed): access rules, redaction, prompts, chat client."""
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "access")]
import aidp  # noqa: E402
import build_access  # noqa: E402

CFG = {"groups": {"aidp-break-glass": ["admin"]},
       "users": {"alice": {"llm": {"local": True, "online": True}},
                 "bob-x": {"groups": ["dbx-fdl-viewer-staging"], "llm": {"local": True, "online": False}}}}


def test_sandbox_name_is_safe_identifier():
    assert aidp.sandbox("bob-x") == "sandbox_bob_x"
    assert aidp.sandbox("Alice") == "sandbox_alice"


def test_groups_include_every_user_and_extra_groups():
    g = build_access.groups(CFG)
    assert g["aidp-sample-user"] == ["alice", "bob-x"]
    assert g["dbx-fdl-viewer-staging"] == ["bob-x"]
    assert g["aidp-break-glass"] == ["admin"]


def test_each_user_owns_only_their_sandbox():
    r = build_access.rules(CFG)
    owners = {(s.get("user"), s.get("schema")) for s in r["schemas"] if s.get("owner") and "user" in s}
    assert owners == {("alice", "sandbox_alice"), ("bob-x", "sandbox_bob_x")}
    assert r["schemas"][-1] == {"owner": False}
    assert r["tables"][-1] == {"privileges": []}
    assert r["catalogs"][-1] == {"allow": "none"}


def test_federated_crm_is_read_only_and_email_masked():
    crm = [t for t in build_access.rules(CFG)["tables"] if t.get("catalog") == "postgresql"]
    assert len(crm) == 1 and crm[0]["privileges"] == ["SELECT"]
    assert crm[0]["columns"][0]["name"] == "email" and "mask" in crm[0]["columns"][0]


def test_llm_functions_granted_to_sample_users():
    fn = [f for f in build_access.rules(CFG)["functions"] if f.get("catalog") == "llm"]
    assert fn and "aidp-sample-user" in fn[0]["group"] and fn[0]["privileges"] == ["EXECUTE"]


def test_committed_rules_are_up_to_date():
    for path, text in build_access.render(build_access.load()).items():
        assert path.read_text() == text, f"{path.name} is stale: run samples/access/build_access.py"


@pytest.mark.parametrize("text,expected,n", [
    ("mail jo.doe@corp.com now", "mail <email> now", 1),
    ("ssn 123-45-6789", "ssn <ssn>", 1),
    ("card 4111 1111 1111 1111", "card <card>", 1),
    ("masked ***@example.com", "masked ***@example.com", 0),
])
def test_redact(text, expected, n):
    assert aidp.redact(text) == (expected, n)


def test_messages_ground_only_with_context():
    assert "AIDP data" not in aidp.messages("q", None)[0]["content"]
    assert "AIDP data:\nrows" in aidp.messages("q", "rows")[0]["content"]


class _Resp:
    status_code = 200

    @staticmethod
    def json():
        return {"choices": [{"message": {"content": " hi "}}]}


@pytest.mark.parametrize("provider,header,suffix", [("openai", "Authorization", ""), ("azure", "api-key", "?api-version=")])
def test_chat_auth_by_provider(monkeypatch, provider, header, suffix):
    seen = {}

    def post(url, json, headers, timeout):
        seen.update(url=url, headers=headers, body=json)
        return _Resp()

    monkeypatch.setattr(aidp.requests, "post", post)
    assert aidp.chat("https://x/v1/", "m", [], api_key="k", provider=provider) == "hi"
    assert header in seen["headers"] and seen["url"].startswith("https://x/v1/chat/completions" + suffix)
    assert seen["body"]["model"] == "m"


def test_users_mapping_to_same_sandbox_are_rejected():
    with pytest.raises(SystemExit):
        build_access.rules({"users": {"bob-x": {}, "bob_x": {}}})


def test_trino_auth_per_user_and_https_only(monkeypatch):
    monkeypatch.setenv("TRINO_PASSWORD", "shared")
    monkeypatch.setenv("TRINO_PASSWORD_ADMIN", "adminpw")
    monkeypatch.setattr(aidp, "TRINO_URL", "https://trino.example")
    assert aidp._trino_auth("admin") == ("admin", "adminpw")
    assert aidp._trino_auth("bob-x") == ("bob-x", "shared")
    monkeypatch.setattr(aidp, "TRINO_URL", "http://trino.example")
    with pytest.raises(SystemExit):
        aidp._trino_auth("bob")
