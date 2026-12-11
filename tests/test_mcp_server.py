from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from holdsport.client import DECLINED, JOINED, Holdsport
from holdsport.mcp_server import ServerConfig, create_server, parse_enabled_writes

FRONT_PAGE_HTML = """<html><head><meta name="csrf-token" content="meta-tok"></head>
<body><form action="/sessions"><input name="_csrf_token" value="form-tok"></form></body></html>"""
LOGGED_IN_HTML = '<html><body><a href="/sign_out">Log ud</a></body></html>'
MESSAGE_CENTER_HTML = """<html><body><a href="/sign_out">Log ud</a>
<div class="message_row unread" phx-value-id="m1">
  <span class="sender">Træner</span><span class="timestamp">10. dec</span>
  <span class="subject">Juleafslutning</span><div class="message">Husk nissehue!</div>
</div></body></html>"""
CHAT_HTML = """<html><body><a href="/sign_out">Log ud</a>
<div class="chat_room_row unread" phx-value-id="c1">
  <span class="chat_room_name">U12 Forældre</span><span class="timestamp">11. dec</span>
  <span class="chat_room_message">Anna: Jeg tager kage med</span>
</div></body></html>"""


class FakeBackend:
    """In-memory mock Holdsport API + website backend for MCP tool testing."""

    def __init__(self, *, fail_web: bool = False) -> None:
        self.fail_web = fail_web
        self.join_calls: list[tuple[int, int]] = []
        self.decline_calls: list[tuple[int, str]] = []
        self.teams = [{"id": 10, "name": "U12 Drenge", "role": "Spiller"}]
        self.members = [
            {"id": 42, "firstname": "Mikkel", "lastname": "Sørensen", "email": "mikkel@example.dk", "role": "Spiller"},
            {"id": 43, "firstname": "Træner", "lastname": "Larsen", "email": "coach@example.dk", "role": "Træner"},
        ]
        self.activities: list[dict[str, Any]] = [
            {
                "id": 100,
                "name": "Træning",
                "event_type": "Træning",
                "starttime": "2026-12-14T17:00:00Z",
                "endtime": "2026-12-14T18:30:00Z",
                "place": "Bane 1",
                "comment": "Medbring drikkedunk",
                "activities_users": [
                    {"user_id": 42, "name": "Mikkel Sørensen", "status": "Tilmeldt", "status_code": JOINED}
                ],
                "no_rsvp": [],
            },
            {
                "id": 101,
                "name": "Kamp mod Østerbro",
                "event_type": "Kamp",
                "starttime": "2026-12-16T09:00:00Z",
                "endtime": "2026-12-16T11:00:00Z",
                "place": "Stadion",
                "comment": "",
                "activities_users": [],
                "no_rsvp": [{"id": 42, "name": "Mikkel Sørensen"}],
            },
        ]
        self.web_state: dict[int, str] = {100: "attending", 101: "unanswered"}

    def make_client(self) -> Holdsport:
        return Holdsport(
            "mikkel@example.dk",
            "secret",
            max_retries=0,
            retry_backoff=0.0,
            api_transport=httpx.MockTransport(self._api),
            web_transport=httpx.MockTransport(self._web),
        )

    def _api(self, req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/teams":
            return httpx.Response(200, json=self.teams)
        if req.url.path == "/v1/teams/10/members":
            return httpx.Response(200, json=self.members)
        if req.url.path == "/v1/teams/10/activities":
            return httpx.Response(200, json=self.activities)
        if req.method == "POST" and req.url.path.endswith("/activities_users"):
            act_id = int(req.url.path.split("/")[3])
            body = json.loads(req.content.decode())["activities_user"]
            uid = int(body["user_id"])
            self.join_calls.append((act_id, uid))
            for act in self.activities:
                if act["id"] == act_id:
                    act["no_rsvp"] = [u for u in act["no_rsvp"] if u.get("id") != uid]
                    act["activities_users"] = [u for u in act["activities_users"] if u.get("user_id") != uid]
                    act["activities_users"].append(
                        {"user_id": uid, "name": "Mikkel Sørensen", "status": "Tilmeldt", "status_code": JOINED}
                    )
            self.web_state[act_id] = "attending"
            return httpx.Response(201, json={"status_code": JOINED})
        return httpx.Response(404)

    def _web(self, req: httpx.Request) -> httpx.Response:
        if self.fail_web:
            return httpx.Response(500, text="Server error")
        if req.url.path == "/" and req.method == "GET":
            return httpx.Response(200, text=FRONT_PAGE_HTML)
        if req.url.path == "/sessions" and req.method == "POST":
            return httpx.Response(200, text=LOGGED_IN_HTML)
        if req.url.path == "/message_center":
            return httpx.Response(200, text=MESSAGE_CENTER_HTML)
        if req.url.path == "/chat":
            return httpx.Response(200, text=CHAT_HTML)
        if req.url.path.startswith("/activities/") and req.method == "GET":
            act_id = int(req.url.path.split("/")[2])
            state = self.web_state.get(act_id, "attending")
            html = (
                f'<html><head><meta name="csrf-token" content="tok-{act_id}"></head>'
                f'<body><a href="/sign_out">Log ud</a><div class="{state} choice"></div></body></html>'
            )
            return httpx.Response(200, text=html)
        if req.url.path.endswith("/unattends") and req.method == "POST":
            act_id = int(req.url.path.split("/")[2])
            from urllib.parse import parse_qs

            reason = parse_qs(req.content.decode())["unattend_reason"][0]
            self.decline_calls.append((act_id, reason))
            self.web_state[act_id] = "not_attending"
            for act in self.activities:
                if act["id"] == act_id:
                    act["no_rsvp"] = [u for u in act["no_rsvp"] if u.get("id") != 42]
                    act["activities_users"] = [u for u in act["activities_users"] if u.get("user_id") != 42]
                    act["activities_users"].append(
                        {
                            "user_id": 42,
                            "name": "Mikkel Sørensen",
                            "status": "Afmeldt",
                            "status_code": DECLINED,
                            "comment": reason,
                        }
                    )
            return httpx.Response(200, text="ok")
        return httpx.Response(404)


def _extract_text(result: Any) -> str:
    """Extract the plain text from MCPServer.call_tool's result."""
    if isinstance(result, tuple):
        blocks = result[0]
    elif hasattr(result, "content"):
        blocks = result.content
    else:
        blocks = result
    return "\n".join(getattr(b, "text", str(b)) for b in blocks)


def test_parse_enabled_writes() -> None:
    assert parse_enabled_writes(None) == frozenset()
    assert parse_enabled_writes("") == frozenset()
    assert parse_enabled_writes("0") == frozenset()
    assert parse_enabled_writes("false") == frozenset()
    assert parse_enabled_writes("1") == frozenset({"holdsport_join", "holdsport_decline"})
    assert parse_enabled_writes("true") == frozenset({"holdsport_join", "holdsport_decline"})
    assert parse_enabled_writes("holdsport_join") == frozenset({"holdsport_join"})
    assert parse_enabled_writes("join, unknown_tool") == frozenset({"holdsport_join"})
    assert parse_enabled_writes("decline") == frozenset({"holdsport_decline"})


async def test_write_gating_and_annotations() -> None:
    backend = FakeBackend()

    # Default: read-only
    ro_server = create_server(ServerConfig(), client_factory=backend.make_client)
    ro_tools = await ro_server.list_tools()
    ro_names = {t.name for t in ro_tools}
    assert "holdsport_join" not in ro_names
    assert "holdsport_decline" not in ro_names
    assert len(ro_names) == 8
    for t in ro_tools:
        assert t.annotations is not None
        assert t.annotations.read_only_hint is True
        assert t.annotations.destructive_hint is False

    # Selective write: join only
    join_only = create_server(
        ServerConfig(enabled_writes=frozenset({"holdsport_join"})),
        client_factory=backend.make_client,
    )
    join_names = {t.name for t in await join_only.list_tools()}
    assert "holdsport_join" in join_names
    assert "holdsport_decline" not in join_names

    # All writes enabled
    rw_server = create_server(
        ServerConfig(enabled_writes=parse_enabled_writes("1")),
        client_factory=backend.make_client,
    )
    rw_tools = {t.name: t for t in await rw_server.list_tools()}
    assert "holdsport_join" in rw_tools
    assert "holdsport_decline" in rw_tools
    for wname in ("holdsport_join", "holdsport_decline"):
        ann = rw_tools[wname].annotations
        assert ann is not None
        assert ann.read_only_hint is False
        assert ann.destructive_hint is True


async def test_read_tools_text_and_json() -> None:
    backend = FakeBackend()
    server = create_server(ServerConfig(), client_factory=backend.make_client)

    status_out = _extract_text(await server.call_tool("holdsport_status", {}))
    assert "mikkel@example.dk" in status_out
    assert "U12 Drenge" in status_out
    assert "disabled" in status_out

    teams_json = json.loads(_extract_text(await server.call_tool("holdsport_teams", {"format": "json"})))
    assert teams_json == [{"id": 10, "name": "U12 Drenge", "role": "Spiller"}]

    overview_out = _extract_text(await server.call_tool("holdsport_overview", {"days": 30}))
    assert "U12 Drenge" in overview_out
    assert "[NEEDS ANSWER]" in overview_out
    assert "Juleafslutning" in overview_out
    assert "U12 Forældre" in overview_out

    acts_out = _extract_text(await server.call_tool("holdsport_activities", {"team": "u12", "only_unanswered": True}))
    assert "Kamp mod Østerbro" in acts_out
    assert "Træning" not in acts_out

    detail_out = _extract_text(await server.call_tool("holdsport_activity", {"activity_id": 100}))
    assert "Attending (1): Mikkel Sørensen" in detail_out

    members_out = _extract_text(await server.call_tool("holdsport_members", {"query": "mikkel"}))
    assert "Mikkel Sørensen (id=42)" in members_out
    assert "Træner Larsen" not in members_out

    msgs_out = _extract_text(await server.call_tool("holdsport_messages", {"unread_only": True}))
    assert "Juleafslutning" in msgs_out

    chat_out = _extract_text(await server.call_tool("holdsport_chat_rooms", {"unread_only": True}))
    assert "U12 Forældre" in chat_out


async def test_overview_degrades_gracefully_when_web_fails() -> None:
    backend = FakeBackend(fail_web=True)
    server = create_server(ServerConfig(), client_factory=backend.make_client)

    out = _extract_text(await server.call_tool("holdsport_overview", {"days": 30}))
    assert "U12 Drenge" in out
    assert "Could not read website messages/chat" in out


async def test_write_tools_noop_join_and_decline_with_verification() -> None:
    backend = FakeBackend()
    server = create_server(
        ServerConfig(enabled_writes=parse_enabled_writes("1")),
        client_factory=backend.make_client,
    )

    # Already joined -> no-op, no API POST sent
    noop_out = _extract_text(await server.call_tool("holdsport_join", {"activity_id": 100}))
    assert "Already signed up" in noop_out
    assert backend.join_calls == []

    # Join unanswered activity 101 -> posts and verifies
    join_out = _extract_text(await server.call_tool("holdsport_join", {"activity_id": 101}))
    assert "Signed up Mikkel Sørensen" in join_out
    assert "Verified status: Tilmeldt" in join_out
    assert backend.join_calls == [(101, 42)]

    # Empty decline reason -> clean ToolError
    with pytest.raises(ToolError, match="reason"):
        await server.call_tool("holdsport_decline", {"activity_id": 100, "reason": "   "})

    # Decline activity 100 -> website post + read-back verification
    dec_out = _extract_text(await server.call_tool("holdsport_decline", {"activity_id": 100, "reason": "Syg"}))
    assert "Declined Træning [100]" in dec_out
    assert "Verified status: Afmeldt" in dec_out
    assert backend.decline_calls == [(100, "Syg")]


async def test_prompt_weekly_checkup() -> None:
    backend = FakeBackend()
    server = create_server(ServerConfig(), client_factory=backend.make_client)
    prompts = await server.list_prompts()
    assert any(p.name == "weekly_checkup" for p in prompts)
    result = await server.get_prompt("weekly_checkup", {"days": "7"})
    assert "holdsport_overview(days=7)" in str(result)


async def test_multi_team_requires_team_and_missing_activity_errors() -> None:
    backend = FakeBackend()
    backend.teams.append({"id": 20, "name": "U14 Piger", "role": "Træner"})
    server = create_server(ServerConfig(), client_factory=backend.make_client)

    with pytest.raises(ToolError, match="Multiple teams found"):
        await server.call_tool("holdsport_activities", {})

    with pytest.raises(ToolError, match="not found"):
        await server.call_tool("holdsport_activity", {"activity_id": 9999, "team": "U12"})


@pytest.mark.parametrize(
    ("enable_write", "expect_writes"),
    [
        (None, False),
        ("1", True),
    ],
)
def test_stdio_mcp_smoke_handshake(enable_write: str | None, expect_writes: bool) -> None:
    """Spawn the real MCP server over stdio and verify JSON-RPC initialize + tools/list."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("HOLDSPORT_")}
    if enable_write is not None:
        env["HOLDSPORT_ENABLE_WRITE"] = enable_write
    proc = subprocess.Popen(
        [sys.executable, "-m", "holdsport.mcp_server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert proc.stdin and proc.stdout
    try:
        init_req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "0.1"},
            },
        }
        proc.stdin.write(json.dumps(init_req) + "\n")
        proc.stdin.flush()
        init_resp = json.loads(proc.stdout.readline())
        assert init_resp["id"] == 1
        assert init_resp["result"]["serverInfo"]["name"] == "holdsport"

        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n")
        proc.stdin.flush()
        tools_resp = json.loads(proc.stdout.readline())
        tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
        assert "holdsport_overview" in tool_names
        assert ("holdsport_join" in tool_names) is expect_writes
        assert ("holdsport_decline" in tool_names) is expect_writes
    finally:
        proc.stdin.close()
        proc.wait(timeout=5)
