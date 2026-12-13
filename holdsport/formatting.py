from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .client import DECLINED, JOINED, member_name, text_matches

DEFAULT_TZ = "Europe/Copenhagen"
_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def get_timezone(tz_name: str = DEFAULT_TZ) -> ZoneInfo:
    """Resolve an IANA timezone name, falling back to Europe/Copenhagen if invalid."""
    try:
        return ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(DEFAULT_TZ)


def parse_timestamp(value: Any, tz: ZoneInfo) -> datetime | None:
    """Parse a Holdsport timestamp string into a timezone-aware datetime in `tz`."""
    if not value or not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(raw, fmt)
                break
            except ValueError:
                continue
        else:
            return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)


def format_timespan(starttime: Any, endtime: Any, tz: ZoneInfo) -> str:
    """Format an activity's start/end time concisely in local time."""
    start = parse_timestamp(starttime, tz)
    end = parse_timestamp(endtime, tz)
    if start is None:
        raw_start = str(starttime or "").strip()
        raw_end = str(endtime or "").strip()
        if raw_start and raw_end:
            return f"{raw_start} – {raw_end}"
        return raw_start or "Unknown time"

    day = _WEEKDAYS[start.weekday()]
    start_str = f"{day} {start.strftime('%Y-%m-%d %H:%M')}"
    if end is None:
        return start_str
    if end.date() == start.date():
        return f"{start_str}–{end.strftime('%H:%M')}"
    end_day = _WEEKDAYS[end.weekday()]
    return f"{start_str} – {end_day} {end.strftime('%Y-%m-%d %H:%M')}"


def activity_counts(activity: dict[str, Any]) -> dict[str, int]:
    """Return counts of attending, declined, other, and unanswered members."""
    attending = 0
    declined = 0
    other = 0
    for u in activity.get("activities_users", []):
        code = u.get("status_code")
        status = str(u.get("status") or "").strip().casefold()
        if code == JOINED or status == "tilmeldt":
            attending += 1
        elif code == DECLINED or status == "afmeldt":
            declined += 1
        else:
            other += 1
    unanswered = len(activity.get("no_rsvp", []))
    return {"attending": attending, "declined": declined, "other": other, "unanswered": unanswered}


def _entry_matches_user(entry: dict[str, Any], user_id: int) -> bool:
    entry_uid = entry.get("user_id")
    if entry_uid is not None:
        return entry_uid == user_id
    return entry.get("id") == user_id


def user_answer_for_activity(activity: dict[str, Any], user_id: int | None) -> str | None:
    """Return the user's status label on an activity ('Tilmeldt', 'Afmeldt', 'Unanswered', or None)."""
    if user_id is None:
        return None
    for u in activity.get("activities_users", []):
        if _entry_matches_user(u, user_id):
            status = str(u.get("status") or "").strip()
            if status:
                return status
            if u.get("status_code") == JOINED:
                return "Tilmeldt"
            if u.get("status_code") == DECLINED:
                return "Afmeldt"
            return "Answered"
    for u in activity.get("no_rsvp", []):
        if _entry_matches_user(u, user_id):
            return "Unanswered"
    return None


