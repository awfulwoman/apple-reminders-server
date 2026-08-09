from __future__ import annotations
import hmac
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from apple_reminders_server import store
from apple_reminders_server.config import Config

_config: Config | None = None


def init(config: Config) -> None:
    global _config
    _config = config


def _authorized(request: Request) -> bool:
    if not _config or not _config.bearer_tokens:
        return False
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer "):
        return False
    # Starlette decodes header bytes as latin-1 (datastructures.py), so encode
    # back the same way to get the original bytes rather than raising on
    # non-ASCII input.
    token = header[len("Bearer "):].encode("latin-1")
    return any(hmac.compare_digest(token, t.encode("latin-1", errors="ignore")) for t in _config.bearer_tokens)


def _err(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


async def _json_body(request: Request) -> tuple[dict, JSONResponse | None]:
    try:
        return (await request.json()), None
    except Exception:
        return {}, _err(400, "invalid_json", "body must be valid JSON")


async def get_reminders(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _err(401, "unauthorized", "missing or invalid bearer token")
    since = request.query_params.get("since") or None
    if since is not None:
        try:
            store.validate_timestamp(since)
        except ValueError as e:
            return _err(400, "validation_error", str(e))
    list_name = request.query_params.get("list") or None
    server_time = store.now_utc()
    reminders = store.list_reminders(since=since, include_deleted=True, list_name=list_name)
    return JSONResponse({"server_time": server_time, "reminders": reminders})


async def get_reminder(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _err(401, "unauthorized", "missing or invalid bearer token")
    id = request.path_params["id"]
    reminder = store.get(id)
    if reminder is None:
        return _err(404, "not_found", f"no reminder with id {id!r}")
    return JSONResponse(reminder)


async def put_reminder(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _err(401, "unauthorized", "missing or invalid bearer token")
    body, error = await _json_body(request)
    if error:
        return error
    body["id"] = request.path_params["id"]
    try:
        stored = store.upsert(body)
    except store.Stale as e:
        return JSONResponse({"current": e.current}, status_code=409)
    except (ValueError, KeyError) as e:
        return _err(400, "validation_error", str(e))
    return JSONResponse(stored)


async def delete_reminder(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _err(401, "unauthorized", "missing or invalid bearer token")
    body = {}
    if await request.body():
        body, error = await _json_body(request)
        if error:
            return error

    id = request.path_params["id"]
    try:
        tombstone = store.soft_delete(id, updated_at=body.get("updated_at"))
    except KeyError:
        return _err(404, "not_found", f"no reminder with id {id!r}")
    except store.Stale as e:
        return JSONResponse({"current": e.current}, status_code=409)
    return JSONResponse(tombstone)


async def gc_tombstones(request: Request) -> JSONResponse:
    if not _authorized(request):
        return _err(401, "unauthorized", "missing or invalid bearer token")
    body: dict = {}
    if await request.body():
        body, error = await _json_body(request)
        if error:
            return error
    try:
        older_than_days = int(body.get("older_than_days", 30))
    except (TypeError, ValueError):
        return _err(400, "validation_error", "older_than_days must be an integer")
    if older_than_days < 0:
        return _err(400, "validation_error", "older_than_days must not be negative")
    removed = store.gc_tombstones(older_than_days=older_than_days)
    return JSONResponse({"removed": removed})


routes: list[Route] = [
    Route("/reminders", get_reminders, methods=["GET"]),
    Route("/reminders/{id}", get_reminder, methods=["GET"]),
    Route("/reminders/{id}", put_reminder, methods=["PUT"]),
    Route("/reminders/{id}", delete_reminder, methods=["DELETE"]),
    Route("/admin/gc_tombstones", gc_tombstones, methods=["POST"]),
]


def create_app() -> Starlette:
    return Starlette(routes=routes)
