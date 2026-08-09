import pytest


def _new_reminder(store_module, **overrides):
    now = store_module.now_utc()
    r = {
        "id": store_module.new_id(),
        "title": "Buy milk",
        "notes": None,
        "due": None,
        "priority": 0,
        "list": "Reminders",
        "done": False,
        "completed_at": None,
        "location": None,
        "created_at": now,
        "updated_at": now,
        "deleted": False,
    }
    r.update(overrides)
    return r


def test_upsert_and_get_roundtrip(store_module):
    r = _new_reminder(store_module, title="Buy milk", notes="2%", priority=1, due="2026-08-01")
    stored = store_module.upsert(r)
    assert stored["title"] == "Buy milk"
    assert stored["notes"] == "2%"
    assert stored["priority"] == 1
    assert stored["due"] == "2026-08-01"

    fetched = store_module.get(r["id"])
    assert fetched["title"] == "Buy milk"
    assert fetched["id"] == r["id"]


def test_upsert_full_timestamp_due(store_module):
    r = _new_reminder(store_module, due="2026-08-01T09:30:00Z")
    stored = store_module.upsert(r)
    assert stored["due"] == "2026-08-01T09:30:00Z"


def test_upsert_with_location(store_module):
    loc = {"name": "Home", "lat": 51.5, "lon": -0.1, "radius_m": 200, "trigger": "arrive"}
    r = _new_reminder(store_module, location=loc)
    stored = store_module.upsert(r)
    assert stored["location"]["name"] == "Home"
    assert stored["location"]["lat"] == pytest.approx(51.5)
    assert stored["location"]["radius_m"] == 200
    assert stored["location"]["trigger"] == "arrive"


def test_upsert_rejects_stale_write(store_module):
    r = _new_reminder(store_module)
    stored = store_module.upsert(r)

    stale = dict(stored)
    stale["title"] = "Buy oat milk"
    # Same updated_at as the stored version — not strictly newer, so it's stale.
    with pytest.raises(store_module.Stale) as exc:
        store_module.upsert(stale)
    assert exc.value.current["title"] == "Buy milk"


def test_upsert_requires_title(store_module):
    r = _new_reminder(store_module, title="  ")
    with pytest.raises(ValueError):
        store_module.upsert(r)


def test_soft_delete_produces_tombstone(store_module):
    r = _new_reminder(store_module, title="Buy milk")
    store_module.upsert(r)

    tombstone = store_module.soft_delete(r["id"])
    assert tombstone["deleted"] is True
    assert tombstone["title"] == "Buy milk"  # content preserved on the tombstone

    fetched = store_module.get(r["id"])
    assert fetched["deleted"] is True


def test_soft_delete_rejects_stale_updated_at(store_module):
    r = _new_reminder(store_module, title="Buy milk")
    stored = store_module.upsert(r)
    with pytest.raises(store_module.Stale) as exc:
        store_module.soft_delete(r["id"], updated_at=stored["updated_at"])
    assert exc.value.current["title"] == "Buy milk"
    assert store_module.get(r["id"])["deleted"] is False


def test_soft_delete_unknown_id_raises(store_module):
    with pytest.raises(KeyError):
        store_module.soft_delete("no-such-id")


def test_list_reminders_adopts_natively_created(store_module, fake_ek):
    native = fake_ek.new_reminder(None)
    native.setTitle_("Walk the dog")
    native.setCalendar_(fake_ek.get_or_create_calendar(None, "Reminders"))
    fake_ek.save_reminder(None, native)

    results = store_module.list_reminders()
    assert len(results) == 1
    assert results[0]["title"] == "Walk the dog"
    assert results[0]["id"] != native.calendarItemIdentifier()  # our own id, not EventKit's

    # Second call reuses the same adopted id rather than adopting again.
    again = store_module.list_reminders()
    assert again[0]["id"] == results[0]["id"]


def test_list_reminders_self_heals_native_deletion(store_module, fake_ek):
    r = _new_reminder(store_module, title="Buy milk")
    store_module.upsert(r)
    assert len(store_module.list_reminders(include_deleted=False)) == 1

    # Deleted directly in Reminders.app / Siri, bypassing our soft_delete.
    ek_identifier = store_module._sidecar.by_id(r["id"])["ek_identifier"]
    fake_ek.reminders[ek_identifier]._removed = True

    live = store_module.list_reminders(include_deleted=False)
    assert live == []
    all_results = store_module.list_reminders(include_deleted=True)
    assert all_results[0]["deleted"] is True
    assert all_results[0]["title"] == "Buy milk"


