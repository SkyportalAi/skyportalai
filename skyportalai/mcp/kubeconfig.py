"""Read a kubeconfig, keep one context with its credentials inlined, and never repeat what the file holds in an error."""

import base64
import ipaddress
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from .._client import describe_base_url

NO_CURRENT_CONTEXT = "There is no current context. Pass the context name."
PLUGIN_USER = (
    "The context {name} signs in with an exec or auth-provider plugin, which only runs on this machine, "
    "so skyportalai can't use it. Use a context with a token or a client certificate, "
    "or connect the cluster from the skyportalai site."
)
NO_CREDENTIALS = "The context {name} has no token or client certificate skyportalai can use."
LOOPBACK = "The API server {server} is only reachable from this machine. skyportalai connects from the cloud, so it can't reach it."  # noqa: E501


class KubeconfigRefused(Exception):
    """Why a context can't be sent. The text is safe to show: it names files, contexts and fields, never their content."""  # noqa: E501


class EntryMissing(KubeconfigRefused):
    """A context, cluster or user the kubeconfig doesn't have."""


@dataclass(frozen=True)
class ClusterContext:
    context: str
    server: str
    kubeconfig: str


@dataclass(frozen=True)
class _Entry:
    body: dict[str, Any]
    folder: Path


@dataclass
class _Merged:
    clusters: dict[str, _Entry]
    users: dict[str, _Entry]
    contexts: dict[str, _Entry]
    current_context: str | None


def kubeconfig_paths(environ: Mapping[str, str] = os.environ) -> list[Path]:
    entries = [Path(part) for part in environ.get("KUBECONFIG", "").split(os.pathsep) if part]
    return entries or [Path.home() / ".kube" / "config"]


def _load(path: Path) -> dict[str, Any]:
    try:
        document = yaml.safe_load(path.read_bytes())
    except (OSError, yaml.YAMLError, ValueError):
        raise KubeconfigRefused(f"Can't read {path} as a kubeconfig.") from None
    if document is None:
        return {}
    if not isinstance(document, dict):
        raise KubeconfigRefused(f"Can't read {path} as a kubeconfig.")
    return document


def _named(document: dict[str, Any], section: str, key: str, folder: Path, into: dict[str, _Entry]) -> None:
    items = document.get(section)
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or "name" not in item or item["name"] in into:
            continue
        body = item.get(key)
        into[item["name"]] = _Entry(body if isinstance(body, dict) else {}, folder)


def _merge(paths: list[Path]) -> _Merged:
    merged = _Merged({}, {}, {}, None)
    read_any = False
    for path in paths:
        if not path.is_file():
            continue
        read_any = True
        document = _load(path)
        _named(document, "clusters", "cluster", path.parent, merged.clusters)
        _named(document, "users", "user", path.parent, merged.users)
        _named(document, "contexts", "context", path.parent, merged.contexts)
        current = document.get("current-context")
        if merged.current_context is None and isinstance(current, str) and current:
            merged.current_context = current
    if not read_any:
        raise KubeconfigRefused(f"No kubeconfig found (looked at {', '.join(str(p) for p in paths)}).")
    return merged


def shown(server: str) -> str:
    """The API server URL without userinfo, for every text the person or the model reads."""
    try:
        return describe_base_url(server)[0]
    except ValueError:
        return "the API server"


def _host(server: str) -> str:
    try:
        return (urlsplit(server if "://" in server else "//" + server).hostname or "").lower().rstrip(".")
    except ValueError:
        return server.strip().lower().rstrip(".")


def _is_loopback(server: str) -> bool:
    host = _host(server)
    if host == "localhost" or host.endswith((".localhost", ".docker.internal")):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


def _cannot_be_a_path(value: Any) -> bool:
    if not isinstance(value, str) or "\n" in value or "\0" in value or "-----BEGIN" in value:
        return True
    return any(len(part.encode("utf-8", "replace")) > 255 for part in value.replace("\\", "/").split("/"))


