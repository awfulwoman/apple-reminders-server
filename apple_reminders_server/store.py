"""Reminders store backed by real EventKit content plus the `sidecar` bookkeeping
table. Public interface (get/list_reminders/upsert/soft_delete/gc_tombstones/
now_utc/now_after/new_id/Stale) is designed so a caller can treat this as a thin
HTTP client over a REST API, without needing its own EventKit access.

Reminders created outside this service — Siri, the Reminders widget, another
device — are "adopted" on first sight: the first list/get call that observes an
EKReminder with no sidecar row mints one. That's what makes native edits show up
through this API too, unlike a naive backend that only ever saw writes that went
through it.
"""
from __future__ import annotations
import uuid
from datetime import datetime, timedelta, timezone
from Foundation import NSDateComponents, NSDateComponentUndefined
from apple_reminders_server import eventkit_client as ek
from apple_reminders_server.config import Config
from apple_reminders_server.sidecar import Sidecar

_config: Config | None = None
_store = None
_sidecar: Sidecar | None = None


class Stale(Exception):
    def __init__(self, current: dict):
        super().__init__(f"stale write for reminder {current.get('id')!r}")
        self.current = current


def init(config: Config) -> None:
    global _config, _store, _sidecar
    _config = config
    _store = ek.new_store()
    ek.request_access(_store)
    _sidecar = Sidecar(config.db_path)


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_after(previous: str) -> str:
    """A timestamp strictly after `previous`: needed (instead of bare now_utc())
    because two edits within the same wall-clock second would otherwise collide,
    and the second (legitimately later) one would be spuriously rejected by
    upsert's LWW guard, which correctly treats an equal updated_at as stale."""
    now = now_utc()
    if now > previous:
        return now
    dt = datetime.strptime(previous, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (dt + timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_id() -> str:
    return str(uuid.uuid4())


def _nsdate_to_iso(nsdate) -> str | None:
    if nsdate is None:
        return None
    ts = nsdate.timeIntervalSince1970()
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _due_to_components(due: str) -> NSDateComponents:
    comps = NSDateComponents.alloc().init()
    if len(due) == 10:
        y, m, d = due.split("-")
        comps.setYear_(int(y))
        comps.setMonth_(int(m))
        comps.setDay_(int(d))
    else:
        dt = datetime.strptime(due, "%Y-%m-%dT%H:%M:%SZ")
        comps.setYear_(dt.year)
        comps.setMonth_(dt.month)
        comps.setDay_(dt.day)
        comps.setHour_(dt.hour)
        comps.setMinute_(dt.minute)
        comps.setSecond_(dt.second)
    return comps


def _components_to_due(comps) -> str | None:
    if comps is None:
        return None
    year = comps.year()
    if year == NSDateComponentUndefined or not year:
        return None
    month, day = comps.month(), comps.day()
    hour = comps.hour()
    if hour == NSDateComponentUndefined:
        return f"{year:04d}-{month:02d}-{day:02d}"
    minute = comps.minute() if comps.minute() != NSDateComponentUndefined else 0
    second = comps.second() if comps.second() != NSDateComponentUndefined else 0
    return f"{year:04d}-{month:02d}-{day:02d}T{hour:02d}:{minute:02d}:{second:02d}Z"


def _parse_location(reminder) -> dict | None:
    for alarm in (reminder.alarms() or []):
        loc = alarm.structuredLocation()
        if loc is None or loc.geoLocation() is None:
            continue
        coord = loc.geoLocation().coordinate()
        return {
            "name": str(loc.title() or ""),
            "lat": coord.latitude,
            "lon": coord.longitude,
            "radius_m": loc.radius(),
            "trigger": "arrive" if alarm.proximity() == ek.PROXIMITY_ENTER else "leave",
        }
    return None


def _apply_location(reminder, loc: dict | None) -> None:
    for alarm in list(reminder.alarms() or []):
        if alarm.structuredLocation() is not None:
            reminder.removeAlarm_(alarm)
    if loc is None:
        return
    structured = ek.make_structured_location(loc.get("name") or "", loc["lat"], loc["lon"], loc.get("radius_m", 150))
    proximity = ek.PROXIMITY_ENTER if loc.get("trigger", "arrive") == "arrive" else ek.PROXIMITY_LEAVE
    reminder.addAlarm_(ek.make_alarm(structured, proximity))


def _reminder_to_dict(reminder, id: str, updated_at: str) -> dict:
    return {
        "id": id,
        "title": str(reminder.title() or ""),
        "notes": str(reminder.notes()) if reminder.notes() else None,
        "due": _components_to_due(reminder.dueDateComponents()),
        "priority": int(reminder.priority() or 0),
        "list": str(reminder.calendar().title()) if reminder.calendar() else (_config.default_list if _config else "Reminders"),
        "done": bool(reminder.isCompleted()),
        "completed_at": _nsdate_to_iso(reminder.completionDate()),
        "created_at": _nsdate_to_iso(reminder.creationDate()) or updated_at,
        "updated_at": updated_at,
        "deleted": False,
        "location": _parse_location(reminder),
    }


def _adopt(reminder) -> dict:
    """A live EKReminder with no sidecar row yet — created natively. Mint an id,
    cache the current content, and persist the mapping."""
    ek_identifier = reminder.calendarItemIdentifier()
    updated_at = _nsdate_to_iso(reminder.lastModifiedDate()) or _nsdate_to_iso(reminder.creationDate()) or now_utc()
    id = new_id()
    d = _reminder_to_dict(reminder, id, updated_at)
    _sidecar.put(id, ek_identifier, updated_at, deleted=False, content=d)
    return d


def _observe(reminder, row: dict) -> dict:
    """A live EKReminder with a known sidecar row — refresh the cached content,
    keeping the sidecar's app-authoritative updated_at (not EventKit's own clock)."""
    d = _reminder_to_dict(reminder, row["id"], row["updated_at"])
    _sidecar.put(row["id"], row["ek_identifier"], row["updated_at"], deleted=False, content=d)
    return d


def _tombstone_dict(row: dict) -> dict:
    d = dict(row["content"]) if row["content"] else {"id": row["id"], "title": ""}
    d["id"] = row["id"]
    d["updated_at"] = row["updated_at"]
    d["deleted"] = True
    return d


def get(id: str) -> dict | None:
    row = _sidecar.by_id(id)
    if row is None:
        return None
    if row["deleted"]:
        return _tombstone_dict(row)
    reminder = ek.reminder_by_identifier(_store, row["ek_identifier"]) if row["ek_identifier"] else None
    if reminder is None:
        # Deleted natively (outside soft_delete) since we last saw it — self-heal into a tombstone.
        updated_at = now_after(row["updated_at"])
        _sidecar.put(id, None, updated_at, deleted=True)
        return _tombstone_dict({**row, "ek_identifier": None, "updated_at": updated_at})
    return _observe(reminder, row)


def list_reminders(since: str | None = None, include_deleted: bool = True, list_name: str | None = None) -> list[dict]:
    live = ek.fetch_all_reminders(_store)
    seen_ek_identifiers = set()
    results = []

    for reminder in live:
        ek_identifier = reminder.calendarItemIdentifier()
        seen_ek_identifiers.add(ek_identifier)
        row = _sidecar.by_ek_identifier(ek_identifier)
        d = _adopt(reminder) if row is None else _observe(reminder, row)
        results.append(d)

    for row in _sidecar.all():
        if row["deleted"]:
            # Already a tombstone — include as-is so a `since` sync sees it.
            results.append(_tombstone_dict(row))
        elif row["ek_identifier"] not in seen_ek_identifiers:
            # Sidecar knows this reminder but it's no longer live — deleted natively.
            updated_at = now_after(row["updated_at"])
            _sidecar.put(row["id"], None, updated_at, deleted=True)
            results.append(_tombstone_dict({**row, "ek_identifier": None, "updated_at": updated_at}))

    if list_name:
        results = [r for r in results if r["list"] == list_name]
    if since:
        results = [r for r in results if r["updated_at"] > since]
    if not include_deleted:
        results = [r for r in results if not r["deleted"]]
    results.sort(key=lambda r: r["updated_at"])
    return results


def upsert(reminder: dict) -> dict:
    if not (reminder.get("title") or "").strip():
        raise ValueError("title is required and must be non-empty")
    loc = reminder.get("location")
    if loc is not None and (loc.get("lat") is None or loc.get("lon") is None):
        raise ValueError("location requires lat and lon")

    id = reminder["id"]
    row = _sidecar.by_id(id)
    existing = get(id) if row is not None else None
    if existing is not None and reminder["updated_at"] <= existing["updated_at"]:
        raise Stale(existing)

    ek_reminder = ek.reminder_by_identifier(_store, row["ek_identifier"]) if (row and row["ek_identifier"]) else None
    if ek_reminder is None:
        ek_reminder = ek.new_reminder(_store)

    target_list = reminder.get("list") or (_config.default_list if _config else "Reminders")
    ek_reminder.setCalendar_(ek.get_or_create_calendar(_store, target_list))
    ek_reminder.setTitle_(reminder["title"])
    ek_reminder.setNotes_(reminder.get("notes") or None)
    ek_reminder.setDueDateComponents_(_due_to_components(reminder["due"]) if reminder.get("due") else None)
    ek_reminder.setPriority_(reminder.get("priority") or 0)
    ek_reminder.setCompleted_(bool(reminder.get("done")))
    _apply_location(ek_reminder, loc)

    ek.save_reminder(_store, ek_reminder)
    ek_identifier = ek_reminder.calendarItemIdentifier()
    _sidecar.put(id, ek_identifier, reminder["updated_at"], deleted=False)
    return _observe(ek_reminder, {"id": id, "ek_identifier": ek_identifier, "updated_at": reminder["updated_at"]})


def soft_delete(id: str, updated_at: str | None = None) -> dict:
    row = _sidecar.by_id(id)
    if row is None:
        raise KeyError(f"no reminder with id {id!r}")
    existing = get(id)
    if existing is None or existing.get("deleted"):
        raise KeyError(f"no reminder with id {id!r}")

    new_updated_at = updated_at or now_after(existing["updated_at"])
    if new_updated_at <= existing["updated_at"]:
        raise Stale(existing)
    ek_reminder = ek.reminder_by_identifier(_store, row["ek_identifier"]) if row["ek_identifier"] else None
    if ek_reminder is not None:
        ek.remove_reminder(_store, ek_reminder)

    tombstone = dict(existing)
    tombstone["deleted"] = True
    tombstone["updated_at"] = new_updated_at
    _sidecar.put(id, None, new_updated_at, deleted=True, content=tombstone)
    return _tombstone_dict(_sidecar.by_id(id))


def gc_tombstones(older_than_days: int = 30) -> int:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=older_than_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    old = _sidecar.tombstones_older_than(cutoff)
    for row in old:
        _sidecar.delete_row(row["id"])
    return len(old)
