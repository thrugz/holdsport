from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from . import __version__
from .client import Holdsport, HoldsportError
from .formatting import (
    DEFAULT_TZ,
    filter_activities,
    format_activities,
    format_chat_rooms,
    format_messages,
    format_teams,
    get_timezone,
)
from .mcp_server import ServerConfig, configure_logging, run_stdio


def main_mcp(argv: Sequence[str] | None = None) -> None:
    """Direct entrypoint for the `holdsport-mcp` stdio server script."""
    parser = argparse.ArgumentParser(
        prog="holdsport-mcp",
        description="Run the Holdsport MCP server over stdio.",
    )
    parser.add_argument("--version", action="version", version=f"holdsport-mcp {__version__}")
    parser.parse_args(argv)
    try:
        run_stdio()
    except (HoldsportError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


def main(argv: Sequence[str] | None = None) -> int:
    """Entrypoint for the `holdsport` CLI."""
    parser = argparse.ArgumentParser(
        prog="holdsport",
        description="CLI and MCP server for Holdsport (holdsport.dk).",
    )
    parser.add_argument("--version", action="version", version=f"holdsport {__version__}")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("mcp", help="Run the Holdsport MCP server over stdio")
    sub.add_parser("status", help="Verify Holdsport API login and show teams and configuration")
    sub.add_parser("doctor", help="Check both Holdsport API and website surfaces (read-only)")
    sub.add_parser("teams", help="List your Holdsport teams")

    p_act = sub.add_parser("activities", help="List upcoming activities for a team")
    p_act.add_argument(
        "--team", help="Team name or numeric ID (optional if you have one team or HOLDSPORT_TEAM is set)"
    )
    p_act.add_argument("--days", type=int, default=None, help="Only show activities within the next N days")
    p_act.add_argument("--user", help="Member name or numeric ID for personal RSVP status")
    p_act.add_argument("--unanswered", action="store_true", help="Only show activities awaiting your answer")
    p_act.add_argument("--limit", type=int, default=25, help="Maximum activities to display (default: 25)")

    p_msg = sub.add_parser("messages", help="Read the message center (does not mark anything read)")
    p_msg.add_argument("--unread", action="store_true", help="Only show unread messages")
    p_msg.add_argument("--limit", type=int, default=20, help="Maximum messages to display (default: 20)")

    p_chat = sub.add_parser("chat", help="List chat rooms with their latest message")
    p_chat.add_argument("--unread", action="store_true", help="Only show unread chat rooms")
    p_chat.add_argument("--limit", type=int, default=30, help="Maximum chat rooms to display (default: 30)")

    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0

    try:
        if getattr(args, "limit", None) is not None and args.limit < 1:
            raise ValueError("--limit must be at least 1")
        if getattr(args, "days", None) is not None and args.days < 1:
            raise ValueError("--days must be at least 1")
        cfg = ServerConfig.from_env()
        configure_logging(debug=cfg.debug)
        if args.command == "mcp":
            run_stdio(cfg)
            return 0
        return _run_cli_command(args, cfg)
    except (HoldsportError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def _run_cli_command(args: argparse.Namespace, cfg: ServerConfig) -> int:
    tz = get_timezone(cfg.timezone or DEFAULT_TZ)
    with Holdsport.from_env(timeout=cfg.timeout) as hs:
        if args.command == "status":
            teams = hs.teams()
            writes = sorted(cfg.enabled_writes)
            print(f"Account: {hs.username}")
            print(f"Timezone: {tz.key}")
            print(f"MCP writes: {', '.join(writes) if writes else 'disabled'}")
            print()
            print(format_teams(teams))
            return 0

        if args.command == "doctor":
            return _run_doctor(hs)

        if args.command == "teams":
            print(format_teams(hs.teams()))
            return 0

        if args.command == "activities":
            team_query = args.team or cfg.default_team
            if team_query:
                team_obj = hs.find_team(team_query)
            else:
                teams = hs.teams()
                if len(teams) == 1:
                    team_obj = teams[0]
                else:
                    names = ", ".join(f"{t.get('name', '?')} (id={t.get('id')})" for t in teams)
                    raise HoldsportError(f"Specify --team (or set HOLDSPORT_TEAM). Available: {names}")
            tid = int(team_obj["id"])
            tname = str(team_obj.get("name") or f"Team {tid}")
            uid: int | None = None
            try:
                member = hs.resolve_user(
                    tid,
                    args.user,
                    default_user_id=cfg.default_user_id,
                    default_member=cfg.default_member,
                )
                uid = int(member["id"])
            except HoldsportError:
                if args.user or args.unanswered:
                    raise
            acts = filter_activities(
                hs.activities(tid),
                tz=tz,
                days=args.days,
                only_unanswered=args.unanswered,
                user_id=uid,
            )
            print(format_activities(acts, team_name=tname, team_id=tid, tz=tz, user_id=uid, limit=args.limit))
            return 0

        if args.command == "messages":
            msgs = hs.messages()
            if args.unread:
                msgs = [m for m in msgs if m.get("unread")]
            print(format_messages(msgs, limit=args.limit))
            return 0

        if args.command == "chat":
            rooms = hs.chat_rooms()
            if args.unread:
                rooms = [r for r in rooms if r.get("unread")]
            print(format_chat_rooms(rooms, limit=args.limit))
            return 0

    return 1


def _run_doctor(hs: Holdsport) -> int:
    """Exercise read-only API and website endpoints and print a concise health report."""
    ok = True
    teams: list[dict] = []

    def check(label: str, fn) -> None:
        nonlocal ok
        try:
            detail = fn()
            print(f"[OK]   {label}: {detail}")
        except Exception as exc:
            ok = False
            print(f"[FAIL] {label}: {exc}")

    def check_teams() -> str:
        nonlocal teams
        teams = hs.teams()
        return f"{len(teams)} team(s)"

    check("API GET /teams", check_teams)
    if teams:
        tid = int(teams[0]["id"])
        tname = teams[0].get("name", tid)
        check(f"API GET /teams/{tid}/activities ({tname})", lambda: f"{len(hs.activities(tid))} upcoming")
        check(f"API GET /teams/{tid}/members ({tname})", lambda: f"{len(hs.members(tid))} member(s)")
    check("Web GET /message_center", lambda: f"{len(hs.messages())} message(s)")
    check("Web GET /chat", lambda: f"{len(hs.chat_rooms())} chat room(s)")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
