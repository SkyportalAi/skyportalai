import json
from unittest.mock import patch

from skyportalai._client import Skyportal
from skyportalai._version import __version__
from skyportalai.shell.portal import SkyportalClient


class _Response:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def read(self):
        return json.dumps({}).encode()


def test_sdk_user_agent_default_is_unchanged(requests_mock):
    requests_mock.get("https://api.test/api/v1/ping", json={})

    Skyportal(api_key="sk-test", base_url="https://api.test")._request("GET", "/api/v1/ping")

    assert requests_mock.last_request.headers["User-Agent"] == f"skyportalai-python/{__version__}"


def test_sdk_sends_the_given_user_agent(requests_mock):
    requests_mock.get("https://api.test/api/v1/ping", json={})

    Skyportal(api_key="sk-test", base_url="https://api.test", user_agent="skyportalai-mcp/9.9")._request(
        "GET", "/api/v1/ping"
    )

    assert requests_mock.last_request.headers["User-Agent"] == "skyportalai-mcp/9.9"


def test_portal_client_sends_the_given_user_agent():
    client = SkyportalClient("https://app.skyportal.ai", user_agent="skyportalai-mcp/9.9")

    with patch("skyportalai.shell.portal.urlopen", return_value=_Response()) as call:
        client._request("GET", "/api/v1/ping", authenticated=False)

    assert call.call_args[0][0].get_header("User-agent") == "skyportalai-mcp/9.9"
