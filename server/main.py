"""FastAPI entry point for TALK platform."""

from __future__ import annotations

import asyncio
import json
import itertools
import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from sqlalchemy import and_, exists, literal, or_
from sqlmodel import Session
from sqlmodel import select
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.concurrency import run_in_threadpool

from server.auth import OPERATOR_ID, ensure_local_operator, resolve_transport_member
import server.db as db
from server.origin_guard import (
    FORBIDDEN_ORIGIN_DETAIL,
    TrustedOriginMiddleware,
    WS_CLOSE_FORBIDDEN_ORIGIN,
    is_trusted_origin_allowed,
    requires_trusted_origin_check,
)
from server.conversation_access import is_conversation_observer
from server.db import (
    FILE_RETENTION_DAYS,
    HOST,
    PORT,
    REVOKE_WINDOW_SEC,
    STORAGE_DIR,
    UPLOAD_MAX_MB,
    WS_PING_INTERVAL,
    WS_PING_TIMEOUT,
    engine,
    init_db,
)
from server.logging_config import configure_logging
from server.models import GroupMember, Member, Message, MessageCreate, MessageOut
from server.routes import local_workspaces, discussions, files, groups, hall_types, instances, members, messages, mcp, projects, role_requests, role_services, role_deletions, runners, runtime_diagnostics, tasks
from server.routes import workspace_diagnostics, local_shutdown, boot_status
from server.ws_hub import hub

configure_logging()
logger = logging.getLogger("talk")
START_TIME = time.monotonic()


def _backend_failure(app, subsystem, exc, *, stage="serve"):
    recorder = getattr(app.state, "backend_recorder", None)
    if recorder is not None:
        recorder.lifecycle("api_background_exception", stage=stage, exc=exc, context={"subsystem": subsystem})

WS_CLOSE_INVALID_API_KEY = 4001
WS_CLOSE_IDLE_TIMEOUT = 4002
SSE_BACKFILL_BATCH_SIZE = 500


def _format_validation_error(exc: ValidationError) -> str:
    return "; ".join(error["msg"] for error in exc.errors()) or "invalid websocket payload"


async def _send_ws_error(ws: WebSocket, error: str) -> None:
    await ws.send_json({"type": "send_ack", "ok": False, "error": error})


async def _heartbeat_loop(ws: WebSocket, state: dict[str, float]) -> None:
    while True:
        await asyncio.sleep(WS_PING_INTERVAL)

        if time.monotonic() - state["last_seen"] > WS_PING_TIMEOUT:
            await ws.close(code=WS_CLOSE_IDLE_TIMEOUT, reason="Ping timeout")
            return

        try:
            await ws.send_json({"type": "ping"})
        except Exception:
            return


async def _handle_ws_send_event(ws: WebSocket, member: Member, payload: object) -> None:
    try:
        body = MessageCreate.model_validate(payload)
    except ValidationError as exc:
        await _send_ws_error(ws, _format_validation_error(exc))
        return

    with Session(engine) as session:
        try:
            await messages.create_message(body, member, session)
        except HTTPException as exc:
            await _send_ws_error(ws, str(exc.detail))


async def _handle_ws_event(ws: WebSocket, member: Member, raw_text: str) -> None:
    try:
        event = json.loads(raw_text)
    except json.JSONDecodeError:
        logger.warning("Ignoring invalid WS JSON from %s", member.id)
        return

    if not isinstance(event, dict):
        logger.warning("Ignoring non-object WS event from %s", member.id)
        return

    event_type = event.get("type")
    if event_type == "pong":
        return
    if event_type == "ping":
        await ws.send_json({"type": "pong"})
        return
    if event_type == "send":
        await _handle_ws_send_event(ws, member, event.get("payload"))
        return

    logger.warning("Ignoring unsupported WS event from %s: %s", member.id, event_type)


def _check_db_health() -> str:
    with engine.connect() as conn:
        conn.exec_driver_sql("SELECT 1")
    return "ok"


def _check_storage_health() -> str:
    storage_path = STORAGE_DIR.resolve()
    storage_path.mkdir(parents=True, exist_ok=True)
    probe_path = storage_path / (".healthcheck-" + uuid.uuid4().hex)
    created = False
    try:
        with probe_path.open("x", encoding="utf-8") as probe:
            created = True
            probe.write("ok")
    finally:
        if created:
            probe_path.unlink(missing_ok=True)
    return "ok"


