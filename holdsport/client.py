from __future__ import annotations

import contextlib
import logging
import math
import os
import re
import time
import unicodedata
from typing import Any

import httpx
import lxml.etree
import lxml.html

API = "https://api.holdsport.dk/v1"
WEB = "https://www.holdsport.dk"

# The reasons the website offers when you decline. Any text is accepted.
DECLINE_REASONS = ("Syg", "Skadet", "Ferie", "Skole", "Arbejde", "Sport", "Andet")

JOINED = 1  # "Tilmeld"
DECLINED = 2  # "Afmeld"

_RETRYABLE_STATUS_CODES = frozenset({429, 502, 503, 504})
_logger = logging.getLogger("holdsport")


class HoldsportError(RuntimeError):
    """Base error raised when Holdsport returns an unexpected response."""


class HoldsportAuthError(HoldsportError):
    """Raised when credentials are missing, rejected, or the web session cannot be established."""


class HoldsportNotFoundError(HoldsportError):
    """Raised when a requested team, activity, or member cannot be found."""


class Holdsport:
    """A Holdsport user. Pass the username (or email) and password you log in with."""

    def __init__(
        self,
        username: str,
        password: str,
        timeout: float = 20.0,
        *,
        max_retries: int = 2,
        retry_backoff: float = 0.5,
        api_transport: httpx.BaseTransport | None = None,
        web_transport: httpx.BaseTransport | None = None,
    ):
        if not username or not username.strip():
            raise ValueError("Holdsport username must not be empty")
        if not password:
            raise ValueError("Holdsport password must not be empty")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a positive finite number")
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")

        self._auth = (username.strip(), password)
        self._timeout = timeout
        self._max_retries = max_retries
        self._retry_backoff = retry_backoff
        self._web_transport = web_transport
        self._api = httpx.Client(
            base_url=API,
            auth=self._auth,
            timeout=timeout,
            headers={"Accept": "application/json"},
            transport=api_transport,
        )
        self._web: httpx.Client | None = None
        self._me: dict[str, Any] | None = None

    @classmethod
    def from_env(cls, *, timeout: float | None = None) -> Holdsport:
        """Create a client from HOLDSPORT_USER (or HOLDSPORT_USERNAME) and HOLDSPORT_PASSWORD."""
        username = (os.environ.get("HOLDSPORT_USER") or os.environ.get("HOLDSPORT_USERNAME") or "").strip()
        password = os.environ.get("HOLDSPORT_PASSWORD") or ""
        if not username or not password:
            raise HoldsportAuthError(
                "Missing Holdsport credentials. Set HOLDSPORT_USER and HOLDSPORT_PASSWORD environment variables."
            )
        if timeout is None:
            raw_timeout = os.environ.get("HOLDSPORT_TIMEOUT", "").strip()
            if raw_timeout:
                try:
                    timeout = float(raw_timeout)
                except ValueError as exc:
                    raise ValueError(f"Invalid HOLDSPORT_TIMEOUT: {raw_timeout!r}") from exc
            else:
                timeout = 20.0
        return cls(username, password, timeout=timeout)

    @property
    def username(self) -> str:
        """The login username or email (never exposes the password)."""
        return self._auth[0]

    def close(self) -> None:
        self._api.close()
        self._close_web()

    def _close_web(self) -> None:
        if self._web is not None:
            self._web.close()
            self._web = None

    def __enter__(self) -> Holdsport:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ---- reading (API) ----

    def _get(self, path: str) -> Any:
        r = self._request_with_retry(self._api, "GET", path)
        if r.status_code in (401, 403):
            raise HoldsportAuthError(f"GET {path}: HTTP {r.status_code} (check HOLDSPORT_USER and HOLDSPORT_PASSWORD)")
        if r.status_code == 404:
            raise HoldsportNotFoundError(f"GET {path}: HTTP 404")
        if r.status_code != 200:
            raise HoldsportError(f"GET {path}: HTTP {r.status_code}")
        try:
            return r.json()
        except ValueError as exc:
            raise HoldsportError(f"GET {path}: response was not valid JSON") from exc

    def _request_with_retry(self, client: httpx.Client, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Execute an HTTP request, retrying only idempotent GET calls on transient failures."""
        attempts = (self._max_retries + 1) if method.upper() == "GET" else 1
        last_exc: Exception | None = None
        for attempt in range(attempts):
            try:
                _logger.debug("%s %s%s (attempt %d/%d)", method, client.base_url, path, attempt + 1, attempts)
                response = client.request(method, path, **kwargs)
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                last_exc = exc
                if attempt + 1 < attempts:
                    self._sleep_backoff(attempt)
                    continue
                raise HoldsportError(f"{method} {path}: {exc}") from exc
            except httpx.HTTPError as exc:
                raise HoldsportError(f"{method} {path}: {exc}") from exc

            if method.upper() == "GET" and response.status_code in _RETRYABLE_STATUS_CODES and attempt + 1 < attempts:
                _logger.debug("%s %s returned HTTP %d; retrying", method, path, response.status_code)
                self._sleep_backoff(attempt, response.headers.get("Retry-After"))
                continue
            return response

        raise HoldsportError(f"{method} {path}: {last_exc}")

    def _sleep_backoff(self, attempt: int, retry_after: str | None = None) -> None:
        delay = self._retry_backoff * (2**attempt)
        if retry_after:
            with contextlib.suppress(ValueError):
                delay = min(max(float(retry_after), 0.0), 10.0)
        if delay > 0:
            time.sleep(delay)

    def me(self) -> dict[str, Any]:
        """The authenticated user's profile (GET /user)."""
        if self._me is not None:
            return self._me
        data = self._get("/user")
        if not isinstance(data, dict):
            raise HoldsportError("GET /user: expected a JSON object")
        self._me = data
        return data

    def _authenticated_user_id(self, *, team_id: int | None = None) -> int | None:
        """Return the authenticated account's numeric user ID via `me()`, falling back to login-matched team members."""
        try:
            me = self.me()
        except HoldsportNotFoundError:
            me = None
        if isinstance(me, dict):
            uid = _parse_int(me.get("id"))
            if uid is not None:
                return uid

        login = self._auth[0].strip().casefold()
        team_ids: list[int] = []
        if team_id is not None:
            team_ids = [team_id]
        else:
            try:
                team_ids = [tid for t in self.teams() if (tid := _parse_int(t.get("id"))) is not None]
            except HoldsportError:
                return None

        for tid in team_ids:
            try:
                members = self.members(tid)
            except HoldsportError:
                continue
            for field in ("email", "username"):
                exact = [m for m in members if str(m.get(field) or "").strip().casefold() == login]
                if len(exact) == 1:
                    uid = _parse_int(exact[0].get("id"))
                    if uid is not None:
                        return uid
        return None

    def _matches_authenticated_user(self, query: str, auth_uid: int) -> bool:
        """Return True if `query` (numeric ID, email, username, or name) refers to the authenticated user."""
        numeric = _parse_int(query)
        if numeric is not None:
            return numeric == auth_uid
        if query.strip().casefold() == self._auth[0].strip().casefold():
            return True
        profiles: list[dict[str, Any]] = []
        if isinstance(self._me, dict):
            profiles.append(self._me)
        else:
            with contextlib.suppress(HoldsportNotFoundError):
                profiles.append(self.me())
        if not profiles:
            with contextlib.suppress(HoldsportError):
                for t in self.teams():
                    tid = _parse_int(t.get("id"))
                    if tid is None:
                        continue
                    for m in self.members(tid):
                        if _parse_int(m.get("id")) == auth_uid:
                            profiles.append(m)
                            break
                    if profiles:
                        break
        if not profiles:
            return False
        try:
            matched = _match_member(profiles, query, team_id=0)
            return _parse_int(matched.get("id")) == auth_uid
        except HoldsportError:
            return False

    def teams(self) -> list[dict[str, Any]]:
        """Teams the user belongs to: id, name, role."""
        data = self._get("/teams")
        if not isinstance(data, list):
            raise HoldsportError("GET /teams: expected a JSON list")
        return data

    def activities(self, team_id: int) -> list[dict[str, Any]]:
        """Upcoming activities of a team.

        Each has id, name, starttime, endtime, place, comment, event_type, activities_users
        (who answered and how) and no_rsvp (who has not answered yet).
        """
        data = self._get(f"/teams/{team_id}/activities")
        if not isinstance(data, list):
            raise HoldsportError(f"GET /teams/{team_id}/activities: expected a JSON list")
        return data

    def activity(self, team_id: int, activity_id: int) -> dict[str, Any]:
        """Find a single upcoming activity in a team by its ID."""
        for item in self.activities(team_id):
            if item.get("id") == activity_id:
                return item
        raise HoldsportNotFoundError(f"activity {activity_id} not found in team {team_id}")

    def members(self, team_id: int) -> list[dict[str, Any]]:
        """Members of a team."""
        data = self._get(f"/teams/{team_id}/members")
        if not isinstance(data, list):
            raise HoldsportError(f"GET /teams/{team_id}/members: expected a JSON list")
        return data

    def unanswered(self, team_id: int, user_id: int) -> list[dict[str, Any]]:
        """Activities this user has not answered yet."""
        return [a for a in self.activities(team_id) if any(u.get("id") == user_id for u in a.get("no_rsvp", []))]

    # ---- lookup helpers ----

    def find_team(self, team: int | str) -> dict[str, Any]:
        """Resolve a team by numeric ID or name (case, prefix, and Danish æ/ø/å tolerant).

        Refuses to guess if multiple teams match equally well.
        """
        teams = self.teams()
        return _match_team(teams, team)

    def find_member(self, team_id: int, query: int | str) -> dict[str, Any]:
        """Resolve a team member by numeric ID, email, or name (Danish æ/ø/å tolerant).

        Refuses to guess if multiple members match equally well.
        """
        members = self.members(team_id)
        return _match_member(members, query, team_id=team_id)

    def resolve_user(
        self,
        team_id: int,
        user: int | str | None = None,
        *,
        default_user_id: int | None = None,
        default_member: str | None = None,
    ) -> dict[str, Any]:
        """Resolve which member of `team_id` to act for or inspect.

        Resolution order:
        1. Explicit `user` argument (numeric ID, email, or name)
        2. `default_user_id` (e.g. from HOLDSPORT_USER_ID)
        3. `default_member` (e.g. from HOLDSPORT_MEMBER)
        4. Automatic match against this client's login username/email in the team's member list
        """
        members = self.members(team_id)
        if user is not None and str(user).strip():
            return _match_member(members, user, team_id=team_id)
        if default_user_id is not None:
            return _match_member(members, default_user_id, team_id=team_id)
        if default_member and default_member.strip():
            return _match_member(members, default_member.strip(), team_id=team_id)

        login = self._auth[0].strip().lower()
        for field in ("email", "username"):
            exact = [m for m in members if str(m.get(field) or "").strip().lower() == login]
            if len(exact) == 1:
                return exact[0]
        if len(members) == 1:
            return members[0]
        raise HoldsportNotFoundError(
            f"Could not determine which member in team {team_id} corresponds to login {self._auth[0]!r}. "
            "Pass `user` (name or numeric ID) or set HOLDSPORT_USER_ID / HOLDSPORT_MEMBER."
        )

    # ---- answering ----

    def join(self, activity_id: int, user_id: int) -> None:
        """Sign up for an activity ("Tilmeld").

        The API sets a first answer. Once a user has answered, the API still returns 201 but
        ignores the change, so in that case the website's own form is used instead (only when
        `user_id` matches the authenticated account, since the website always mutates the
        logged-in account).
        """
        r = self._request_with_retry(
            self._api,
            "POST",
            f"/activities/{activity_id}/activities_users",
            json={"activities_user": {"user_id": user_id, "picked": 1, "joined_status": JOINED}},
        )
        if r.status_code in (401, 403):
            raise HoldsportAuthError(f"join {activity_id}: HTTP {r.status_code}")
        if r.status_code == 404:
            raise HoldsportNotFoundError(f"join {activity_id}: HTTP 404")
        if r.status_code not in (200, 201):
            raise HoldsportError(f"join {activity_id}: HTTP {r.status_code}")

        try:
            body = r.json()
        except ValueError:
            body = {}
        if isinstance(body, dict) and body.get("status_code") == JOINED:
            return

        auth_user_id = self._authenticated_user_id()
        if auth_user_id is None:
            raise HoldsportError(
                f"join {activity_id}: API did not update attendance for user {user_id}, and could not verify "
                "the authenticated user before falling back to the website form"
            )
        if auth_user_id != user_id:
            raise HoldsportError(
                f"join {activity_id}: API did not update attendance for user {user_id}; cannot fall back to the "
                f"website form because it only updates the logged-in account (user_id={auth_user_id})"
            )

        page = self._web_get(f"/activities/{activity_id}")
        action, token = _find_answer_form(page.text, activity_id)
        if not action or not token:
            raise HoldsportError(f"join {activity_id}: no answer form on the activity page")
        web = self._login()
        r = self._request_with_retry(
            web,
            "POST",
            action,
            data={"utf8": "✓", "_method": "put", "authenticity_token": token, "activities_user[joined_status]": JOINED},
        )
        # The site has answered this request with HTTP 500 while still saving it, so the
        # page is read back instead of trusting the status code.
        self._expect(activity_id, "attending", f"join {activity_id}: HTTP {r.status_code}, still not signed up")

    def decline(self, activity_id: int, reason: str) -> None:
        """Decline an activity ("Afmeld") with a reason, as the website requires.

        The API has no route for this, so it goes through the website with a session login.
        Note: declining always acts as the logged-in Holdsport account.
        """
        cleaned_reason = reason.strip()
        if not cleaned_reason:
            raise ValueError("Holdsport requires a reason to decline")
        page = self._web_get(f"/activities/{activity_id}")
        token = _find_unattend_token(page.text, activity_id)
        if not token:
            raise HoldsportError(f"decline {activity_id}: no CSRF token on activity page")
        web = self._login()
        r = self._request_with_retry(
            web,
            "POST",
            f"/activities/{activity_id}/unattends",
            data={"utf8": "✓", "authenticity_token": token, "unattend_reason": cleaned_reason},
            headers={"X-CSRF-Token": token},
        )
        self._expect(activity_id, "not_attending", f"decline {activity_id}: HTTP {r.status_code}, still not declined")

    def _expect(self, activity_id: int, state: str, error: str) -> None:
        page = self._web_get(f"/activities/{activity_id}").text
        if not _has_choice_state(page, state):
            raise HoldsportError(error)

    def status(self, team_id: int, activity_id: int, user_id: int) -> str | None:
        """The user's current answer on an activity, e.g. "Tilmeldt" or "Afmeldt"; None if unanswered."""
        activity = self.activity(team_id, activity_id)
        for u in activity.get("activities_users", []):
            if u.get("user_id") == user_id:
                return u.get("status")
        return None

    # ---- messages (website only: the API has none) ----

    def messages(self) -> list[dict[str, Any]]:
        """The message center: id, sender, when (as shown, e.g. "3. nov"), subject, text, unread.
        Reading the page does not mark anything read."""
        page = self._web_get("/message_center")
        doc = _parse_html(page.text, "/message_center")
        out: list[dict[str, Any]] = []
        for row in doc.find_class("message_row"):
            out.append(
                {
                    "id": row.get("phx-value-id") or "",
                    "sender": _text(row, "sender"),
                    "when": _text(row, "timestamp"),
                    "subject": _text(row, "subject"),
                    "text": _text(row, "message"),
                    "unread": "unread" in (row.get("class") or "").split(),
                }
            )
        return out

    def chat_rooms(self) -> list[dict[str, Any]]:
        """Every chat room with its latest message: id, name, when (as shown), last ("Author: text"),
        unread. The full history of a room is only on the page's live socket, not here."""
        page = self._web_get("/chat")
        doc = _parse_html(page.text, "/chat")
        out: list[dict[str, Any]] = []
        for row in doc.find_class("chat_room_row"):
            last = [" ".join(m.text_content().split()) for m in row.find_class("chat_room_message")]
            out.append(
                {
                    "id": row.get("phx-value-id") or "",
                    "name": _text(row, "chat_room_name"),
                    "when": _text(row, "timestamp"),
                    "last": next((m for m in last if m), ""),
                    "unread": "unread" in (row.get("class") or "").split() or bool(row.find_class("unread")),
                }
            )
        return out

    # ---- website session ----

    def _web_get(self, path: str) -> httpx.Response:
        """GET a logged-in website page, re-authenticating once if the session expired."""
        for attempt in range(2):
            web = self._login()
            r = self._request_with_retry(web, "GET", path)
            if r.status_code == 404:
                raise HoldsportNotFoundError(f"GET {WEB}{path}: HTTP 404")
            if r.status_code != 200:
                raise HoldsportError(f"GET {WEB}{path}: HTTP {r.status_code}")
            if "/sign_out" in r.text:
                return r
            if attempt == 0:
                _logger.debug("Web session appears expired on %s; re-logging in", path)
                self._close_web()
                continue
            raise HoldsportAuthError(f"GET {WEB}{path}: website returned a logged-out page after re-login")
        raise HoldsportAuthError(f"GET {WEB}{path}: website session failed")

    def _login(self) -> httpx.Client:
        if self._web is not None:
            return self._web
        web = httpx.Client(
            base_url=WEB,
            timeout=self._timeout,
            follow_redirects=True,
            headers={"Accept": "text/html,application/xhtml+xml"},
            transport=self._web_transport,
        )
        try:
            front = self._request_with_retry(web, "GET", "/")
            if front.status_code != 200:
                raise HoldsportError(f"login: front page HTTP {front.status_code}")
            # The login form carries a Phoenix-style _csrf_token, but the site is Rails and checks the
            # meta csrf-token as authenticity_token. Without it (since 09/11 2026) the password is still
            # checked and the redirect says login_suc=t, but the session is thrown away (null_session),
            # so every page after it is the logged-out front page. Send both.
            form_token = _token(front.text, "_csrf_token")
            rails_token = _meta_token(front.text)
            if not form_token and not rails_token:
                raise HoldsportError("login: no CSRF token on the front page")
            data: dict[str, str] = {
                "session[username]": self._auth[0],
                "session[password]": self._auth[1],
                "session[remember_me]": "0",
            }
            if rails_token:
                data["authenticity_token"] = rails_token
            if form_token:
                data["_csrf_token"] = form_token
            r = self._request_with_retry(web, "POST", "/sessions", data=data)
            if "invalid_login" in str(r.url):
                raise HoldsportAuthError("login: website did not accept the username and password")
            if "/sign_out" not in r.text:
                raise HoldsportAuthError(
                    "login: the password was accepted but the website kept no session (login changed?)"
                )
        except Exception:
            web.close()
            raise
        self._web = web
        return web


def member_name(member: dict[str, Any]) -> str:
    """Return a clean full name for a Holdsport member dict."""
    full = str(member.get("name") or "").strip()
    if full:
        return " ".join(full.split())
    parts = [str(member.get("firstname") or "").strip(), str(member.get("lastname") or "").strip()]
    joined = " ".join(p for p in parts if p)
    return joined or str(member.get("username") or member.get("email") or member.get("id") or "Unknown")


def normalize_text(value: str, *, loose: bool = False) -> str:
    """Normalize text for case- and Danish æ/ø/å-tolerant matching."""
    text = " ".join(value.strip().casefold().split())
    if loose:
        text = text.replace("æ", "a").replace("ø", "o").replace("å", "a")
    else:
        text = text.replace("æ", "ae").replace("ø", "oe").replace("å", "aa")
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def text_matches(query: str, text: str) -> bool:
    """Return True if `query` matches within `text`, tolerating case and Danish æ/ø/å (both ae/oe/aa and a/o/a)."""
    return normalize_text(query, loose=False) in normalize_text(text, loose=False) or normalize_text(
        query, loose=True
    ) in normalize_text(text, loose=True)


def _parse_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        s = value.strip()
        if s.isdigit():
            return int(s)
    return None


def _match_team(teams: list[dict[str, Any]], query: int | str) -> dict[str, Any]:
    if not teams:
        raise HoldsportNotFoundError("This Holdsport account does not belong to any teams")

    numeric = _parse_int(query)
    if numeric is not None:
        for t in teams:
            if t.get("id") == numeric:
                return t
        available = ", ".join(f"{t.get('name', '?')} ({t.get('id')})" for t in teams)
        raise HoldsportNotFoundError(f"Team {numeric} not found. Available teams: {available}")

    raw = str(query).strip()
    if not raw:
        raise ValueError("Team query must not be empty")

    for loose in (False, True):
        q = normalize_text(raw, loose=loose)
        exact = [t for t in teams if normalize_text(str(t.get("name") or ""), loose=loose) == q]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            raise _ambiguous_error("team", raw, [(t.get("name", "?"), t.get("id")) for t in exact])

        prefix = [t for t in teams if normalize_text(str(t.get("name") or ""), loose=loose).startswith(q)]
        if len(prefix) == 1:
            return prefix[0]
        if len(prefix) > 1:
            raise _ambiguous_error("team", raw, [(t.get("name", "?"), t.get("id")) for t in prefix])

        sub = [t for t in teams if q in normalize_text(str(t.get("name") or ""), loose=loose)]
        if len(sub) == 1:
            return sub[0]
        if len(sub) > 1:
            raise _ambiguous_error("team", raw, [(t.get("name", "?"), t.get("id")) for t in sub])

    available = ", ".join(f"{t.get('name', '?')} ({t.get('id')})" for t in teams)
    raise HoldsportNotFoundError(f"No team matching {raw!r}. Available teams: {available}")


def _match_member(members: list[dict[str, Any]], query: int | str, *, team_id: int) -> dict[str, Any]:
    if not members:
        raise HoldsportNotFoundError(f"Team {team_id} has no members")

    numeric = _parse_int(query)
    if numeric is not None:
        for m in members:
            if m.get("id") == numeric:
                return m
        raise HoldsportNotFoundError(f"Member {numeric} not found in team {team_id}")

    raw = str(query).strip()
    if not raw:
        raise ValueError("Member query must not be empty")

    raw_lower = raw.casefold()
    for field in ("email", "username"):
        exact_id = [m for m in members if str(m.get(field) or "").strip().casefold() == raw_lower]
        if len(exact_id) == 1:
            return exact_id[0]
        if len(exact_id) > 1:
            raise _ambiguous_error("member", raw, [(member_name(m), m.get("id")) for m in exact_id])

    for loose in (False, True):
        q = normalize_text(raw, loose=loose)

        exact_full = [m for m in members if normalize_text(member_name(m), loose=loose) == q]
        if len(exact_full) == 1:
            return exact_full[0]
        if len(exact_full) > 1:
            raise _ambiguous_error("member", raw, [(member_name(m), m.get("id")) for m in exact_full])

        exact_first = [m for m in members if normalize_text(str(m.get("firstname") or ""), loose=loose) == q]
        if len(exact_first) == 1:
            return exact_first[0]
        if len(exact_first) > 1:
            raise _ambiguous_error("member", raw, [(member_name(m), m.get("id")) for m in exact_first])

        prefix = [
            m
            for m in members
            if normalize_text(member_name(m), loose=loose).startswith(q)
            or normalize_text(str(m.get("firstname") or ""), loose=loose).startswith(q)
        ]
        if len(prefix) == 1:
            return prefix[0]
        if len(prefix) > 1:
            raise _ambiguous_error("member", raw, [(member_name(m), m.get("id")) for m in prefix])

        sub = [m for m in members if q in normalize_text(member_name(m), loose=loose)]
        if len(sub) == 1:
            return sub[0]
        if len(sub) > 1:
            raise _ambiguous_error("member", raw, [(member_name(m), m.get("id")) for m in sub])

    raise HoldsportNotFoundError(f"No member matching {raw!r} in team {team_id}")


def _ambiguous_error(kind: str, query: str, matches: list[tuple[Any, Any]]) -> HoldsportError:
    listing = ", ".join(f"{name} (id={item_id})" for name, item_id in matches)
    return HoldsportError(f"Ambiguous {kind} {query!r}; matches: {listing}. Be more specific or pass the numeric ID.")


def _parse_html(html: str, path: str) -> lxml.html.HtmlElement:
    if not html or not html.strip():
        raise HoldsportError(f"GET {WEB}{path}: empty HTML response")
    try:
        return lxml.html.fromstring(html)
    except (lxml.etree.ParserError, ValueError) as exc:
        raise HoldsportError(f"GET {WEB}{path}: failed to parse HTML") from exc


def _has_choice_state(html: str, state: str) -> bool:
    if f"<div class='{state} choice'>" in html or f'<div class="{state} choice">' in html:
        return True
    try:
        doc = lxml.html.fromstring(html)
    except (lxml.etree.ParserError, ValueError):
        return False
    for el in doc.find_class("choice"):
        classes = (el.get("class") or "").split()
        if state in classes:
            return True
    return False


def _find_answer_form(html: str, activity_id: int) -> tuple[str | None, str | None]:
    m = re.search(
        rf"""<form[^>]+action=["'](/activities/{activity_id}/activities_users/\d+)["'](.*?)</form>""",
        html,
        re.S,
    )
    if m:
        token = _token(m.group(2), "authenticity_token") or _meta_token(html)
        return m.group(1), token
    return None, None


def _find_unattend_token(html: str, activity_id: int) -> str | None:
    m = re.search(
        rf"""<form[^>]+action=["']/activities/{activity_id}/unattends["'](.*?)</form>""",
        html,
        re.S,
    )
    if m:
        token = _token(m.group(1), "authenticity_token")
        if token:
            return token
    return _meta_token(html)


def _text(el: Any, cls: str) -> str:
    found = el.find_class(cls)
    return " ".join(found[0].text_content().split()) if found else ""


def _token(html: str, name: str) -> str | None:
    escaped = re.escape(name)
    m = re.search(rf"""name=["']{escaped}["'][^>]*value=["']([^"']+)["']""", html) or re.search(
        rf"""value=["']([^"']+)["'][^>]*name=["']{escaped}["']""", html
    )
    return m.group(1) if m else None


def _meta_token(html: str) -> str | None:
    m = re.search(r"""<meta[^>]+name=["']csrf-token["'][^>]+content=["']([^"']+)["']""", html) or re.search(
        r"""<meta[^>]+content=["']([^"']+)["'][^>]+name=["']csrf-token["']""", html
    )
    return m.group(1) if m else None