def filter_activities(
    activities: list[dict[str, Any]],
    *,
    tz: ZoneInfo,
    days: int | None = None,
    event_type: str | None = None,
    query: str | None = None,
    only_unanswered: bool = False,
    user_id: int | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Filter an activity list client-side by date window, event type, text query, or unanswered state."""
    current = now.astimezone(tz) if now else datetime.now(tz)
    cutoff = current + timedelta(days=days) if days is not None else None
    type_q = event_type.strip() if event_type and event_type.strip() else None
    text_q = query.strip() if query and query.strip() else None

    result: list[dict[str, Any]] = []
    for act in activities:
        if cutoff is not None:
            start = parse_timestamp(act.get("starttime"), tz)
            if start is not None and start > cutoff:
                continue
        if type_q and not text_matches(type_q, str(act.get("event_type") or "")):
            continue
        if text_q:
            haystack = " ".join(str(act.get(k) or "") for k in ("name", "place", "comment", "event_type"))
            if not text_matches(text_q, haystack):
                continue
        if only_unanswered:
            if user_id is None:
                continue
            if not any(_entry_matches_user(u, user_id) for u in act.get("no_rsvp", [])):
                continue
        result.append(act)
    return result


def compact_activity_dict(
    activity: dict[str, Any],
    *,
    tz: ZoneInfo,
    team_id: int | None = None,
    team_name: str | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    """Return a compact, LLM-friendly JSON representation of an activity."""
    counts = activity_counts(activity)
    out: dict[str, Any] = {
        "id": activity.get("id"),
        "name": activity.get("name") or "",
        "event_type": activity.get("event_type") or "",
        "when": format_timespan(activity.get("starttime"), activity.get("endtime"), tz),
        "starttime": activity.get("starttime"),
        "endtime": activity.get("endtime"),
        "place": activity.get("place") or "",
        "comment": _clean_text(activity.get("comment")),
        "counts": counts,
    }
    if team_id is not None:
        out["team_id"] = team_id
    if team_name:
        out["team_name"] = team_name
    my_status = user_answer_for_activity(activity, user_id)
    if my_status is not None:
        out["your_status"] = my_status
    return out


def format_teams(teams: list[dict[str, Any]]) -> str:
    if not teams:
        return "No teams found on this Holdsport account."
    lines = [f"Teams ({len(teams)}):"]
    for t in teams:
        role = t.get("role") or ""
        role_suffix = f" — {role}" if role else ""
        lines.append(f"- {t.get('name', 'Unnamed')} (id={t.get('id')}){role_suffix}")
    return "\n".join(lines)


def format_activities(
    activities: list[dict[str, Any]],
    *,
    team_name: str,
    team_id: int,
    tz: ZoneInfo,
    user_id: int | None = None,
    limit: int = 25,
) -> str:
    if not activities:
        return f"No matching upcoming activities for {team_name} (id={team_id})."

    shown = activities[:limit]
    lines = [f"Activities for {team_name} (id={team_id}) — showing {len(shown)} of {len(activities)} ({tz.key}):"]
    for act in shown:
        when = format_timespan(act.get("starttime"), act.get("endtime"), tz)
        name = act.get("name") or "Untitled"
        etype = act.get("event_type") or ""
        place = str(act.get("place") or "").strip()
        counts = activity_counts(act)
        my_status = user_answer_for_activity(act, user_id)

        header = f"- [{act.get('id')}] {when} | {name}"
        if etype and etype.casefold() != name.casefold():
            header += f" ({etype})"
        lines.append(header)

        meta: list[str] = []
        if place:
            meta.append(f"Place: {place}")
        if my_status:
            meta.append(f"You: {my_status}")
        meta.append(
            f"RSVP: {counts['attending']} attending, {counts['declined']} declined, {counts['unanswered']} unanswered"
        )
        lines.append("  " + " | ".join(meta))

        comment = _clean_text(act.get("comment"), max_len=160)
        if comment:
            lines.append(f"  Note: {comment}")

    omitted = len(activities) - len(shown)
    if omitted > 0:
        lines.append(f"... {omitted} more activity(ies) omitted (increase `limit` to see more).")
    return "\n".join(lines)


def format_activity_detail(
    activity: dict[str, Any],
    *,
    team_name: str,
    team_id: int,
    tz: ZoneInfo,
    user_id: int | None = None,
) -> str:
    when = format_timespan(activity.get("starttime"), activity.get("endtime"), tz)
    lines = [
        f"{activity.get('name') or 'Untitled'} (activity_id={activity.get('id')})",
        f"Team: {team_name} (id={team_id})",
        f"When: {when} ({tz.key})",
    ]
    if activity.get("event_type"):
        lines.append(f"Type: {activity['event_type']}")
    if activity.get("place"):
        lines.append(f"Place: {activity['place']}")
    if activity.get("pickup_place"):
        lines.append(f"Meeting point: {activity['pickup_place']}")
    if activity.get("pickup_time"):
        lines.append(f"Meeting time: {format_timespan(activity['pickup_time'], None, tz)}")
    my_status = user_answer_for_activity(activity, user_id)
    if my_status:
        lines.append(f"Your status: {my_status}")
    comment = _clean_text(activity.get("comment"))
    if comment:
        lines.append(f"Comment: {comment}")

    attending: list[str] = []
    declined: list[str] = []
    other: list[str] = []
    for u in activity.get("activities_users", []):
        name = _rsvp_person_name(u)
        note = _clean_text(u.get("comment") or u.get("reason"))
        entry = f"{name} ({note})" if note else name
        code = u.get("status_code")
        status = str(u.get("status") or "").strip().casefold()
        if code == JOINED or status == "tilmeldt":
            attending.append(entry)
        elif code == DECLINED or status == "afmeldt":
            declined.append(entry)
        else:
            status_label = u.get("status") or f"status={code}"
            other.append(f"{entry} [{status_label}]")

    unanswered = [_rsvp_person_name(u) for u in activity.get("no_rsvp", [])]

    lines.append("")
    lines.append(f"Attending ({len(attending)}): {', '.join(attending) if attending else 'none'}")
    lines.append(f"Declined ({len(declined)}): {', '.join(declined) if declined else 'none'}")
    if other:
        lines.append(f"Other ({len(other)}): {', '.join(other)}")
    lines.append(f"Unanswered ({len(unanswered)}): {', '.join(unanswered) if unanswered else 'none'}")
    return "\n".join(lines)


def format_members(members: list[dict[str, Any]], *, team_name: str, team_id: int, limit: int = 100) -> str:
    if not members:
        return f"No matching members in {team_name} (id={team_id})."
    shown = members[:limit]
    lines = [f"Members of {team_name} (id={team_id}) — showing {len(shown)} of {len(members)}:"]
    for m in shown:
        name = member_name(m)
        role = str(m.get("role") or "").strip()
        role_part = f" — {role}" if role else ""
        lines.append(f"- {name} (id={m.get('id')}){role_part}")
    omitted = len(members) - len(shown)
    if omitted > 0:
        lines.append(f"... {omitted} more member(s) omitted (increase `limit` or pass `query`).")
    return "\n".join(lines)


def format_messages(messages: list[dict[str, Any]], *, limit: int = 20) -> str:
    if not messages:
        return "No matching messages in the message center."
    shown = messages[:limit]
    unread_count = sum(1 for m in messages if m.get("unread"))
    lines = [
        f"Message center — showing {len(shown)} of {len(messages)} ({unread_count} unread; reading does not mark read):"
    ]
    for msg in shown:
        flag = "[UNREAD] " if msg.get("unread") else ""
        sender = msg.get("sender") or "Unknown"
        when = msg.get("when") or ""
        subject = msg.get("subject") or "(no subject)"
        text = _clean_text(msg.get("text"), max_len=300)
        when_part = f" ({when})" if when else ""
        lines.append(f"- {flag}{subject} — {sender}{when_part}")
        if text:
            lines.append(f"  {text}")
    omitted = len(messages) - len(shown)
    if omitted > 0:
        lines.append(f"... {omitted} more message(s) omitted (increase `limit` to see more).")
    return "\n".join(lines)


def format_chat_rooms(rooms: list[dict[str, Any]], *, limit: int = 30) -> str:
    if not rooms:
        return "No matching chat rooms."
    shown = rooms[:limit]
    unread_count = sum(1 for r in rooms if r.get("unread"))
    lines = [f"Chat rooms — showing {len(shown)} of {len(rooms)} ({unread_count} unread; latest message only):"]
    for room in shown:
        flag = "[UNREAD] " if room.get("unread") else ""
        name = room.get("name") or "Unnamed room"
        when = room.get("when") or ""
        last = _clean_text(room.get("last"), max_len=240)
        when_part = f" ({when})" if when else ""
        lines.append(f"- {flag}{name}{when_part}")
        if last:
            lines.append(f"  {last}")
    omitted = len(rooms) - len(shown)
    if omitted > 0:
        lines.append(f"... {omitted} more chat room(s) omitted (increase `limit` to see more).")
    return "\n".join(lines)


def _rsvp_person_name(entry: dict[str, Any]) -> str:
    name = member_name(entry)
    if name != "Unknown":
        return name
    uid = entry.get("user_id") or entry.get("id")
    return f"user#{uid}" if uid is not None else "Unknown"


def _clean_text(value: Any, *, max_len: int | None = None) -> str:
    if not value:
        return ""
    text = " ".join(str(value).split())
    if max_len is not None and len(text) > max_len:
        return text[: max_len - 1].rstrip() + "…"
    return text