def _resolve_sse_last_event_id(last_event_id: int | None, header_value: str | None) -> tuple[int, bool]:
    if last_event_id is not None:
        return last_event_id, True
    if header_value is None or not header_value.strip():
        return 0, False

    try:
        parsed = int(header_value.strip())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Last-Event-ID must be a non-negative integer") from exc
    if parsed < 0:
        raise HTTPException(status_code=400, detail="Last-Event-ID must be a non-negative integer")
    return parsed, True


def _group_visible_to_member_expr(member_id: str):
    return exists(
        select(literal(1))
        .where(GroupMember.group_id == Message.group_id)
        .where(GroupMember.member_id == member_id)
    )


def _sse_backfill_stmt(member_id: str, since_id: int, *, include_all_groups: bool = False):
    global_visible = and_(
        Message.group_id.is_(None),
        messages._visible_to_member_expr(member_id),
    )
    if include_all_groups:
        # 已配置且合法的人工观察者：断线补发覆盖全部 Group Hall 消息，
        # 与 messages 路由的只读旁观判定保持同一权威策略；legacy 可见性不变。
        group_visible = Message.group_id.is_not(None)
    else:
        group_visible = and_(
            Message.group_id.is_not(None),
            _group_visible_to_member_expr(member_id),
        )
    return (
        select(Message)
        .where(Message.id > since_id)
        .where(or_(global_visible, group_visible))
        .order_by(Message.id)
        .limit(SSE_BACKFILL_BATCH_SIZE)
    )


def _sse_backfill_events(member_id: str, since_id: int, session: Session, *, include_all_groups: bool = False):
    cursor = since_id
    while True:
        # A connection-time grant is only a ceiling.  Each subsequent page
        # rechecks current configuration and fresh member state so a long
        # backfill cannot retain observer rights after revocation/disable.
        current = session.get(Member, member_id, populate_existing=True)
        if current is None or current.disabled_at is not None:
            return
        observer = include_all_groups and is_conversation_observer(current)
        batch = session.exec(_sse_backfill_stmt(member_id, cursor, include_all_groups=observer)).all()
        if not batch:
            return

        reply_lookup = messages._build_reply_lookup(batch, session)
        for message in batch:
            out = MessageOut.from_orm_msg(message, reply_to=reply_lookup.get(message.reply_to))
            yield out.id, hub.format_sse_event(
                "message",
                out.model_dump(by_alias=True),
                event_id=out.id,
            )
            cursor = max(cursor, out.id)


def _sse_event_id(event_text: str) -> int | None:
    for line in event_text.splitlines():
        if not line.startswith("id: "):
            continue
        try:
            return int(line[4:])
        except ValueError:
            return None
    return None


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        start = time.perf_counter()
        request_id = uuid.uuid4().hex  # never trust a supplied correlation header
        def backend(event, *, status=None, exc=None):
            recorder = getattr(request.app.state, "backend_recorder", None)
            if recorder is None:
                return
            if getattr(request.state, "auth_database_file", None) != recorder.database_file:
                return
            route = request.scope.get("route")
            project_id = request.path_params.get("project_id")
            # Only matched project routes can attribute request context. Global
            # and unauthenticated calls are not guessed into a local project.
            if not project_id or not getattr(request.state, "member_id", None) or route is None:
                return
            context = {"stage": "request", "request_id": request_id, "method": request.method,
                "route": route.path, "status": status,
                "duration_ms": int((time.perf_counter()-start)*1000),
                "member_id": getattr(request.state, "backend_member_id", None)}
            recorder.emit(project_id, event, context=context, exc=exc)
        try:
            response = await call_next(request)
        except Exception as exc:
            backend("api_exception", status=500, exc=exc)
            logger.exception(
                "http exception",
                extra={
                    "event": "exception",
                    "method": request.method,
                    "path": request.url.path,
                    "member_id": getattr(request.state, "member_id", None),
                },
            )
            raise

        if response.status_code >= 400 or request.method not in ("GET", "HEAD", "OPTIONS") or time.perf_counter()-start >= 5:
            backend("api_request", status=response.status_code)

        logger.info(
            "http request",
            extra={
                "event": "http_request",
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "cost_ms": round((time.perf_counter() - start) * 1000, 2),
                "member_id": getattr(request.state, "member_id", None),
            },
        )
        response.headers["X-TALK-Request-ID"] = request_id
        return response