def _unreadable(entry: _Entry, field: str, value: Any, name: str) -> KubeconfigRefused:
    if _cannot_be_a_path(value):
        return KubeconfigRefused(f"Can't read the {field} file, which the context {name} points to.")
    path = Path(value)
    path = path if path.is_absolute() else entry.folder / path
    return KubeconfigRefused(f"Can't read {path}, which the context {name} points to.")


def _file_bytes(entry: _Entry, field: str, value: Any, name: str) -> bytes:
    if _cannot_be_a_path(value):
        raise _unreadable(entry, field, value, name)
    path = Path(value)
    path = path if path.is_absolute() else entry.folder / path
    try:
        return path.read_bytes()
    except (OSError, ValueError):
        raise _unreadable(entry, field, value, name) from None


def _inline(entry: _Entry, body: dict[str, Any], field: str, name: str) -> dict[str, Any]:
    """`body` with a file field (such as client-key) replaced by its base64 `-data` twin."""
    result = dict(body)
    path = result.pop(field, None)
    if path and not result.get(f"{field}-data"):
        result[f"{field}-data"] = base64.b64encode(_file_bytes(entry, field, path, name)).decode("ascii")
    return result


def _token_from_file(entry: _Entry, body: dict[str, Any], name: str) -> dict[str, Any]:
    result = dict(body)
    path = result.pop("tokenFile", None)
    if path and not result.get("token"):
        try:
            result["token"] = _file_bytes(entry, "tokenFile", path, name).decode("utf-8").strip()
        except UnicodeDecodeError:
            raise _unreadable(entry, "tokenFile", path, name) from None
    return result


def _has_credentials(user: dict[str, Any]) -> bool:
    certificate = user.get("client-certificate") or user.get("client-certificate-data")
    key = user.get("client-key") or user.get("client-key-data")
    return bool(
        user.get("token")
        or user.get("tokenFile")
        or (certificate and key)
        or (user.get("username") and user.get("password"))
    )


def _lookup(table: dict[str, _Entry], kind: str, name: Any) -> _Entry:
    if name not in table:
        raise EntryMissing(f"The {kind} {name} is not in the kubeconfig.")
    return table[name]


def extract_context(
    paths: list[Path], context: str | None = None, *, allow_loopback: bool = False
) -> ClusterContext:
    merged = _merge(paths)
    name = context or merged.current_context
    if not name:
        raise KubeconfigRefused(NO_CURRENT_CONTEXT)
    context_entry = _lookup(merged.contexts, "context", name)
    cluster_entry = _lookup(merged.clusters, "cluster", context_entry.body.get("cluster"))
    user_name = context_entry.body.get("user")
    user_entry = _lookup(merged.users, "user", user_name) if user_name else _Entry({}, context_entry.folder)

    if "exec" in user_entry.body or "auth-provider" in user_entry.body:
        raise KubeconfigRefused(PLUGIN_USER.format(name=name))
    if not _has_credentials(user_entry.body):
        raise KubeconfigRefused(NO_CREDENTIALS.format(name=name))
    server = cluster_entry.body.get("server")
    if not isinstance(server, str) or not server:
        raise KubeconfigRefused(f"The cluster {context_entry.body.get('cluster')} has no server address.")
    if not allow_loopback and _is_loopback(server):
        raise KubeconfigRefused(LOOPBACK.format(server=shown(server)))

    cluster = _inline(cluster_entry, cluster_entry.body, "certificate-authority", name)
    user = _token_from_file(user_entry, user_entry.body, name)
    user = _inline(user_entry, _inline(user_entry, user, "client-certificate", name), "client-key", name)
    context_body = {"cluster": context_entry.body["cluster"], "user": user_name}
    if context_entry.body.get("namespace"):
        context_body["namespace"] = context_entry.body["namespace"]
    document = {
        "apiVersion": "v1",
        "kind": "Config",
        "current-context": name,
        "clusters": [{"name": context_entry.body["cluster"], "cluster": cluster}],
        "users": [{"name": user_name, "user": user}],
        "contexts": [{"name": name, "context": context_body}],
        "preferences": {},
    }
    return ClusterContext(context=name, server=server, kubeconfig=yaml.safe_dump(document, sort_keys=False))
