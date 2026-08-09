from starlette.testclient import TestClient

AUTH = {"Authorization": "Bearer test-token"}


def test_requires_bearer_token(app):
    client = TestClient(app)
    resp = client.get("/reminders")
    assert resp.status_code == 401


def test_rejects_wrong_token(app):
    client = TestClient(app)
    resp = client.get("/reminders", headers={"Authorization": "Bearer wrong"})
    assert resp.status_code == 401


def test_put_get_list_roundtrip(app, store_module):
    client = TestClient(app)
    id = store_module.new_id()
    now = store_module.now_utc()
    body = {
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

    put_resp = client.put(f"/reminders/{id}", json=body, headers=AUTH)
    assert put_resp.status_code == 200
    assert put_resp.json()["title"] == "Buy milk"

    get_resp = client.get(f"/reminders/{id}", headers=AUTH)
    assert get_resp.status_code == 200
    assert get_resp.json()["id"] == id

    list_resp = client.get("/reminders", headers=AUTH)
    assert list_resp.status_code == 200
    payload = list_resp.json()
    assert "server_time" in payload
    assert any(r["id"] == id for r in payload["reminders"])


def test_put_stale_returns_409(app, store_module):
    client = TestClient(app)
    id = store_module.new_id()
    now = store_module.now_utc()
    body = {"title": "Buy milk", "created_at": now, "updated_at": now}
    client.put(f"/reminders/{id}", json=body, headers=AUTH)

    # Same updated_at again — not strictly newer.
    resp = client.put(f"/reminders/{id}", json={**body, "title": "Buy oat milk"}, headers=AUTH)
    assert resp.status_code == 409
    assert resp.json()["current"]["title"] == "Buy milk"


def test_get_missing_returns_404(app):
    client = TestClient(app)
    resp = client.get("/reminders/no-such-id", headers=AUTH)
    assert resp.status_code == 404


def test_delete_roundtrip(app, store_module):
    client = TestClient(app)
    id = store_module.new_id()
    now = store_module.now_utc()
    client.put(f"/reminders/{id}", json={"title": "Buy milk", "created_at": now, "updated_at": now}, headers=AUTH)

    del_resp = client.delete(f"/reminders/{id}", headers=AUTH)
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted"] is True

    missing_resp = client.delete(f"/reminders/{id}", headers=AUTH)
    assert missing_resp.status_code == 404


def test_gc_tombstones_endpoint(app, store_module):
    client = TestClient(app)
    id = store_module.new_id()
    now = store_module.now_utc()
    client.put(f"/reminders/{id}", json={"title": "Buy milk", "created_at": now, "updated_at": now}, headers=AUTH)
    tombstone = client.delete(f"/reminders/{id}", headers=AUTH).json()
    store_module._sidecar.put(tombstone["id"], None, "2000-01-01T00:00:00Z", deleted=True, content=tombstone)

    resp = client.post("/admin/gc_tombstones", json={"older_than_days": 30}, headers=AUTH)
    assert resp.status_code == 200
    assert resp.json()["removed"] == 1


def test_non_ascii_token_is_rejected_not_crashed(app):
    """Starlette decodes headers as latin-1, but hmac.compare_digest refuses
    non-ASCII str — so a byte like 0xFC in the Authorization header raises
    TypeError out of _authorized. An unauthenticated caller can 500 any
    endpoint. (Sent as raw bytes because httpx won't encode it for us.)"""
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/reminders", headers={b"authorization": "Bearer t\xfcken".encode("latin-1")})
    assert resp.status_code == 401


def test_put_rejects_unparseable_updated_at(app, store_module):
    client = TestClient(app)
    id = store_module.new_id()
    resp = client.put(f"/reminders/{id}", json={"title": "Buy milk", "updated_at": "zzz"}, headers=AUTH)
    assert resp.status_code == 400


def test_put_missing_updated_at_explains_itself(app, store_module):
    """Currently a bare KeyError repr reaches the client as {"message": "'updated_at'"}."""
    client = TestClient(app)
    id = store_module.new_id()
    resp = client.put(f"/reminders/{id}", json={"title": "Buy milk"}, headers=AUTH)
    assert resp.status_code == 400
    assert "updated_at" in resp.json()["error"]["message"]
    assert resp.json()["error"]["message"] != "'updated_at'"


def test_bad_since_is_rejected_not_silently_empty(app, store_module):
    """A corrupted client cursor currently yields an empty sync forever, with a
    200 and no indication anything is wrong."""
    client = TestClient(app, raise_server_exceptions=False)
    id = store_module.new_id()
    now = store_module.now_utc()
    client.put(f"/reminders/{id}", json={"title": "Buy milk", "updated_at": now}, headers=AUTH)

    resp = client.get("/reminders?since=banana", headers=AUTH)
    assert resp.status_code == 400


def test_gc_rejects_non_integer_window(app):
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.post("/admin/gc_tombstones", json={"older_than_days": "abc"}, headers=AUTH)
    assert resp.status_code == 400


def test_gc_rejects_negative_window(app, store_module):
    """A negative window puts the cutoff in the future, purging live tombstones —
    which resurrects deleted reminders on every client that hasn't synced yet."""
    client = TestClient(app)
    id = store_module.new_id()
    now = store_module.now_utc()
    client.put(f"/reminders/{id}", json={"title": "Buy milk", "updated_at": now}, headers=AUTH)
    client.delete(f"/reminders/{id}", headers=AUTH)

    resp = client.post("/admin/gc_tombstones", json={"older_than_days": -99999}, headers=AUTH)
    assert resp.status_code == 400
    assert store_module.get(id)["deleted"] is True


def test_gc_rejects_malformed_json(app):
    """Every other handler surfaces a JSON parse failure; this one discards the
    error (`body, _ = ...`) and proceeds as if the body were {}."""
    client = TestClient(app)
    resp = client.post(
        "/admin/gc_tombstones",
        content=b"not json",
        headers={**AUTH, "Content-Type": "application/json"},
    )
    assert resp.status_code == 400


def test_rapid_writes_survive_cursor_based_sync(app, store_module):
    """The documented sync loop: poll, keep server_time, pass it back as `since`.
    Timestamps are 1-second resolution and `since` is strictly exclusive, so a
    write landing in the same second as the cursor it's compared against is
    skipped — and, once the cursor advances past that second, never returned
    again. Ten writes in a tight loop all land in one second."""
    client = TestClient(app)
    cursor = client.get("/reminders", headers=AUTH).json()["server_time"]

    written, seen = [], set()
    for i in range(10):
        id = store_module.new_id()
        written.append(id)
        client.put(
            f"/reminders/{id}",
            json={"title": f"task {i}", "updated_at": store_module.now_utc()},
            headers=AUTH,
        )
        payload = client.get(f"/reminders?since={cursor}", headers=AUTH).json()
        seen.update(r["id"] for r in payload["reminders"])
        cursor = payload["server_time"]

    payload = client.get(f"/reminders?since={cursor}", headers=AUTH).json()
    seen.update(r["id"] for r in payload["reminders"])

    assert set(written) - seen == set()
