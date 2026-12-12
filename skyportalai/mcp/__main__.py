"""Entry point: ``skyportalai-mcp`` or ``python -m skyportalai.mcp``. stdout is the MCP channel."""

import importlib.util
import sys

from .settings import scrub_placeholder_env

# What the server imports beyond the SDK: the `mcp` extra in pyproject.toml.
MCP_PACKAGES = ("mcp", "yaml")
INSTALL_HINT = 'The MCP server needs extra packages: pip install "skyportalai[mcp]"'


def main() -> None:
    if missing := [name for name in MCP_PACKAGES if importlib.util.find_spec(name) is None]:
        print(f"{INSTALL_HINT}\n(missing: {', '.join(missing)})", file=sys.stderr)
        raise SystemExit(1)
    # Deferred: the console script is installed without the extra, and this import needs it.
    from .server import build_server

    scrub_placeholder_env()
    build_server().run("stdio")


if __name__ == "__main__":
    main()
