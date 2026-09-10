# apple-reminders-server

A small authorised REST API in front of the real macOS Reminders app (via
`EventKit`), so client applications can read and write the Reminders the user
actually uses — on any device, via Siri, the widget, or the Reminders UI —
instead of a synthetic store nothing else syncs with.

## Why a sidecar database

EventKit has no equivalent of CalDAV's `STATUS:CANCELLED` tombstone, no custom
properties for an app-authoritative `updated_at`, and no client-assignable UID (its
`calendarItemIdentifier` is system-assigned). `apple_reminders_server/sidecar.py`
keeps a small local SQLite table — `id ↔ calendarItemIdentifier`, `updated_at`,
`deleted`/last-known content — purely for that bookkeeping. The reminder *content*
always lives in the real Reminders.app; the sidecar is never authoritative for it.

Because of this, reminders created outside the API (Siri, the widget, another
device) are transparently **adopted** the first time they're observed — see the
`store.py` module docstring.

## Running locally

```bash
uv sync
cp .env.example .env   # set REMINDERS_SERVER_BEARER_TOKENS at minimum
uv run apple-reminders-server
```

First run triggers a macOS permission dialog for Reminders access — approve it once.

## Installing as a LaunchAgent

```bash
./scripts/install_service.sh    # ./scripts/uninstall_service.sh to remove
```

Must run as a **LaunchAgent** (`gui/<uid>` domain), not a LaunchDaemon — Reminders'
TCC permission is granted per logged-in user in a GUI session; a root-owned system
daemon never sees the prompt. In practice that means running it on a Mac that stays
logged into a GUI session — a headless box can never hold the grant.

### Why the interpreter is code-signed (permission stability)

macOS TCC grants Reminders access to a **code identity**. An unsigned or
ad-hoc-signed Python interpreter is identified only by its `cdhash`, which changes
on every `uv sync`, venv rebuild, or Python patch bump — so an interpreter signed
that way would have its grant silently revert to *denied* on the next rebuild, and
a headless LaunchAgent can never re-prompt to recover it.

To keep the grant stable across rebuilds:

- **The LaunchAgent execs the venv interpreter directly**
  (`.venv/bin/python3 -m apple_reminders_server.main`), not via `uv run` — `uv run`
  re-resolves the venv and can swap the interpreter out from under it, changing
  its identity.
- **The interpreter is signed with a stable identity.**
  `scripts/setup_signing_cert.sh` creates a long-lived self-signed code-signing
  cert once (in the login keychain of the user the agent runs as);
  `scripts/sign_runtime.sh` signs the interpreter with a fixed identifier
  (`com.awfulwoman.apple-reminders-server`). TCC then matches on the Designated
  Requirement (identifier + cert) instead of the cdhash, so the grant **survives
  rebuilds and upgrades**. Re-run `sign_runtime.sh` after any manual rebuild.
- **The identity is SHARED with `apple-calendar-server` and
  `apple-contacts-server`.** All three pin the same `.python-version`, so uv
  hard-links them to one CPython file on disk, and `codesign --force` replaces
  the whole signature — if each service signed with its own identifier the last
  deploy would win and break the other two grants (noticed only on their next
  restart). So all three sign that one file with **this** identity
  (`com.awfulwoman.apple-reminders-server`); the Reminders, Calendars and
  Contacts TCC grants are all pinned to it. This repo's role owns provisioning +
  trusting the cert (it deploys first); the other two only re-sign. Override
  `SIGNING_IDENTITY_CN` / `SIGNING_BUNDLE_ID` only for a deliberate migration
  (`tccutil reset` all three services, then re-approve).
- **`.python-version` is pinned to an exact patch** so uv doesn't swap the
  interpreter underneath the grant.
- This is also why the server stays on EventKit rather than AppleScript:
  AppleScript's Automation permission would face the same unstable-client-identity
  problem, and its Reminders dictionary has no location/geofence support, which
  this server relies on (`location` field, proximity alarms).

You still approve Reminders access **once** at first launch
(System Settings › Privacy & Security › Reminders). After that it persists.

## API

All endpoints require `Authorization: Bearer <token>` (one of
`REMINDERS_SERVER_BEARER_TOKENS`).

| Method | Path | |
|---|---|---|
| GET | `/reminders?since=&list=` | List reminders (optionally filtered) |
| GET | `/reminders/{id}` | Fetch one |
| PUT | `/reminders/{id}` | Upsert (last-write-wins on `updated_at`, `409` + current on stale) |
| DELETE | `/reminders/{id}` | Soft delete (tombstone) |
| POST | `/admin/gc_tombstones` | Prune tombstones older than `older_than_days` (default 30) |

`GET /reminders` responses include a `server_time`; pass it back as `since` on a
later call to fetch only what changed (including tombstones) — cheap incremental
sync for offline-capable clients.

## Testing

```bash
uv run pytest
```

EventKit calls are mocked (`tests/conftest.py`'s `FakeEventKit`) — no permission
prompt, no real Reminders data touched. `apple_reminders_server/eventkit_client.py`
is the only module that imports EventKit directly, kept thin so it's the one thing
that needs occasional live verification against real Reminders.app.
