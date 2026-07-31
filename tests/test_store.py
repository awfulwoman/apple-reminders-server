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
    assert results[0]["id"] != native.calendarItemIdentifier()  # gateway id, not EventKit's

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
