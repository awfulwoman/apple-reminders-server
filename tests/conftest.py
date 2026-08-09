"""A fake standing in for `apple_reminders_server.eventkit_client` — in-memory,
no TCC/Reminders.app dependency, so the store/http tests run anywhere. Uses real
Foundation/CoreLocation objects where that's safe (they don't need permission;
only touching the user's actual Reminders/Location data does)."""
from __future__ import annotations
import uuid
import pytest
from CoreLocation import CLLocation


class FakeCalendar:
    def __init__(self, title):
        self._title = title

    def title(self):
        return self._title


class FakeAlarm:
    def __init__(self):
        self._structured_location = None
        self._proximity = None

    def structuredLocation(self):
        return self._structured_location

    def setStructuredLocation_(self, loc):
        self._structured_location = loc

    def proximity(self):
        return self._proximity

    def setProximity_(self, p):
        self._proximity = p


class FakeStructuredLocation:
    def __init__(self):
        self._title = ""
        self._geo = None
        self._radius = 0.0

    def title(self):
        return self._title

    def setTitle_(self, v):
        self._title = v

    def geoLocation(self):
        return self._geo

    def setGeoLocation_(self, v):
        self._geo = v

    def radius(self):
        return self._radius

    def setRadius_(self, v):
        self._radius = v


class FakeReminder:
    def __init__(self, identifier):
        self._identifier = identifier
        self._title = ""
        self._notes = None
        self._due = None
        self._priority = 0
        self._calendar = None
        self._completed = False
        self._completion_date = None
        self._creation_date = None
        self._last_modified = None
        self._alarms = []
        self._removed = False

    def calendarItemIdentifier(self):
        return self._identifier

    def title(self):
        return self._title

    def setTitle_(self, v):
        self._title = v

    def notes(self):
        return self._notes

    def setNotes_(self, v):
        self._notes = v

    def dueDateComponents(self):
        return self._due

    def setDueDateComponents_(self, v):
        self._due = v

    def priority(self):
        return self._priority

    def setPriority_(self, v):
        self._priority = v

    def calendar(self):
        return self._calendar

    def setCalendar_(self, v):
        self._calendar = v

    def isCompleted(self):
        return self._completed

    def setCompleted_(self, v):
        # Mirrors real EKReminder: completing sets completionDate (if not
        # already set), un-completing clears it — it isn't caller-managed.
        self._completed = v
        if v:
            if self._completion_date is None:
                from Foundation import NSDate
                self._completion_date = NSDate.date()
        else:
            self._completion_date = None

    def completionDate(self):
        return self._completion_date

    def creationDate(self):
        return self._creation_date

    def lastModifiedDate(self):
        return self._last_modified

    def alarms(self):
        return self._alarms

    def addAlarm_(self, alarm):
        self._alarms.append(alarm)

    def removeAlarm_(self, alarm):
        self._alarms.remove(alarm)


class FakeEventKit:
    """Implements the same functions as `eventkit_client`, backed by an in-memory dict."""

    PROXIMITY_ENTER = "enter"
    PROXIMITY_LEAVE = "leave"
    PROXIMITY_NONE = "none"

    def __init__(self):
        self.reminders: dict[str, FakeReminder] = {}
        self.calendars: dict[str, FakeCalendar] = {}
        self._now = None  # set by tests wanting deterministic creation/modified dates

    def new_store(self):
        return self

    def request_access(self, store):
        pass

    def fetch_all_reminders(self, store):
        return [r for r in self.reminders.values() if not r._removed]

    def reminder_by_identifier(self, store, ek_identifier):
        r = self.reminders.get(ek_identifier)
        return r if r and not r._removed else None

    def writable_calendars(self, store):
        return list(self.calendars.values())

    def get_or_create_calendar(self, store, name):
        if name not in self.calendars:
            self.calendars[name] = FakeCalendar(name)
        return self.calendars[name]

    def new_reminder(self, store):
        return FakeReminder(str(uuid.uuid4()))

    def save_reminder(self, store, reminder):
        if reminder._creation_date is None:
            reminder._creation_date = self._clock()
        reminder._last_modified = self._clock()
        self.reminders[reminder._identifier] = reminder

    def remove_reminder(self, store, reminder):
        reminder._removed = True

    def make_geo_location(self, lat, lon):
        return CLLocation.alloc().initWithLatitude_longitude_(lat, lon)

    def make_structured_location(self, name, lat, lon, radius_m):
        loc = FakeStructuredLocation()
        loc.setTitle_(name)
        loc.setGeoLocation_(self.make_geo_location(lat, lon))
        loc.setRadius_(radius_m)
        return loc

    def make_alarm(self, structured_location, proximity):
        alarm = FakeAlarm()
        alarm.setStructuredLocation_(structured_location)
        alarm.setProximity_(proximity)
        return alarm

    def _clock(self):
        from Foundation import NSDate
        return NSDate.date()


@pytest.fixture
def fake_ek():
    return FakeEventKit()


@pytest.fixture
def store_module(fake_ek, tmp_path, monkeypatch):
    from apple_reminders_server import store as store_mod
    from apple_reminders_server.config import Config

    monkeypatch.setattr(store_mod, "ek", fake_ek)
    config = Config(bearer_tokens=["test-token"], db_path=str(tmp_path / "meta.db"))
    store_mod.init(config)
    return store_mod


@pytest.fixture
def app(store_module):
    from apple_reminders_server import http

    http.init(store_module._config)
    return http.create_app()