def test_list_reminders_since_filters_unchanged(store_module):
    r1 = _new_reminder(store_module, title="First")
    store_module.upsert(r1)
    cursor = store_module.now_after(r1["updated_at"])
    r2 = _new_reminder(store_module, title="Second", updated_at=cursor)
    store_module.upsert(r2)

    results = store_module.list_reminders(since=r1["updated_at"], include_deleted=False)
    titles = {r["title"] for r in results}
    assert titles == {"Second"}


def test_gc_tombstones_removes_old_only(store_module):
    r = _new_reminder(store_module, title="Old task")
    store_module.upsert(r)
    tombstone = store_module.soft_delete(r["id"])

    # Not old enough yet.
    assert store_module.gc_tombstones(older_than_days=30) == 0

    # Force the tombstone to look old by rewriting its updated_at directly.
    store_module._sidecar.put(
        tombstone["id"], None, "2000-01-01T00:00:00Z", deleted=True, content=tombstone
    )
    assert store_module.gc_tombstones(older_than_days=30) == 1
    assert store_module.get(tombstone["id"]) is None


def test_native_edit_reaches_an_incremental_sync(store_module, fake_ek):
    """Adopting native reminders is only half the job: an edit made in
    Reminders.app/Siri must also cross the `since` filter, or a client syncing
    incrementally never learns about it. `_observe` currently refreshes the
    cached content while preserving the old updated_at, so it doesn't."""
    r = _new_reminder(store_module, title="Buy milk")
    store_module.upsert(r)
    cursor = store_module.list_reminders()[0]["updated_at"]

    ek_identifier = store_module._sidecar.by_id(r["id"])["ek_identifier"]
    fake_ek.reminders[ek_identifier].setTitle_("Buy oat milk")  # edited outside this API

    changed = store_module.list_reminders(since=cursor)
    assert [c["title"] for c in changed] == ["Buy oat milk"]


def test_unchanged_reminder_stays_out_of_an_incremental_sync(store_module, fake_ek):
    """Guards the fix for the test above: re-observing a reminder must not bump
    updated_at unless the content actually changed, or every poll returns
    everything and `since` becomes useless."""
    store_module.upsert(_new_reminder(store_module, title="Buy milk"))
    cursor = store_module.list_reminders()[0]["updated_at"]

    store_module.list_reminders()  # a poll that observes but changes nothing
    assert store_module.list_reminders(since=cursor) == []


def test_upsert_rejects_unparseable_updated_at(store_module):
    """updated_at is only ever string-compared, so a non-timestamp is accepted
    and silently poisons LWW ordering — and any later operation that has to
    parse it (now_after, via soft_delete) blows up on a record that can then
    never be deleted through the API."""
    with pytest.raises(ValueError):
        store_module.upsert(_new_reminder(store_module, updated_at="zzz"))


def test_upsert_rejects_out_of_range_priority(store_module):
    """EventKit's reminder priority is 0-9."""
    with pytest.raises(ValueError):
        store_module.upsert(_new_reminder(store_module, priority=9999))


def test_upsert_rejects_negative_priority(store_module):
    with pytest.raises(ValueError):
        store_module.upsert(_new_reminder(store_module, priority=-1))


def test_location_with_null_radius_falls_back_to_a_usable_default(store_module):
    """`radius_m: null` is not the same as an absent key: .get(k, default) only
    covers the absent case, so the None reaches EKStructuredLocation."""
    loc = {"name": "Home", "lat": 51.5, "lon": -0.1, "radius_m": None}
    stored = store_module.upsert(_new_reminder(store_module, location=loc))
    radius = stored["location"]["radius_m"]
    assert isinstance(radius, (int, float)) and radius > 0


def test_completing_a_reminder_records_completed_at(store_module):
    """Real EventKit sets completionDate when a reminder is completed; the fake
    doesn't, so the whole completion path is currently unexercised. Fixing this
    one is a change to FakeReminder.setCompleted_ in conftest.py."""
    stored = store_module.upsert(_new_reminder(store_module))
    later = store_module.now_after(stored["updated_at"])
    done = store_module.upsert({**stored, "done": True, "updated_at": later})
    assert done["done"] is True
    assert done["completed_at"] is not None


def test_timestamp_due_is_anchored_to_utc(store_module):
    """A `Z`-suffixed due is built into NSDateComponents with no timeZone, which
    EventKit reads as *local* time — so 09:30Z is stored as 09:30 local and read
    back out relabelled `Z`. Self-consistent, and wrong."""
    comps = store_module._due_to_components("2026-08-01T09:30:00Z")
    tz = comps.timeZone()
    assert tz is not None, "no timeZone set — EventKit will read these as local"
    assert tz.secondsFromGMT() == 0


def test_date_only_due_stays_floating(store_module):
    """Guards the fix above from overreaching: an all-day due has no time of day
    to anchor, and should stay floating so it means 'that date' everywhere."""
    assert store_module._due_to_components("2026-08-01").timeZone() is None
