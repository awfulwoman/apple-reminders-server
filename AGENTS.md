# apple-reminders-server

A small authorised REST API in front of the real macOS Reminders app via
EventKit, so clients can read and write the Reminders the user actually
uses — on any device, via Siri, the widget or the Reminders UI. Part of the
apple-*-server sibling trio (calendar, contacts, reminders), all of which
wrap the native app behind a thin API with a sidecar SQLite table for
bookkeeping.

## Key facts
- Python with uv; package lives in `apple_reminders_server/`, tests in `tests/`.
- The sidecar (`apple_reminders_server/sidecar.py`) maps external `id`s to
  EventKit's system-assigned identifiers and tracks `updated_at` and
  tombstones. It is never authoritative for reminder content.
- Reminders created outside the API (Siri, the widget, another device) are
  adopted the first time the API sees them (see `store.py`'s module
  docstring).
- Bearer tokens come from `.env` (`REMINDERS_SERVER_BEARER_TOKENS` minimum).
- Production runs as a LaunchAgent on a Mac logged into a GUI session. The
  interpreter must be code-signed (`scripts/setup_signing_cert.sh` once,
  then `scripts/sign_runtime.sh` after any rebuild) or the TCC grant
  silently reverts to denied. The signing identity is shared with
  apple-calendar-server.

## Commands
```bash
uv sync
cp .env.example .env
uv run pytest
uv run apple-reminders-server
./scripts/install_service.sh     # or ./scripts/uninstall_service.sh
```
