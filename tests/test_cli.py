from __future__ import annotations

import pytest

from holdsport.cli import main
from tests.test_mcp_server import FakeBackend


def test_cli_help_returns_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "holdsport" in out
    assert "doctor" in out


def test_cli_missing_credentials_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("HOLDSPORT_USER", raising=False)
    monkeypatch.delenv("HOLDSPORT_USERNAME", raising=False)
    monkeypatch.delenv("HOLDSPORT_PASSWORD", raising=False)
    assert main(["status"]) == 1
    assert "HOLDSPORT_USER" in capsys.readouterr().err


def test_cli_commands_with_mock_client(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    backend = FakeBackend()
    monkeypatch.setattr(
        "holdsport.cli.Holdsport.from_env", classmethod(lambda cls, timeout=20.0: backend.make_client())
    )

    assert main(["status"]) == 0
    assert "U12 Drenge" in capsys.readouterr().out

    assert main(["doctor"]) == 0
    doctor_out = capsys.readouterr().out
    assert "[OK]   API GET /teams" in doctor_out
    assert "[OK]   Web GET /message_center" in doctor_out
    assert "[OK]   Web GET /chat" in doctor_out

    assert main(["teams"]) == 0
    assert "U12 Drenge" in capsys.readouterr().out

    assert main(["activities", "--unanswered"]) == 0
    act_out = capsys.readouterr().out
    assert "Kamp mod Østerbro" in act_out

    assert main(["messages", "--unread"]) == 0
    assert "Juleafslutning" in capsys.readouterr().out

    assert main(["chat", "--unread"]) == 0
    assert "U12 Forældre" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("argv", "expected_flag"),
    [
        (["activities", "--limit", "0"], "--limit"),
        (["activities", "--limit", "-1"], "--limit"),
        (["activities", "--days", "0"], "--days"),
        (["activities", "--days", "-3"], "--days"),
        (["messages", "--limit", "0"], "--limit"),
        (["messages", "--limit", "-2"], "--limit"),
        (["chat", "--limit", "0"], "--limit"),
        (["chat", "--limit", "-1"], "--limit"),
    ],
)
def test_cli_rejects_non_positive_limit_and_days(
    capsys: pytest.CaptureFixture[str], argv: list[str], expected_flag: str
) -> None:
    assert main(argv) == 1
    assert expected_flag in capsys.readouterr().err
