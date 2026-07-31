# apple-reminders-server

A small authorised REST API in front of the real macOS Reminders app (via
`EventKit`), so [`gateway`](https://github.com/awfulwoman/gateway)'s reminders can be
backed by the Reminders app the user actually uses — on any device, via Siri, the
widget, or the Reminders UI — instead of a synthetic CalDAV store nothing else syncs
with. It replaces Radicale as gateway's reminders backend (Radicale still backs
Contacts). Runs on **Malcolm** (`apple-macmini-m4-16gb-malcolm`), the always-on Mac.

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
daemon never sees the prompt. In production this is installed by the infra role
`system-apple-reminders-server` instead of the script above.

### Why the interpreter is code-signed (permission stability)

macOS TCC grants Reminders access to a **code identity**. An unsigned or
ad-hoc-signed Python interpreter is identified only by its `cdhash`, which changes
on every `uv sync`, venv rebuild, or Python patch bump — so the grant silently
reverts to *denied*, and a headless LaunchAgent can never re-prompt. That was the
cause of the "permission randomly drops" failures.

The fix, and why this stays on EventKit rather than AppleScript:

- **`install_service.sh` no longer launches via `uv run`.** `uv run` re-resolves
  the venv and can swap the interpreter at launch. The plist now execs the venv
  interpreter directly (`.venv/bin/python3 -m apple_reminders_server.main`).
- **The interpreter is signed with a stable identity.**
  `scripts/setup_signing_cert.sh` creates a long-lived self-signed code-signing
  cert once (in the login keychain of the user the agent runs as);
  `scripts/sign_runtime.sh` signs the interpreter with a fixed identifier
  (`com.awfulwoman.apple-reminders-server`). TCC then matches on the Designated
  Requirement (identifier + cert) instead of the cdhash, so the grant **survives
  rebuilds and upgrades**. Re-run `sign_runtime.sh` after any manual rebuild; the
  infra role runs it on every deploy.
- **`.python-version` is pinned to an exact patch** so uv stops auto-swapping the
  interpreter underneath the grant.
- Switching to AppleScript would *not* have fixed this — it moves the grant to
  TCC's Automation category but keeps the same unstable Python client identity,
  and AppleScript's Reminders dictionary has no location/geofence support, which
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

The reminder dict shape and LWW/tombstone semantics match gateway's own
`/v1/reminders` — see `gateway/gateway/reminders/store.py`'s docstring and
`gateway/docs/superpowers/specs/2026-07-19-radicale-contacts-reminders-design.md` for
the original design this backend swap builds on.

## Testing

```bash
uv run pytest
```

EventKit calls are mocked (`tests/conftest.py`'s `FakeEventKit`) — no permission
prompt, no real Reminders data touched. `apple_reminders_server/eventkit_client.py`
is the only module that imports EventKit directly, kept thin so it's the one thing
that needs occasional live verification against real Reminders.app.
