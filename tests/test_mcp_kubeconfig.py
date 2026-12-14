"""Reading one context out of a kubeconfig. Every path is under tmp_path: the real ~/.kube/config is never read."""

import base64
import os
from pathlib import Path

import pytest
import yaml

from skyportalai.mcp.kubeconfig import KubeconfigRefused, extract_context, kubeconfig_paths

SERVER = "https://k8s.example.com:6443"


def kubeconfig(path: Path, contexts=("prod", "dev"), current="prod", server=SERVER, cluster="c", user=None):
    user = user or {"token": "tok"}
    document = {
        "apiVersion": "v1",
        "kind": "Config",
        "current-context": current,
        "clusters": [{"name": f"{cluster}-{name}", "cluster": {"server": server}} for name in contexts],
        "users": [{"name": f"u-{name}", "user": dict(user)} for name in contexts],
        "contexts": [
            {"name": name, "context": {"cluster": f"{cluster}-{name}", "user": f"u-{name}"}} for name in contexts
        ],
    }
    if current is None:
        del document["current-context"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document))
    return document


def flat(result):
    return yaml.safe_load(result.kubeconfig)


def test_keeps_only_the_current_context(tmp_path):
    path = tmp_path / "config"
    kubeconfig(path)
    result = extract_context([path])
    document = flat(result)
    assert result.context == "prod" and result.server == SERVER
    assert document["current-context"] == "prod"
    assert [item["name"] for item in document["contexts"]] == ["prod"]
    assert [item["name"] for item in document["clusters"]] == ["c-prod"]
    assert [item["name"] for item in document["users"]] == ["u-prod"]
    assert extract_context([path], "dev").context == "dev"


def test_keeps_the_namespace_of_the_context(tmp_path):
    path = tmp_path / "config"
    document = kubeconfig(path)
    document["contexts"][0]["context"]["namespace"] = "serving"
    path.write_text(yaml.safe_dump(document))
    assert flat(extract_context([path]))["contexts"][0]["context"]["namespace"] == "serving"


def test_inlines_files_relative_to_the_kubeconfig(tmp_path):
    folder = tmp_path / "kube"
    (folder / "certs").mkdir(parents=True)
    (folder / "certs" / "ca.crt").write_bytes(b"CA")
    (folder / "certs" / "client.crt").write_bytes(b"CERT")
    (folder / "certs" / "client.key").write_bytes(b"KEY")
    document = kubeconfig(folder / "config", user={"client-certificate": "certs/client.crt",
                                                   "client-key": "certs/client.key"})
    document["clusters"][0]["cluster"]["certificate-authority"] = "certs/ca.crt"
    (folder / "config").write_text(yaml.safe_dump(document))
    result = flat(extract_context([folder / "config"]))
    cluster, user = result["clusters"][0]["cluster"], result["users"][0]["user"]
    assert cluster["certificate-authority-data"] == base64.b64encode(b"CA").decode()
    assert "certificate-authority" not in cluster
    assert user["client-certificate-data"] == base64.b64encode(b"CERT").decode()
    assert user["client-key-data"] == base64.b64encode(b"KEY").decode()
    assert "client-key" not in user and "client-certificate" not in user


def test_reads_the_token_file(tmp_path):
    (tmp_path / "token").write_text("tok-from-file\n")
    kubeconfig(tmp_path / "config", user={"tokenFile": "token"})
    user = flat(extract_context([tmp_path / "config"]))["users"][0]["user"]
    assert user["token"] == "tok-from-file" and "tokenFile" not in user


@pytest.mark.parametrize("user", [{"exec": {"command": "aws"}}, {"auth-provider": {"name": "gcp"}}])
def test_refuses_plugins_that_only_run_here(tmp_path, user):
    kubeconfig(tmp_path / "config", user=user | {"token": "tok"})
    with pytest.raises(KubeconfigRefused, match="only runs on this machine"):
        extract_context([tmp_path / "config"])


INTERNAL = "is a private or internal address"

INTERNAL_SERVERS = [
    "https://localhost:6443",
    "https://kind.localhost:6443",
    "https://[::1]:6443",
    "https://127.0.0.1:6443",
    "https://localhost.:6443",
    "https://0.0.0.0:6443",
    "https://[::]:6443",
    "https://kubernetes.docker.internal:6443",
    "https://10.0.0.5:6443",
    "https://192.168.1.10:6443",
    "https://172.16.0.1:6443",
    "https://169.254.169.254",
    "https://100.64.0.1:6443",
    "https://[fd00::1]:6443",
    "https://[::ffff:10.0.0.1]:6443",
    "https://127.1:6443",
    "https://2130706433:6443",
    "https://0x7f.1:6443",
    "https://k8s.local:6443",
    "https://api.cluster.internal:6443",
    "https://localhost.localdomain:6443",
    "https://LOCALHOST:6443",
]


