from types import SimpleNamespace

import httpx
import pytest

from tomato import mcp_server
from tomato.control import common
from tomato.gateway.errors import GatewayError


def _settings(monkeypatch, disabled: bool) -> None:
    s = SimpleNamespace(admin_token="secret", admin_auth_disabled=disabled)
    monkeypatch.setattr(common, "get_settings", lambda: s)


async def test_token_required_by_default(monkeypatch):
    _settings(monkeypatch, False)
    for token in (None, "wrong"):
        with pytest.raises(GatewayError):
            await common.require_admin(token, None)
    assert await common.require_admin("secret", None) == "admin"


async def test_auth_disabled_needs_no_token(monkeypatch):
    _settings(monkeypatch, True)
    assert await common.require_admin(None, None) == "admin"
    assert await common.require_admin("stale-token", None) == "admin"


@pytest.mark.parametrize("disabled, token, status", [(False, None, 401), (False, "wrong", 401), (False, "secret", 200), (True, None, 200)])
async def test_mcp_over_http_follows_the_same_setting(monkeypatch, disabled, token, status):
    async def tools(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    monkeypatch.setattr(mcp_server, "get_settings", lambda: SimpleNamespace(admin_token="secret", admin_auth_disabled=disabled))
    monkeypatch.setattr(mcp_server.mcp, "streamable_http_app", lambda **_: tools)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mcp_server.http_app()), base_url="http://test") as c:
        assert (await c.post("/mcp", headers=headers)).status_code == status