@asynccontextmanager
async def _server_lifespan(app: FastAPI):
    logger.info("Initializing database")
    init_db()
    if db.AUTH_MODE == "trusted":
        with Session(engine) as session:
            ensure_local_operator(session)
    logger.info("Authentication mode: %s", db.AUTH_MODE)
    from server.local_runtime import ensure_local_runtime
    try:
        runtime_state = ensure_local_runtime(engine)
        logger.info("Local runtime: %s", runtime_state, extra={"event": "local_runtime_start"})
    except Exception as exc:
        # 仅记录类型，避免本机清单路径/凭据/命令进入公开日志。
        logger.error("Local runtime unavailable: %s", type(exc).__name__, extra={"event": "local_runtime_start_failed"})
        _backend_failure(app, "local_runtime", exc, stage="startup")
    with Session(engine) as session:
        cleanup_stats = files.purge_expired_files(session, FILE_RETENTION_DAYS)
    if FILE_RETENTION_DAYS > 0:
        logger.info(
            "Expired file cleanup finished",
            extra={
                "event": "startup_cleanup",
                "deleted": cleanup_stats["deleted"],
                "missing_on_disk": cleanup_stats["missing_on_disk"],
                "retention_days": FILE_RETENTION_DAYS,
            },
        )
    else:
        logger.info("Expired file cleanup disabled", extra={"event": "startup_cleanup_disabled"})
    from server.db import CONFIG
    from server.runtime_log_retention import RetentionService
    retention_service = None
    try:
        retention_service = RetentionService(engine, CONFIG)
        retention_service.start()
    except Exception as exc:
        logger.error("Log retention unavailable: %s", type(exc).__name__)
        _backend_failure(app, "log_retention", exc, stage="startup")
    logger.info("TALK server ready", extra={"event": "startup_ready", "host": HOST, "port": PORT})
    try:
        yield
    finally:
        if retention_service is not None:
            await asyncio.to_thread(retention_service.stop)


@asynccontextmanager
async def lifespan(app: FastAPI):
    from server.backend_diagnostics import BackendRecorder
    from server.db import CONFIG
    recorder = BackendRecorder(CONFIG, engine)
    app.state.backend_recorder = recorder
    recorder.lifecycle("backend_starting", stage="startup")

    async def heartbeat():
        while True:
            await asyncio.sleep(30)
            await asyncio.to_thread(recorder.lifecycle, "backend_heartbeat", stage="serve")

    heartbeat_task = None
    try:
        async with _server_lifespan(app):
            recorder.lifecycle("backend_ready", stage="startup")
            heartbeat_task = asyncio.create_task(heartbeat())
            try:
                yield
            finally:
                recorder.lifecycle("backend_stopping", stage="shutdown")
        recorder.lifecycle("backend_stopped", stage="shutdown")
    except BaseException as exc:
        recorder.lifecycle("backend_failed", stage="shutdown" if heartbeat_task else "startup", exc=exc)
        raise
    finally:
        if heartbeat_task is not None:
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except asyncio.CancelledError:
                pass
        recorder.close()
        app.state.backend_recorder = None


app = FastAPI(title="TALK", version="0.1.0", lifespan=lifespan)
# Placed inside RequestLoggingMiddleware so blocked 403 responses still get logged with request IDs.
app.add_middleware(TrustedOriginMiddleware)
app.add_middleware(RequestLoggingMiddleware)


@app.middleware("http")
async def revalidate_html(request: Request, call_next):
    response = await call_next(request)
    if request.method == "GET" and response.headers.get("content-type", "").lower().startswith("text/html"):
        response.headers["Cache-Control"] = "no-cache"
    return response

app.include_router(local_shutdown.router)
app.include_router(boot_status.router)
app.include_router(members.router)
app.include_router(members.setup_router)
app.include_router(groups.router)
app.include_router(hall_types.router)
app.include_router(projects.router)
app.include_router(workspace_diagnostics.router)
app.include_router(local_workspaces.router)
app.include_router(role_requests.router)
app.include_router(role_services.router)
app.include_router(role_deletions.router)
app.include_router(runners.router)
app.include_router(discussions.router)
app.include_router(instances.router)
app.include_router(tasks.router)
app.include_router(messages.router)
app.include_router(files.router)
app.include_router(runtime_diagnostics.router)
app.include_router(mcp.router)


@app.get("/healthz")
def healthz():
    db_status = "ok"
    storage_status = "ok"
    http_status = 200

    try:
        db_status = _check_db_health()
    except Exception as exc:
        logger.exception("healthz db check failed", extra={"event": "healthz_db_error"})
        _backend_failure(app, "database", exc)
        db_status = "error"
        http_status = 503

    try:
        storage_status = _check_storage_health()
    except Exception as exc:
        logger.exception("healthz storage check failed", extra={"event": "healthz_storage_error"})
        _backend_failure(app, "storage", exc)
        storage_status = "error"
        http_status = 503

    return JSONResponse(
        {
            "status": "ok" if http_status == 200 else "error",
            "db": db_status,
            "storage": storage_status,
            "uptime_sec": int(time.monotonic() - START_TIME),
            "online_members": hub.online_members_count(),
        },
        status_code=http_status,
    )


