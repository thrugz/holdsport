# holdsport

> [!NOTE]
> **Looking for an all-in-one Danish MCP server?** This standalone repository is kept for reference and receives only occasional updates. Holdsport is also integrated into **[DK-MCP](https://dkmcp.dk)** ([`thrugz/dk-mcp`](https://github.com/thrugz/dk-mcp)) alongside 22 other Danish services (Aula, DBA, Nemlig, Bank, Elpriser, Boligsiden, CVR, DMI & more).

MCP server (stdio), CLI, and Python client for [Holdsport](https://www.holdsport.dk), the platform Danish sports clubs use for training, matches, RSVPs, messages, and team chat.

Holdsport has no public, documented API. This project uses the same two surfaces an ordinary member, coach, or parent login can reach — the mobile JSON API and the website — without admin rights or any special agreement with Holdsport.

## Highlights

- **Teams and members by name.** Pass `"U12 Århus"`, `"aarhus"`, `"Søren"`, `"soeren"`, or a numeric ID. Matching is case-, prefix-, and Danish `æ/ø/å`-tolerant, and refuses to guess when a name is ambiguous.
- **Local time everywhere.** Activity times are formatted in `Europe/Copenhagen` (configurable via `HOLDSPORT_TZ`).
- **Compact, LLM-friendly answers.** Summarises attendance counts and your own RSVP instead of dumping raw roster payloads, with `format: "json"` when you want structured data.
- **Safer by default.** Runs over stdio only; write tools (`holdsport_join`, `holdsport_decline`) are disabled unless explicitly enabled via `HOLDSPORT_ENABLE_WRITE`, annotated as destructive, check current status first, and verify the saved state afterwards.
- **Self-healing web session.** Retries transient read errors (never writes) and automatically re-authenticates if the website session expires during a long-running MCP session.
- **Read-only message inspection.** Reading the message center and chat rooms never marks anything as read.

## Install

Requires Python 3.10 or newer.

With [uv](https://docs.astral.sh/uv/) (recommended — no manual install needed):

```sh
uvx --from git+https://github.com/thrugz/holdsport.git holdsport-mcp
```

Or install into a virtual environment with `pip` / `uv`:

```sh
pip install git+https://github.com/thrugz/holdsport.git
```

For local development:

```sh
git clone https://github.com/thrugz/holdsport.git
cd holdsport
uv sync --dev
uv run pytest
```

## Verify your account first

Set your Holdsport login in environment variables (never hardcode credentials) and run the read-only health check:

```sh
export HOLDSPORT_USER="you@example.dk"
export HOLDSPORT_PASSWORD="your-password"

holdsport status
holdsport doctor
```

`holdsport doctor` tests both the JSON API (`/teams`, `/activities`, `/members`) and the website (`/message_center`, `/chat`) without modifying anything.

## Register the MCP server

### Claude Code

Read-only (default):

```sh
claude mcp add holdsport \
  -e HOLDSPORT_USER="you@example.dk" \
  -e HOLDSPORT_PASSWORD="your-password" \
  -- uvx --from git+https://github.com/thrugz/holdsport.git holdsport-mcp
```

With write tools enabled (`HOLDSPORT_ENABLE_WRITE=1`, or a comma-separated subset like `holdsport_join`):

```sh
claude mcp add holdsport \
  -e HOLDSPORT_USER="you@example.dk" \
  -e HOLDSPORT_PASSWORD="your-password" \
  -e HOLDSPORT_ENABLE_WRITE=1 \
  -- uvx --from git+https://github.com/thrugz/holdsport.git holdsport-mcp
```

### Claude Desktop / generic stdio MCP clients

Add to `claude_desktop_config.json` (or your client's MCP config):

```json
{
  "mcpServers": {
    "holdsport": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/thrugz/holdsport.git", "holdsport-mcp"],
      "env": {
        "HOLDSPORT_USER": "you@example.dk",
        "HOLDSPORT_PASSWORD": "your-password"
      }
    }
  }
}
```

If you installed `holdsport` into a local environment, set `"command"` to the full path of `holdsport-mcp` (and omit `"args"`).

## MCP tools

| Tool | What it does | Surface |
|---|---|---|
| `holdsport_status` | Check connectivity, show teams, timezone, and enabled write tools | API |
| `holdsport_overview` | Compact digest across all teams (or one): upcoming activities, unanswered invitations, unread messages and chat rooms | API + web |
| `holdsport_teams` | List your teams (`id`, `name`, `role`) | API |
| `holdsport_activities` | List upcoming activities for a team, with `days`, `event_type`, `query`, `only_unanswered`, and `limit` filters | API |
| `holdsport_activity` | Full details for one activity, including who is attending, declined (with reasons), and unanswered | API |
| `holdsport_members` | List or search members of a team | API |
| `holdsport_messages` | Read the message center (`sender`, `when`, `subject`, `text`, `unread`); marks nothing read | Web |
| `holdsport_chat_rooms` | List chat rooms with each room's latest message and unread flag | Web |
| `holdsport_join` | Sign up ("Tilmeld") for an activity; no-op if already signed up, verifies status afterwards *(write)* | API / web |
| `holdsport_decline` | Decline ("Afmeld") with a required reason; always acts as the logged-in account and verifies afterwards *(write)* | Web |

**MCP prompt:** `weekly_checkup` — reviews upcoming activities, unanswered invitations, and unread messages, and asks how you want to respond before making any changes.

**Write gating:** `holdsport_join` and `holdsport_decline` are not registered unless `HOLDSPORT_ENABLE_WRITE` is set:
- `HOLDSPORT_ENABLE_WRITE=1` (or `true` / `all`) registers both write tools.
- `HOLDSPORT_ENABLE_WRITE=holdsport_join` registers only the named tool(s).

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `HOLDSPORT_USER` | *(required)* | Holdsport username or email (`HOLDSPORT_USERNAME` is also accepted) |
| `HOLDSPORT_PASSWORD` | *(required)* | Holdsport password |
| `HOLDSPORT_TEAM` | *(auto if 1 team)* | Default team name or numeric ID when omitted |
| `HOLDSPORT_USER_ID` | *(auto-matched)* | Default Holdsport numeric user ID for personal RSVP status and `join` |
| `HOLDSPORT_MEMBER` | *(auto-matched)* | Default member name when `HOLDSPORT_USER_ID` is unset |
| `HOLDSPORT_ENABLE_WRITE` | off | `1` enables all write tools; comma-separated names enable a subset |
| `HOLDSPORT_TZ` | `Europe/Copenhagen` | IANA timezone for displayed activity dates and times |
| `HOLDSPORT_TIMEOUT` | `20` | HTTP request timeout in seconds |
| `HOLDSPORT_DEBUG` | off | Set `1` to log HTTP diagnostics to `stderr` (credentials are never logged) |

See [`.env.example`](.env.example) for a template.

## CLI

```sh
holdsport status
holdsport doctor
holdsport teams
holdsport activities --days 14 --unanswered
holdsport messages --unread
holdsport chat --unread
holdsport mcp
```

## Python library

The underlying Python client can also be used directly:

```python
from holdsport import Holdsport

with Holdsport.from_env() as hs:
    team = hs.find_team("U12")
    me = hs.resolve_user(team["id"])

    for activity in hs.unanswered(team["id"], me["id"]):
        print(activity["starttime"], activity["name"], activity["place"])
        if activity["event_type"] == "Træning":
            hs.join(activity["id"], me["id"])
        else:
            hs.decline(activity["id"], "Arbejde")
```

All calls raise `HoldsportError` (or its subclasses `HoldsportAuthError` and `HoldsportNotFoundError`) on unexpected responses, so upstream changes fail loudly instead of silently.

## How Holdsport works

Holdsport exposes two undocumented surfaces and neither covers everything:

- **JSON API (`https://api.holdsport.dk/v1`)** with HTTP Basic auth: teams, upcoming activities, members, and recording a *first* sign-up. Later changes via the API return `201` without saving, and there is no API route for declining with a reason or reading messages/chat.
- **Website (`https://www.holdsport.dk`)** with a Rails/Phoenix session login (sending both the form's `_csrf_token` and the page meta `csrf-token` as `authenticity_token`): changing an existing answer back to attending, declining with a reason, reading the message center, and listing chat rooms.

Messages and chat are web-only. Reading the server-rendered `/message_center` and `/chat` pages marks nothing read; a chat room's full message history arrives over a Phoenix LiveView socket, so `chat_rooms()` returns each room's latest message only, with dates formatted as the site displays them (e.g. `"3. nov"`).

See [docs/DESIGN.md](docs/DESIGN.md) for endpoint details, quirks, and architectural notes.

## Calendar

If you only need read-only calendar sync, Holdsport also provides a personal ICS subscription URL in the app. That URL contains a personal token, so treat it like a password.

## Good manners

This uses your own account to do what you could do by hand in the app. Keep request volume at human levels, do not scrape other members' personal data, and never run unattended polling loops. Holdsport's user terms do not mention automated access either way.

Not affiliated with Holdsport ApS.

## Status

- **Live-verified against Holdsport** (November 2026): teams, activities, members, signing up, declining with a reason, switching answers back and forth, dual-CSRF website login, message center, and chat room list.
- **Verified by unit tests** (`uv run pytest`): API client, retries, Danish `æ/ø/å` lookup and ambiguity handling, web login & session-expiry recovery, join/decline forms and read-back verification, timezone formatting, MCP write gating, tool annotations, CLI commands, and stdio JSON-RPC handshake.

## About

Made by [Skarnlabs](https://skarnlabs.dk) in Denmark, shared for the Danish community.

## License

MIT — see [LICENSE](LICENSE).
