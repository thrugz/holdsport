from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from holdsport import (
    DECLINED,
    JOINED,
    Holdsport,
    HoldsportAuthError,
    HoldsportError,
    HoldsportNotFoundError,
    member_name,
)
from holdsport.client import normalize_text

FRONT_PAGE_HTML = """<!doctype html>
<html>
<head><meta name="csrf-token" content="rails-meta-token-123"></head>
<body>
  <form action="/sessions" method="post">
    <input type="hidden" name="_csrf_token" value="phoenix-form-token-456">
    <input name="session[username]">
    <input name="session[password]">
  </form>
</body>
</html>
"""

LOGGED_IN_HOME = "<html><body><a href='/sign_out'>Log ud</a></body></html>"

MESSAGE_CENTER_HTML = """<html><body>
<a href="/sign_out">Log ud</a>
<div class="message_row unread" phx-value-id="m1">
  <span class="sender">Træner Søren</span>
  <span class="timestamp">3. nov</span>
  <span class="subject">Kamp på lørdag</span>
  <div class="message">Husk   benskinner\nog drikkedunk!</div>
</div>
<div class="message_row" phx-value-id="m2">
  <span class="sender">Klubben</span>
  <span class="timestamp">1. nov</span>
  <span class="subject">Kontingent</span>
  <div class="message">Tak for betalingen.</div>
</div>
</body></html>
"""

CHAT_HTML = """<html><body>
<a href="/sign_out">Log ud</a>
<div class="chat_room_row unread" phx-value-id="c1">
  <span class="chat_room_name">U12 Forældre</span>
  <span class="timestamp">14:22</span>
  <span class="chat_room_message"></span>
  <span class="chat_room_message">Mette: Nogen der kan køre?</span>
</div>
<div class="chat_room_row" phx-value-id="c2">
  <span class="chat_room_name">Trænerteam</span>
  <span class="timestamp">2. nov</span>
  <span class="chat_room_message">Søren: Vi ses i hallen</span>
</div>
</body></html>
"""


def _make_client(
    api_handler: Any,
    web_handler: Any | None = None,
    *,
    username: str = "soren@example.dk",
    password: str = "secret",
    max_retries: int = 0,
) -> Holdsport:
    return Holdsport(
        username,
        password,
        max_retries=max_retries,
        retry_backoff=0.0,
        api_transport=httpx.MockTransport(api_handler),
        web_transport=httpx.MockTransport(web_handler) if web_handler else None,
    )


def test_init_validation() -> None:
    with pytest.raises(ValueError, match="username"):
        Holdsport("   ", "pw")
    with pytest.raises(ValueError, match="password"):
        Holdsport("user", "")
    with pytest.raises(ValueError, match="timeout"):
        Holdsport("user", "pw", timeout=0)
    with pytest.raises(ValueError, match="timeout"):
        Holdsport("user", "pw", timeout=-5)
    with pytest.raises(ValueError, match="timeout"):
        Holdsport("user", "pw", timeout=float("nan"))
    with pytest.raises(ValueError, match="timeout"):
        Holdsport("user", "pw", timeout=float("inf"))
    with pytest.raises(ValueError, match="max_retries"):
        Holdsport("user", "pw", max_retries=-1)


def test_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HOLDSPORT_USER", raising=False)
    monkeypatch.delenv("HOLDSPORT_USERNAME", raising=False)
    monkeypatch.delenv("HOLDSPORT_PASSWORD", raising=False)
    with pytest.raises(HoldsportAuthError, match="HOLDSPORT_USER"):
        Holdsport.from_env()

    monkeypatch.setenv("HOLDSPORT_USERNAME", "fallback@example.dk")
    monkeypatch.setenv("HOLDSPORT_PASSWORD", "pw123")
    monkeypatch.setenv("HOLDSPORT_TIMEOUT", "12.5")
    with Holdsport.from_env() as hs:
        assert hs.username == "fallback@example.dk"
        assert hs._timeout == 12.5


