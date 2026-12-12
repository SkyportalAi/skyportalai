"""The list_servers tool of the MCP server."""

import pytest
from mcp_helpers import BASE, FakePortal, call, make_server, save_credential, structured

pytestmark = pytest.mark.anyio

MY_SERVERS = "/api/v1/experiments/my-servers/"
CLUSTERS_URL = f"{BASE}/api/v1/infrastructure/kubernetes/"


async def listed(protocol):
    return structured(await call(make_server(), "list_servers", protocol=protocol))["servers"]


async def test_list_servers_joins_owned_hosts_and_team_clusters(skyportal_home, protocol, requests_mock):
    save_credential("sk_saved")
    FakePortal().route("GET", MY_SERVERS, [
        {"id": "7", "hostname": "gpu-a", "target_kind": "ssh"},
        {"id": "9", "hostname": "prod-k8s", "target_kind": "kubernetes"},
        {"id": "5", "hostname": "ana-laptop", "target_kind": "local"},
    ])
    requests_mock.get(CLUSTERS_URL, json={"clusters": [
        {"id": 9, "name": "prod-k8s", "environment": "Production", "status": "connected"},
        {"id": 12, "name": "team-k8s", "environment": "Dev"},
    ]})
    servers = await listed(protocol)
    assert [s["id"] for s in servers] == [7, 9, 12]
    assert servers[0] == {"id": 7, "name": "gpu-a", "kind": "host", "environment": None, "status": None,
                          "owned": True}
    assert servers[1]["kind"] == "kubernetes" and servers[1]["environment"] == "Production"
    assert servers[1]["status"] == "connected" and servers[1]["owned"] is True
    assert servers[2]["owned"] is False and servers[2]["environment"] == "Dev"


async def test_list_servers_on_an_empty_account(skyportal_home, protocol, requests_mock):
    save_credential("sk_saved")
    FakePortal().route("GET", MY_SERVERS, [])
    requests_mock.get(CLUSTERS_URL, json={"clusters": []})
    assert await listed(protocol) == []


async def test_list_servers_reads_the_list_inside_an_object(skyportal_home, protocol, requests_mock):
    save_credential("sk_saved")
    FakePortal().route("GET", MY_SERVERS, {"servers": [
        {"id": 3, "hostname": "b-box", "target_kind": "ssh", "status": "online"},
        {"id": 2, "hostname": "a-box"},
        "not a server",
        {"hostname": "no-id"},
    ]})
    requests_mock.get(CLUSTERS_URL, json={"clusters": []})
    servers = await listed(protocol)
    assert [(s["name"], s["kind"], s["status"]) for s in servers] == [("a-box", "host", None),
                                                                      ("b-box", "host", "online")]


async def test_list_servers_puts_hosts_before_clusters_then_sorts_by_name(skyportal_home, protocol, requests_mock):
    save_credential("sk_saved")
    FakePortal().route("GET", MY_SERVERS, [{"id": 1, "hostname": "z-host", "target_kind": "ssh"}])
    requests_mock.get(CLUSTERS_URL, json={"clusters": [{"id": 4, "name": "b-k8s"}, {"id": 3, "name": "a-k8s"}]})
    assert [s["name"] for s in await listed(protocol)] == ["z-host", "a-k8s", "b-k8s"]


async def test_list_servers_needs_a_login(skyportal_home, protocol):
    result = await call(make_server(), "list_servers", protocol=protocol)
    assert result.is_error
    assert "Not signed in" in result.content[0].text


async def test_list_servers_accepts_integer_ids_and_rejects_bad_ones(skyportal_home, protocol, requests_mock):
    save_credential("sk_saved")
    FakePortal().route("GET", MY_SERVERS, [
        {"id": 4, "hostname": "int-box", "target_kind": "ssh"},
        {"id": True, "hostname": "bool-box"},
        {"id": "x1", "hostname": "text-box"},
        {"id": "-3", "hostname": "negative-box"},
    ])
    requests_mock.get(CLUSTERS_URL, json={"clusters": []})
    assert [s["id"] for s in await listed(protocol)] == [4]


async def test_list_servers_matches_a_string_kubernetes_id_to_the_cluster(skyportal_home, protocol, requests_mock):
    save_credential("sk_saved")
    FakePortal().route("GET", MY_SERVERS, [{"id": "9", "hostname": "prod-k8s", "target_kind": "kubernetes"}])
    requests_mock.get(CLUSTERS_URL, json={"clusters": [{"id": 9, "name": "prod-k8s", "environment": "Production"}]})
    servers = await listed(protocol)
    assert len(servers) == 1
    assert servers[0]["id"] == 9 and servers[0]["owned"] is True and servers[0]["environment"] == "Production"