@app.get("/api/config")
def get_public_config():
    return {
        "revoke_window_sec": REVOKE_WINDOW_SEC,
        "max_upload_bytes": UPLOAD_MAX_MB * 1024 * 1024,
        "ws_ping_interval": WS_PING_INTERVAL,
        "ws_ping_timeout": WS_PING_TIMEOUT,
        "file_retention_days": FILE_RETENTION_DAYS,
    }


@app.get("/api/auth/mode")
def auth_mode(session: Session = Depends(db.get_session)):
    return {"mode": db.AUTH_MODE, "operator_member_id": OPERATOR_ID,
            "requires_setup": members.needs_human_setup(session)}


def _resolve_sse_member(token: str | None, host: str | None):
    with Session(engine) as session:
        return resolve_transport_member(token, host, session)


def _sse_backfill_page(member_id: str, since_id: int, include_all_groups: bool):
    with Session(engine) as session:
        return list(itertools.islice(
            _sse_backfill_events(member_id, since_id, session, include_all_groups=include_all_groups),
            SSE_BACKFILL_BATCH_SIZE,
        ))


@app.get("/api/events")
async def sse_events(
    request: Request,
    token: str | None = Query(None),
    last_event_id: int | None = Query(None, ge=0),
    last_event_id_header: str | None = Header(None, alias="Last-Event-ID"),
):
    """Server-Sent Events stream authenticated by source and optional token."""
    member = await run_in_threadpool(_resolve_sse_member, token, request.client.host if request.client else None)

    if member is None:
        raise HTTPException(status_code=401, detail="Invalid API key")

    # 观察者身份在连接建立时按当前配置与成员状态判定；禁用 / 配置失效不扩权。
    include_all_groups = is_conversation_observer(member)
    since_id, backfill_requested = _resolve_sse_last_event_id(last_event_id, last_event_id_header)

    async def event_generator():
        queue = await hub.subscribe_events(member.id)
        replayed_event_ids: set[int] = set()
        try:
            try:
                yield queue.get_nowait()
            except asyncio.QueueEmpty:
                pass

            if backfill_requested:
                cursor = since_id
                while True:
                    page = await run_in_threadpool(_sse_backfill_page, member.id, cursor, include_all_groups)
                    if not page:
                        break
                    for event_id, event_text in page:
                        replayed_event_ids.add(event_id)
                        cursor = max(cursor, event_id)
                        yield event_text
                    if len(page) < SSE_BACKFILL_BATCH_SIZE:
                        break

            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=WS_PING_INTERVAL)
                    queued_event_id = _sse_event_id(event)
                    if queued_event_id is not None and queued_event_id in replayed_event_ids:
                        continue
                    yield event
                except asyncio.TimeoutError:
                    yield hub.format_sse_event("ping", {})
        finally:
            await hub.unsubscribe_events(member.id, queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.websocket("/ws")
async def websocket_endpoint(
    ws: WebSocket,
    token: str | None = Query(None),
):
    """WebSocket connection authenticated by source and optional token."""
    if requires_trusted_origin_check(ws) and not is_trusted_origin_allowed(ws):
        await ws.close(code=WS_CLOSE_FORBIDDEN_ORIGIN, reason=FORBIDDEN_ORIGIN_DETAIL)
        return
    with Session(engine) as session:
        member = resolve_transport_member(token, ws.client.host if ws.client else None, session)

    if member is None:
        await ws.close(code=WS_CLOSE_INVALID_API_KEY, reason="Invalid API key")
        return

    await hub.connect(member.id, ws)
    heartbeat_state = {"last_seen": time.monotonic()}
    heartbeat_task = asyncio.create_task(_heartbeat_loop(ws, heartbeat_state))

    try:
        while True:
            data = await ws.receive_text()
            heartbeat_state["last_seen"] = time.monotonic()
            await _handle_ws_event(ws, member, data)
    except WebSocketDisconnect:
        pass
    finally:
        heartbeat_task.cancel()
        try:
            await heartbeat_task
        except asyncio.CancelledError:
            pass
        await hub.disconnect_and_broadcast(member.id, ws)


app.mount("/", StaticFiles(directory="web", html=True), name="web")