@pytest.mark.parametrize("server", INTERNAL_SERVERS)
def test_refuses_servers_the_backend_always_refuses(tmp_path, server):
    kubeconfig(tmp_path / "config", server=server)
    with pytest.raises(KubeconfigRefused, match=INTERNAL):
        extract_context([tmp_path / "config"])


@pytest.mark.parametrize("server", ["http://k8s.example.com:6443", "k8s.example.com:6443", "HTTP://k8s.example.com"])
def test_refuses_servers_that_are_not_https(tmp_path, server):
    kubeconfig(tmp_path / "config", server=server)
    with pytest.raises(KubeconfigRefused, match="doesn't use https://"):
        extract_context([tmp_path / "config"])


def test_refuses_a_cluster_with_a_proxy_url(tmp_path):
    document = kubeconfig(tmp_path / "config")
    document["clusters"][0]["cluster"]["proxy-url"] = "http://proxy.example.com:3128"
    (tmp_path / "config").write_text(yaml.safe_dump(document))
    with pytest.raises(KubeconfigRefused) as refused:
        extract_context([tmp_path / "config"])
    assert str(refused.value) == (
        "The cluster c-prod sets a proxy-url, which skyportalai doesn't support. "
        "Point its server at a public API endpoint instead."
    )


@pytest.mark.parametrize(
    "server", ["https://k8s.example.com:6443", "https://8.8.8.8:6443", "https://[2001:4860:4860::8888]:6443"]
)
def test_keeps_public_servers(tmp_path, server):
    kubeconfig(tmp_path / "config", server=server)
    assert extract_context([tmp_path / "config"]).server == server


def test_the_internal_refusal_does_not_repeat_the_userinfo(tmp_path):
    kubeconfig(tmp_path / "config", server="https://admin:hunter2@127.0.0.1:6443")
    with pytest.raises(KubeconfigRefused) as refused:
        extract_context([tmp_path / "config"])
    assert str(refused.value).startswith("The API server https://127.0.0.1:6443 is a private or internal address")
    assert "hunter2" not in str(refused.value) and "admin:" not in str(refused.value)


def test_the_scheme_refusal_does_not_repeat_the_userinfo(tmp_path):
    kubeconfig(tmp_path / "config", server="http://admin:hunter2@k8s.example.com:6443")
    with pytest.raises(KubeconfigRefused) as refused:
        extract_context([tmp_path / "config"])
    assert "hunter2" not in str(refused.value) and "admin:" not in str(refused.value)


PEM = "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkq\n-----END PRIVATE KEY-----\n"


@pytest.mark.parametrize("value", [PEM, "x" * 300, "s3cr3t\ntoken"])
def test_a_path_field_that_is_not_a_path_is_not_echoed(tmp_path, value):
    kubeconfig(tmp_path / "config", user={"client-certificate-data": "Q0VSVA==", "client-key": value})
    with pytest.raises(KubeconfigRefused) as refused:
        extract_context([tmp_path / "config"])
    assert str(refused.value) == "Can't read the client-key file, which the context prod points to."


def test_a_token_in_token_file_is_not_echoed_when_it_is_not_a_path(tmp_path):
    token = "eyJ" + "a" * 400
    kubeconfig(tmp_path / "config", user={"tokenFile": token})
    with pytest.raises(KubeconfigRefused) as refused:
        extract_context([tmp_path / "config"])
    assert token not in str(refused.value) and "the tokenFile file" in str(refused.value)


def test_a_missing_path_names_the_field_and_never_the_value(tmp_path):
    kubeconfig(tmp_path / "config", user={"tokenFile": "missing-token"})
    with pytest.raises(KubeconfigRefused) as refused:
        extract_context([tmp_path / "config"])
    assert str(refused.value) == "Can't read the tokenFile file, which the context prod points to."
    assert "missing-token" not in str(refused.value) and str(tmp_path) not in str(refused.value)


SHORT_SECRETS = ["abcdef.0123456789abcdef", "sha256~A1b2C3d4E5f6G7h8I9j0KlMnOpQrStUvWxYz", "dop_v1_" + "a1" * 32]


@pytest.mark.parametrize("secret", SHORT_SECRETS)
def test_a_short_token_in_token_file_is_not_echoed(tmp_path, secret):
    kubeconfig(tmp_path / "config", user={"tokenFile": secret})
    with pytest.raises(KubeconfigRefused) as refused:
        extract_context([tmp_path / "config"])
    assert str(refused.value) == "Can't read the tokenFile file, which the context prod points to."


