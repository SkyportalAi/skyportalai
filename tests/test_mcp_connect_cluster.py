"""The connect_kubernetes_cluster tool: one kubeconfig context goes to skyportalai only after the person confirms."""

import pytest
import yaml
from mcp_helpers import BASE, answer_with, call, cancel, decline, make_server, save_credential, structured

pytestmark = pytest.mark.anyio

URL = f"{BASE}/api/v1/infrastructure/kubernetes/"
TOKEN = "secret-token-123"
CREATED = {"success": True, "cluster": {"id": 31, "name": "prod-gpu", "environment": "Production",
                                        "status": "connected", "connection_verified": True}}


def write_kubeconfig(tmp_path, monkeypatch, user=None, server="https://k8s.example.com:6443"):
    user = user or {"token": TOKEN}
    document = {
        "apiVersion": "v1",
        "kind": "Config",
        "current-context": "prod",
        "clusters": [{"name": name, "cluster": {"server": server}} for name in ("c-prod", "c-dev")],
        "users": [{"name": "u-prod", "user": user}, {"name": "u-dev", "user": {"token": "dev-token"}}],
        "contexts": [{"name": "prod", "context": {"cluster": "c-prod", "user": "u-prod"}},
                     {"name": "dev", "context": {"cluster": "c-dev", "user": "u-dev"}}],
    }
    path = tmp_path / "config"
    path.write_text(yaml.safe_dump(document))
    monkeypatch.setenv("KUBECONFIG", str(path))
    save_credential("sk_saved")


async def test_connect_sends_one_context_after_the_person_confirms(
    skyportal_home, protocol, monkeypatch, requests_mock
):
    write_kubeconfig(skyportal_home, monkeypatch)
    requests_mock.post(URL, json=CREATED, status_code=201)
    answer = answer_with(name="prod-gpu", environment="Production")
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol, answer=answer)
    body = requests_mock.last_request.json()
    assert body["name"] == "prod-gpu" and body["environment"] == "Production"
    assert [c["name"] for c in yaml.safe_load(body["kubeconfig"])["contexts"]] == ["prod"]
    assert TOKEN in body["kubeconfig"] and "dev-token" not in body["kubeconfig"]
    assert structured(result)["status"] == "connected" and structured(result)["cluster_id"] == 31
    assert structured(result)["connection_verified"] is True
    assert TOKEN not in result.model_dump_json()
    assert "https://k8s.example.com:6443" in answer.asked[0].message
    assert answer.asked[0].requested_schema["properties"]["name"]["default"] == "prod"
    assert answer.asked[0].requested_schema["properties"]["environment"]["default"] == "Custom"


async def test_the_name_argument_is_the_default_of_the_form(skyportal_home, protocol, monkeypatch, requests_mock):
    write_kubeconfig(skyportal_home, monkeypatch)
    requests_mock.post(URL, json=CREATED, status_code=201)
    answer = answer_with(name="prod-gpu", environment="Production")
    await call(make_server(), "connect_kubernetes_cluster", {"context": "dev", "name": "my-dev"},
               protocol=protocol, answer=answer)
    assert answer.asked[0].requested_schema["properties"]["name"]["default"] == "my-dev"
    assert yaml.safe_load(requests_mock.last_request.json()["kubeconfig"])["current-context"] == "dev"


async def test_an_emptied_name_falls_back_to_the_default(skyportal_home, protocol, monkeypatch, requests_mock):
    write_kubeconfig(skyportal_home, monkeypatch)
    requests_mock.post(URL, json=CREATED, status_code=201)
    await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol,
               answer=answer_with(name="  ", environment="Dev"))
    assert requests_mock.last_request.json()["name"] == "prod"


async def test_closing_the_form_sends_nothing(skyportal_home, protocol, monkeypatch, requests_mock):
    write_kubeconfig(skyportal_home, monkeypatch)
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol, answer=cancel())
    assert structured(result)["status"] == "not_sent" and "Nothing was sent." in structured(result)["message"]
    assert not requests_mock.called


async def test_declining_the_form_sends_nothing(skyportal_home, protocol, monkeypatch, requests_mock):
    write_kubeconfig(skyportal_home, monkeypatch)
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol, answer=decline())
    assert structured(result)["status"] == "not_sent"
    assert not requests_mock.called


async def test_a_client_without_forms_sends_nothing(skyportal_home, protocol, monkeypatch, requests_mock):
    write_kubeconfig(skyportal_home, monkeypatch)
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol)
    assert structured(result)["status"] == "not_sent" and "can't show forms" in structured(result)["message"]
    assert not requests_mock.called


async def test_an_exec_context_is_refused_without_asking(skyportal_home, protocol, monkeypatch, requests_mock):
    write_kubeconfig(skyportal_home, monkeypatch, user={"exec": {"command": "aws"}})
    answer = answer_with(name="x", environment="Custom")
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol, answer=answer)
    assert answer.asked == []
    assert structured(result)["status"] == "refused" and "exec" in structured(result)["message"]
    assert not requests_mock.called


async def test_a_loopback_server_is_refused_for_a_remote_skyportalai(
    skyportal_home, protocol, monkeypatch, requests_mock
):
    write_kubeconfig(skyportal_home, monkeypatch, server="https://127.0.0.1:6443")
    answer = answer_with(name="x", environment="Custom")
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol, answer=answer)
    assert answer.asked == [] and structured(result)["status"] == "refused"
    assert "only reachable from this machine" in structured(result)["message"]


async def test_a_malformed_kubeconfig_never_leaks_into_the_result(
    skyportal_home, protocol, monkeypatch, requests_mock
):
    path = skyportal_home / "config"
    path.write_text(f"clusters: [\nusers: token: {TOKEN}\n  - bad: : :\n")
    monkeypatch.setenv("KUBECONFIG", str(path))
    save_credential("sk_saved")
    answer = answer_with(name="x", environment="Custom")
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol, answer=answer)
    assert answer.asked == [] and structured(result)["status"] == "refused"
    assert str(path) in structured(result)["message"]
    assert TOKEN not in result.model_dump_json()
    assert not requests_mock.called


async def test_no_kubeconfig_is_refused(skyportal_home, protocol, monkeypatch, requests_mock):
    monkeypatch.setenv("KUBECONFIG", str(skyportal_home / "missing"))
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol,
                        answer=answer_with(name="x", environment="Custom"))
    assert structured(result)["status"] == "refused" and "No kubeconfig found" in structured(result)["message"]