def test_teams_activities_members_status_and_unanswered() -> None:
    teams_data = [{"id": 10, "name": "U12 Drenge", "role": "Spiller"}]
    activities_data = [
        {
            "id": 100,
            "name": "Træning",
            "event_type": "Træning",
            "starttime": "2026-12-14T17:00:00Z",
            "endtime": "2026-12-14T18:30:00Z",
            "place": "Bane 2",
            "activities_users": [{"user_id": 42, "status": "Tilmeldt", "status_code": JOINED}],
            "no_rsvp": [],
        },
        {
            "id": 101,
            "name": "Kamp mod Østerbro",
            "event_type": "Kamp",
            "starttime": "2026-12-16T09:00:00Z",
            "endtime": "2026-12-16T11:00:00Z",
            "place": "Stadion",
            "activities_users": [],
            "no_rsvp": [{"id": 42, "name": "Søren Hansen"}],
        },
    ]
    members_data = [
        {"id": 42, "firstname": "Søren", "lastname": "Hansen", "email": "soren@example.dk"},
        {"id": 43, "firstname": "Ørn", "lastname": "Jensen", "email": "orn@example.dk"},
    ]

    def api(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/teams":
            return httpx.Response(200, json=teams_data)
        if req.url.path == "/v1/teams/10/activities":
            return httpx.Response(200, json=activities_data)
        if req.url.path == "/v1/teams/10/members":
            return httpx.Response(200, json=members_data)
        return httpx.Response(404)

    with _make_client(api) as hs:
        assert hs.teams() == teams_data
        assert len(hs.activities(10)) == 2
        assert hs.activity(10, 100)["name"] == "Træning"
        assert hs.status(10, 100, 42) == "Tilmeldt"
        assert hs.status(10, 101, 42) is None
        assert [a["id"] for a in hs.unanswered(10, 42)] == [101]
        with pytest.raises(HoldsportNotFoundError):
            hs.status(10, 999, 42)


def test_danish_lookup_and_ambiguity_refusal() -> None:
    teams_data = [
        {"id": 1, "name": "U12 Århus"},
        {"id": 2, "name": "U14 Østerbro"},
        {"id": 3, "name": "U14 Øresund"},
    ]
    members_data = [
        {"id": 10, "firstname": "Søren", "lastname": "Møller", "email": "soren@example.dk"},
        {"id": 11, "firstname": "Ørn", "lastname": "Lind"},
        {"id": 12, "firstname": "Emil", "lastname": "Andersen"},
        {"id": 13, "firstname": "Emil", "lastname": "Bjerre"},
    ]

    def api(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1/teams":
            return httpx.Response(200, json=teams_data)
        if req.url.path == "/v1/teams/1/members":
            return httpx.Response(200, json=members_data)
        return httpx.Response(404)

    with _make_client(api) as hs:
        # Danish folding: å -> aa / a, ø -> oe / o
        assert hs.find_team("U12 Aarhus")["id"] == 1
        assert hs.find_team("1")["id"] == 1
        assert hs.find_team("osterbro")["id"] == 2
        with pytest.raises(HoldsportError, match="Ambiguous team"):
            hs.find_team("U14")

        assert hs.find_member(1, "soren")["id"] == 10
        assert hs.find_member(1, "soeren")["id"] == 10
        assert hs.find_member(1, "orn")["id"] == 11
        assert hs.find_member(1, "oern")["id"] == 11
        assert hs.find_member(1, "Emil Bjerre")["id"] == 13
        with pytest.raises(HoldsportError, match="Ambiguous member"):
            hs.find_member(1, "Emil")

        # Auto-resolve via login email
        assert hs.resolve_user(1)["id"] == 10
        assert hs.resolve_user(1, default_user_id=11)["id"] == 11
        assert hs.resolve_user(1, default_member="Ørn")["id"] == 11

    assert normalize_text("Ålborg") == "aalborg"
    assert normalize_text("Ørn", loose=True) == "orn"
    assert member_name({"firstname": "Søren", "lastname": "Møller"}) == "Søren Møller"


def test_api_retries_on_transient_get_but_never_on_post() -> None:
    get_calls = 0
    post_calls = 0

    def api(req: httpx.Request) -> httpx.Response:
        nonlocal get_calls, post_calls
        if req.method == "GET" and req.url.path == "/v1/teams":
            get_calls += 1
            if get_calls < 3:
                return httpx.Response(503)
            return httpx.Response(200, json=[{"id": 1, "name": "Hold A"}])
        if req.method == "POST":
            post_calls += 1
            return httpx.Response(503)
        return httpx.Response(404)

    with _make_client(api, max_retries=2) as hs:
        assert hs.teams() == [{"id": 1, "name": "Hold A"}]
        assert get_calls == 3

        with pytest.raises(HoldsportError, match="HTTP 503"):
            hs.join(100, 42)
        assert post_calls == 1


def test_api_auth_error() -> None:
    def api(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    with _make_client(api) as hs, pytest.raises(HoldsportAuthError, match="HTTP 401"):
        hs.teams()


def test_join_api_fast_path() -> None:
    captured: list[dict[str, Any]] = []

    def api(req: httpx.Request) -> httpx.Response:
        captured.append(json.loads(req.content.decode()))
        return httpx.Response(201, json={"status_code": JOINED})

    with _make_client(api) as hs:
        hs.join(55, 42)

    assert captured == [{"activities_user": {"user_id": 42, "picked": 1, "joined_status": JOINED}}]


def test_join_falls_back_to_website_even_on_http_500() -> None:
    state = {"attending": False}
    posted_forms: list[dict[str, list[str]]] = []

    def api(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path == "/v1/user":
            return httpx.Response(200, json={"id": 42, "email": "soren@example.dk"})
        # API returns 201 but keeps DECLINED because user already answered before.
        return httpx.Response(201, json={"status_code": DECLINED})

    def web(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/" and req.method == "GET":
            return httpx.Response(200, text=FRONT_PAGE_HTML)
        if req.url.path == "/sessions" and req.method == "POST":
            form = parse_qs(req.content.decode())
            assert form["authenticity_token"] == ["rails-meta-token-123"]
            assert form["_csrf_token"] == ["phoenix-form-token-456"]
            return httpx.Response(200, text=LOGGED_IN_HOME)
        if req.url.path == "/activities/55" and req.method == "GET":
            choice = (
                "<div class='attending choice'></div>"
                if state["attending"]
                else "<div class='not_attending choice'></div>"
            )
            html = f"""<html><body><a href="/sign_out">Log ud</a>{choice}
            <form action="/activities/55/activities_users/777" method="post">
              <input name="authenticity_token" value="act-tok-9">
            </form></body></html>"""
            return httpx.Response(200, text=html)
        if req.url.path == "/activities/55/activities_users/777" and req.method == "POST":
            posted_forms.append(parse_qs(req.content.decode()))
            state["attending"] = True
            return httpx.Response(500, text="Internal Server Error")
        return httpx.Response(404)

    with _make_client(api, web) as hs:
        hs.join(55, 42)

    assert len(posted_forms) == 1
    assert posted_forms[0]["_method"] == ["put"]
    assert posted_forms[0]["authenticity_token"] == ["act-tok-9"]
    assert posted_forms[0]["activities_user[joined_status]"] == ["1"]


def test_join_refuses_website_fallback_for_different_user() -> None:
    web_calls: list[str] = []

    def api(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path == "/v1/user":
            return httpx.Response(200, json={"id": 42, "email": "soren@example.dk"})
        if req.method == "POST":
            return httpx.Response(201, json={"status_code": DECLINED})
        return httpx.Response(404)

    def web(req: httpx.Request) -> httpx.Response:
        web_calls.append(f"{req.method} {req.url.path}")
        return httpx.Response(200, text=LOGGED_IN_HOME)

    with _make_client(api, web) as hs, pytest.raises(HoldsportError, match="logged-in account"):
        hs.join(55, 99)

    assert web_calls == []


def test_join_refuses_website_fallback_when_authenticated_user_unknown() -> None:
    web_calls: list[str] = []

    def api(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            return httpx.Response(201, json={"status_code": DECLINED})
        return httpx.Response(404)

    def web(req: httpx.Request) -> httpx.Response:
        web_calls.append(f"{req.method} {req.url.path}")
        return httpx.Response(200, text=LOGGED_IN_HOME)

    with _make_client(api, web) as hs, pytest.raises(HoldsportError, match="could not verify"):
        hs.join(55, 42)

    assert web_calls == []


def test_join_answer_form_falls_back_to_meta_csrf_token() -> None:
    state = {"attending": False}
    posted_forms: list[dict[str, list[str]]] = []

    def api(req: httpx.Request) -> httpx.Response:
        if req.method == "GET" and req.url.path == "/v1/user":
            return httpx.Response(200, json={"id": 42, "email": "soren@example.dk"})
        return httpx.Response(201, json={"status_code": DECLINED})

    def web(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/" and req.method == "GET":
            return httpx.Response(200, text=FRONT_PAGE_HTML)
        if req.url.path == "/sessions" and req.method == "POST":
            return httpx.Response(200, text=LOGGED_IN_HOME)
        if req.url.path == "/activities/55" and req.method == "GET":
            choice = (
                "<div class='attending choice'></div>"
                if state["attending"]
                else "<div class='not_attending choice'></div>"
            )
            html = f"""<html><head><meta name="csrf-token" content="meta-join-tok"></head>
            <body><a href="/sign_out">Log ud</a>{choice}
            <form action="/activities/55/activities_users/777" method="post"></form></body></html>"""
            return httpx.Response(200, text=html)
        if req.url.path == "/activities/55/activities_users/777" and req.method == "POST":
            posted_forms.append(parse_qs(req.content.decode()))
            state["attending"] = True
            return httpx.Response(200, text="ok")
        return httpx.Response(404)

    with _make_client(api, web) as hs:
        hs.join(55, 42)

    assert len(posted_forms) == 1
    assert posted_forms[0]["authenticity_token"] == ["meta-join-tok"]


def test_decline_validates_reason_and_verifies_state() -> None:
    state = {"declined": False}
    posted: dict[str, Any] = {}

    def api(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    def web(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/" and req.method == "GET":
            return httpx.Response(200, text=FRONT_PAGE_HTML)
        if req.url.path == "/sessions" and req.method == "POST":
            return httpx.Response(200, text=LOGGED_IN_HOME)
        if req.url.path == "/activities/88" and req.method == "GET":
            choice = (
                '<div class="not_attending choice"></div>'
                if state["declined"]
                else '<div class="attending choice"></div>'
            )
            html = f'<html><head><meta name="csrf-token" content="meta-88"></head><body><a href="/sign_out">Log ud</a>{choice}</body></html>'
            return httpx.Response(200, text=html)
        if req.url.path == "/activities/88/unattends" and req.method == "POST":
            posted["form"] = parse_qs(req.content.decode())
            posted["csrf_header"] = req.headers.get("X-CSRF-Token")
            state["declined"] = True
            return httpx.Response(200, text="ok")
        return httpx.Response(404)

    with _make_client(api, web) as hs:
        with pytest.raises(ValueError, match="reason"):
            hs.decline(88, "   ")
        hs.decline(88, "  Arbejde  ")

    assert posted["form"]["unattend_reason"] == ["Arbejde"]
    assert posted["form"]["authenticity_token"] == ["meta-88"]
    assert posted["csrf_header"] == "meta-88"


@pytest.mark.parametrize(
    ("include_unattends_form", "expected_token"),
    [
        (True, "unattend-form-tok"),
        (False, "meta-88-tok"),
    ],
)
def test_decline_scopes_csrf_token_to_unattends_form(include_unattends_form: bool, expected_token: str) -> None:
    state = {"declined": False}
    posted: dict[str, Any] = {}

    def api(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    def web(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/" and req.method == "GET":
            return httpx.Response(200, text=FRONT_PAGE_HTML)
        if req.url.path == "/sessions" and req.method == "POST":
            return httpx.Response(200, text=LOGGED_IN_HOME)
        if req.url.path == "/activities/88" and req.method == "GET":
            choice = (
                '<div class="not_attending choice"></div>'
                if state["declined"]
                else '<div class="attending choice"></div>'
            )
            unattend_form = (
                '<form action="/activities/88/unattends" method="post">'
                '<input type="hidden" name="authenticity_token" value="unattend-form-tok">'
                "</form>"
                if include_unattends_form
                else ""
            )
            html = (
                '<html><head><meta name="csrf-token" content="meta-88-tok"></head><body>'
                '<a href="/sign_out">Log ud</a>'
                '<form action="/other_action"><input name="authenticity_token" value="wrong-other-tok"></form>'
                f"{unattend_form}{choice}</body></html>"
            )
            return httpx.Response(200, text=html)
        if req.url.path == "/activities/88/unattends" and req.method == "POST":
            posted["form"] = parse_qs(req.content.decode())
            posted["csrf_header"] = req.headers.get("X-CSRF-Token")
            state["declined"] = True
            return httpx.Response(200, text="ok")
        return httpx.Response(404)

    with _make_client(api, web) as hs:
        hs.decline(88, "Syg")

    assert posted["form"]["authenticity_token"] == [expected_token]
    assert posted["csrf_header"] == expected_token


def test_messages_chat_rooms_and_web_session_expiry_recovery() -> None:
    login_count = 0
    msg_requests = 0

    def api(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    def web(req: httpx.Request) -> httpx.Response:
        nonlocal login_count, msg_requests
        if req.url.path == "/" and req.method == "GET":
            return httpx.Response(200, text=FRONT_PAGE_HTML)
        if req.url.path == "/sessions" and req.method == "POST":
            login_count += 1
            return httpx.Response(200, text=LOGGED_IN_HOME)
        if req.url.path == "/message_center":
            msg_requests += 1
            # Simulate an expired session on the 2nd message_center read:
            if msg_requests == 2:
                return httpx.Response(200, text="<html><body>Please log in</body></html>")
            return httpx.Response(200, text=MESSAGE_CENTER_HTML)
        if req.url.path == "/chat":
            return httpx.Response(200, text=CHAT_HTML)
        return httpx.Response(404)

    with _make_client(api, web) as hs:
        msgs = hs.messages()
        assert len(msgs) == 2
        assert msgs[0] == {
            "id": "m1",
            "sender": "Træner Søren",
            "when": "3. nov",
            "subject": "Kamp på lørdag",
            "text": "Husk benskinner og drikkedunk!",
            "unread": True,
        }
        assert msgs[1]["unread"] is False
        assert login_count == 1

        # Second call hits expired session -> re-logs in once -> succeeds!
        msgs_again = hs.messages()
        assert len(msgs_again) == 2
        assert login_count == 2

        rooms = hs.chat_rooms()
        assert rooms == [
            {
                "id": "c1",
                "name": "U12 Forældre",
                "when": "14:22",
                "last": "Mette: Nogen der kan køre?",
                "unread": True,
            },
            {
                "id": "c2",
                "name": "Trænerteam",
                "when": "2. nov",
                "last": "Søren: Vi ses i hallen",
                "unread": False,
            },
        ]


def test_login_failures() -> None:
    def api(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    def bad_password_web(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/":
            return httpx.Response(200, text=FRONT_PAGE_HTML)
        return httpx.Response(302, headers={"Location": "https://www.holdsport.dk/?invalid_login=1"})

    with _make_client(api, bad_password_web) as hs, pytest.raises(HoldsportAuthError, match="did not accept"):
        hs.messages()

    def null_session_web(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/":
            return httpx.Response(200, text=FRONT_PAGE_HTML)
        return httpx.Response(200, text="<html><body>Front page without sign_out</body></html>")

    with _make_client(api, null_session_web) as hs, pytest.raises(HoldsportAuthError, match="kept no session"):
        hs.messages()
