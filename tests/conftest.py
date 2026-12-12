"""Fixtures for the MCP server tests. None is autouse, so the rest of the suite never sees them."""

from unittest import mock

import pytest

_MACHINE_SETTINGS = (
    "SKYPORTALAI_API_KEY",
    "SKYPORTALAI_ACCESS_TOKEN",
    "SKYPORTALAI_BASE_URL",
    "SKYPORTALAI_URL",
    "KUBECONFIG",
)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(params=["legacy", "auto"])
def protocol(request):
    """How the client connects: the initialize handshake, or discovery of the newest protocol revision."""
    return request.param


@pytest.fixture
def skyportal_home(tmp_path, monkeypatch):
    """No saved login, key, base URL or kubeconfig from the machine running the tests."""
    monkeypatch.setenv("SKYPORTALAI_CREDENTIALS_PATH", str(tmp_path / "credentials.json"))
    for name in _MACHINE_SETTINGS:
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def pytest_runtest_teardown(item):
    """Stop patches a helper started for one test, such as FakePortal's urlopen, so none outlives it."""
    mock.patch.stopall()
