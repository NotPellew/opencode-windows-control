"""The companion's Windows-MCP client and release, against a fake MCP endpoint (no desktop)."""

import json

import httpx
import pytest

from owc_voice.winmcp import McpHttpClient, WindowsMcp


def fake_client(tool_result: dict) -> McpHttpClient:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if "id" not in body:
            return httpx.Response(202)
        if body["method"] == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {}},
                                  headers={"mcp-session-id": "s1"})
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": tool_result})

    client = McpHttpClient("http://mcp.test/mcp", "key")
    client._client = httpx.Client(transport=httpx.MockTransport(handler))
    return client


def test_a_tool_result_is_returned():
    client = fake_client({"structuredContent": {"state": "ready"}})
    assert client.call("ControlStatus", {"release": True}) == {"state": "ready"}


def test_a_tool_error_raises_instead_of_looking_like_a_result():
    client = fake_client({"isError": True, "content": [{"type": "text", "text": "boom"}]})
    with pytest.raises(RuntimeError, match="boom"):
        client.call("ControlStatus", {"release": True})


@pytest.mark.parametrize(
    "result, outcome",
    [
        ({"structuredContent": {"state": "ready"}}, "released:ready"),
        ({"structuredContent": {"state": "user"}}, "released:user"),
        ({"structuredContent": {"state": "ai"}}, "restarted"),  # still held: take the hooks away
        ({"content": [{"type": "text", "text": "no state"}]}, "restarted"),  # unknown is not released
        ({"isError": True, "content": []}, "restarted"),
    ],
)
def test_release_counts_only_a_known_released_state(monkeypatch, result, outcome):
    wm = WindowsMcp(job=None, exclude_process="python.exe")
    wm._client = fake_client(result)
    restarts = []
    monkeypatch.setattr(wm, "restart", lambda: restarts.append(1))
    assert wm.release() == outcome
    assert len(restarts) == (outcome == "restarted")


def test_a_killed_windows_mcp_is_not_restarted_by_a_release(monkeypatch):
    wm = WindowsMcp(job=None, exclude_process="python.exe")
    wm._client = fake_client({"isError": True, "content": []})
    wm.killed = True
    starts = []
    monkeypatch.setattr(wm, "start", lambda: starts.append(1))
    assert wm.release() == "killed"
    wm.restart()
    assert starts == []
    wm.revive()
    assert starts == [1] and not wm.killed
