"""The MCP server is SDK code: it loads no CLI module, and its only shell import is the login client."""

import ast
import importlib.util
import pathlib

from test_shell_lazy_import import CLI_ONLY, modules_after

MCP = pathlib.Path(__file__).resolve().parents[1] / "skyportalai" / "mcp"
CLI_PACKAGES = ("typer", "rich", "click", "prompt_toolkit", "skyportalai.cli", "skyportalai.shell")
LOGIN_CLIENT = "skyportalai.shell.portal"


def _within(name: str, package: str) -> bool:
    return name == package or name.startswith(package + ".")


def _imported(path: pathlib.Path) -> set[str]:
    """Every module a file imports, and every name it takes from one (`from a import b` gives a and a.b)."""
    package = ".".join(("skyportalai", *path.parent.relative_to(MCP.parent).parts))
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = importlib.util.resolve_name("." * node.level + (node.module or ""), package)
            names.add(base)
            names.update(f"{base}.{alias.name}" for alias in node.names)
    return names


def _is_cli(name: str) -> bool:
    return not _within(name, LOGIN_CLIENT) and any(_within(name, banned) for banned in CLI_PACKAGES)


def test_server_import_leaves_the_cli_unloaded():
    assert modules_after("import skyportalai.mcp.server") & CLI_ONLY == set()


def test_mcp_code_imports_no_cli_package():
    files = sorted(MCP.rglob("*.py"))
    assert files
    found = {path.relative_to(MCP).as_posix(): sorted(filter(_is_cli, _imported(path))) for path in files}
    assert found == {name: [] for name in found}
