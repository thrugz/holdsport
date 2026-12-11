# Design notes

This document records how Holdsport's two undocumented surfaces behave (as observed in November 2026) and the design decisions behind the Python client and MCP server.

## Surfaces and observed quirks

### 1. JSON API (`https://api.holdsport.dk/v1`)

Uses HTTP Basic authentication with the same username/email and password as the mobile app, with `Accept: application/json`.

- `GET /teams` — lists teams the account belongs to (`id`, `name`, `role`).
- `GET /teams/{id}/activities` — lists upcoming activities (`id`, `name`, `starttime`, `endtime`, `place`, `comment`, `event_type`, `activities_users`, `no_rsvp`).
- `GET /teams/{id}/members` — lists team members.
- `POST /activities/{id}/activities_users` with `{"activities_user": {"user_id": …, "picked": 1, "joined_status": 1}}` — records a **first** answer (`1` = signed up / *Tilmeldt*, `2` = declined / *Afmeldt*).

Observed quirks:
- **First answer only:** once a user has answered an activity, later `POST` requests still return HTTP `201` but ignore the change. The client inspects `status_code` in the JSON response and falls back to the website form when the API did not apply the change.
- **Strict payload:** sending any extra field in the `activities_user` JSON body causes HTTP `500`.
- **Missing features:** there is no JSON API endpoint for declining with a reason, editing an answer, creating activities, or reading the message center / chat rooms.

### 2. Website (`https://www.holdsport.dk`)

Uses standard Rails/Phoenix cookie sessions with `Accept: text/html,application/xhtml+xml`.

Observed quirks:
- **HTML `Accept` header is mandatory:** requesting an activity page with a generic `Accept: */*` returns an iCalendar (`.ics`) file instead of HTML.
- **Dual CSRF tokens on login (observed 9 Nov 2026):** `GET /` has a Phoenix-style `_csrf_token` input in the login form *and* a Rails `<meta name="csrf-token">` tag. Without sending the meta token as `authenticity_token` in `POST /sessions`, Holdsport validates the password and redirects with `login_suc=t`, but drops the session (`null_session`), leaving every subsequent request logged out. The client sends both tokens and verifies `/sign_out` is present on the resulting page.
- **Changing an answer back to attending:** `POST /activities/{id}/activities_users/{answer_id}` with `_method=put`, `authenticity_token`, and `activities_user[joined_status]=1`. Holdsport sometimes responds with HTTP `500` even though it persisted the change, so the client reads `/activities/{id}` back and verifies `<div class="attending choice">` (single or double quotes) instead of trusting the HTTP status code.
- **Declining with a reason:** `POST /activities/{id}/unattends` with `authenticity_token` (also in `X-CSRF-Token`) and a non-empty `unattend_reason`. Suggested reasons are `Syg`, `Skadet`, `Ferie`, `Skole`, `Arbejde`, `Sport`, and `Andet`, though any non-empty text works. Because this uses the browser session cookie rather than a `user_id` parameter, declining always acts as the logged-in account.
- **Message center & chat rooms:** `/message_center` and `/chat` are server-rendered HTML and reading them does not mark items read. Full chat history inside a room is delivered over a Phoenix LiveView WebSocket, so `chat_rooms()` returns each room's latest message only.

## Client design (`holdsport/client.py`)

- **Fail loudly:** unexpected status codes, malformed JSON/HTML, missing CSRF tokens, or unconfirmed state transitions raise `HoldsportError` (or subclasses `HoldsportAuthError`, `HoldsportNotFoundError`).
- **Safe retries:** only idempotent `GET` requests retry on transient network/timeout errors or HTTP `429`/`502`/`503`/`504`. Mutations (`POST`/`PUT`) are never retried automatically.
- **Session recovery:** in long-lived MCP processes, a website session cookie may eventually expire. `_web_get()` checks for `/sign_out` on every fetched page, invalidates the cached session, re-logs in once, and retries the read.
- **Danish-friendly lookup:** `find_team()` and `find_member()` accept numeric IDs, exact names, prefixes, or substrings with case and `æ/ø/å` (`ae/oe/aa` and `a/o/a`) folding, and raise an ambiguity error instead of guessing when multiple candidates match.

## MCP server design (`holdsport/mcp_server.py`)

- **Transport:** `stdio` only via the official Python `mcp` SDK (`MCPServer`). All diagnostics go to `stderr` so `stdout` carries only JSON-RPC frames.
- **Write safety:** write tools (`holdsport_join`, `holdsport_decline`) are not registered at all unless `HOLDSPORT_ENABLE_WRITE` is set (`1` for all, or a comma-separated list). Every tool declares MCP `ToolAnnotations` (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`).
- **Idempotency & read-back:** `holdsport_join` checks current attendance first and returns without sending a write if the user is already `Tilmeldt`; both write tools verify the resulting state afterwards.
- **Context efficiency:** `holdsport_activities` and `holdsport_overview` summarise attendance counts and the resolved user's status rather than repeating full member rosters on every activity; full rosters are fetched on demand with `holdsport_activity`.
- **Thread safety:** a re-entrant lock serialises access to the shared `httpx.Client` and web cookie jar inside the server process.
