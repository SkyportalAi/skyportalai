"""Interactive shell, portal client, and configuration for the CLI."""

from importlib import import_module
from typing import Any

_EXPORTS = {
    "ConfigManager": "config",
    "CredentialStore": "portal",
    "InteractiveShell": "interactive",
    "PortalConfig": "config",
    "PortalError": "portal",
    "SkyportalClient": "portal",
    "SkyportalConfig": "config",
    "show_startup_animation": "animation",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        try:
            return import_module(f"{__name__}.{name}")
        except ModuleNotFoundError as error:
            if error.name != f"{__name__}.{name}":
                raise
            raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
    return getattr(import_module(f"{__name__}.{module}"), name)
