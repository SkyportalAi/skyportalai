import subprocess
import sys

import pytest

CLI_ONLY = {
    "skyportalai.cli",
    "skyportalai.shell.interactive",
    "skyportalai.shell.config",
    "skyportalai.shell.animation",
    "prompt_toolkit",
    "typer",
}


def modules_after(code: str) -> set[str]:
    """Names in sys.modules once `code` has run in a fresh interpreter."""
    script = f"{code}\nimport sys\nprint('\\n'.join(sys.modules))"
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)
    return set(result.stdout.split())


def test_portal_import_leaves_the_cli_unloaded():
    assert modules_after("import skyportalai.shell.portal") & CLI_ONLY == set()


def test_shell_package_keeps_its_exports():
    import skyportalai.shell as shell

    assert set(shell.__all__) == {
        "ConfigManager",
        "CredentialStore",
        "InteractiveShell",
        "PortalConfig",
        "PortalError",
        "SkyportalClient",
        "SkyportalConfig",
        "show_startup_animation",
    }
    assert shell.InteractiveShell.__name__ == "InteractiveShell"
    with pytest.raises(AttributeError):
        _ = shell.not_a_name


def test_submodules_still_import_from_the_package():
    from skyportalai.shell import portal

    assert portal.__name__ == "skyportalai.shell.portal"
