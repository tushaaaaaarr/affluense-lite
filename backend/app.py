import asyncio
import csv
import io
import ipaddress
import json
import logging
import os
import re
import socket
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from typing import Literal
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from engine import chat, pipeline, watcher
from engine.shared import auth, benchmark, config, costlog, library, report, reviews
from engine.steps import ranker

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
SESSION_COOKIE = "affluense_session"
CSRF_HEADER = ("x-requested-with", "affluense")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
MAX_SOURCE_FILE_BYTES = 25 * 1024 * 1024
ANALYSIS_FAILED = "Analysis failed. Check the source links and model API configuration, then try again."
CHAT_FAILED = "The assistant could not answer. Check the model API configuration and try again."
RUN_ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{0,119}")
LOG_SPECS = {
    "costs": ("CSV_PATH", costlog.FIELDS, "cost_log.csv"),
    "runs": ("RUNS_PATH", costlog.RUN_FIELDS, "runs.csv"),
}


def _validate_public_url(value):
    parsed = urlparse(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username:
        raise ValueError("Use a public http:// or https:// link")
    host = parsed.hostname.rstrip(".").lower()
    if host == "localhost" or host.endswith((".localhost", ".local")):
        raise ValueError("Local network links are not allowed")
    try:
        addresses = {item[4][0].split("%")[0] for item in socket.getaddrinfo(host, parsed.port or 443)}
        if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
            raise ValueError("Links must resolve to a public address")
    except (socket.gaierror, ValueError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith("Links must"):
            raise
        raise ValueError("The link host could not be resolved") from exc
    return value.strip()


class AnalyzeRequest(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    urls: list[str] = Field(min_length=1, max_length=8)
    follow_web: bool = False
    stream: bool = False

    @field_validator("urls")
    @classmethod
    def validate_urls(cls, urls):
        return [_validate_public_url(url) for url in urls]


class ReviewRequest(BaseModel):
    run_id: str = Field(min_length=1, max_length=64)
    event: str = Field(min_length=1, max_length=160)
    person: str = Field(min_length=1, max_length=200)
    decision: Literal["accepted", "rejected", "needs_review"]
    note: str = Field(default="", max_length=1000)


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class ChatRequest(BaseModel):
    run_id: str | None = Field(default=None, max_length=120)
    question: str = Field(min_length=2, max_length=1000)
    history: list[ChatTurn] = Field(default_factory=list, max_length=20)
    stream: bool = False


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=200)


class UserCreate(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    name: str = Field(default="", max_length=120)
    role: Literal["rm", "manager", "admin"] = "rm"
    password: str = Field(min_length=1, max_length=200)


class UserUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    role: Literal["rm", "manager", "admin"] | None = None
    active: bool | None = None
    password: str | None = Field(default=None, max_length=200)


async def _analyze_new_filings(items):
    for item in items:
        async with _analysis_lock:
            await run_in_threadpool(watcher.analyze_item, item)


async def _watch_loop():
    while True:
        try:
            out = await run_in_threadpool(watcher.poll)
            if config.WATCH_AUTO_ANALYZE:
                await _analyze_new_filings(out["new"])
        except Exception:
            logger.exception("Filing watch failed")
        await asyncio.sleep(config.WATCH_INTERVAL_MINUTES * 60)


@asynccontextmanager
async def lifespan(_app):
    try:
        if auth.ensure_admin(os.getenv("ADMIN_EMAIL", ""), os.getenv("ADMIN_PASSWORD", "")):
            logger.info("Created the first admin user from ADMIN_EMAIL")
    except auth.AuthError as exc:
        logger.error("Could not create the first admin from ADMIN_EMAIL/ADMIN_PASSWORD: %s", exc)
    task = asyncio.create_task(_watch_loop()) if config.WATCH_ENABLED else None
    yield
    if task:
        task.cancel()


app = FastAPI(title="Affluense-lite API", version="1.0.0", lifespan=lifespan)
origins = [origin.strip() for origin in __import__("os").getenv(
    "FRONTEND_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
).split(",") if origin.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-Requested-With"],
)

_analysis_lock = asyncio.Lock()
_background_tasks = set()


@app.get("/api/health")
async def health():
    return {"status": "ok"}


def _check_csrf(request):
    # a custom header can't be sent cross-site without a CORS preflight, which only our origins pass
    if request.method not in SAFE_METHODS and request.headers.get(CSRF_HEADER[0]) != CSRF_HEADER[1]:
        raise HTTPException(status_code=403, detail="Request blocked: missing X-Requested-With header.")


def current_user(request: Request):
    _check_csrf(request)
    user = auth.user_for_token(request.cookies.get(SESSION_COOKIE))
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in to continue.")
    return user


def require_role(role):
    def dependency(user=Depends(current_user)):
        if auth.RANK[user["role"]] < auth.RANK[role]:
            raise HTTPException(status_code=403, detail=f"This needs the {role} role.")
        return user
    return dependency


require_manager = require_role("manager")
require_admin = require_role("admin")


def _charge(user, kind):
    try:
        auth.charge(user, kind)
    except auth.AuthError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc


@app.post("/api/auth/login")
async def login(body: LoginRequest, request: Request, response: Response):
    _check_csrf(request)
    try:
        user = await run_in_threadpool(auth.authenticate, body.email, body.password)
    except auth.AuthError as exc:
        auth.audit(body.email.strip().lower()[:254], "login_failed")
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    response.set_cookie(SESSION_COOKIE, auth.create_session(user["id"]), httponly=True,
                        secure=config.AUTH_COOKIE_SECURE, samesite=config.AUTH_COOKIE_SAMESITE,
                        max_age=config.AUTH_SESSION_HOURS * 3600, path="/")
    auth.audit(user, "login")
    return {"user": user, "usage": auth.usage_today(user)}


@app.post("/api/auth/logout")
async def logout(request: Request, response: Response, user=Depends(current_user)):
    auth.delete_session(request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(SESSION_COOKIE, path="/", secure=config.AUTH_COOKIE_SECURE,
                           samesite=config.AUTH_COOKIE_SAMESITE)
    auth.audit(user, "logout")
    return {"ok": True}


@app.get("/api/auth/me")
async def me(user=Depends(current_user)):
    return {"user": user, "usage": auth.usage_today(user)}


@app.get("/api/users")
async def read_users(_admin=Depends(require_admin)):
    return {"users": auth.list_users()}


@app.post("/api/users")
async def add_user(body: UserCreate, admin=Depends(require_admin)):
    try:
        user = await run_in_threadpool(auth.create_user, body.email, body.password, body.role, body.name)
    except auth.AuthError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    auth.audit(admin, "user_create", f"{user['email']} as {user['role']}")
    return user


@app.post("/api/users/{user_id}")
async def change_user(user_id: int, body: UserUpdate, admin=Depends(require_admin)):
    if user_id == admin["id"] and (body.active is False or (body.role and body.role != "admin")):
        raise HTTPException(status_code=422, detail="You can't remove your own admin access.")
    try:
        user = await run_in_threadpool(auth.update_user, user_id, body.role, body.active, body.password, body.name)
    except auth.AuthError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    changes = [k for k, v in body.model_dump().items() if v is not None]
    auth.audit(admin, "user_update", f"{user['email']}: {', '.join(changes)}")
    return user


@app.get("/api/audit")
async def read_audit(limit: int = Query(default=200, ge=1, le=1000), _manager=Depends(require_manager)):
    rows = auth.recent_audit(limit)
    return {"columns": ["time", "user", "action", "detail"], "rows": rows, "total": len(rows)}


@app.get("/api/logs/csv/{kind}", dependencies=[Depends(require_manager)])
async def download_log_csv(kind: Literal["costs", "runs"]):
    path_name, fields, filename = LOG_SPECS[kind]
    path = getattr(costlog, path_name)
    if path.exists():
        return FileResponse(path, media_type="text/csv", filename=filename)
    buffer = io.StringIO(newline="")
    csv.writer(buffer).writerow(fields)
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/logs/{kind}", dependencies=[Depends(require_manager)])
async def read_log(kind: Literal["costs", "runs"]):
    path_name, fields, _ = LOG_SPECS[kind]
    path = getattr(costlog, path_name)
    rows = []
    if path.exists():
        with path.open(newline="", encoding="utf-8") as file:
            rows = list(csv.DictReader(file))
    return {"columns": fields, "rows": list(reversed(rows[-100:])), "total": len(rows)}


@app.post("/api/reviews")
async def save_review(request: ReviewRequest, user=Depends(current_user)):
    saved = reviews.save(
        request.run_id,
        request.event.strip(),
        request.person.strip(),
        request.decision,
        request.note.strip(),
        user["email"],
    )
    auth.audit(user, "review", f"{request.decision}: {request.person.strip()} ({request.event.strip()})")
    return saved


@app.get("/api/reviews", dependencies=[Depends(require_manager)])
async def read_reviews(limit: int = Query(default=100, ge=1, le=500)):
    rows = reviews.list_recent(limit)
    return {
        "columns": ["run_id", "event", "person", "decision", "note", "reviewer", "updated_at"],
        "rows": rows,
        "total": len(rows),
    }


def _finish(result):
    """Score against an answer key when one exists, and save the run so it shows in history."""
    scored = benchmark.for_result(result)
    if scored:
        result["benchmark"] = scored
    if result.get("people") or result.get("institutions"):
        try:
            result["saved_id"] = report.write(result).parent.name
        except Exception:
            logger.exception("Could not save the report for %s", result.get("event"))
    return result


async def _analyze(spec, follow_web):
    async with _analysis_lock:
        try:
            result = await run_in_threadpool(pipeline.run_event, spec, follow_web=follow_web)
            return await run_in_threadpool(_finish, result)
        except Exception as exc:
            logger.exception("Event analysis failed for %s", spec["name"])
            raise HTTPException(status_code=502, detail=ANALYSIS_FAILED) from exc


def _stream_analysis(spec, follow_web, cleanup=None):
    """Runs the pipeline and streams newline-delimited JSON: progress events, then the result."""
    loop = asyncio.get_running_loop()
    queue = asyncio.Queue()

    def on_progress(stage, message, data):
        loop.call_soon_threadsafe(queue.put_nowait,
                                  {"type": "progress", "stage": stage, "message": message, "data": data})

    async def worker():
        try:
            if _analysis_lock.locked():
                await queue.put({"type": "progress", "stage": "queue",
                                 "message": "Waiting for another analysis to finish", "data": {}})
            async with _analysis_lock:
                result = await run_in_threadpool(pipeline.run_event, spec, follow_web=follow_web,
                                                 on_progress=on_progress)
                await run_in_threadpool(_finish, result)
            await queue.put({"type": "result", "result": result})
        except Exception:
            logger.exception("Event analysis failed for %s", spec["name"])
            await queue.put({"type": "error", "detail": ANALYSIS_FAILED})
        finally:
            if cleanup:
                cleanup()
            await queue.put(None)

    task = asyncio.create_task(worker())
    _background_tasks.add(task)                 # keeps the run alive if the browser disconnects
    task.add_done_callback(_background_tasks.discard)

    async def lines():
        while (item := await queue.get()) is not None:
            yield json.dumps(item, default=str, ensure_ascii=False) + "\n"

    return StreamingResponse(lines(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/events/analyze")
async def analyze_event(request: AnalyzeRequest, user=Depends(current_user)):
    spec = {"name": request.name.strip(), "sources": request.urls}
    _charge(user, "analysis")
    auth.audit(user, "analyze", spec["name"])
    if request.stream:
        return _stream_analysis(spec, request.follow_web)
    return await _analyze(spec, request.follow_web)


@app.post("/api/events/analyze-upload")
async def analyze_event_with_pdf(
    name: str = Form(...),
    urls: str = Form(...),
    source_file_url: str = Form(...),
    source_file: UploadFile = File(...),
    follow_web: bool = Form(False),
    stream: bool = Form(False),
    user=Depends(current_user),
):
    name = name.strip()
    source_urls = [_validate_public_url(url) for url in urls.splitlines() if url.strip()]
    source_file_url = _validate_public_url(source_file_url)
    if not 2 <= len(name) <= 160:
        raise HTTPException(status_code=422, detail="Event name must be between 2 and 160 characters.")
    if not 1 <= len(source_urls) <= 8:
        raise HTTPException(status_code=422, detail="Provide between 1 and 8 public source links.")
    if source_file_url not in source_urls:
        raise HTTPException(status_code=422, detail="The uploaded file's public URL must be in Source links.")

    file_bytes = await source_file.read(MAX_SOURCE_FILE_BYTES + 1)
    if len(file_bytes) > MAX_SOURCE_FILE_BYTES:
        raise HTTPException(status_code=413, detail="Source file uploads are limited to 25 MB.")
    suffix = Path(source_file.filename or "").suffix.lower()
    if suffix == ".pdf" and file_bytes.startswith(b"%PDF-"):
        pass
    elif suffix in {".html", ".htm"}:
        html_start = file_bytes[:4096].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
        if not any(marker in html_start for marker in (b"<html", b"<!doctype html", b"<head", b"<body")):
            raise HTTPException(status_code=422, detail="Upload a valid HTML page or PDF file.")
    else:
        raise HTTPException(status_code=422, detail="Upload a valid HTML page or PDF file.")

    upload_dir = config.CACHE_DIR / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    file_path = upload_dir / f"{uuid4().hex}{suffix}"
    file_path.write_bytes(file_bytes)
    await source_file.close()
    sources = [
        {"url": url, "file": str(file_path)} if url == source_file_url else url
        for url in source_urls
    ]
    spec = {"name": name, "sources": sources}
    _charge(user, "analysis")
    auth.audit(user, "analyze", f"{name} (with uploaded file)")
    if stream:
        return _stream_analysis(spec, follow_web, cleanup=lambda: file_path.unlink(missing_ok=True))
    try:
        return await _analyze(spec, follow_web)
    finally:
        file_path.unlink(missing_ok=True)


def _saved_report(run_id):
    path = config.OUT_DIR / run_id / "report.json"
    if not RUN_ID_PATTERN.fullmatch(run_id) or not path.is_file():
        raise HTTPException(status_code=404, detail="Saved analysis not found.")
    return json.loads(path.read_text(encoding="utf-8")), path


@app.get("/api/runs", dependencies=[Depends(current_user)])
def list_runs():
    runs = []
    for path in config.OUT_DIR.glob("*/report.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        runs.append({
            "id": path.parent.name,
            "event": data.get("event") or path.parent.name,
            "status": data.get("analysis_status", "complete"),
            "people": len(data.get("people") or []),
            "institutions": len(data.get("institutions") or []),
            "cost_usd": (data.get("cost") or {}).get("cost_usd"),
            "saved_at": datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat(timespec="seconds"),
            "benchmarked": benchmark.key_for(data) is not None,
        })
    runs.sort(key=lambda run: run["saved_at"], reverse=True)
    return {"runs": runs}


@app.get("/api/runs/{run_id}", dependencies=[Depends(current_user)])
def read_run(run_id: str):
    data, _ = _saved_report(run_id)
    for lead in (data.get("people") or []) + (data.get("institutions") or []):
        # reports saved before score_parts existed still get the rank explanation
        if "score_parts" not in lead and lead.get("amount") and lead.get("timing") and lead.get("confidence") is not None:
            lead["score_parts"] = ranker.rank_parts(lead)
    data.pop("benchmark", None)
    scored = benchmark.for_result(data)
    if scored:
        data["benchmark"] = scored
    data["saved_id"] = run_id
    return data


@app.post("/api/chat")
async def chat_with_assistant(request: ChatRequest, user=Depends(current_user)):
    _charge(user, "chat")
    reports = await run_in_threadpool(library.load_reports)
    focus = None
    if request.run_id:
        data, _ = _saved_report(request.run_id)
        focus = next((r for r in reports if r["saved_id"] == request.run_id), None)
        if focus is None:
            focus = {**data, "saved_id": request.run_id}
            reports.append(focus)
    args = (request.question.strip(), [turn.model_dump() for turn in request.history], focus, reports)

    if request.stream:
        def events():
            try:
                for event in chat.respond(*args):
                    yield json.dumps(event, ensure_ascii=False, default=str) + "\n"
            except costlog.BudgetError as exc:
                yield json.dumps({"type": "error", "detail": str(exc)}) + "\n"
            except Exception:
                logger.exception("Chat failed (run %s)", request.run_id)
                yield json.dumps({"type": "error", "detail": CHAT_FAILED}) + "\n"

        return StreamingResponse(events(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
    try:
        return await run_in_threadpool(chat.answer, *args)
    except costlog.BudgetError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Chat failed (run %s)", request.run_id)
        raise HTTPException(status_code=502, detail=CHAT_FAILED) from exc


@app.get("/api/leads", dependencies=[Depends(current_user)])
def list_leads():
    reports = library.load_reports()
    return {"rows": library.leads(reports), "events": len(reports)}


@app.get("/api/person")
def read_person(name: str = Query(min_length=2, max_length=200), user=Depends(current_user)):
    profile = library.person(name.strip(), library.load_reports())
    if not profile["appearances"]:
        raise HTTPException(status_code=404, detail="No saved analysis mentions this name.")
    auth.audit(user, "view_person", profile["name"])
    return profile


@app.get("/api/watch", dependencies=[Depends(current_user)])
def read_watch():
    items, last_poll = watcher.recent()
    return {"enabled": config.WATCH_ENABLED, "interval_minutes": config.WATCH_INTERVAL_MINUTES,
            "auto_analyze": config.WATCH_AUTO_ANALYZE, "alerts": bool(config.WATCH_WEBHOOK_URL),
            "feeds": config.WATCH_FEEDS, "last_poll": last_poll, "items": items}


@app.post("/api/watch/poll")
async def poll_watch(user=Depends(require_manager)):
    auth.audit(user, "watch_poll")
    out = await run_in_threadpool(watcher.poll)
    if config.WATCH_AUTO_ANALYZE and out["new"]:
        task = asyncio.create_task(_analyze_new_filings(out["new"]))
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)
    return out