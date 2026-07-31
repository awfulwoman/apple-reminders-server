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
