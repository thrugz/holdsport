from __future__ import annotations

import json
import logging
import math
import os
import sys
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import __version__
from .client import (
    DECLINE_REASONS,
    Holdsport,
    HoldsportError,
    HoldsportNotFoundError,
    member_name,
    text_matches,
)
from .formatting import (
    DEFAULT_TZ,
    compact_activity_dict,
    filter_activities,
    format_activities,
    format_activity_detail,
    format_chat_rooms,
    format_members,
    format_messages,
    format_teams,
    format_timespan,
    get_timezone,
    user_answer_for_activity,
)

WRITE_TOOLS = frozenset({"holdsport_join", "holdsport_decline"})
_WRITE_ALIASES = {
    "join": "holdsport_join",
    "holdsport_join": "holdsport_join",
    "decline": "holdsport_decline",
    "holdsport_decline": "holdsport_decline",
}

_READ_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)
_WRITE_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=True,
    open_world_hint=True,
)

_SERVER_INSTRUCTIONS = """Holdsport MCP server for Danish sports clubs (holdsport.dk).

Guidelines:
- Teams and members can be passed by name (case-, prefix-, and Danish æ/ø/å-insensitive) or numeric ID.
- Start with `holdsport_overview` for a compact digest of upcoming activities, unanswered invitations, and unread messages.
- Times are displayed in local time (Europe/Copenhagen by default).
- Reading the message center and chat rooms never marks anything as read.
- Write tools (`holdsport_join`, `holdsport_decline`) are disabled unless `HOLDSPORT_ENABLE_WRITE` is set.
- Always confirm with the user before changing attendance. Declining requires a reason (suggested: Syg, Skadet, Ferie, Skole, Arbejde, Sport, Andet, or custom text) and always acts as the logged-in account.
"""


def parse_enabled_writes(raw: str | None) -> frozenset[str]:
    """Parse HOLDSPORT_ENABLE_WRITE into the set of enabled write tool names.

    - Unset, empty, '0', 'false', 'off', 'no' -> no write tools
    - '1', 'true', 'all', 'yes', '*' -> all write tools
    - Comma-separated tool names (e.g. 'holdsport_join' or 'join,decline') -> matching subset
    """
    if not raw:
        return frozenset()
    cleaned = raw.strip().casefold()
    if cleaned in ("", "0", "false", "off", "no"):
        return frozenset()
    if cleaned in ("1", "true", "all", "yes", "*"):
        return WRITE_TOOLS
    enabled: set[str] = set()
    for part in cleaned.split(","):
        canonical = _WRITE_ALIASES.get(part.strip())
        if canonical:
            enabled.add(canonical)
    return frozenset(enabled)


@dataclass(frozen=True)
class ServerConfig:
    """Runtime configuration for the Holdsport MCP server."""

    default_team: str | None = None
    default_user_id: int | None = None
    default_member: str | None = None
    enabled_writes: frozenset[str] = frozenset()
    timezone: str = DEFAULT_TZ
    timeout: float = 20.0
    debug: bool = False

    @classmethod
    def from_env(cls) -> ServerConfig:
        raw_uid = os.environ.get("HOLDSPORT_USER_ID", "").strip()
        default_user_id: int | None = None
        if raw_uid:
            if not raw_uid.isdigit():
                raise ValueError(f"HOLDSPORT_USER_ID must be a numeric ID, got {raw_uid!r}")
            default_user_id = int(raw_uid)

        raw_timeout = os.environ.get("HOLDSPORT_TIMEOUT", "").strip()
        timeout = 20.0
        if raw_timeout:
            try:
                timeout = float(raw_timeout)
            except ValueError as exc:
                raise ValueError(f"HOLDSPORT_TIMEOUT must be a positive finite number, got {raw_timeout!r}") from exc
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError(f"HOLDSPORT_TIMEOUT must be a positive finite number, got {raw_timeout!r}")

        debug_raw = os.environ.get("HOLDSPORT_DEBUG", "").strip().casefold()
        debug = debug_raw in ("1", "true", "yes", "on")

        return cls(
            default_team=os.environ.get("HOLDSPORT_TEAM", "").strip() or None,
            default_user_id=default_user_id,
            default_member=os.environ.get("HOLDSPORT_MEMBER", "").strip() or None,
            enabled_writes=parse_enabled_writes(os.environ.get("HOLDSPORT_ENABLE_WRITE")),
            timezone=os.environ.get("HOLDSPORT_TZ", "").strip() or DEFAULT_TZ,
            timeout=timeout,
            debug=debug,
        )


