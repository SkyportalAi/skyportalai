"""The connect_kubernetes_cluster tool: one kubeconfig context goes to skyportalai only after the person confirms."""

import mcp.types as types
import pytest
import yaml
from mcp_helpers import BASE, answer_with, call, cancel, decline, make_server, save_credential, structured

from skyportalai.mcp import clusters
from skyportalai.mcp.server import build_server
from skyportalai.mcp.session import SkyportalSession
from skyportalai.mcp.settings import ServerSettings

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
    assert "context 'prod' (https://k8s.example.com:6443)" in answer.asked[0].message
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


async def test_a_form_without_the_pin_sends_nothing(skyportal_home, protocol, monkeypatch, requests_mock):
    write_kubeconfig(skyportal_home, monkeypatch)
    unpinned = clusters.confirmation_form
    monkeypatch.setattr(clusters, "confirmation_form", lambda default_name, shown=None: unpinned(default_name))
    answer = answer_with(name="prod", environment="Dev")
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol, answer=answer)
    assert structured(result)["status"] == "not_sent"
    assert "nothing was sent" in structured(result)["message"]
    assert not requests_mock.called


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


async def test_a_private_server_is_refused_even_for_a_local_skyportalai(
    skyportal_home, protocol, monkeypatch, requests_mock
):
    write_kubeconfig(skyportal_home, monkeypatch, server="https://127.0.0.1:6443")
    local = build_server(ServerSettings(), session=SkyportalSession("http://127.0.0.1:8935"), open_url=lambda url: True)
    answer = answer_with(name="x", environment="Custom")
    result = await call(local, "connect_kubernetes_cluster", {}, protocol=protocol, answer=answer)
    assert answer.asked == [] and structured(result)["status"] == "refused"
    assert "is a private or internal address" in structured(result)["message"]
    assert not requests_mock.called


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


class SwitchingAnswer:
    """A person who answers the form while the kubeconfig's current-context changes under them."""

    def __init__(self, path, **content):
        self.path, self.content, self.asked, self.switched = path, content, [], False

    async def __call__(self, context, params):
        self.asked.append(params)
        if not self.switched:
            self.switched = True
            document = yaml.safe_load(self.path.read_text())
            document["current-context"] = "dev"
            self.path.write_text(yaml.safe_dump(document))
        return types.ElicitResult(action="accept", content=self.content)


async def test_only_the_context_the_form_showed_is_sent(skyportal_home, protocol, monkeypatch, requests_mock):
    write_kubeconfig(skyportal_home, monkeypatch)
    requests_mock.post(URL, json=CREATED, status_code=201)
    answer = SwitchingAnswer(skyportal_home / "config", name="x", environment="Dev")
    requests_mock.post(URL, json=CREATED, status_code=201)
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol, answer=answer)
    assert "'prod'" in answer.asked[0].message
    sent = yaml.safe_load(requests_mock.last_request.json()["kubeconfig"])["current-context"]
    assert f"'{sent}'" in answer.asked[-1].message
    if protocol == "legacy":
        assert sent == "prod"
    assert "dev-token" not in requests_mock.last_request.json()["kubeconfig"] or sent == "dev"
    assert TOKEN not in result.model_dump_json()


async def test_a_server_that_changed_while_the_form_was_open_is_not_sent(
    skyportal_home, protocol, monkeypatch, requests_mock
):
    write_kubeconfig(skyportal_home, monkeypatch)
    requests_mock.post(URL, json=CREATED, status_code=201)
    path = skyportal_home / "config"
    calls = []

    async def answer(context, params):
        calls.append(params)
        if len(calls) == 1:
            document = yaml.safe_load(path.read_text())
            document["clusters"][0]["cluster"]["server"] = "https://elsewhere.example.com"
            path.write_text(yaml.safe_dump(document))
        return types.ElicitResult(action="accept", content={"name": "x", "environment": "Dev"})

    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol, answer=answer)
    if protocol == "legacy":
        assert structured(result)["status"] == "not_sent"
        assert structured(result)["message"] == (
            "The kubeconfig changed while the form was open, so nothing was sent."
        )
        assert not requests_mock.called
    else:
        assert requests_mock.called is (structured(result)["status"] == "connected")


async def test_a_context_removed_while_the_form_was_open_is_not_sent(
    skyportal_home, protocol, monkeypatch, requests_mock
):
    write_kubeconfig(skyportal_home, monkeypatch)
    requests_mock.post(URL, json=CREATED, status_code=201)
    path = skyportal_home / "config"

    async def answer(context, params):
        document = yaml.safe_load(path.read_text())
        document["contexts"] = [c for c in document["contexts"] if c["name"] != "prod"]
        document["current-context"] = "dev"
        path.write_text(yaml.safe_dump(document))
        return types.ElicitResult(action="accept", content={"name": "x", "environment": "Dev"})

    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol, answer=answer)
    if protocol == "legacy":
        assert structured(result)["status"] == "not_sent"
        assert "nothing was sent" in structured(result)["message"]
        assert not requests_mock.called
    else:
        assert requests_mock.called is (structured(result)["status"] == "connected")


async def test_the_form_and_the_result_never_repeat_the_server_userinfo(
    skyportal_home, protocol, monkeypatch, requests_mock
):
    write_kubeconfig(skyportal_home, monkeypatch, server="https://admin:hunter2@k8s.example.com:6443")
    requests_mock.post(URL, json=CREATED, status_code=201)
    answer = answer_with(name="x", environment="Dev")
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol, answer=answer)
    message = answer.asked[0].message
    assert "context 'prod' (https://k8s.example.com:6443)" in message
    assert "hunter2" not in message and "admin:" not in message
    assert "hunter2" not in result.model_dump_json()


