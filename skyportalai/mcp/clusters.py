"""The `connect_kubernetes_cluster` tool: the person confirms a form, then one kubeconfig context is sent."""

from typing import Annotated, Any, ClassVar, Literal

import anyio
import yaml
from mcp.server.mcpserver import (
    AcceptedElicitation,
    CancelledElicitation,
    Context,
    DeclinedElicitation,
    Elicit,
    ElicitationResult,
    Resolve,
)
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, create_model

from .._exceptions import APIError
from .kubeconfig import ClusterContext, EntryMissing, KubeconfigRefused, extract_context, kubeconfig_paths, shown
from .person import NotAsked, can_ask
from .server import app_state
from .session import refusal_line, refusal_text, skyportal_errors

Environment = Literal["Production", "Staging", "Dev", "Custom"]

NO_FORMS = "This client can't show forms, so nothing was sent."
NOTHING_SENT = "Nothing was sent."
CHANGED = "The kubeconfig changed while the form was open, so nothing was sent."
UNPINNED = "The form did not say which context it showed, so nothing was sent."


class ClusterConfirmation(BaseModel):
    """The form's base. The context and server it showed are class attributes, so they never reach the schema."""

    shown_context: ClassVar[str | None] = None
    shown_server: ClassVar[str | None] = None


def confirmation_form(default_name: str, shown: ClusterContext | None = None) -> type[BaseModel]:
    form = create_model(
        "ClusterConfirmationForm",
        __base__=ClusterConfirmation,
        name=(str, default_name),
        environment=(Environment, "Custom"),
    )
    if shown is not None:
        form.shown_context = shown.context
        form.shown_server = shown.server
    return form


class ClusterConnection(BaseModel):
    status: Literal["connected", "refused", "not_sent"]
    cluster_id: int | None = None
    name: str | None = None
    environment: str | None = None
    connection_verified: bool | None = None
    message: str


MIN_SECRET = 4
PIECE = 16


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    items = value.values() if isinstance(value, dict) else value if isinstance(value, list) else []
    return [text for item in items for text in _strings(item)]


def _echoes(text: str, secret: str) -> bool:
    """Whether the text carries the secret, or for a long one, any 16-character piece of it."""
    if len(secret) < PIECE:
        return secret in text
    return any(secret[i : i + PIECE] in text for i in range(len(secret) - PIECE + 1))


def _refusal(error: APIError, sent: ClusterContext) -> ClusterConnection:
    """The backend's text, unless it repeats something from the credentials that were sent."""
    plain = f"skyportalai refused the cluster (HTTP {error.status_code})."
    text = refusal_text(error)
    if text is None:
        return ClusterConnection(status="refused", message=plain)
    users = yaml.safe_load(sent.kubeconfig).get("users") or []
    secrets = [s for entry in users for s in _strings(entry.get("user")) if len(s) >= MIN_SECRET]
    return ClusterConnection(
        status="refused", message=plain if any(_echoes(text, s) for s in secrets) else refusal_line(text)
    )


def _read(context: str | None) -> ClusterContext:
    return extract_context(kubeconfig_paths(), context)


async def ask_to_send(ctx: Context, context: str | None, name: str | None) -> Elicit[BaseModel] | NotAsked:
    if not can_ask(ctx):
        return NotAsked(NO_FORMS)
    try:
        found = await anyio.to_thread.run_sync(_read, context)
    except KubeconfigRefused as error:
        return NotAsked(str(error))
    message = (
        f"Send the Kubernetes context '{found.context}' ({shown(found.server)}) to skyportalai? "
        "Its credentials go to skyportalai encrypted and are never shown to the AI assistant. "
        "Production refuses destructive commands."
    )
    return Elicit(message, confirmation_form(name or found.context, found))


async def connect_kubernetes_cluster(
    ctx: Context,
    confirmation: Annotated[ElicitationResult[BaseModel], Resolve(ask_to_send)],
    context: str | None = None,
    name: str | None = None,
) -> ClusterConnection:
    """Send the person's current Kubernetes context to skyportalai, after they confirm a form. The person's kubeconfig and their confirmation never come from you; pass context only to pick another context than the current one."""
    state = app_state(ctx)

    async def read(
        which: str | None = context, pinned_server: str | None = None
    ) -> ClusterContext | ClusterConnection:
        try:
            found = await anyio.to_thread.run_sync(_read, which)
        except EntryMissing as error:
            status = "not_sent" if pinned_server else "refused"
            return ClusterConnection(status=status, message=CHANGED if pinned_server else str(error))
        except KubeconfigRefused as error:
            return ClusterConnection(status="refused", message=str(error))
        if pinned_server is not None and found.server != pinned_server:
            return ClusterConnection(status="not_sent", message=CHANGED)
        return found

    def send(found: ClusterContext, form: BaseModel) -> ClusterConnection:
        chosen = (form.name or "").strip() or name or found.context
        with state.session.api() as api:
            try:
                cluster = api.kubernetes.connect(chosen, found.kubeconfig, environment=form.environment)
            except APIError as error:
                if error.status_code is None or not 400 <= error.status_code < 500:
                    raise
                return _refusal(error, found)
        return ClusterConnection(
            status="connected",
            cluster_id=cluster.id,
            name=cluster.name or chosen,
            environment=cluster.environment,
            connection_verified=cluster.connection_verified,
            message=f"Connected {cluster.name or chosen} to skyportalai as {cluster.environment}.",
        )

    match confirmation:
        case AcceptedElicitation(data=NotAsked(reason=reason)):
            found = await read()
            return found if isinstance(found, ClusterConnection) else ClusterConnection(
                status="not_sent", message=reason
            )
        case AcceptedElicitation(data=form):
            pinned_context = getattr(type(form), "shown_context", None)
            pinned_server = getattr(type(form), "shown_server", None)
            if pinned_context is None or pinned_server is None:
                return ClusterConnection(status="not_sent", message=UNPINNED)
            found = await read(pinned_context, pinned_server)
            if isinstance(found, ClusterConnection):
                return found
            with skyportal_errors(state.session):
                return await anyio.to_thread.run_sync(send, found, form)
        case DeclinedElicitation() | CancelledElicitation():
            return ClusterConnection(status="not_sent", message=NOTHING_SENT)
    raise ToolError("The form gave an answer this server doesn't know.")