def configure_logging(*, debug: bool = False) -> None:
    """Configure logging strictly on stderr so stdout remains clean for stdio MCP JSON-RPC."""
    level = logging.DEBUG if debug else logging.WARNING
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    logger = logging.getLogger("holdsport")
    logger.handlers.clear()
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False


class _ClientHolder:
    """Lazily initializes and thread-safely guards a shared Holdsport client."""

    def __init__(self, factory: Callable[[], Holdsport]) -> None:
        self._factory = factory
        self._client: Holdsport | None = None
        self._lock = threading.RLock()

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    def get(self) -> Holdsport:
        with self._lock:
            if self._client is None:
                self._client = self._factory()
            return self._client

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                self._client.close()
                self._client = None


def create_server(
    config: ServerConfig | None = None,
    *,
    client_factory: Callable[[], Holdsport] | None = None,
) -> MCPServer:
    """Build and configure the Holdsport MCPServer instance."""
    cfg = config if config is not None else ServerConfig.from_env()
    tz = get_timezone(cfg.timezone)
    factory = client_factory or (lambda: Holdsport.from_env(timeout=cfg.timeout))
    holder = _ClientHolder(factory)

    @asynccontextmanager
    async def lifespan(_app: MCPServer) -> AsyncIterator[None]:
        try:
            yield
        finally:
            holder.close()

    server = MCPServer(
        name="holdsport",
        title="Holdsport",
        description="Read teams, activities, members, messages, and chat rooms from Holdsport (holdsport.dk), and optionally sign up or decline.",
        instructions=_SERVER_INSTRUCTIONS,
        website_url="https://github.com/thrugz/holdsport",
        version=__version__,
        lifespan=lifespan,
    )

    def _resolve_team(hs: Holdsport, team: str | None) -> dict[str, Any]:
        target = (team or "").strip() or cfg.default_team
        if target:
            return hs.find_team(target)
        teams = hs.teams()
        if len(teams) == 1:
            return teams[0]
        if not teams:
            raise HoldsportNotFoundError("This Holdsport account does not belong to any teams.")
        names = ", ".join(f"{t.get('name', '?')} (id={t.get('id')})" for t in teams)
        raise HoldsportError(
            f"Multiple teams found; specify `team` (name or ID) or set HOLDSPORT_TEAM. Available: {names}"
        )

    def _try_resolve_user_id(hs: Holdsport, team_id: int, user: str | None) -> tuple[int | None, str | None]:
        """Resolve a user when requested or determinable; return (None, None) when optional and unknown."""
        explicit = (user or "").strip() or None
        try:
            member = hs.resolve_user(
                team_id,
                explicit,
                default_user_id=cfg.default_user_id,
                default_member=cfg.default_member,
            )
            uid = member.get("id")
            return (int(uid) if uid is not None else None), member_name(member)
        except HoldsportNotFoundError:
            if explicit is not None:
                raise
            return None, None

    def _find_activity_and_team(
        hs: Holdsport, activity_id: int, team: str | None
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if (team or "").strip() or cfg.default_team:
            team_obj = _resolve_team(hs, team)
            return hs.activity(int(team_obj["id"]), activity_id), team_obj
        teams = hs.teams()
        for team_obj in teams:
            for act in hs.activities(int(team_obj["id"])):
                if act.get("id") == activity_id:
                    return act, team_obj
        raise HoldsportNotFoundError(f"Activity {activity_id} not found in any of your teams' upcoming activities.")

    # ---- Read-only tools ----

    @server.tool(
        name="holdsport_status",
        title="Holdsport status",
        annotations=_READ_ANNOTATIONS,
    )
    def holdsport_status() -> str:
        """Check Holdsport API connectivity, list your teams, and show server configuration (timezone and write-tool status)."""
        try:
            with holder.lock:
                hs = holder.get()
                teams = hs.teams()
                write_list = sorted(cfg.enabled_writes)
                lines = [
                    f"Holdsport connected as: {hs.username}",
                    f"Timezone: {tz.key}",
                    f"Write tools: {', '.join(write_list) if write_list else 'disabled (set HOLDSPORT_ENABLE_WRITE=1 to enable)'}",
                ]
                if cfg.default_team:
                    lines.append(f"Default team: {cfg.default_team}")
                if cfg.default_user_id is not None:
                    lines.append(f"Default user ID: {cfg.default_user_id}")
                elif cfg.default_member:
                    lines.append(f"Default member: {cfg.default_member}")
                lines.append("")
                lines.append(format_teams(teams))
                return "\n".join(lines)
        except (HoldsportError, ValueError) as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(
        name="holdsport_overview",
        title="Holdsport overview",
        annotations=_READ_ANNOTATIONS,
    )
    def holdsport_overview(
        team: str | None = None,
        days: int = 14,
        user: str | None = None,
        include_messages: bool = True,
        format: Literal["text", "json"] = "text",
    ) -> str:
        """Get a compact digest of upcoming activities, unanswered invitations, and unread messages across your teams (or one team)."""
        if days < 1:
            raise ToolError("`days` must be at least 1.")
        try:
            with holder.lock:
                hs = holder.get()
                teams = [_resolve_team(hs, team)] if (team or "").strip() else hs.teams()

                team_digests: list[dict[str, Any]] = []
                for t in teams:
                    tid = int(t["id"])
                    tname = str(t.get("name") or f"Team {tid}")
                    uid, uname = _try_resolve_user_id(hs, tid, user)
                    acts = filter_activities(hs.activities(tid), tz=tz, days=days)
                    unanswered_acts = (
                        [a for a in acts if user_answer_for_activity(a, uid) == "Unanswered"] if uid is not None else []
                    )
                    team_digests.append(
                        {
                            "team": {"id": tid, "name": tname, "role": t.get("role")},
                            "resolved_user": {"id": uid, "name": uname} if uid is not None else None,
                            "upcoming": [
                                compact_activity_dict(a, tz=tz, team_id=tid, team_name=tname, user_id=uid) for a in acts
                            ],
                            "unanswered_ids": [a.get("id") for a in unanswered_acts],
                        }
                    )

                msg_summary: dict[str, Any] | None = None
                web_warning: str | None = None
                if include_messages:
                    try:
                        msgs = hs.messages()
                        rooms = hs.chat_rooms()
                        msg_summary = {
                            "messages_total": len(msgs),
                            "messages_unread": sum(1 for m in msgs if m.get("unread")),
                            "unread_messages": [m for m in msgs if m.get("unread")][:5],
                            "chat_rooms_total": len(rooms),
                            "chat_rooms_unread": sum(1 for r in rooms if r.get("unread")),
                            "unread_chat_rooms": [r for r in rooms if r.get("unread")][:5],
                        }
                    except HoldsportError as exc:
                        web_warning = f"Could not read website messages/chat: {exc}"

                if format == "json":
                    payload: dict[str, Any] = {
                        "timezone": tz.key,
                        "days": days,
                        "teams": team_digests,
                    }
                    if msg_summary is not None:
                        payload["messages"] = msg_summary
                    if web_warning:
                        payload["web_warning"] = web_warning
                    return json.dumps(payload, ensure_ascii=False, indent=2)

                lines = [f"Holdsport overview — next {days} day(s) ({tz.key}):"]
                if not team_digests:
                    lines.append("No teams found on this account.")
                for digest in team_digests:
                    t = digest["team"]
                    upcoming = digest["upcoming"]
                    unanswered_ids = set(digest["unanswered_ids"])
                    lines.append("")
                    header = f"## {t['name']} (id={t['id']})"
                    if digest["resolved_user"]:
                        header += f" — {digest['resolved_user']['name']}"
                    lines.append(header)
                    if not upcoming:
                        lines.append("  No upcoming activities in this window.")
                        continue
                    if unanswered_ids:
                        lines.append(f"  Needs answer ({len(unanswered_ids)}):")
                    for a in upcoming[:15]:
                        marker = " [NEEDS ANSWER]" if a["id"] in unanswered_ids else ""
                        you = f" | You: {a['your_status']}" if a.get("your_status") else ""
                        place = f" @ {a['place']}" if a.get("place") else ""
                        lines.append(f"  - [{a['id']}] {a['when']} | {a['name']}{place}{you}{marker}")
                    if len(upcoming) > 15:
                        lines.append(f"  ... {len(upcoming) - 15} more activity(ies) in this window.")

                if msg_summary is not None:
                    lines.append("")
                    lines.append(
                        f"## Messages & Chat: {msg_summary['messages_unread']} unread message(s) "
                        f"(of {msg_summary['messages_total']}), {msg_summary['chat_rooms_unread']} unread chat room(s) "
                        f"(of {msg_summary['chat_rooms_total']})"
                    )
                    for m in msg_summary["unread_messages"]:
                        lines.append(
                            f"  - [MSG] {m.get('subject') or '(no subject)'} — {m.get('sender')} ({m.get('when')})"
                        )
                    for r in msg_summary["unread_chat_rooms"]:
                        lines.append(f"  - [CHAT] {r.get('name')} ({r.get('when')}): {r.get('last')}")
                elif web_warning:
                    lines.append("")
                    lines.append(f"Note: {web_warning}")

                return "\n".join(lines)
        except (HoldsportError, ValueError) as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(
        name="holdsport_teams",
        title="List Holdsport teams",
        annotations=_READ_ANNOTATIONS,
    )
    def holdsport_teams(format: Literal["text", "json"] = "text") -> str:
        """List all teams this Holdsport account belongs to (id, name, role)."""
        try:
            with holder.lock:
                teams = holder.get().teams()
            if format == "json":
                compact = [{"id": t.get("id"), "name": t.get("name"), "role": t.get("role")} for t in teams]
                return json.dumps(compact, ensure_ascii=False, indent=2)
            return format_teams(teams)
        except (HoldsportError, ValueError) as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(
        name="holdsport_activities",
        title="List team activities",
        annotations=_READ_ANNOTATIONS,
    )
    def holdsport_activities(
        team: str | None = None,
        days: int | None = None,
        event_type: str | None = None,
        query: str | None = None,
        only_unanswered: bool = False,
        user: str | None = None,
        limit: int = 25,
        format: Literal["text", "json"] = "text",
    ) -> str:
        """List upcoming activities for a team (by name or ID), with optional filters for days ahead, event type, text query, or unanswered status."""
        if limit < 1:
            raise ToolError("`limit` must be at least 1.")
        if days is not None and days < 1:
            raise ToolError("`days` must be at least 1.")
        try:
            with holder.lock:
                hs = holder.get()
                team_obj = _resolve_team(hs, team)
                tid = int(team_obj["id"])
                tname = str(team_obj.get("name") or f"Team {tid}")
                uid, _ = _try_resolve_user_id(hs, tid, user)
                if only_unanswered and uid is None:
                    raise HoldsportError(
                        "Cannot filter by `only_unanswered` without knowing which member to check. "
                        "Pass `user` (name or ID) or set HOLDSPORT_USER_ID / HOLDSPORT_MEMBER."
                    )
                filtered = filter_activities(
                    hs.activities(tid),
                    tz=tz,
                    days=days,
                    event_type=event_type,
                    query=query,
                    only_unanswered=only_unanswered,
                    user_id=uid,
                )
            if format == "json":
                payload = {
                    "team": {"id": tid, "name": tname},
                    "timezone": tz.key,
                    "total": len(filtered),
                    "activities": [
                        compact_activity_dict(a, tz=tz, team_id=tid, team_name=tname, user_id=uid)
                        for a in filtered[:limit]
                    ],
                }
                return json.dumps(payload, ensure_ascii=False, indent=2)
            return format_activities(filtered, team_name=tname, team_id=tid, tz=tz, user_id=uid, limit=limit)
        except (HoldsportError, ValueError) as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(
        name="holdsport_activity",
        title="Get activity details",
        annotations=_READ_ANNOTATIONS,
    )
    def holdsport_activity(
        activity_id: int,
        team: str | None = None,
        user: str | None = None,
        format: Literal["text", "json"] = "text",
    ) -> str:
        """Get full details for a single upcoming activity, including who is attending, declined (with reasons), and unanswered."""
        try:
            with holder.lock:
                hs = holder.get()
                act, team_obj = _find_activity_and_team(hs, activity_id, team)
                tid = int(team_obj["id"])
                tname = str(team_obj.get("name") or f"Team {tid}")
                uid, _ = _try_resolve_user_id(hs, tid, user)
            if format == "json":
                detail = compact_activity_dict(act, tz=tz, team_id=tid, team_name=tname, user_id=uid)
                detail["activities_users"] = [
                    {
                        "user_id": u.get("user_id") or u.get("id"),
                        "name": member_name(u),
                        "status": u.get("status"),
                        "status_code": u.get("status_code"),
                        "comment": u.get("comment") or u.get("reason") or "",
                    }
                    for u in act.get("activities_users", [])
                ]
                detail["no_rsvp"] = [
                    {"user_id": u.get("id") or u.get("user_id"), "name": member_name(u)} for u in act.get("no_rsvp", [])
                ]
                return json.dumps(detail, ensure_ascii=False, indent=2)
            return format_activity_detail(act, team_name=tname, team_id=tid, tz=tz, user_id=uid)
        except (HoldsportError, ValueError) as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(
        name="holdsport_members",
        title="List team members",
        annotations=_READ_ANNOTATIONS,
    )
    def holdsport_members(
        team: str | None = None,
        query: str | None = None,
        limit: int = 100,
        format: Literal["text", "json"] = "text",
    ) -> str:
        """List members of a team (by name or ID), with optional name/role search."""
        if limit < 1:
            raise ToolError("`limit` must be at least 1.")
        try:
            with holder.lock:
                hs = holder.get()
                team_obj = _resolve_team(hs, team)
                tid = int(team_obj["id"])
                tname = str(team_obj.get("name") or f"Team {tid}")
                members = hs.members(tid)
            if query and query.strip():
                q = query.strip()
                members = [
                    m
                    for m in members
                    if text_matches(q, f"{member_name(m)} {m.get('role') or ''} {m.get('email') or ''}")
                ]
            if format == "json":
                payload = {
                    "team": {"id": tid, "name": tname},
                    "total": len(members),
                    "members": [
                        {"id": m.get("id"), "name": member_name(m), "role": m.get("role") or ""}
                        for m in members[:limit]
                    ],
                }
                return json.dumps(payload, ensure_ascii=False, indent=2)
            return format_members(members, team_name=tname, team_id=tid, limit=limit)
        except (HoldsportError, ValueError) as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(
        name="holdsport_messages",
        title="Read message center",
        annotations=_READ_ANNOTATIONS,
    )
    def holdsport_messages(
        unread_only: bool = False,
        query: str | None = None,
        limit: int = 20,
        format: Literal["text", "json"] = "text",
    ) -> str:
        """Read the Holdsport message center (sender, date, subject, text, unread flag). Reading does not mark anything as read."""
        if limit < 1:
            raise ToolError("`limit` must be at least 1.")
        try:
            with holder.lock:
                msgs = holder.get().messages()
            if unread_only:
                msgs = [m for m in msgs if m.get("unread")]
            if query and query.strip():
                q = query.strip()
                msgs = [
                    m
                    for m in msgs
                    if text_matches(q, f"{m.get('sender', '')} {m.get('subject', '')} {m.get('text', '')}")
                ]
            if format == "json":
                return json.dumps({"total": len(msgs), "messages": msgs[:limit]}, ensure_ascii=False, indent=2)
            return format_messages(msgs, limit=limit)
        except (HoldsportError, ValueError) as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(
        name="holdsport_chat_rooms",
        title="List chat rooms",
        annotations=_READ_ANNOTATIONS,
    )
    def holdsport_chat_rooms(
        unread_only: bool = False,
        query: str | None = None,
        limit: int = 30,
        format: Literal["text", "json"] = "text",
    ) -> str:
        """List Holdsport chat rooms with each room's latest message, timestamp, and unread status (full room history is LiveView-only)."""
        if limit < 1:
            raise ToolError("`limit` must be at least 1.")
        try:
            with holder.lock:
                rooms = holder.get().chat_rooms()
            if unread_only:
                rooms = [r for r in rooms if r.get("unread")]
            if query and query.strip():
                q = query.strip()
                rooms = [r for r in rooms if text_matches(q, f"{r.get('name', '')} {r.get('last', '')}")]
            if format == "json":
                return json.dumps({"total": len(rooms), "chat_rooms": rooms[:limit]}, ensure_ascii=False, indent=2)
            return format_chat_rooms(rooms, limit=limit)
        except (HoldsportError, ValueError) as exc:
            raise ToolError(str(exc)) from exc

    # ---- Write tools (gated by HOLDSPORT_ENABLE_WRITE) ----

    if "holdsport_join" in cfg.enabled_writes:

        @server.tool(
            name="holdsport_join",
            title="Sign up for an activity",
            annotations=_WRITE_ANNOTATIONS,
        )
        def holdsport_join(
            activity_id: int,
            team: str | None = None,
            user: str | None = None,
        ) -> str:
            """Sign up ('Tilmeld') for an activity. Checks current status first (no-op if already signed up) and reads back the verified status."""
            try:
                with holder.lock:
                    hs = holder.get()
                    act, team_obj = _find_activity_and_team(hs, activity_id, team)
                    tid = int(team_obj["id"])
                    tname = str(team_obj.get("name") or f"Team {tid}")
                    member = hs.resolve_user(
                        tid,
                        user,
                        default_user_id=cfg.default_user_id,
                        default_member=cfg.default_member,
                    )
                    uid = int(member["id"])
                    uname = member_name(member)
                    when = format_timespan(act.get("starttime"), act.get("endtime"), tz)
                    act_name = act.get("name") or f"Activity {activity_id}"

                    current = user_answer_for_activity(act, uid)
                    if current and current.casefold() == "tilmeldt":
                        return (
                            f"Already signed up (no change sent): {uname} is already Tilmeldt for "
                            f"{act_name} [{activity_id}] on {when} ({tname})."
                        )

                    hs.join(activity_id, uid)
                    verified = hs.status(tid, activity_id, uid)
                    if not verified or verified.strip().casefold() != "tilmeldt":
                        raise ToolError(
                            f"Sign-up for {uname} (id={uid}) on {act_name} [{activity_id}] could not be verified: "
                            f"current status is {verified or 'Unanswered'}."
                        )
                    return (
                        f"Signed up {uname} (id={uid}) for {act_name} [{activity_id}] on {when} ({tname}). "
                        f"Verified status: {verified}."
                    )
            except (HoldsportError, ValueError) as exc:
                raise ToolError(str(exc)) from exc

    if "holdsport_decline" in cfg.enabled_writes:

        @server.tool(
            name="holdsport_decline",
            title="Decline an activity",
            annotations=_WRITE_ANNOTATIONS,
        )
        def holdsport_decline(
            activity_id: int,
            reason: str,
            team: str | None = None,
            user: str | None = None,
        ) -> str:
            """Decline ('Afmeld') an activity with a required reason (e.g. Syg, Skadet, Ferie, Skole, Arbejde, Sport, Andet, or free text).

            Always acts as the logged-in Holdsport account via the website, skips the write if already declined, and verifies the declined state afterwards.
            """
            cleaned = reason.strip()
            if not cleaned:
                suggested = ", ".join(DECLINE_REASONS)
                raise ToolError(f"Holdsport requires a non-empty reason to decline. Suggested: {suggested}.")
            try:
                with holder.lock:
                    hs = holder.get()
                    act: dict[str, Any] | None = None
                    team_obj: dict[str, Any] | None = None
                    if (team or "").strip() or cfg.default_team:
                        # Resolve the explicit (or configured default) team first so bad team names fail clearly.
                        team_obj = _resolve_team(hs, team)
                        try:
                            act = hs.activity(int(team_obj["id"]), activity_id)
                        except HoldsportNotFoundError:
                            # Still allow declining by explicit activity_id if it fell outside upcoming list.
                            act = None
                    else:
                        try:
                            act, team_obj = _find_activity_and_team(hs, activity_id, None)
                        except HoldsportNotFoundError:
                            # Still allow declining by explicit activity_id if it fell outside upcoming list.
                            act, team_obj = None, None

                    tid = int(team_obj["id"]) if team_obj is not None else None
                    auth_uid = hs._authenticated_user_id(team_id=tid)
                    explicit_user = (user or "").strip() or None
                    uname: str | None = None

                    if explicit_user is not None:
                        if tid is not None:
                            member = hs.resolve_user(tid, explicit_user)
                            target_uid = int(member["id"])
                            uname = member_name(member)
                            if auth_uid is None:
                                raise ToolError(
                                    f"Cannot verify whether {uname} (id={target_uid}) is the logged-in account; "
                                    "Holdsport's decline endpoint only acts as the logged-in account."
                                )
                            if target_uid != auth_uid:
                                raise ToolError(
                                    f"Cannot decline for {uname} (id={target_uid}): Holdsport's decline endpoint "
                                    f"only acts as the logged-in account (user_id={auth_uid})."
                                )
                        else:
                            if auth_uid is None:
                                raise ToolError(
                                    "Cannot verify whether the requested `user` is the logged-in account; "
                                    "Holdsport's decline endpoint only acts as the logged-in account."
                                )
                            if not hs._matches_authenticated_user(explicit_user, auth_uid):
                                raise ToolError(
                                    f"Cannot decline for {explicit_user!r}: Holdsport's decline endpoint "
                                    f"only acts as the logged-in account (user_id={auth_uid})."
                                )

                    if act is not None and team_obj is not None and auth_uid is not None:
                        current = user_answer_for_activity(act, auth_uid)
                        if current and current.casefold() == "afmeldt":
                            when = format_timespan(act.get("starttime"), act.get("endtime"), tz)
                            act_name = act.get("name") or f"Activity {activity_id}"
                            tname = str(team_obj.get("name") or f"Team {team_obj['id']}")
                            who = uname or hs.username
                            return (
                                f"Already declined (no change sent): {who} is already Afmeldt for "
                                f"{act_name} [{activity_id}] on {when} ({tname})."
                            )

                    hs.decline(activity_id, cleaned)

                    verified_note = "Verified on website: not_attending."
                    if tid is not None and auth_uid is not None:
                        try:
                            api_status = hs.status(tid, activity_id, auth_uid)
                            if api_status:
                                verified_note = f"Verified status: {api_status}."
                        except HoldsportNotFoundError:
                            pass

                    if act is not None and team_obj is not None:
                        when = format_timespan(act.get("starttime"), act.get("endtime"), tz)
                        act_name = act.get("name") or f"Activity {activity_id}"
                        tname = str(team_obj.get("name") or f"Team {team_obj['id']}")
                        return (
                            f"Declined {act_name} [{activity_id}] on {when} ({tname}) "
                            f"with reason {cleaned!r}. {verified_note}"
                        )
                    return f"Declined activity [{activity_id}] with reason {cleaned!r}. {verified_note}"
            except (HoldsportError, ValueError) as exc:
                raise ToolError(str(exc)) from exc

    # ---- Prompt ----

    @server.prompt(
        name="weekly_checkup",
        title="Weekly Holdsport checkup",
        description="Review upcoming Holdsport activities, unanswered invitations, and unread messages before deciding how to RSVP.",
    )
    def weekly_checkup(days: int = 14) -> str:
        return (
            f"Use `holdsport_overview(days={days})` to inspect my upcoming Holdsport activities, "
            "unanswered invitations, and unread messages/chats. Summarize what needs my attention, "
            "and ask me how I want to respond before calling any write tool."
        )

    return server


def run_stdio(config: ServerConfig | None = None) -> None:
    """Run the Holdsport MCP server over stdio."""
    cfg = config if config is not None else ServerConfig.from_env()
    configure_logging(debug=cfg.debug)
    server = create_server(cfg)
    server.run(transport="stdio")


if __name__ == "__main__":
    run_stdio()
