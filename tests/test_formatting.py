from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from holdsport.formatting import (
    activity_counts,
    filter_activities,
    format_activities,
    format_activity_detail,
    format_chat_rooms,
    format_messages,
    format_timespan,
    get_timezone,
    parse_timestamp,
    user_answer_for_activity,
)

CPH = ZoneInfo("Europe/Copenhagen")


def test_timezone_and_timestamp_formatting() -> None:
    assert get_timezone("Europe/Copenhagen").key == "Europe/Copenhagen"
    assert get_timezone("Not/A_Real_Zone").key == "Europe/Copenhagen"
    assert get_timezone("").key == "Europe/Copenhagen"
    assert get_timezone("../etc/passwd").key == "Europe/Copenhagen"

    # Winter (CET = UTC+1)
    assert format_timespan("2026-12-14T17:00:00Z", "2026-12-14T18:30:00Z", CPH) == "Mon 2026-12-14 18:00–19:30"
    # Summer (CEST = UTC+2)
    assert format_timespan("2026-07-01T16:00:00Z", "2026-07-01T17:30:00Z", CPH) == "Wed 2026-07-01 18:00–19:30"
    # Multi-day event
    assert (
        format_timespan("2026-12-19T08:00:00Z", "2026-12-20T14:00:00Z", CPH)
        == "Sat 2026-12-19 09:00 – Sun 2026-12-20 15:00"
    )
    # Fallback when timestamp cannot be parsed
    assert format_timespan("TBD", None, CPH) == "TBD"
    assert parse_timestamp("2026-12-14 18:00", CPH).tzinfo == CPH


def test_user_answer_avoids_join_row_id_collision() -> None:
    # Join-table row id=42 belongs to user_id=99; user 42 is actually in no_rsvp.
    act = {
        "activities_users": [
            {"id": 42, "user_id": 99, "status": "Afmeldt", "status_code": 2},
        ],
        "no_rsvp": [{"id": 42, "name": "Mikkel"}],
    }
    assert user_answer_for_activity(act, 42) == "Unanswered"
    assert user_answer_for_activity(act, 99) == "Afmeldt"

    # When user 42 has their own row after a colliding row id, user_id still wins.
    act_both = {
        "activities_users": [
            {"id": 42, "user_id": 99, "status": "Afmeldt", "status_code": 2},
            {"id": 100, "user_id": 42, "status": "Tilmeldt", "status_code": 1},
        ],
        "no_rsvp": [],
    }
    assert user_answer_for_activity(act_both, 42) == "Tilmeldt"

    # Fallback to id only when user_id is None.
    act_legacy = {
        "activities_users": [{"id": 42, "status": "Tilmeldt", "status_code": 1}],
        "no_rsvp": [],
    }
    assert user_answer_for_activity(act_legacy, 42) == "Tilmeldt"


def test_filter_activities() -> None:
    now = datetime(2026, 12, 11, 12, 0, tzinfo=CPH)
    acts = [
        {
            "id": 1,
            "name": "Træning",
            "event_type": "Træning",
            "starttime": "2026-12-14T17:00:00Z",
            "place": "Hal 1",
            "activities_users": [{"user_id": 7, "status": "Tilmeldt", "status_code": 1}],
            "no_rsvp": [],
        },
        {
            "id": 2,
            "name": "Kamp mod Århus",
            "event_type": "Kamp",
            "starttime": "2026-12-18T10:00:00Z",
            "place": "Østerbro Stadion",
            "activities_users": [],
            "no_rsvp": [{"id": 7, "name": "Mikkel"}],
        },
        {
            "id": 3,
            "name": "Nytårsturnering",
            "event_type": "Stævne",
            "starttime": "2027-01-10T09:00:00Z",
            "place": "Aalborg",
            "activities_users": [],
            "no_rsvp": [{"id": 7, "name": "Mikkel"}],
        },
    ]

    assert [a["id"] for a in filter_activities(acts, tz=CPH, days=10, now=now)] == [1, 2]
    assert [a["id"] for a in filter_activities(acts, tz=CPH, event_type="traening", now=now)] == [1]
    assert [a["id"] for a in filter_activities(acts, tz=CPH, event_type="traning", now=now)] == [1]
    assert [a["id"] for a in filter_activities(acts, tz=CPH, event_type="stavne", now=now)] == [3]
    assert [a["id"] for a in filter_activities(acts, tz=CPH, query="aarhus", now=now)] == [2]
    assert [a["id"] for a in filter_activities(acts, tz=CPH, query="arhus", now=now)] == [2]
    assert [a["id"] for a in filter_activities(acts, tz=CPH, query="osterbro", now=now)] == [2]
    assert [a["id"] for a in filter_activities(acts, tz=CPH, only_unanswered=True, user_id=7, now=now)] == [2, 3]


def test_formatters_and_truncation() -> None:
    act = {
        "id": 10,
        "name": "Kamp mod Brøndby",
        "event_type": "Kamp",
        "starttime": "2026-12-14T17:00:00Z",
        "endtime": "2026-12-14T18:30:00Z",
        "pickup_place": "Klubhuset",
        "pickup_time": "2026-12-14T16:30:00Z",
        "place": "Bane 3",
        "comment": "Mød op 30 min før",
        "activities_users": [
            {"user_id": 1, "name": "Mikkel", "status": "Tilmeldt", "status_code": 1},
            {"user_id": 2, "name": "Kasper", "status": "Afmeldt", "status_code": 2, "comment": "Syg"},
        ],
        "no_rsvp": [{"id": 3, "name": "Sofie"}],
    }
    assert activity_counts(act) == {"attending": 1, "declined": 1, "other": 0, "unanswered": 1}

    list_text = format_activities([act, act], team_name="U12", team_id=5, tz=CPH, user_id=1, limit=1)
    assert "showing 1 of 2" in list_text
    assert "You: Tilmeldt" in list_text
    assert "1 more activity(ies) omitted" in list_text

    detail = format_activity_detail(act, team_name="U12", team_id=5, tz=CPH, user_id=1)
    assert "Meeting point: Klubhuset" in detail
    assert "Meeting time: Mon 2026-12-14 17:30" in detail
    assert "Attending (1): Mikkel" in detail
    assert "Declined (1): Kasper (Syg)" in detail
    assert "Unanswered (1): Sofie" in detail

    plain_pickup = format_activity_detail(
        {**act, "pickup_time": "17:30"},
        team_name="U12",
        team_id=5,
        tz=CPH,
        user_id=1,
    )
    assert "Meeting time: 17:30" in plain_pickup

    msg_text = format_messages(
        [{"sender": "A", "when": "3. nov", "subject": "Hi", "text": "Body", "unread": True}] * 3,
        limit=1,
    )
    assert "2 more message(s) omitted" in msg_text

    chat_text = format_chat_rooms(
        [{"name": "Room", "when": "14:00", "last": "A: Hi", "unread": True}] * 2,
        limit=1,
    )
    assert "1 more chat room(s) omitted" in chat_text
