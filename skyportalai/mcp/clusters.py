"""The `connect_kubernetes_cluster` tool: the person confirms a form, then one kubeconfig context is sent."""

from typing import Annotated, Literal

import anyio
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

from .kubeconfig import ClusterContext, KubeconfigRefused, extract_context, kubeconfig_paths
from .person import NotAsked, can_ask
from .server import app_state
from .session import skyportal_errors

Environment = Literal["Production", "Staging", "Dev", "Custom"]

NO_FORMS = "This client can't show forms, so nothing was sent."
NOTHING_SENT = "Nothing was sent."


def confirmation_form(default_name: str) -> type[BaseModel]:
    return create_model(
        "ClusterConfirmation",
        name=(str, default_name),
        environment=(Environment, "Custom"),
    )


class ClusterConnection(BaseModel):
    status: Literal["connected", "refused", "not_sent"]
    cluster_id: int | None = None
    name: str | None = None
    environment: str | None = None
    connection_verified: bool | None = None
    message: str


def _read(context: str | None, allow_loopback: bool) -> ClusterContext:
    return extract_context(kubeconfig_paths(), context, allow_loopback=allow_loopback)


async def ask_to_send(ctx: Context, context: str | None, name: str | None) -> Elicit[BaseModel] | NotAsked:
    if not can_ask(ctx):
        return NotAsked(NO_FORMS)
    allow_loopback = app_state(ctx).session.is_loopback()
    try:
        found = await anyio.to_thread.run_sync(_read, context, allow_loopback)
    except KubeconfigRefused as error:
        return NotAsked(str(error))
    message = (
        f"Send the Kubernetes context '{found.context}' ({found.server}) to skyportalai? "
        "Its credentials go to skyportalai encrypted and are never shown to Claude. "
        "Production refuses destructive commands."
    )
    return Elicit(message, confirmation_form(name or found.context))


async def connect_kubernetes_cluster(
    ctx: Context,
    confirmation: Annotated[ElicitationResult[BaseModel], Resolve(ask_to_send)],
    context: str | None = None,
    name: str | None = None,
) -> ClusterConnection:
    """Send the person's current Kubernetes context to skyportalai, after they confirm a form. The person's kubeconfig and their confirmation never come from you; pass context only to pick another context than the current one."""  # noqa: E501
    state = app_state(ctx)
    allow_loopback = state.session.is_loopback()

    async def read() -> ClusterContext | ClusterConnection:
        try:
            return await anyio.to_thread.run_sync(_read, context, allow_loopback)
        except KubeconfigRefused as error:
            return ClusterConnection(status="refused", message=str(error))

    def send(found: ClusterContext, form: BaseModel) -> ClusterConnection:
        chosen = (form.name or "").strip() or name or found.context
        with state.session.api() as api:
            cluster = api.kubernetes.connect(chosen, found.kubeconfig, environment=form.environment)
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
            found = await read()
            if isinstance(found, ClusterConnection):
                return found
            with skyportal_errors(state.session):
                return await anyio.to_thread.run_sync(send, found, form)
        case DeclinedElicitation() | CancelledElicitation():
            return ClusterConnection(status="not_sent", message=NOTHING_SENT)
    raise ToolError("The form gave an answer this server doesn't know.")