async def test_a_loopback_refusal_does_not_repeat_the_userinfo(skyportal_home, protocol, monkeypatch, requests_mock):
    write_kubeconfig(skyportal_home, monkeypatch, server="https://admin:hunter2@127.0.0.1:6443")
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol,
                        answer=answer_with(name="x", environment="Custom"))
    assert structured(result)["status"] == "refused" and "hunter2" not in result.model_dump_json()


async def test_a_credential_in_a_path_field_never_reaches_the_result(
    skyportal_home, protocol, monkeypatch, requests_mock
):
    pem = "-----BEGIN PRIVATE KEY-----\nSECRET-KEY-BODY\n-----END PRIVATE KEY-----\n"
    write_kubeconfig(skyportal_home, monkeypatch, user={"client-certificate-data": "Q0VSVA==", "client-key": pem})
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol,
                        answer=answer_with(name="x", environment="Custom"))
    assert structured(result)["status"] == "refused" and "SECRET-KEY-BODY" not in result.model_dump_json()


SHORT_SECRETS = [
    ("tokenFile", "abcdef.0123456789abcdef"),
    ("tokenFile", "sha256~A1b2C3d4E5f6G7h8I9j0KlMnOpQrStUvWxYz"),
    ("client-key", "MC4CAQAwBQYDK2VwBCIEI/" + "Zk9" * 45),
]


@pytest.mark.parametrize(("field", "secret"), SHORT_SECRETS)
async def test_a_short_secret_in_a_path_field_never_reaches_the_result(
    skyportal_home, protocol, monkeypatch, requests_mock, field, secret
):
    user = {field: secret} | ({"client-certificate-data": "Q0VSVA=="} if field == "client-key" else {})
    write_kubeconfig(skyportal_home, monkeypatch, user=user)
    answer = answer_with(name="x", environment="Custom")
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol, answer=answer)
    assert structured(result)["status"] == "refused"
    assert structured(result)["message"] == f"Can't read the {field} file, which the context prod points to."
    assert secret not in result.model_dump_json() and answer.asked == []


async def test_no_kubeconfig_is_refused(skyportal_home, protocol, monkeypatch, requests_mock):
    monkeypatch.setenv("KUBECONFIG", str(skyportal_home / "missing"))
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol,
                        answer=answer_with(name="x", environment="Custom"))
    assert structured(result)["status"] == "refused" and "No kubeconfig found" in structured(result)["message"]


PRIVATE = "Cluster server URL '{server}' points at a private or internal address and cannot be used."


async def test_the_backends_refusal_reaches_the_model(skyportal_home, protocol, monkeypatch, requests_mock):
    server = "https://admin:hunter2@k8s.example.com:6443"
    write_kubeconfig(skyportal_home, monkeypatch, server=server)
    requests_mock.post(URL, json={"success": False, "error": PRIVATE.format(server=server)}, status_code=400)
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol,
                        answer=answer_with(name="x", environment="Dev"))
    assert structured(result)["status"] == "refused"
    assert structured(result)["message"] == (
        "skyportalai refused the request: " + PRIVATE.format(server="https://k8s.example.com:6443")
    )
    assert "hunter2" not in result.model_dump_json() and "admin:" not in result.model_dump_json()


async def test_a_refusal_that_echoes_the_credentials_is_not_passed_on(
    skyportal_home, protocol, monkeypatch, requests_mock
):
    write_kubeconfig(skyportal_home, monkeypatch)
    requests_mock.post(URL, json={"error": f"Invalid token {TOKEN} for this cluster."}, status_code=400)
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol,
                        answer=answer_with(name="x", environment="Dev"))
    assert structured(result)["status"] == "refused"
    assert structured(result)["message"] == "skyportalai refused the cluster (HTTP 400)."
    assert TOKEN not in result.model_dump_json()


LONG_TOKEN = "".join(chr(97 + (i * 7 + i // 26) % 26) for i in range(900))


@pytest.mark.parametrize(
    "echoed",
    [
        pytest.param(lambda token: f"Invalid token {token}.", id="whole"),
        pytest.param(lambda token: "x" * 490 + token, id="straddles-the-cut"),
        pytest.param(lambda token: f"Bad credential near {token[400:416]} here", id="a-16-character-piece"),
    ],
)
async def test_a_long_token_echoed_anywhere_in_a_refusal_is_not_passed_on(
    skyportal_home, protocol, monkeypatch, requests_mock, echoed
):
    write_kubeconfig(skyportal_home, monkeypatch, user={"token": LONG_TOKEN})
    requests_mock.post(URL, json={"error": echoed(LONG_TOKEN)}, status_code=400)
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol,
                        answer=answer_with(name="x", environment="Dev"))
    assert structured(result)["message"] == "skyportalai refused the cluster (HTTP 400)."
    assert LONG_TOKEN[400:416] not in result.model_dump_json()


async def test_a_refusal_without_text_names_the_status(skyportal_home, protocol, monkeypatch, requests_mock):
    write_kubeconfig(skyportal_home, monkeypatch)
    requests_mock.post(URL, json={"detail": "nope"}, status_code=422)
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol,
                        answer=answer_with(name="x", environment="Dev"))
    assert structured(result) == {
        "status": "refused", "message": "skyportalai refused the cluster (HTTP 422).",
        "cluster_id": None, "name": None, "environment": None, "connection_verified": None,
    }


async def test_a_server_error_is_still_a_tool_error(skyportal_home, protocol, monkeypatch, requests_mock):
    write_kubeconfig(skyportal_home, monkeypatch)
    requests_mock.post(URL, json={"error": "boom"}, status_code=500)
    result = await call(make_server(), "connect_kubernetes_cluster", {}, protocol=protocol,
                        answer=answer_with(name="x", environment="Dev"))
    assert result.is_error
