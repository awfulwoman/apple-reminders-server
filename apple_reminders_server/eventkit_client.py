"""Thin wrapper around PyObjC's EventKit bindings — the only module that imports
EventKit directly, so tests can substitute a fake without touching real Reminders data.

Selectors confirmed against pyobjc-framework-EventKit 12.2.1 by introspecting the
installed bindings (`dir(EK.EKReminder)` etc.) rather than from memory/docs.
"""
from __future__ import annotations
import threading
import EventKit as EK
from CoreLocation import CLLocation

ENTITY_TYPE_REMINDER = EK.EKEntityTypeReminder


class AccessDenied(Exception):
    pass


class SaveFailed(Exception):
    pass


def _run_sync(start):
    """Bridge an EventKit completion-handler call to a blocking call. `start` is
    given a callback and must invoke it exactly once; returns the callback's args."""
    done = threading.Event()
    result: list = []

    def callback(*args):
        result.extend(args)
        done.set()

    start(callback)
    done.wait()
    return tuple(result)


def new_store() -> EK.EKEventStore:
    return EK.EKEventStore.alloc().init()


def request_access(store: EK.EKEventStore) -> None:
    """Blocks on the TCC prompt the first time it's called for this binary. Must run
    in a GUI session — a LaunchAgent (gui/<uid>), not a LaunchDaemon (no TCC identity)."""
    status = EK.EKEventStore.authorizationStatusForEntityType_(ENTITY_TYPE_REMINDER)
    if status == EK.EKAuthorizationStatusFullAccess:
        return
    granted, error = _run_sync(lambda cb: store.requestFullAccessToRemindersWithCompletion_(cb))
    if not granted:
        raise AccessDenied(f"Reminders access not granted: {error}")


def fetch_all_reminders(store: EK.EKEventStore) -> list:
    predicate = store.predicateForRemindersInCalendars_(None)
    (reminders,) = _run_sync(lambda cb: store.fetchRemindersMatchingPredicate_completion_(predicate, cb))
    return list(reminders or [])


def reminder_by_identifier(store: EK.EKEventStore, ek_identifier: str):
    return store.reminderWithIdentifier_(ek_identifier)


def writable_calendars(store: EK.EKEventStore) -> list:
    calendars = store.calendarsForEntityType_(ENTITY_TYPE_REMINDER) or []
    return [c for c in calendars if c.allowsContentModifications()]


def get_or_create_calendar(store: EK.EKEventStore, name: str):
    for c in writable_calendars(store):
        if str(c.title()) == name:
            return c
    cal = EK.EKCalendar.calendarForEntityType_eventStore_(ENTITY_TYPE_REMINDER, store)
    cal.setTitle_(name)
    cal.setSource_(store.defaultCalendarForNewReminders().source())
    ok, error = store.saveCalendar_commit_error_(cal, True, None)
    if not ok:
        raise SaveFailed(f"could not create list {name!r}: {error}")
    return cal


def new_reminder(store: EK.EKEventStore) -> EK.EKReminder:
    return EK.EKReminder.reminderWithEventStore_(store)


def save_reminder(store: EK.EKEventStore, reminder: EK.EKReminder) -> None:
    ok, error = store.saveReminder_commit_error_(reminder, True, None)
    if not ok:
        raise SaveFailed(str(error))


def remove_reminder(store: EK.EKEventStore, reminder: EK.EKReminder) -> None:
    ok, error = store.removeReminder_commit_error_(reminder, True, None)
    if not ok:
        raise SaveFailed(str(error))


def make_geo_location(lat: float, lon: float) -> CLLocation:
    return CLLocation.alloc().initWithLatitude_longitude_(lat, lon)


def make_alarm(structured_location, proximity) -> EK.EKAlarm:
    alarm = EK.EKAlarm.alloc().init()
    alarm.setStructuredLocation_(structured_location)
    alarm.setProximity_(proximity)
    return alarm


def make_structured_location(name: str, lat: float, lon: float, radius_m: float) -> EK.EKStructuredLocation:
    loc = EK.EKStructuredLocation.alloc().init()
    loc.setTitle_(name)
    loc.setGeoLocation_(make_geo_location(lat, lon))
    loc.setRadius_(radius_m)
    return loc


PROXIMITY_ENTER = EK.EKAlarmProximityEnter
PROXIMITY_LEAVE = EK.EKAlarmProximityLeave
PROXIMITY_NONE = EK.EKAlarmProximityNone