def test_a_short_base64_key_in_client_key_is_not_echoed(tmp_path):
    secret = base64.b64encode(b"-----BEGIN PRIVATE KEY-----" + bytes(range(60, 100))).decode()[:160] + "/Ab"
    kubeconfig(tmp_path / "config", user={"client-certificate-data": "Q0VSVA==", "client-key": secret})
    with pytest.raises(KubeconfigRefused) as refused:
        extract_context([tmp_path / "config"])
    assert str(refused.value) == "Can't read the client-key file, which the context prod points to."


def test_refuses_a_context_without_credentials(tmp_path):
    kubeconfig(tmp_path / "config", user={"client-certificate-data": "Q0VSVA=="})
    with pytest.raises(KubeconfigRefused, match="has no token or client certificate"):
        extract_context([tmp_path / "config"])


def test_accepts_a_username_with_a_password(tmp_path):
    kubeconfig(tmp_path / "config", user={"username": "ana", "password": "pw"})
    assert extract_context([tmp_path / "config"]).context == "prod"


def test_first_file_wins(tmp_path):
    kubeconfig(tmp_path / "a", contexts=("x",), current="x", server="https://a.example.com")
    kubeconfig(tmp_path / "b", contexts=("x", "y"), current="y", server="https://b.example.com")
    assert extract_context([tmp_path / "a", tmp_path / "b"]).server == "https://a.example.com"
    assert extract_context([tmp_path / "a", tmp_path / "b"]).context == "x"
    assert extract_context([tmp_path / "a", tmp_path / "b"], "y").server == "https://b.example.com"


def test_the_first_file_that_sets_a_current_context_decides(tmp_path):
    kubeconfig(tmp_path / "a", contexts=("x",), current=None)
    kubeconfig(tmp_path / "b", contexts=("y",), current="y")
    assert extract_context([tmp_path / "a", tmp_path / "b"]).context == "y"


def test_names_a_missing_file(tmp_path):
    document = kubeconfig(tmp_path / "config")
    document["clusters"][0]["cluster"]["certificate-authority"] = "certs/ca.crt"
    (tmp_path / "config").write_text(yaml.safe_dump(document))
    with pytest.raises(KubeconfigRefused, match="the certificate-authority file") as refused:
        extract_context([tmp_path / "config"])
    assert "prod" in str(refused.value)
    assert "ca.crt" not in str(refused.value) and "certs/" not in str(refused.value)


def test_skips_an_entry_whose_name_is_not_a_string(tmp_path):
    document = kubeconfig(tmp_path / "config")
    for section in ("clusters", "users", "contexts"):
        document[section].append({"name": ["not", "a", "name"]})
    (tmp_path / "config").write_text(yaml.safe_dump(document))
    assert extract_context([tmp_path / "config"]).context == "prod"


def test_names_a_context_that_does_not_exist(tmp_path):
    kubeconfig(tmp_path / "config")
    with pytest.raises(KubeconfigRefused, match="staging"):
        extract_context([tmp_path / "config"], "staging")


def test_needs_a_context(tmp_path):
    kubeconfig(tmp_path / "config", current=None)
    with pytest.raises(KubeconfigRefused, match="There is no current context. Pass the context name."):
        extract_context([tmp_path / "config"])


def test_no_file_found_lists_where_it_looked(tmp_path):
    with pytest.raises(KubeconfigRefused, match="No kubeconfig found") as refused:
        extract_context([tmp_path / "nope"])
    assert str(tmp_path / "nope") in str(refused.value)


def test_a_file_that_does_not_parse_never_leaks_its_content(tmp_path):
    path = tmp_path / "config"
    path.write_text("clusters: [\nusers: token: SECRET-TOKEN-XYZ\n  - bad: : :\n")
    with pytest.raises(KubeconfigRefused) as refused:
        extract_context([path])
    assert str(path) in str(refused.value) and "SECRET-TOKEN-XYZ" not in str(refused.value)
    assert refused.value.__cause__ is None and refused.value.__suppress_context__


def test_a_file_that_is_not_a_mapping_is_refused(tmp_path):
    (tmp_path / "config").write_text("- just\n- a list\n")
    with pytest.raises(KubeconfigRefused, match="Can't read"):
        extract_context([tmp_path / "config"])


def test_paths_come_from_kubeconfig_without_the_empty_entries(tmp_path):
    environ = {"KUBECONFIG": os.pathsep.join(["", str(tmp_path / "a"), "", str(tmp_path / "b")])}
    assert kubeconfig_paths(environ) == [tmp_path / "a", tmp_path / "b"]


def test_paths_default_to_the_kube_config_in_home():
    assert kubeconfig_paths({}) == [Path.home() / ".kube" / "config"]
