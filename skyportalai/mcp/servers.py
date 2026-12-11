"""The `list_servers` tool: the hosts and Kubernetes clusters SARA can work on."""

from typing import Any, Literal

import anyio
from mcp.server.mcpserver import Context
from pydantic import BaseModel

from ..types import KubernetesCluster
from .server import app_state
from .session import SkyportalSession, skyportal_errors


class ServerInfo(BaseModel):
    id: int
    name: str
    kind: Literal["host", "kubernetes"]
    environment: str | None
    status: str | None
    owned: bool


class ServerList(BaseModel):
    servers: list[ServerInfo]


def _items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("data", "items", "servers"):
            value = payload.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    return []


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _server_id(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isascii() and value.isdigit():
        return int(value)
    return None


def _owned(item: dict[str, Any], clusters: dict[int, KubernetesCluster]) -> ServerInfo | None:
    server_id, name = _server_id(item.get("id")), _text(item.get("hostname"))
    target_kind = item.get("target_kind")
    if server_id is None or name is None or target_kind == "local":
        return None
    if target_kind != "kubernetes":
        return ServerInfo(
            id=server_id, name=name, kind="host", environment=None, status=_text(item.get("status")), owned=True
        )
    cluster = clusters.get(server_id)
    return ServerInfo(
        id=server_id,
        name=name,
        kind="kubernetes",
        environment=cluster.environment if cluster else None,
        status=_text(cluster.status if cluster else item.get("status")),
        owned=True,
    )


def _team_cluster(cluster: KubernetesCluster) -> ServerInfo:
    return ServerInfo(
        id=cluster.id,
        name=cluster.name,
        kind="kubernetes",
        environment=cluster.environment,
        status=cluster.status or None,
        owned=False,
    )


def _collect(session: SkyportalSession) -> list[ServerInfo]:
    with session.api() as api:
        clusters = {cluster.id: cluster for cluster in api.kubernetes.list()}
        mine = [info for item in _items(session.portal().servers()) if (info := _owned(item, clusters))]
    owned_ids = {info.id for info in mine if info.kind == "kubernetes"}
    team = [_team_cluster(cluster) for cluster in clusters.values() if cluster.id not in owned_ids]
    return sorted(mine + team, key=lambda info: (info.kind != "host", info.name.lower()))


async def list_servers(ctx: Context) -> ServerList:
    """List the hosts and Kubernetes clusters SARA can work on, to scope a question to one of them."""
    session = app_state(ctx).session
    with skyportal_errors(session):
        servers = await anyio.to_thread.run_sync(_collect, session)
    return ServerList(servers=servers)
