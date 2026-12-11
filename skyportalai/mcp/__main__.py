"""Entry point: ``skyportalai-mcp`` or ``python -m skyportalai.mcp``. stdout is the MCP channel."""

from .server import build_server
from .settings import scrub_placeholder_env


def main() -> None:
    scrub_placeholder_env()
    build_server().run("stdio")


if __name__ == "__main__":
    main()
