"""FastAPI application for Tarnfield Commercial Insurance — AI Underwriting Intake & Triage Workbench."""

from __future__ import annotations

from contextlib import asynccontextmanager
import csv
from datetime import date, datetime, timezone
import io
import json
import math
import os
from pathlib import Path
import random
import re
import secrets
from typing import Any
import uuid

from fastapi import (
    BackgroundTasks,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import desc, func, select, text
from sqlalchemy.orm import Session, load_only

from app.config import get_settings
from app.database import get_db, get_session_factory
from app.domain.constants import (
    OPEN_FILE_CAP,
    OPEN_STATUSES,
    CanonicalBusinessClass,
    DecisionType,
    DeclineReasonCode,
    GateName,
    SubmissionStatus,
    UserRole,
)
from app.domain.rules import DomainRuleError, open_discrepancies, working_days_elapsed
from starlette.exceptions import HTTPException as StarletteHTTPException
from app.models import (
    AppetiteEvaluation,
    AppetiteGuide,
    AppSetting,
    AppUser,
    AuditEvent,
    AuditRecord,
    BatchRun,
    BatchRunItem,
    BrokerCommunication,
    CompletenessCheck,
    EvaluationResult,
    EvaluationRun,
    ExtractionResult,
    GateApproval,
    InboxAttachment,
    InboxMessage,
    Notification,
    OutboxEntry,
    PolicySystemRecord,
    StageHistory,
    Submission,
    SubmissionFile,
)
from app.seed import SEED_USERS, seed_initial_data
from app.services.auth import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    create_app_session_token,
    generate_csrf_token,
    get_current_user,
    neon_auth_sign_in,
    require_csrf,
    require_roles,
    verify_neon_auth_jwt,
)
from app.services.preprocessing import (
    compute_sha256,
    guess_doc_category,
    sanitize_filename,
    validate_upload_bytes,
)
from app.services.agents import classify_inbox_email
from app.services.email_service import MailConfigError, fetch_shared_inbox
from app.services.workflow import (
    ConflictError,
    gate_g0_approve_batch,
    gate_g0_assign_single,
    gate_g1_accept_extraction,
    gate_g2_accept_appetite,
    gate_g3_send_broker_request,
    gate_g4_decide,
    gate_g5_write_policy_stub,
    get_current_appetite,
    get_current_completeness,
    get_current_extraction,
    handoff_to_underwriter,
    has_gate_approval,
    next_submission_reference,
    reassign_submission,
    record_broker_response,
    resolve_submission_discrepancy,
    run_batch_from_inbox,
    run_sla_check,
    run_submission_pipeline,
    save_manual_extraction_fallback,
    seed_eval_inbox,
)

from app.presentation import (
    TIMEZONE_OPTIONS,
    batch_status_label,
    fmt_datetime,
    register_template_helpers,
    render_safe_markdown,
    utc_iso,
)
from urllib.parse import quote_plus

APP_DIR = Path(__file__).resolve().parent
BASE_DIR = APP_DIR.parent
templates = Jinja2Templates(directory=str(APP_DIR / "templates"))
templates.env.autoescape = True
register_template_helpers(templates.env)

_last_mail_check_at: datetime | None = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Idempotent lightweight startup seed (only if app_users or appetite_guides missing).
    try:
        with get_session_factory()() as db:
            seed_initial_data(db)
    except Exception:
        # Avoid crashing import/health probe during cold start; /health reports db status.
        pass
    yield


app = FastAPI(title="Tarnfield Commercial Insurance", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")

_ALLOWED_TIMEZONES = {tz for tz, _label in TIMEZONE_OPTIONS}
_cached_workspace_tz: tuple[str, float] = ("Asia/Kolkata", 0.0)


def get_workspace_timezone(db: Session | None = None) -> str:
    """Read configured workspace timezone from app_settings (cached 30s, defaults to Asia/Kolkata)."""
    global _cached_workspace_tz
    import time

    now = time.monotonic()
    cached_val, cached_at = _cached_workspace_tz
    if now - cached_at < 30.0 and cached_val:
        return cached_val
    try:
        if db is not None:
            row = db.get(AppSetting, "workspace_timezone")
            tz = row.value.strip() if row and row.value else "Asia/Kolkata"
        else:
            with get_session_factory()() as s:
                row = s.get(AppSetting, "workspace_timezone")
                tz = row.value.strip() if row and row.value else "Asia/Kolkata"
    except Exception:
        tz = cached_val or "Asia/Kolkata"
    _cached_workspace_tz = (tz, now)
    return tz


def _invalidate_workspace_tz_cache(new_tz: str) -> None:
    global _cached_workspace_tz
    import time

    _cached_workspace_tz = (new_tz, time.monotonic())


@app.exception_handler(StarletteHTTPException)
async def _http_exception_handler(request: Request, exc: StarletteHTTPException):
    accept = (request.headers.get("accept") or "").lower()
    is_api = request.url.path.startswith("/api/") or request.url.path.startswith("/auth/")
    wants_json = "application/json" in accept and "text/html" not in accept
    if exc.status_code == 401 and not is_api and not wants_json and request.method in {"GET", "HEAD"}:
        msg = quote_plus("Your session has expired. Please sign in again.")
        resp = RedirectResponse(url=f"/login?err={msg}", status_code=302)
        resp.delete_cookie(SESSION_COOKIE_NAME, path="/")
        resp.delete_cookie(CSRF_COOKIE_NAME, path="/")
        return resp
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


def _try_get_user(request: Request, db: Session) -> AppUser | None:
    try:
        return get_current_user(request, db)
    except HTTPException:
        return None


def _asset_version() -> int:
    try:
        css_t = int((APP_DIR / "static" / "styles.css").stat().st_mtime)
        js_t = int((APP_DIR / "static" / "app.js").stat().st_mtime)
        return max(css_t, js_t)
    except OSError:
        return 1


def _default_landing(role: str) -> str:
    if role == UserRole.COMPLIANCE.value:
        return "/audit"
    if role in {UserRole.ASSISTANT.value, UserRole.UNDERWRITER.value, UserRole.SENIOR_UNDERWRITER.value}:
        return "/my-queue"
    return "/dashboard"


def _get_my_queue_open_count(user: AppUser | None) -> int:
    if user is None or user.role == UserRole.COMPLIANCE.value:
        return 0
    try:
        open_vals = [s.value for s in OPEN_STATUSES]
        with get_session_factory()() as s:
            cnt = s.execute(
                select(func.count(Submission.id)).where(
                    Submission.assigned_to_user_id == user.id,
                    Submission.status.in_(open_vals),
                )
            ).scalar_one()
            return int(cnt or 0)
    except Exception:
        return 0


_ROLE_SWITCH_OPTIONS: list[dict[str, str]] = [
    {"role": UserRole.ADMIN.value, "label": "Operations Admin", "email": "dana.whitfield@tarnfield.com"},
    {"role": UserRole.ASSISTANT.value, "label": "Underwriting Assistant", "email": "maya.patel@tarnfield.com"},
    {"role": UserRole.UNDERWRITER.value, "label": "Underwriter", "email": "jordan.brooks@tarnfield.com"},
    {"role": UserRole.SENIOR_UNDERWRITER.value, "label": "Senior Underwriter", "email": "alex.morales@tarnfield.com"},
    {"role": UserRole.CUO.value, "label": "CUO", "email": "elena.vance@tarnfield.com"},
    {"role": UserRole.COMPLIANCE.value, "label": "Compliance (Read-only)", "email": "sam.chen@tarnfield.com"},
]
_ROLE_SWITCH_MAP: dict[str, str] = {o["role"]: o["email"] for o in _ROLE_SWITCH_OPTIONS}


def _base_ctx(request: Request, user: AppUser | None, **extra: Any) -> dict[str, Any]:
    tz = extra.pop("workspace_tz", None) or get_workspace_timezone()
    my_q_cnt = extra.pop("my_queue_open_count", None)
    if my_q_cnt is None:
        my_q_cnt = _get_my_queue_open_count(user)
    ctx: dict[str, Any] = {
        "request": request,
        "user": user,
        "workspace_tz": tz,
        "my_queue_open_count": my_q_cnt,
        "email_enabled": get_settings().email_enabled,
        "open_file_cap": OPEN_FILE_CAP,
        "asset_ver": _asset_version(),
        "can_switch_roles": bool(getattr(request.state, "can_switch_roles", False)) if user else False,
        "is_impersonating": bool(getattr(request.state, "is_impersonating", False)) if user else False,
        "real_admin_email": getattr(request.state, "real_admin_email", "") if user else "",
        "role_switch_options": _ROLE_SWITCH_OPTIONS,
        "msg": request.query_params.get("msg"),
        "err": request.query_params.get("err"),
    }
    ctx.update(extra)
    return ctx


def _verify_cron_token(request: Request) -> None:
    expected = get_settings().cron_token
    auth_header = request.headers.get("authorization", "")
    provided = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
    if not expected or not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized cron token.")


# ---------------------------------------------------------------------------
# Health & Auth
# ---------------------------------------------------------------------------

@app.get("/health")
def health(db: Session = Depends(get_db)):
    settings = get_settings()
    try:
        db.execute(text("SELECT 1"))
        return {"status": "ok", "db": "ok", "model": settings.gemini_model}
    except Exception:
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "db": "unavailable", "model": settings.gemini_model},
        )


@app.get("/waking", response_class=HTMLResponse)
def waking_page(request: Request):
    return templates.TemplateResponse(request, "waking.html", _base_ctx(request, None))


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request, db: Session = Depends(get_db)):
    existing = _try_get_user(request, db)
    if existing is not None:
        dest = "/audit" if existing.role == UserRole.COMPLIANCE.value else "/dashboard"
        return RedirectResponse(url=dest, status_code=302)
    err_msg = request.query_params.get("error") or request.query_params.get("err")
    return templates.TemplateResponse(
        request,
        "login.html",
        _base_ctx(request, None, error=err_msg, email_value=""),
    )


@app.post("/auth/login")
async def auth_login(
    request: Request,
    email: str = Form(""),
    password: str = Form(""),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    clean_email = email.strip().lower()
    if not clean_email or not password:
        return templates.TemplateResponse(
            request,
            "login.html",
            _base_ctx(request, None, error="Enter your work email and password.", email_value=clean_email),
            status_code=401,
        )
    try:
        token, user_info = await neon_auth_sign_in(clean_email, password)
    except HTTPException as exc:
        if exc.status_code == 401:
            return templates.TemplateResponse(
                request,
                "login.html",
                _base_ctx(request, None, error="Email or password is incorrect.", email_value=clean_email),
                status_code=401,
            )
        if exc.status_code in (502, 503, 504):
            return templates.TemplateResponse(
                request,
                "login.html",
                _base_ctx(request, None, error=str(exc.detail), email_value=clean_email),
                status_code=exc.status_code,
            )
        raise

    claims = verify_neon_auth_jwt(token)
    sub = str(claims.get("sub") or user_info.get("id") or "")
    normalized_email = str(claims.get("email") or clean_email).strip().lower()

    user = db.execute(select(AppUser).where(AppUser.email == normalized_email)).scalar_one_or_none()
    if user is None or not user.is_active:
        return templates.TemplateResponse(
            request,
            "login.html",
            _base_ctx(
                request,
                None,
                error="This account does not have access to Tarnfield Commercial Insurance.",
                email_value=clean_email,
            ),
            status_code=403,
        )
    if sub and not user.neon_auth_user_id:
        user.neon_auth_user_id = sub
        db.commit()

    session_token = (
        create_app_session_token(user_id=str(user.id), neon_sub=sub, email=user.email)
        if settings.app_session_secret
        else token
    )
    csrf_token = generate_csrf_token(str(user.id)) if settings.app_session_secret else secrets.token_hex(16)
    dest = _default_landing(user.role)
    resp = RedirectResponse(url=dest, status_code=302)
    resp.set_cookie(
        SESSION_COOKIE_NAME,
        session_token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    resp.set_cookie(
        CSRF_COOKIE_NAME,
        csrf_token,
        max_age=SESSION_TTL_SECONDS,
        httponly=False,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    return resp


@app.post("/auth/logout")
def auth_logout():
    resp = RedirectResponse(url="/login", status_code=302)
    resp.delete_cookie(SESSION_COOKIE_NAME, path="/")
    resp.delete_cookie(CSRF_COOKIE_NAME, path="/")
    return resp


@app.post("/auth/switch-role", dependencies=[Depends(require_csrf)])
def auth_switch_role(
    request: Request,
    target_role: str = Form(...),
    _current: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    if not settings.app_session_secret:
        raise HTTPException(status_code=503, detail="Role switching requires APP_SESSION_SECRET.")

    real_admin_id = getattr(request.state, "real_admin_id", None)
    if not real_admin_id:
        raise HTTPException(status_code=403, detail="Only an authenticated Admin session can switch roles.")
    try:
        real_admin = db.get(AppUser, uuid.UUID(str(real_admin_id)))
    except Exception:
        real_admin = None
    if real_admin is None or not real_admin.is_active or real_admin.role != UserRole.ADMIN.value:
        raise HTTPException(status_code=403, detail="Only an authenticated Admin session can switch roles.")

    clean_role = target_role.strip().upper()
    if clean_role == UserRole.ADMIN.value:
        token = create_app_session_token(
            user_id=str(real_admin.id),
            neon_sub=real_admin.neon_auth_user_id or str(real_admin.id),
            email=real_admin.email,
        )
        csrf_token = generate_csrf_token(str(real_admin.id))
        dest = "/dashboard?msg=Returned+to+Operations+Admin+view"
    else:
        target_email = _ROLE_SWITCH_MAP.get(clean_role)
        if not target_email:
            raise HTTPException(status_code=400, detail="Unsupported role.")
        target_user = db.execute(select(AppUser).where(AppUser.email == target_email)).scalar_one_or_none()
        if target_user is None or not target_user.is_active:
            raise HTTPException(status_code=404, detail="Target role account not found or inactive.")
        token = create_app_session_token(
            user_id=str(target_user.id),
            neon_sub=target_user.neon_auth_user_id or str(target_user.id),
            email=target_user.email,
            real_admin_id=str(real_admin.id),
            real_admin_email=real_admin.email,
            real_admin_sub=real_admin.neon_auth_user_id or str(real_admin.id),
        )
        csrf_token = generate_csrf_token(str(target_user.id))
        role_lbl = next((o["label"] for o in _ROLE_SWITCH_OPTIONS if o["role"] == clean_role), clean_role)
        dest = f"{_default_landing(target_user.role)}?msg={quote_plus(f'Viewing as {target_user.full_name} ({role_lbl})')}"

    resp = RedirectResponse(url=dest, status_code=303)
    resp.set_cookie(
        SESSION_COOKIE_NAME,
        token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    resp.set_cookie(
        CSRF_COOKIE_NAME,
        csrf_token,
        max_age=SESSION_TTL_SECONDS,
        httponly=False,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    return resp


@app.get("/")
def root(request: Request, db: Session = Depends(get_db)):
    existing = _try_get_user(request, db)
    if existing is None:
        return RedirectResponse(url="/login", status_code=302)
    return RedirectResponse(url=_default_landing(existing.role), status_code=302)


# ---------------------------------------------------------------------------
# Notifications API + Pages (CORRECTIONS.md Notification module)
# ---------------------------------------------------------------------------

@app.get("/api/notifications/unread-count")
def api_notifications_unread_count(
    user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    count = db.execute(
        select(func.count(Notification.id)).where(
            Notification.recipient_user_id == user.id,
            Notification.read_at.is_(None),
        )
    ).scalar_one()
    return {"unread_count": int(count)}


@app.get("/api/notifications/latest")
def api_notifications_latest(
    user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = db.execute(
        select(Notification)
        .where(Notification.recipient_user_id == user.id)
        .order_by(Notification.created_at.desc())
        .limit(10)
    ).scalars().all()
    return {
        "items": [
            {
                "id": str(n.id),
                "kind": n.kind,
                "title": n.title,
                "body": n.body,
                "link": n.link,
                "created_at": n.created_at.isoformat() if n.created_at else None,
                "read_at": n.read_at.isoformat() if n.read_at else None,
            }
            for n in rows
        ]
    }


@app.post("/api/notifications/{notif_id}/read", dependencies=[Depends(require_csrf)])
def api_notification_mark_read(
    notif_id: uuid.UUID,
    user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    notif = db.execute(
        select(Notification).where(
            Notification.id == notif_id,
            Notification.recipient_user_id == user.id,
        )
    ).scalar_one_or_none()
    if notif is None:
        raise HTTPException(status_code=404, detail="Notification not found.")
    if notif.read_at is None:
        notif.read_at = datetime.now(timezone.utc)
        db.commit()
    return {"ok": True}


@app.post("/api/notifications/read-all", dependencies=[Depends(require_csrf)])
def api_notifications_mark_all_read(
    user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    rows = db.execute(
        select(Notification).where(
            Notification.recipient_user_id == user.id,
            Notification.read_at.is_(None),
        )
    ).scalars().all()
    for n in rows:
        n.read_at = now
    db.commit()
    return {"marked_read": len(rows)}


@app.get("/notifications", response_class=HTMLResponse)
def notifications_page(
    request: Request,
    filter: str = Query("all"),
    user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    stmt = select(Notification).where(Notification.recipient_user_id == user.id)
    if filter == "unread":
        stmt = stmt.where(Notification.read_at.is_(None))
    items = db.execute(stmt.order_by(Notification.created_at.desc())).scalars().all()
    return templates.TemplateResponse(
        request,
        "notifications.html",
        _base_ctx(request, user, items=items, active_filter=filter),
    )


@app.get("/admin/outbox", response_class=HTMLResponse)
def admin_outbox_page(
    request: Request,
    user: AppUser = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
):
    entries = db.execute(select(OutboxEntry).order_by(OutboxEntry.created_at.desc()).limit(200)).scalars().all()
    users = db.execute(select(AppUser)).scalars().all()
    return templates.TemplateResponse(
        request,
        "outbox.html",
        _base_ctx(request, user, entries=entries, users_by_email={u.email: u for u in users}),
    )


# ---------------------------------------------------------------------------
# Dashboard & Submission Pages
# ---------------------------------------------------------------------------

@app.get("/my-queue", response_class=HTMLResponse)
def my_queue_page(
    request: Request,
    view: str = Query("open"),
    q: str = Query(""),
    user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role == UserRole.COMPLIANCE.value:
        return RedirectResponse(url="/audit", status_code=302)

    all_mine = db.execute(
        select(Submission)
        .where(Submission.assigned_to_user_id == user.id)
        .order_by(Submission.updated_at.desc())
        .limit(500)
    ).scalars().all()

    open_vals = {s.value for s in OPEN_STATUSES}
    review_vals = {
        SubmissionStatus.EXTRACTION_REVIEW.value,
        SubmissionStatus.APPETITE_REVIEW.value,
        SubmissionStatus.READY_FOR_DECISION.value,
    }
    closed_vals = {
        SubmissionStatus.DECIDED_QUOTED.value,
        SubmissionStatus.DECIDED_DECLINED.value,
        SubmissionStatus.DECIDED_REFERRED.value,
        SubmissionStatus.CLOSED_INCOMPLETE.value,
    }

    open_count = sum(1 for s in all_mine if s.status in open_vals)
    review_count = sum(1 for s in all_mine if s.status in review_vals)
    waiting_count = sum(1 for s in all_mine if s.status == SubmissionStatus.WAITING_ON_BROKER.value)
    closed_count = sum(1 for s in all_mine if s.status in closed_vals)

    filter_mode = view.strip().lower()
    if filter_mode == "review":
        filtered = [s for s in all_mine if s.status in review_vals]
    elif filter_mode == "waiting":
        filtered = [s for s in all_mine if s.status == SubmissionStatus.WAITING_ON_BROKER.value]
    elif filter_mode == "closed":
        filtered = [s for s in all_mine if s.status in closed_vals]
    elif filter_mode == "all":
        filtered = all_mine
    else:
        filter_mode = "open"
        filtered = [s for s in all_mine if s.status in open_vals]

    search_q = q.strip()
    search_lower = search_q.lower()
    rows = []
    for sub in filtered:
        ext = get_current_extraction(db, sub.id)
        app_eval = get_current_appetite(db, sub.id)
        insured_name = ext.insured_name if ext else None
        if search_lower:
            haystack = " ".join(
                filter(None, [sub.reference_code, insured_name, sub.broker_name, sub.broker_email, sub.email_subject])
            ).lower()
            if search_lower not in haystack:
                continue
        tiv_val = ext.total_insured_value_usd if ext else None
        tiv_display = f"${float(tiv_val):,.0f}" if tiv_val is not None else "—"
        rows.append(
            {
                "sub": sub,
                "insured_name": insured_name,
                "appetite_result": app_eval.result if app_eval else None,
                "tiv_display": tiv_display,
            }
        )

    workspace_tz = get_workspace_timezone(db)
    return templates.TemplateResponse(
        request,
        "my_queue.html",
        _base_ctx(
            request,
            user,
            workspace_tz=workspace_tz,
            my_queue_open_count=open_count,
            search_q=search_q,
            rows=rows,
            filter_mode=filter_mode,
            open_count=open_count,
            review_count=review_count,
            waiting_count=waiting_count,
            closed_count=closed_count,
        ),
    )


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard_page(
    request: Request,
    status_filter: str | None = Query(None, alias="status"),
    q: str = Query(""),
    page: int = Query(1, ge=1),
    user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.role in {
        UserRole.ASSISTANT.value,
        UserRole.UNDERWRITER.value,
        UserRole.SENIOR_UNDERWRITER.value,
    }:
        dest = f"/my-queue?q={quote_plus(q.strip())}" if q.strip() else "/my-queue"
        return RedirectResponse(url=dest, status_code=302)
    stage_counts_rows = db.execute(
        select(Submission.status, func.count(Submission.id)).group_by(Submission.status)
    ).all()
    stage_counts = {s: int(c) for s, c in stage_counts_rows}

    open_vals = [s.value for s in OPEN_STATUSES]
    open_by_uw_rows = db.execute(
        select(AppUser.full_name, AppUser.role, func.count(Submission.id))
        .outerjoin(
            Submission,
            (Submission.assigned_to_user_id == AppUser.id) & Submission.status.in_(open_vals),
        )
        .where(AppUser.role.in_(["UNDERWRITER", "SENIOR_UNDERWRITER", "CUO"]))
        .group_by(AppUser.id, AppUser.full_name, AppUser.role)
        .order_by(AppUser.role, AppUser.full_name)
    ).all()

    sub_stmt = select(Submission).order_by(Submission.created_at.desc())
    if status_filter:
        sub_stmt = sub_stmt.where(Submission.status == status_filter)
    submissions = db.execute(sub_stmt.limit(500)).scalars().all()

    users_map = {u.id: u for u in db.execute(select(AppUser)).scalars().all()}
    now = datetime.now(timezone.utc)
    all_rows = []
    waiting_rows = []
    search_q = q.strip()
    search_lower = search_q.lower()

    for sub in submissions:
        ext = get_current_extraction(db, sub.id)
        app_eval = get_current_appetite(db, sub.id)
        elapsed_wd = (
            working_days_elapsed(sub.broker_request_sent_at, now)
            if sub.broker_request_sent_at
            else None
        )
        insured_name = ext.insured_name if ext else None
        row = {
            "sub": sub,
            "insured_name": insured_name,
            "tiv": float(ext.total_insured_value_usd) if ext and ext.total_insured_value_usd is not None else None,
            "appetite": app_eval.result if app_eval else None,
            "assignee": users_map.get(sub.assigned_to_user_id),
            "elapsed_wd": elapsed_wd,
        }
        if search_lower:
            ref_match = search_lower in (sub.reference_code or "").lower()
            name_match = search_lower in (insured_name or "").lower()
            if not (ref_match or name_match):
                continue
        all_rows.append(row)

    # Waiting on brokers list is always unfiltered by stage search so follow-ups stay visible
    waiting_subs = db.execute(
        select(Submission)
        .where(Submission.status == SubmissionStatus.WAITING_ON_BROKER.value)
        .order_by(Submission.broker_request_sent_at.asc())
    ).scalars().all()
    for sub in waiting_subs:
        ext = get_current_extraction(db, sub.id)
        elapsed_wd = (
            working_days_elapsed(sub.broker_request_sent_at, now)
            if sub.broker_request_sent_at
            else 0
        )
        waiting_rows.append(
            {
                "sub": sub,
                "insured_name": ext.insured_name if ext else None,
                "elapsed_wd": elapsed_wd,
            }
        )

    page_size = 10
    queue_total = len(all_rows)
    total_pages = max(1, math.ceil(queue_total / page_size)) if queue_total else 1
    current_page = min(max(page, 1), total_pages)
    start_idx = (current_page - 1) * page_size
    end_idx = start_idx + page_size
    queue_rows = all_rows[start_idx:end_idx]

    return templates.TemplateResponse(
        request,
        "dashboard.html",
        _base_ctx(
            request,
            user,
            stage_counts=stage_counts,
            open_by_uw=open_by_uw_rows,
            queue_rows=queue_rows,
            queue_total=queue_total,
            queue_start=(start_idx + 1) if queue_total else 0,
            queue_end=min(end_idx, queue_total),
            page=current_page,
            total_pages=total_pages,
            search_q=search_q,
            waiting_rows=waiting_rows,
            status_filter=status_filter or "",
            all_statuses=[s.value for s in SubmissionStatus],
        ),
    )


@app.get("/submissions/new", response_class=HTMLResponse)
def submission_new_page(
    request: Request,
    user: AppUser = Depends(
        require_roles(
            UserRole.ASSISTANT,
            UserRole.UNDERWRITER,
            UserRole.SENIOR_UNDERWRITER,
            UserRole.CUO,
            UserRole.ADMIN,
        )
    ),
):
    return templates.TemplateResponse(request, "submission_new.html", _base_ctx(request, user))


@app.post("/api/submissions/manual")
async def api_manual_submission(
    files: list[UploadFile] = File(...),
    broker_name: str = Form(""),
    broker_email: str = Form(""),
    cover_note: str = Form(""),
    user: AppUser = Depends(
        require_roles(
            UserRole.ASSISTANT,
            UserRole.UNDERWRITER,
            UserRole.SENIOR_UNDERWRITER,
            UserRole.CUO,
            UserRole.ADMIN,
        )
    ),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    if broker_email.strip() and not re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", broker_email.strip()):
        raise HTTPException(status_code=400, detail="Enter a valid broker email address.")
    if not files or len(files) > settings.max_files_per_submission:
        raise HTTPException(
            status_code=400, detail=f"Upload 1 to {settings.max_files_per_submission} files."
        )

    total_bytes = 0
    validated: list[tuple[str, str, str, bytes]] = []
    for up in files:
        safe_name = sanitize_filename(up.filename or "upload")
        data = await up.read()
        total_bytes += len(data)
        if total_bytes > settings.max_submission_bytes:
            raise HTTPException(status_code=400, detail="Submission exceeds 25 MB limit.")
        try:
            mime = validate_upload_bytes(safe_name, data, settings.max_file_bytes)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        validated.append((safe_name, mime, compute_sha256(data), data))

    sub = Submission(
        reference_code=next_submission_reference(db),
        source="MANUAL",
        broker_name=broker_name.strip() or None,
        broker_email=broker_email.strip() or None,
        email_body_text=cover_note.strip() or None,
        status=SubmissionStatus.INGESTED.value,
        created_by_user_id=user.id,
    )
    db.add(sub)
    db.flush()
    db.add(
        StageHistory(
            submission_id=sub.id,
            from_status=None,
            to_status=SubmissionStatus.INGESTED.value,
            changed_by_user_id=user.id,
        )
    )
    for safe_name, mime, sha, data in validated:
        db.add(
            SubmissionFile(
                submission_id=sub.id,
                filename=safe_name,
                mime_type=mime,
                file_size_bytes=len(data),
                sha256_hash=sha,
                doc_category=guess_doc_category(safe_name),
                file_bytes=data,
            )
        )
    db.flush()
    run_submission_pipeline(db, sub, actor_id=user.id)
    db.commit()
    return RedirectResponse(url=f"/submissions/{sub.id}?msg=Submission+created.", status_code=303)


@app.get("/submissions/{sub_id}", response_class=HTMLResponse)
def submission_detail_page(
    sub_id: uuid.UUID,
    request: Request,
    user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    sub = db.get(Submission, sub_id)
    if sub is None:
        raise HTTPException(status_code=404, detail="Submission not found.")
    files = db.execute(
        select(SubmissionFile)
        .options(
            load_only(
                SubmissionFile.id,
                SubmissionFile.filename,
                SubmissionFile.mime_type,
                SubmissionFile.file_size_bytes,
                SubmissionFile.sha256_hash,
                SubmissionFile.doc_category,
                SubmissionFile.is_scanned_pdf,
                SubmissionFile.uploaded_at,
            )
        )
        .where(SubmissionFile.submission_id == sub.id)
    ).scalars().all()
    ext = get_current_extraction(db, sub.id)
    app_eval = get_current_appetite(db, sub.id)
    comp = get_current_completeness(db, sub.id)
    comms = db.execute(
        select(BrokerCommunication)
        .where(BrokerCommunication.submission_id == sub.id)
        .order_by(BrokerCommunication.created_at.desc())
    ).scalars().all()
    approvals = db.execute(
        select(GateApproval)
        .where(GateApproval.submission_id == sub.id)
        .order_by(GateApproval.approved_at.asc())
    ).scalars().all()
    audits = db.execute(
        select(AuditRecord)
        .where(AuditRecord.submission_id == sub.id)
        .order_by(AuditRecord.decided_at.desc())
    ).scalars().all()
    events = db.execute(
        select(AuditEvent)
        .where(AuditEvent.submission_id == sub.id)
        .order_by(AuditEvent.created_at.desc())
    ).scalars().all()
    stub = db.execute(
        select(PolicySystemRecord).where(PolicySystemRecord.submission_id == sub.id)
    ).scalars().first()
    uw_users = db.execute(
        select(AppUser)
        .where(AppUser.is_active.is_(True), AppUser.role.in_(["UNDERWRITER", "SENIOR_UNDERWRITER", "CUO"]))
        .order_by(AppUser.role, AppUser.full_name)
    ).scalars().all()
    users_map = {u.id: u for u in db.execute(select(AppUser)).scalars().all()}

    return templates.TemplateResponse(
        request,
        "submission_detail.html",
        _base_ctx(
            request,
            user,
            sub=sub,
            files=files,
            ext=ext,
            app_eval=app_eval,
            comp=comp,
            comms=comms,
            approvals=approvals,
            approved_gates={g.gate_name for g in approvals},
            audits=audits,
            events=events,
            stub=stub,
            uw_users=uw_users,
            users_map=users_map,
            users_map_email={u.email: u.full_name for u in users_map.values()},
            open_discs=open_discrepancies(ext.discrepancies_json if ext else []),
            business_classes=[c.value for c in CanonicalBusinessClass],
            decline_codes=[c.value for c in DeclineReasonCode],
            smtp_ready=bool(get_settings().email_enabled and get_settings().smtp_configured),
            shared_inbox_email=get_shared_inbox_email(db),
            my_email_conn=get_user_email_connection(db, user.id),
            msg=request.query_params.get("msg"),
            err=request.query_params.get("err"),
        ),
    )


@app.get("/api/submissions/{sub_id}/files/{file_id}")
def api_download_file(
    sub_id: uuid.UUID,
    file_id: uuid.UUID,
    _user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    f = db.execute(
        select(SubmissionFile).where(
            SubmissionFile.id == file_id,
            SubmissionFile.submission_id == sub_id,
        )
    ).scalar_one_or_none()
    if f is None:
        raise HTTPException(status_code=404, detail="File not found.")
    disp = "inline" if f.mime_type == "application/pdf" else "attachment"
    return StreamingResponse(
        io.BytesIO(f.file_bytes),
        media_type=f.mime_type,
        headers={"Content-Disposition": f'{disp}; filename="{f.filename}"'},
    )


# ---------------------------------------------------------------------------
# Gate & Workflow API Endpoints (all enforce RBAC + optimistic locking)
# ---------------------------------------------------------------------------

def _handle_rule_err(exc: Exception) -> HTTPException:
    if isinstance(exc, ConflictError):
        return HTTPException(status_code=409, detail=str(exc))
    if isinstance(exc, DomainRuleError):
        return HTTPException(status_code=422, detail=str(exc))
    return HTTPException(status_code=400, detail=str(exc))


@app.post("/api/submissions/{sub_id}/retry-extraction", dependencies=[Depends(require_csrf)])
def api_retry_extraction(
    sub_id: uuid.UUID,
    expected_version: int = Form(...),
    user: AppUser = Depends(
        require_roles(
            UserRole.ASSISTANT,
            UserRole.UNDERWRITER,
            UserRole.SENIOR_UNDERWRITER,
            UserRole.CUO,
            UserRole.ADMIN,
        )
    ),
    db: Session = Depends(get_db),
):
    sub = db.get(Submission, sub_id)
    if sub is None:
        raise HTTPException(status_code=404, detail="Submission not found.")
    if sub.status != SubmissionStatus.EXTRACTION_FAILED.value:
        raise HTTPException(status_code=409, detail="Retry is only allowed from EXTRACTION_FAILED.")
    sub.status = SubmissionStatus.INGESTED.value
    sub.version = expected_version + 1
    run_submission_pipeline(db, sub, actor_id=user.id)
    db.commit()
    return RedirectResponse(url=f"/submissions/{sub_id}?msg=Document+reading+retried", status_code=303)


@app.post("/api/submissions/{sub_id}/manual-extraction", dependencies=[Depends(require_csrf)])
def api_manual_extraction(
    sub_id: uuid.UUID,
    expected_version: int = Form(...),
    insured_name: str = Form(""),
    business_description: str = Form(""),
    canonical_business_class: str = Form(""),
    total_insured_value_usd: str = Form(""),
    effective_date: str = Form(""),
    earliest_year_built: str = Form(""),
    user: AppUser = Depends(
        require_roles(
            UserRole.ASSISTANT,
            UserRole.UNDERWRITER,
            UserRole.SENIOR_UNDERWRITER,
            UserRole.CUO,
            UserRole.ADMIN,
        )
    ),
    db: Session = Depends(get_db),
):
    sub = db.get(Submission, sub_id)
    if sub is None:
        raise HTTPException(status_code=404, detail="Submission not found.")
    try:
        payload = {
            "insured_name": insured_name.strip() or None,
            "business_description": business_description.strip() or None,
            "canonical_business_class": canonical_business_class.strip() or None,
            "total_insured_value_usd": float(total_insured_value_usd) if total_insured_value_usd.strip() else None,
            "effective_date": effective_date.strip() or None,
            "earliest_year_built": int(earliest_year_built) if earliest_year_built.strip() else None,
            "locations": [],
            "claims_json": [],
            "missing_fields": [],
            "discrepancies": [],
        }
        save_manual_extraction_fallback(db, sub, expected_version, user, payload)
    except (ConflictError, DomainRuleError, ValueError) as exc:
        raise _handle_rule_err(exc) from exc
    return RedirectResponse(url=f"/submissions/{sub_id}?msg=Manual+details+saved", status_code=303)


@app.post("/api/submissions/{sub_id}/gates/assign", dependencies=[Depends(require_csrf)])
def api_gate_g0_assign(
    sub_id: uuid.UUID,
    expected_version: int = Form(...),
    override_assignee_id: str = Form(""),
    user: AppUser = Depends(
        require_roles(UserRole.ASSISTANT, UserRole.SENIOR_UNDERWRITER, UserRole.CUO, UserRole.ADMIN)
    ),
    db: Session = Depends(get_db),
):
    sub = db.get(Submission, sub_id)
    if sub is None:
        raise HTTPException(status_code=404, detail="Submission not found.")
    try:
        override_uuid = uuid.UUID(override_assignee_id) if override_assignee_id.strip() else None
        gate_g0_assign_single(db, sub, expected_version, user, override_assignee_id=override_uuid)
    except (ConflictError, DomainRuleError, ValueError) as exc:
        raise _handle_rule_err(exc) from exc
    return RedirectResponse(url=f"/submissions/{sub_id}?msg=Assignment+confirmed", status_code=303)


@app.post("/api/submissions/{sub_id}/reassign", dependencies=[Depends(require_csrf)])
def api_reassign(
    sub_id: uuid.UUID,
    expected_version: int = Form(...),
    target_user_id: str = Form("NEXT_AVAILABLE"),
    user: AppUser = Depends(
        require_roles(
            UserRole.ASSISTANT,
            UserRole.UNDERWRITER,
            UserRole.SENIOR_UNDERWRITER,
            UserRole.CUO,
            UserRole.ADMIN,
        )
    ),
    db: Session = Depends(get_db),
):
    sub = db.get(Submission, sub_id)
    if sub is None:
        raise HTTPException(status_code=404, detail="Submission not found.")
    try:
        target = None if target_user_id == "NEXT_AVAILABLE" else uuid.UUID(target_user_id)
        reassign_submission(db, sub, expected_version, user, target_user_id=target)
    except (ConflictError, DomainRuleError, ValueError) as exc:
        raise _handle_rule_err(exc) from exc
    return RedirectResponse(url=f"/submissions/{sub_id}?msg=Submission+reassigned", status_code=303)


@app.post("/api/submissions/{sub_id}/discrepancies/resolve", dependencies=[Depends(require_csrf)])
def api_resolve_discrepancy(
    sub_id: uuid.UUID,
    expected_version: int = Form(...),
    index: int = Form(...),
    chosen_value: str = Form(...),
    note: str = Form(...),
    user: AppUser = Depends(
        require_roles(UserRole.ASSISTANT, UserRole.UNDERWRITER, UserRole.SENIOR_UNDERWRITER, UserRole.CUO)
    ),
    db: Session = Depends(get_db),
):
    sub = db.get(Submission, sub_id)
    if sub is None:
        raise HTTPException(status_code=404, detail="Submission not found.")
    try:
        resolve_submission_discrepancy(db, sub, expected_version, user, index, chosen_value, note)
    except (ConflictError, DomainRuleError, ValueError) as exc:
        raise _handle_rule_err(exc) from exc
    return RedirectResponse(url=f"/submissions/{sub_id}?msg=Conflict+resolved+and+eligibility+updated", status_code=303)


@app.post("/api/submissions/{sub_id}/gates/accept-extraction", dependencies=[Depends(require_csrf)])
def api_gate_g1(
    sub_id: uuid.UUID,
    expected_version: int = Form(...),
    insured_name: str = Form(""),
    canonical_business_class: str = Form(""),
    total_insured_value_usd: str = Form(""),
    effective_date: str = Form(""),
    earliest_year_built: str = Form(""),
    notes: str = Form(""),
    user: AppUser = Depends(
        require_roles(UserRole.ASSISTANT, UserRole.UNDERWRITER, UserRole.SENIOR_UNDERWRITER, UserRole.CUO)
    ),
    db: Session = Depends(get_db),
):
    sub = db.get(Submission, sub_id)
    if sub is None:
        raise HTTPException(status_code=404, detail="Submission not found.")
    edits = {
        "insured_name": insured_name.strip() or None,
        "canonical_business_class": canonical_business_class.strip() or None,
        "total_insured_value_usd": total_insured_value_usd.strip() or None,
        "effective_date": effective_date.strip() or None,
        "earliest_year_built": earliest_year_built.strip() or None,
    }
    try:
        gate_g1_accept_extraction(db, sub, expected_version, user, edits=edits, notes=notes.strip() or None)
    except (ConflictError, DomainRuleError, ValueError) as exc:
        raise _handle_rule_err(exc) from exc
    return RedirectResponse(url=f"/submissions/{sub_id}?msg=Extracted+data+verified", status_code=303)


@app.post("/api/submissions/{sub_id}/gates/accept-appetite", dependencies=[Depends(require_csrf)])
def api_gate_g2(
    sub_id: uuid.UUID,
    expected_version: int = Form(...),
    notes: str = Form(""),
    user: AppUser = Depends(
        require_roles(UserRole.ASSISTANT, UserRole.UNDERWRITER, UserRole.SENIOR_UNDERWRITER, UserRole.CUO)
    ),
    db: Session = Depends(get_db),
):
    sub = db.get(Submission, sub_id)
    if sub is None:
        raise HTTPException(status_code=404, detail="Submission not found.")
    try:
        gate_g2_accept_appetite(db, sub, expected_version, user, notes=notes.strip() or None)
    except (ConflictError, DomainRuleError, ValueError) as exc:
        raise _handle_rule_err(exc) from exc
    return RedirectResponse(url=f"/submissions/{sub_id}?msg=Eligibility+confirmed", status_code=303)


@app.post("/api/submissions/{sub_id}/gates/send-broker-request", dependencies=[Depends(require_csrf)])
def api_gate_g3(
    sub_id: uuid.UUID,
    expected_version: int = Form(...),
    subject: str = Form(...),
    body: str = Form(...),
    user: AppUser = Depends(
        require_roles(UserRole.ASSISTANT, UserRole.UNDERWRITER, UserRole.SENIOR_UNDERWRITER, UserRole.CUO)
    ),
    db: Session = Depends(get_db),
):
    sub = db.get(Submission, sub_id)
    if sub is None:
        raise HTTPException(status_code=404, detail="Submission not found.")
    try:
        shared_cc = get_shared_inbox_email(db)
        user_conn = get_user_email_connection(db, user.id)
        _sub, direction, smtp_err = gate_g3_send_broker_request(
            db,
            sub,
            expected_version,
            user,
            subject,
            body,
            cc_email=shared_cc or None,
            sender_email=(user_conn["email"] if user_conn else user.email),
            sender_provider=(user_conn["provider"] if user_conn else None),
        )
    except (ConflictError, DomainRuleError, ValueError) as exc:
        raise _handle_rule_err(exc) from exc
    cc_note = f" (CC: {shared_cc})" if shared_cc else ""
    if direction == "OUTBOUND_SENT":
        return RedirectResponse(
            url=f"/submissions/{sub_id}?msg={quote_plus('Follow-up email sent to broker' + cc_note)}",
            status_code=303,
        )
    if direction == "OUTBOUND_FAILED":
        return RedirectResponse(
            url=f"/submissions/{sub_id}?err={quote_plus('Could not send email: ' + (smtp_err or 'mail server error'))}",
            status_code=303,
        )
    return RedirectResponse(
        url=f"/submissions/{sub_id}?msg={quote_plus('Follow-up marked sent and 10-day window started' + cc_note)}",
        status_code=303,
    )


@app.post("/api/submissions/{sub_id}/handoff", dependencies=[Depends(require_csrf)])
def api_handoff_to_underwriter(
    sub_id: uuid.UUID,
    expected_version: int = Form(...),
    target_user_id: str = Form(""),
    notes: str = Form(""),
    user: AppUser = Depends(
        require_roles(
            UserRole.ASSISTANT,
            UserRole.SENIOR_UNDERWRITER,
            UserRole.CUO,
            UserRole.ADMIN,
        )
    ),
    db: Session = Depends(get_db),
):
    sub = db.get(Submission, sub_id)
    if sub is None:
        raise HTTPException(status_code=404, detail="Submission not found.")
    parsed_target = None
    if target_user_id.strip():
        try:
            parsed_target = uuid.UUID(target_user_id.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid underwriter selection.") from exc
    try:
        assignee = handoff_to_underwriter(
            db,
            sub,
            expected_version,
            user,
            target_user_id=parsed_target,
            notes=notes.strip() or None,
        )
    except (ConflictError, DomainRuleError, ValueError) as exc:
        raise _handle_rule_err(exc) from exc
    msg = quote_plus(f"Passed to {assignee.full_name} for underwriting review.")
    return RedirectResponse(url=f"/submissions/{sub_id}?msg={msg}", status_code=303)


@app.post("/api/submissions/{sub_id}/broker-response", dependencies=[Depends(require_csrf)])
async def api_broker_response(
    sub_id: uuid.UUID,
    expected_version: int = Form(...),
    reply_text: str = Form(""),
    files: list[UploadFile] = File(default=[]),
    user: AppUser = Depends(
        require_roles(
            UserRole.ASSISTANT,
            UserRole.UNDERWRITER,
            UserRole.SENIOR_UNDERWRITER,
            UserRole.CUO,
            UserRole.ADMIN,
        )
    ),
    db: Session = Depends(get_db),
):
    sub = db.get(Submission, sub_id)
    if sub is None:
        raise HTTPException(status_code=404, detail="Submission not found.")
    settings = get_settings()
    uploaded: list[tuple[str, str, bytes]] = []
    for up in files or []:
        if not up.filename:
            continue
        data = await up.read()
        if not data:
            continue
        mime = validate_upload_bytes(sanitize_filename(up.filename), data, settings.max_file_bytes)
        uploaded.append((up.filename, mime, data))
    try:
        record_broker_response(db, sub, expected_version, user, reply_text.strip(), uploaded)
    except (ConflictError, DomainRuleError, ValueError) as exc:
        raise _handle_rule_err(exc) from exc
    return RedirectResponse(url=f"/submissions/{sub_id}?msg=Broker+reply+recorded+and+re-read", status_code=303)


@app.post("/api/submissions/{sub_id}/gates/decide", dependencies=[Depends(require_csrf)])
def api_gate_g4(
    sub_id: uuid.UUID,
    expected_version: int = Form(...),
    decision: str = Form(...),
    decline_reason_code: str = Form(""),
    decision_note: str = Form(...),
    override_reason: str = Form(""),
    user: AppUser = Depends(
        require_roles(UserRole.UNDERWRITER, UserRole.SENIOR_UNDERWRITER, UserRole.CUO)
    ),
    db: Session = Depends(get_db),
):
    sub = db.get(Submission, sub_id)
    if sub is None:
        raise HTTPException(status_code=404, detail="Submission not found.")
    try:
        gate_g4_decide(
            db,
            sub,
            expected_version,
            user,
            decision=decision.strip(),
            decline_reason_code=decline_reason_code.strip() or None,
            decision_note=decision_note,
            override_reason=override_reason.strip() or None,
        )
    except (ConflictError, DomainRuleError, ValueError) as exc:
        raise _handle_rule_err(exc) from exc
    return RedirectResponse(url=f"/submissions/{sub_id}?msg=Decision+saved", status_code=303)


@app.post("/api/submissions/{sub_id}/gates/write-policy-stub", dependencies=[Depends(require_csrf)])
def api_gate_g5(
    sub_id: uuid.UUID,
    expected_version: int = Form(...),
    user: AppUser = Depends(
        require_roles(UserRole.UNDERWRITER, UserRole.SENIOR_UNDERWRITER, UserRole.CUO)
    ),
    db: Session = Depends(get_db),
):
    sub = db.get(Submission, sub_id)
    if sub is None:
        raise HTTPException(status_code=404, detail="Submission not found.")
    try:
        stub = gate_g5_write_policy_stub(db, sub, expected_version, user)
    except (ConflictError, DomainRuleError, ValueError) as exc:
        raise _handle_rule_err(exc) from exc
    return RedirectResponse(url=f"/submissions/{sub_id}?msg=Sent+to+policy+system+(simulated)+-+ref+{quote_plus(stub.stub_reference_id)}", status_code=303)


# ---------------------------------------------------------------------------
# Audit & Compliance
# ---------------------------------------------------------------------------

def _parse_optional_int(raw: str | None, field_name: str) -> int | None:
    if raw is None or not raw.strip():
        return None
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail=f"{field_name} must be an integer."
        ) from exc


def _filter_audit_records(
    db: Session,
    *,
    date_from: str = "",
    date_to: str = "",
    decision: str = "",
    appetite: str = "",
    override: str = "",
    ids: str | None = None,
) -> list[AuditRecord]:
    stmt = select(AuditRecord).order_by(AuditRecord.decided_at.desc())
    if ids:
        id_list = [uuid.UUID(i.strip()) for i in ids.split(",") if i.strip()]
        stmt = stmt.where(AuditRecord.id.in_(id_list))
    if decision:
        stmt = stmt.where(AuditRecord.decision == decision)
    if appetite:
        stmt = stmt.where(AuditRecord.appetite_result == appetite)
    if override == "yes":
        stmt = stmt.where(AuditRecord.is_override.is_(True))
    elif override == "no":
        stmt = stmt.where(AuditRecord.is_override.is_(False))
    rows = db.execute(stmt).scalars().all()
    if date_from:
        try:
            d_from = date.fromisoformat(date_from)
            rows = [r for r in rows if r.decided_at and r.decided_at.date() >= d_from]
        except ValueError:
            pass
    if date_to:
        try:
            d_to = date.fromisoformat(date_to)
            rows = [r for r in rows if r.decided_at and r.decided_at.date() <= d_to]
        except ValueError:
            pass
    return rows


@app.get("/audit", response_class=HTMLResponse)
def audit_page(
    request: Request,
    sample_size: str | None = Query(None),
    seed: str | None = Query(None),
    date_from: str = Query(""),
    date_to: str = Query(""),
    decision: str = Query(""),
    appetite: str = Query(""),
    override: str = Query(""),
    user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    parsed_sample_size = _parse_optional_int(sample_size, "sample_size")
    parsed_seed = _parse_optional_int(seed, "seed")
    filtered = _filter_audit_records(
        db,
        date_from=date_from.strip(),
        date_to=date_to.strip(),
        decision=decision.strip(),
        appetite=appetite.strip(),
        override=override.strip(),
    )
    total_records = len(filtered)
    max_sample = max(1, total_records)

    if parsed_sample_size is not None and parsed_sample_size > 0:
        capped = min(parsed_sample_size, 50, total_records)
        rng = random.Random(parsed_seed) if parsed_seed is not None else random.SystemRandom()
        records = rng.sample(filtered, capped) if capped else []
        sample_ids = ",".join(str(r.id) for r in records)
        parsed_sample_size = min(parsed_sample_size, max_sample)
    else:
        records = filtered
        sample_ids = ""

    users_by_email = {u.email: u for u in db.execute(select(AppUser)).scalars().all()}
    export_params: list[str] = []
    if sample_ids:
        export_params.append(f"ids={quote_plus(sample_ids)}")
    else:
        if date_from:
            export_params.append(f"date_from={quote_plus(date_from)}")
        if date_to:
            export_params.append(f"date_to={quote_plus(date_to)}")
        if decision:
            export_params.append(f"decision={quote_plus(decision)}")
        if appetite:
            export_params.append(f"appetite={quote_plus(appetite)}")
        if override:
            export_params.append(f"override={quote_plus(override)}")

    has_any_filter = bool(date_from or date_to or decision or appetite or override or parsed_sample_size)
    all_count = int(db.execute(select(func.count(AuditRecord.id))).scalar_one())
    showing_all = (len(records) == all_count) and not has_any_filter

    return templates.TemplateResponse(
        request,
        "audit.html",
        _base_ctx(
            request,
            user,
            records=records,
            total_records=all_count,
            max_sample=max_sample,
            showing_all=showing_all,
            sample_size=parsed_sample_size,
            seed=parsed_seed,
            date_from=date_from,
            date_to=date_to,
            decision_filter=decision,
            appetite_filter=appetite,
            override_filter=override,
            export_qs="&".join(export_params),
            users_by_email=users_by_email,
        ),
    )


@app.get("/api/audit/sample")
def api_audit_sample(
    size: int = Query(10, ge=1, le=50),
    seed: str | None = Query(None),
    _user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    parsed_seed = _parse_optional_int(seed, "seed")
    rows = db.execute(select(AuditRecord).order_by(AuditRecord.decided_at.desc())).scalars().all()
    n = min(size, len(rows))
    rng = random.Random(parsed_seed) if parsed_seed is not None else random.SystemRandom()
    picked = rng.sample(rows, n) if n else []
    return {
        "count": len(picked),
        "items": [
            {
                "id": str(r.id),
                "submission_reference": r.submission_reference,
                "decision": r.decision,
                "decline_reason_code": r.decline_reason_code,
                "appetite_result": r.appetite_result,
                "appetite_guide_version": r.appetite_guide_version,
                "is_override": r.is_override,
                "override_reason": r.override_reason,
                "decided_by_email": r.decided_by_email,
                "decided_at": r.decided_at.isoformat() if r.decided_at else None,
            }
            for r in picked
        ],
    }


@app.get("/api/audit/export.csv")
def api_audit_export_csv(
    ids: str | None = Query(None),
    date_from: str = Query(""),
    date_to: str = Query(""),
    decision: str = Query(""),
    appetite: str = Query(""),
    override: str = Query(""),
    _user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = _filter_audit_records(
        db, ids=ids, date_from=date_from, date_to=date_to, decision=decision, appetite=appetite, override=override
    )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "id",
            "submission_reference",
            "decision",
            "decline_reason_code",
            "appetite_guide_version",
            "appetite_result",
            "agent_recommendation",
            "is_override",
            "override_reason",
            "decision_note",
            "decided_by_email",
            "decided_by_role",
            "decided_at",
        ]
    )
    for r in rows:
        writer.writerow(
            [
                str(r.id),
                r.submission_reference,
                r.decision,
                r.decline_reason_code or "",
                r.appetite_guide_version,
                r.appetite_result,
                r.agent_recommendation,
                r.is_override,
                r.override_reason or "",
                r.decision_note,
                r.decided_by_email,
                r.decided_by_role,
                r.decided_at.isoformat() if r.decided_at else "",
            ]
        )
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    row_word = "row" if len(rows) == 1 else "rows"
    fname = f"tarnfield_audit_{today_str}_{len(rows)}{row_word}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.get("/api/audit/export.json")
def api_audit_export_json(
    ids: str | None = Query(None),
    date_from: str = Query(""),
    date_to: str = Query(""),
    decision: str = Query(""),
    appetite: str = Query(""),
    override: str = Query(""),
    _user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = _filter_audit_records(
        db, ids=ids, date_from=date_from, date_to=date_to, decision=decision, appetite=appetite, override=override
    )
    payload = [
        {
            "id": str(r.id),
            "submission_reference": r.submission_reference,
            "source_files_snapshot": r.source_files_snapshot_json,
            "extracted_values_snapshot": r.extracted_values_snapshot_json,
            "appetite_guide_version": r.appetite_guide_version,
            "appetite_result": r.appetite_result,
            "appetite_rules_snapshot": r.appetite_rules_snapshot_json,
            "agent_versions": r.agent_versions_json,
            "agent_recommendation": r.agent_recommendation,
            "decision": r.decision,
            "decline_reason_code": r.decline_reason_code,
            "decision_note": r.decision_note,
            "is_override": r.is_override,
            "override_reason": r.override_reason,
            "decided_by_email": r.decided_by_email,
            "decided_by_role": r.decided_by_role,
            "decided_at": r.decided_at.isoformat() if r.decided_at else None,
        }
        for r in rows
    ]
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    row_word = "row" if len(rows) == 1 else "rows"
    fname = f"tarnfield_audit_{today_str}_{len(rows)}{row_word}.json"
    return Response(
        content=json.dumps(payload, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


# ---------------------------------------------------------------------------
# Evaluation Page (REQUIRED caption per CORRECTIONS.md #24)
# ---------------------------------------------------------------------------

@app.get("/evaluation", response_class=HTMLResponse)
def evaluation_page(
    request: Request,
    user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    latest_run = db.execute(
        select(EvaluationRun).order_by(EvaluationRun.started_at.desc()).limit(1)
    ).scalar_one_or_none()
    results = []
    if latest_run is not None:
        results = db.execute(
            select(EvaluationResult)
            .where(EvaluationResult.evaluation_run_id == latest_run.id)
            .order_by(EvaluationResult.case_id.asc())
        ).scalars().all()
    avg_stage_rows = db.execute(
        select(StageHistory.to_status, func.avg(StageHistory.duration_seconds))
        .where(StageHistory.duration_seconds.is_not(None))
        .group_by(StageHistory.to_status)
    ).all()
    avg_stage_minutes = {s: round(float(avg or 0) / 60.0, 1) for s, avg in avg_stage_rows}
    return templates.TemplateResponse(
        request,
        "evaluation.html",
        _base_ctx(request, user, run=latest_run, results=results, avg_stage_minutes=avg_stage_minutes),
    )


@app.post("/api/evaluation/run", dependencies=[Depends(require_csrf)])
def api_run_evaluation(
    user: AppUser = Depends(require_roles(UserRole.ADMIN, UserRole.CUO)),
    db: Session = Depends(get_db),
):
    from scripts.run_eval import execute_evaluation_run

    execute_evaluation_run(db=db, run_by_user_id=user.id)
    return RedirectResponse(url="/evaluation?msg=Evaluation+complete.", status_code=303)


# ---------------------------------------------------------------------------
# Intake Inbox, Team, Documents & Legacy Admin Compatibility
# ---------------------------------------------------------------------------

def _render_inbox(request: Request, user: AppUser, db: Session) -> HTMLResponse:
    users = db.execute(select(AppUser).order_by(AppUser.role, AppUser.full_name)).scalars().all()
    active_guide = db.execute(
        select(AppetiteGuide).where(AppetiteGuide.is_active.is_(True)).limit(1)
    ).scalar_one_or_none()
    batches = db.execute(select(BatchRun).order_by(BatchRun.started_at.desc()).limit(25)).scalars().all()
    running_batch = next((b for b in batches if b.status == "RUNNING"), None)
    pending_batch = next((b for b in batches if b.status == "PENDING_ASSIGNMENT_APPROVAL"), None)
    pending_subs = []
    if pending_batch is not None:
        pending_subs = db.execute(
            select(Submission).where(
                Submission.batch_run_id == pending_batch.id,
                Submission.status == SubmissionStatus.ASSIGNMENT_PENDING.value,
            )
        ).scalars().all()

    messages = db.execute(
        select(InboxMessage).order_by(InboxMessage.received_at.desc()).limit(100)
    ).scalars().all()
    sub_map = {s.id: s for s in db.execute(select(Submission)).scalars().all()}
    batch_items = db.execute(select(BatchRunItem).order_by(BatchRunItem.created_at.desc())).scalars().all()
    item_by_msgid: dict[str, BatchRunItem] = {}
    for bi in batch_items:
        item_by_msgid.setdefault(bi.email_message_id, bi)

    inbox_rows = []
    for m in messages:
        atts = db.execute(
            select(InboxAttachment)
            .options(load_only(InboxAttachment.id, InboxAttachment.filename, InboxAttachment.mime_type))
            .where(InboxAttachment.inbox_message_id == m.id)
        ).scalars().all()
        bi = item_by_msgid.get(m.email_message_id)
        linked_sub = sub_map.get(m.ingested_submission_id) if m.ingested_submission_id else None
        if linked_sub is None and bi and bi.submission_id:
            linked_sub = sub_map.get(bi.submission_id)

        if bi and bi.outcome == "FAILED":
            st_lbl, st_cls = "Failed", "pill-red"
        elif bi and bi.outcome == "SKIPPED_DUPLICATE":
            st_lbl, st_cls = "Duplicate", "pill-amber"
        elif m.tag == "IRRELEVANT":
            st_lbl, st_cls = "Irrelevant", "pill-gray"
        elif linked_sub is not None or (bi and bi.outcome == "CREATED"):
            st_lbl, st_cls = "Processed", "pill-green"
        else:
            st_lbl, st_cls = "New", "pill-blue"

        if m.tag == "SUBMISSION":
            tag_lbl, tag_cls = "Submission", "pill-blue"
        elif m.tag == "IRRELEVANT":
            tag_lbl, tag_cls = "Irrelevant", "pill-gray"
        else:
            tag_lbl, tag_cls = "Unclassified", "pill-amber"

        inbox_rows.append(
            {
                "msg": m,
                "attachments": atts,
                "att_count": len(atts),
                "sub": linked_sub,
                "status_label": st_lbl,
                "status_class": st_cls,
                "tag_label": tag_lbl,
                "tag_class": tag_cls,
            }
        )

    outbox_count = int(db.execute(select(func.count(OutboxEntry.id))).scalar_one())
    uw_users = [u for u in users if u.role in {"UNDERWRITER", "SENIOR_UNDERWRITER", "CUO"} and u.is_active]
    users_map = {u.id: u for u in users}
    pending_meta = {sub.id: get_current_extraction(db, sub.id) for sub in pending_subs}

    workspace_tz = get_workspace_timezone(db)
    last_checked_iso = utc_iso(_last_mail_check_at) if _last_mail_check_at else ""
    last_checked_display = (
        fmt_datetime(_last_mail_check_at, workspace_tz) if _last_mail_check_at else "Not checked yet"
    )
    settings = get_settings()

    return templates.TemplateResponse(
        request,
        "inbox.html",
        _base_ctx(
            request,
            user,
            workspace_tz=workspace_tz,
            inbox_rows=inbox_rows,
            outbox_count=outbox_count,
            active_guide=active_guide,
            batches=batches,
            running_batch=running_batch,
            pending_batch=pending_batch,
            pending_subs=pending_subs,
            pending_meta=pending_meta,
            users_map=users_map,
            uw_users=uw_users,
            last_checked_iso=last_checked_iso,
            last_checked_display=last_checked_display,
            imap_ready=settings.imap_configured,
            smtp_ready=bool(settings.email_enabled and settings.smtp_configured),
            inbox_sub_count=sum(1 for r in inbox_rows if r["msg"].tag == "SUBMISSION"),
            inbox_irr_count=sum(1 for r in inbox_rows if r["msg"].tag == "IRRELEVANT"),
        ),
    )


@app.get("/inbox", response_class=HTMLResponse)
def inbox_page(
    request: Request,
    user: AppUser = Depends(require_roles(UserRole.ADMIN, UserRole.CUO)),
    db: Session = Depends(get_db),
):
    return _render_inbox(request, user, db)


@app.get("/admin", response_class=HTMLResponse)
def admin_page(
    request: Request,
    user: AppUser = Depends(require_roles(UserRole.ADMIN, UserRole.CUO, UserRole.SENIOR_UNDERWRITER)),
    db: Session = Depends(get_db),
):
    return _render_inbox(request, user, db)


@app.post("/api/inbox/check-mail", dependencies=[Depends(require_csrf)])
def api_inbox_check_mail(
    _user: AppUser = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
):
    global _last_mail_check_at
    running = db.execute(select(BatchRun.id).where(BatchRun.status == "RUNNING").limit(1)).first()
    if running is not None:
        return RedirectResponse(url="/inbox?err=A+batch+is+running.+Please+wait.", status_code=303)
    try:
        stats = fetch_shared_inbox(db, limit=50)
    except MailConfigError:
        return RedirectResponse(
            url="/inbox?err=" + quote_plus("Shared inbox is not connected yet. Set IMAP_USERNAME and IMAP_PASSWORD in Render."),
            status_code=303,
        )
    except Exception as exc:
        return RedirectResponse(
            url="/inbox?err=" + quote_plus(f"Could not fetch mail: {str(exc)[:180]}"),
            status_code=303,
        )

    # Tag any newly fetched (or previously untagged) emails right away.
    unclassified = db.execute(
        select(InboxMessage).where(InboxMessage.tag == "UNCLASSIFIED").order_by(InboxMessage.received_at.desc())
    ).scalars().all()
    sub_tagged = 0
    irr_tagged = 0
    for m in unclassified:
        atts = db.execute(
            select(InboxAttachment.filename).where(InboxAttachment.inbox_message_id == m.id)
        ).scalars().all()
        tag, reason, source = classify_inbox_email(
            db,
            sender_email=m.sender_email,
            subject=m.subject,
            body_text=m.body_text,
            attachment_names=list(atts),
            use_llm=True,
        )
        m.tag = tag
        m.tag_reason = reason
        m.tag_source = source
        m.tagged_at = datetime.now(timezone.utc)
        if tag == "SUBMISSION":
            sub_tagged += 1
        else:
            irr_tagged += 1
    if unclassified:
        db.commit()

    _last_mail_check_at = datetime.now(timezone.utc)
    msg = quote_plus(
        f"Mailbox checked: {stats['fetched']} new email(s) fetched, {sub_tagged} tagged submission, {irr_tagged} tagged irrelevant."
    )
    return RedirectResponse(url=f"/inbox?msg={msg}", status_code=303)


@app.post("/api/inbox/{msg_id}/tag", dependencies=[Depends(require_csrf)])
def api_inbox_set_tag(
    msg_id: uuid.UUID,
    tag: str = Form(...),
    _user: AppUser = Depends(require_roles(UserRole.ADMIN, UserRole.CUO)),
    db: Session = Depends(get_db),
):
    clean_tag = tag.strip().upper()
    if clean_tag not in {"SUBMISSION", "IRRELEVANT"}:
        raise HTTPException(status_code=400, detail="Tag must be SUBMISSION or IRRELEVANT.")
    m = db.get(InboxMessage, msg_id)
    if m is None:
        raise HTTPException(status_code=404, detail="Message not found.")
    m.tag = clean_tag
    m.tag_source = "MANUAL"
    m.tag_reason = "Manually updated in Intake Inbox."
    m.tagged_at = datetime.now(timezone.utc)
    db.commit()
    lbl = "Submission" if clean_tag == "SUBMISSION" else "Irrelevant"
    return RedirectResponse(url=f"/inbox?msg={quote_plus(f'Email tagged as {lbl}.')}", status_code=303)


@app.get("/api/inbox/{msg_id}/attachments/{att_id}")
def api_inbox_attachment_download(
    msg_id: uuid.UUID,
    att_id: uuid.UUID,
    _user: AppUser = Depends(require_roles(UserRole.ADMIN, UserRole.CUO)),
    db: Session = Depends(get_db),
):
    att = db.execute(
        select(InboxAttachment).where(
            InboxAttachment.id == att_id,
            InboxAttachment.inbox_message_id == msg_id,
        )
    ).scalar_one_or_none()
    if att is None:
        raise HTTPException(status_code=404, detail="Attachment not found.")
    return StreamingResponse(
        io.BytesIO(att.file_bytes),
        media_type=att.mime_type,
        headers={"Content-Disposition": f'attachment; filename="{att.filename}"'},
    )


def get_shared_inbox_email(db: Session) -> str:
    """Return the configured shared inbox email used for intake sync and auto-CC."""
    row = db.get(AppSetting, "email_inbox_address")
    if row and row.value and "@" in row.value.strip():
        return row.value.strip().lower()
    fallback = (get_settings().imap_username or "").strip().lower()
    return fallback if "@" in fallback else ""


def get_user_email_connection(db: Session, user_id: uuid.UUID) -> dict[str, str] | None:
    """Return the user's connected Google/Outlook email metadata (never stores passwords)."""
    row = db.get(AppSetting, f"user_email_conn:{user_id}")
    if not row or not row.value:
        return None
    try:
        data = json.loads(row.value)
    except Exception:
        return None
    provider = str(data.get("provider") or "").strip().lower()
    email_addr = str(data.get("email") or "").strip().lower()
    if provider not in {"google", "outlook"} or "@" not in email_addr:
        return None
    return {
        "provider": provider,
        "provider_label": "Google" if provider == "google" else "Outlook",
        "email": email_addr,
        "connected_at": str(data.get("connected_at") or ""),
    }


_ROLE_HELP_GUIDES: dict[str, dict[str, Any]] = {
    UserRole.ASSISTANT.value: {
        "home_url": "/my-queue",
        "home_label": "Open my queue",
        "in_pool": False,
        "tagline": "You are the first reviewer on every incoming submission — verify facts, chase missing info, and hand complete files to an underwriter.",
        "can_do": [
            "Review submissions assigned to you in My queue.",
            "Confirm extracted fields against verbatim source quotes and fix values if needed.",
            "Resolve open TIV or data conflicts with a short written note.",
            "Request missing required details from the broker (with submission ID & shared-inbox auto-CC).",
            "Pass complete, verified submissions to an Underwriter, Senior UW, or CUO.",
        ],
        "cannot_do": [
            "Cannot pass a submission to an underwriter while required details are missing or conflicts remain open.",
            "Cannot record final Quote, Decline, or Refer decisions.",
            "Cannot view or edit Admin team, timezone, or appetite guide settings.",
        ],
        "steps": [
            "Open My queue to see only the submissions assigned to you.",
            "Open a complete file: notice the Broker follow-up card stays hidden and Pass to underwriter is ready.",
            "Open a file missing required info (like Year built): the Broker follow-up card appears with [SUB-XXXX], shared-inbox CC, copy buttons, and Open in Gmail / Outlook / mail app — and Pass to underwriter is locked.",
            "Connect your own Google or Outlook email in Settings so follow-ups pre-fill your preferred mail app.",
        ],
    },
    UserRole.UNDERWRITER.value: {
        "home_url": "/my-queue",
        "home_label": "Open my queue",
        "in_pool": True,
        "tagline": "You evaluate standard commercial submissions up to $10M TIV and record final underwriting decisions.",
        "can_do": [
            "Review files assigned to you in My queue.",
            "Confirm eligibility rules and request missing broker follow-ups when needed.",
            "Record Quote, Decline (with rule-matched reason code), or Refer decisions into the permanent audit log.",
            "Write the internal policy record stub after a decision is saved.",
        ],
        "cannot_do": [
            "Cannot approve risks above $10M TIV without escalation to Senior Underwriter or CUO.",
            "Cannot record a Decline without a matching outside-appetite rule or closed-incomplete status.",
            "Cannot modify Admin team, timezone, or appetite guide settings.",
        ],
        "steps": [
            "Open My queue to view submissions routed to your authority tier.",
            "Review extracted values, source quotes, and appetite rule outcomes.",
            "Confirm eligibility, then record Quote, Decline, or Refer with a brief note.",
            "After saving a decision, write the internal policy record stub and verify it in the Audit log.",
        ],
    },
    UserRole.SENIOR_UNDERWRITER.value: {
        "home_url": "/my-queue",
        "home_label": "Open my queue",
        "in_pool": True,
        "tagline": "You handle mid-to-large submissions ($10M–$50M TIV), referrals, and team escalations.",
        "can_do": [
            "Review and decide submissions up to $50M TIV and referred risks.",
            "Reassign or hand off submissions across the underwriting team.",
            "Escalate risks above $50M or appetite exceptions to the CUO.",
            "View Intake Inbox operational status (via /admin).",
        ],
        "cannot_do": [
            "Cannot approve risks above $50M TIV or grant appetite exceptions (CUO authority).",
            "Cannot alter Admin workspace timezone or appetite guide configuration.",
        ],
        "steps": [
            "Open My queue to inspect $10M–$50M and referred files assigned to you.",
            "Verify TIV, loss history, and conflict resolutions before confirming eligibility.",
            "Escalate exceptions to the CUO or record your final decision into the read-only audit log.",
        ],
    },
    UserRole.CUO.value: {
        "home_url": "/dashboard",
        "home_label": "Open dashboard",
        "in_pool": True,
        "tagline": "You hold top underwriting authority (>$50M TIV and appetite exceptions) with full portfolio visibility.",
        "can_do": [
            "Monitor the entire underwriting queue on the Dashboard and Intake Inbox.",
            "Decide submissions over $50M TIV and referred appetite exceptions.",
            "Override AI email tags manually and reassign submissions across the team.",
            "Inspect the Audit log and Accuracy evaluation benchmarks.",
        ],
        "cannot_do": [
            "Cannot edit historic append-only audit records.",
            "Cannot modify Admin team roster or workspace settings.",
        ],
        "steps": [
            "Start on Dashboard for org-wide counts, authority tiers, and open files.",
            "Check Intake inbox to review AI-classified submissions vs. irrelevant emails.",
            "Open any >$50M submission to review rules and exercise final decision authority.",
            "Inspect Audit log and Accuracy evaluation for governance.",
        ],
    },
    UserRole.COMPLIANCE.value: {
        "home_url": "/dashboard",
        "home_label": "Open dashboard",
        "in_pool": False,
        "tagline": "You have strictly read-only oversight across submissions, decisions, audit records, and evaluation metrics.",
        "can_do": [
            "Browse the Dashboard and open any submission in read-only mode.",
            "Filter the permanent Audit log by date, decision, eligibility, or override.",
            "Draw deterministic seeded audit samples and export CSV reports.",
            "Review Accuracy evaluation results and methodology caveats.",
        ],
        "cannot_do": [
            "Cannot edit submissions, resolve conflicts, send broker follow-ups, or record decisions.",
            "Cannot change team, email, or appetite settings.",
        ],
        "steps": [
            "Open Dashboard to confirm visibility into all submissions without action buttons.",
            "Open Audit log to inspect decided files, apply filters, run a seeded sample, and export CSV.",
            "Open Accuracy evaluation to review benchmark scores and the team-authored caveat.",
        ],
    },
    UserRole.ADMIN.value: {
        "home_url": "/dashboard",
        "home_label": "Open dashboard",
        "in_pool": False,
        "tagline": "You operate the intake pipeline, workspace configuration, team roster, and versioned appetite guides.",
        "can_do": [
            "Sync the shared inbox, review AI tags, trigger batches, and run SLA follow-up checks.",
            "Configure workspace timezone and shared-inbox IMAP/auto-CC settings.",
            "Upload PDF/Markdown/TXT appetite guides for AI parsing, or switch between saved versions.",
            "Manage all 27 team members (names, emails, designations, rotation pool).",
            "Inspect the Outbox, Audit log, and Accuracy evaluation.",
        ],
        "cannot_do": [
            "Cannot edit or delete historic append-only audit records.",
            "Cannot store email passwords in the database (managed strictly in environment variables).",
        ],
        "steps": [
            "Open Intake inbox to inspect real emails tagged Submission vs. Irrelevant and test manual tag overrides.",
            "Open Settings → Appetite guide to view active rules, check version history, or upload a new PDF/MD/TXT guide.",
            "Open Settings → Team management to inspect all 27 users and rotation membership.",
            "Open Audit log and Accuracy evaluation to verify governance and model metrics.",
        ],
    },
}

_ALL_ROLE_ROWS: list[dict[str, str]] = [
    {"code": "ASSISTANT", "label": "Underwriting Assistant", "email": "maya.patel@tarnfield.com", "landing": "My queue", "summary": "First reviewer: verifies quotes, chases missing broker info, hands off complete files."},
    {"code": "UNDERWRITER", "label": "Underwriter", "email": "jordan.brooks@tarnfield.com", "landing": "My queue", "summary": "Decides standard risks up to $10M TIV and writes policy stubs."},
    {"code": "SENIOR_UNDERWRITER", "label": "Senior Underwriter", "email": "alex.morales@tarnfield.com", "landing": "My queue", "summary": "Handles $10M–$50M TIV, referrals, and team reassignments."},
    {"code": "CUO", "label": "Chief Underwriting Officer", "email": "elena.vance@tarnfield.com", "landing": "Dashboard", "summary": "Full visibility, >$50M TIV and appetite exceptions, final authority."},
    {"code": "COMPLIANCE", "label": "Compliance", "email": "sam.chen@tarnfield.com", "landing": "Dashboard", "summary": "Strictly read-only audit review, seeded sampling, and CSV export."},
    {"code": "ADMIN", "label": "Operations Admin", "email": "dana.whitfield@tarnfield.com", "landing": "Dashboard", "summary": "Inbox sync, batches, team roster (27), timezone, and AI appetite guide upload."},
]


@app.get("/help", response_class=HTMLResponse)
def help_page(
    request: Request,
    user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    role_guide = _ROLE_HELP_GUIDES.get(user.role, _ROLE_HELP_GUIDES[UserRole.ASSISTANT.value])
    user_count = int(db.execute(select(func.count(AppUser.id)).where(AppUser.is_active.is_(True))).scalar_one())
    inbox_sub_count = int(db.execute(select(func.count(InboxMessage.id)).where(InboxMessage.tag == "SUBMISSION")).scalar_one())
    inbox_irr_count = int(db.execute(select(func.count(InboxMessage.id)).where(InboxMessage.tag == "IRRELEVANT")).scalar_one())
    sub_count = int(db.execute(select(func.count(Submission.id))).scalar_one())
    active_guide = db.execute(select(AppetiteGuide).where(AppetiteGuide.is_active.is_(True)).limit(1)).scalar_one_or_none()
    mail_settings = get_settings()

    # Build quick-jump links to real live sample submissions if present
    wanted = [
        ("SUB-2027-0014", "Complete file (0014)"),
        ("SUB-2027-0025", "CUO >$50M (0025)"),
        ("SUB-2027-0005", "Missing info (0005)"),
        ("SUB-2027-0023", "Conflict flag (0023)"),
        ("SUB-2027-0004", "Declined & audited (0004)"),
    ]
    sample_rows = db.execute(
        select(Submission.reference_code, Submission.id).where(
            Submission.reference_code.in_([w[0] for w in wanted])
        )
    ).all()
    by_ref = {ref: sid for ref, sid in sample_rows}
    sample_links = [{"label": lbl, "url": f"/submissions/{by_ref[ref]}"} for ref, lbl in wanted if ref in by_ref]

    return templates.TemplateResponse(
        request,
        "help.html",
        _base_ctx(
            request,
            user,
            role_guide=role_guide,
            all_role_rows=_ALL_ROLE_ROWS,
            sample_links=sample_links,
            user_count=user_count,
            inbox_sub_count=inbox_sub_count,
            inbox_irr_count=inbox_irr_count,
            sub_count=sub_count,
            active_guide=active_guide,
            shared_inbox_email=get_shared_inbox_email(db),
            imap_ready=mail_settings.imap_configured,
            smtp_ready=bool(mail_settings.email_enabled and mail_settings.smtp_configured),
            model_name=mail_settings.gemini_model,
        ),
    )


@app.get("/settings", response_class=HTMLResponse)
def settings_page(
    request: Request,
    user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    workspace_tz = get_workspace_timezone(db)
    tz_preview = fmt_datetime(datetime.now(timezone.utc), workspace_tz)
    ctx: dict[str, Any] = {
        "workspace_tz": workspace_tz,
        "timezone_options": TIMEZONE_OPTIONS,
        "tz_preview": tz_preview,
        "my_email_conn": get_user_email_connection(db, user.id),
        "shared_inbox_email": get_shared_inbox_email(db),
    }
    if user.role == UserRole.ADMIN.value:
        users = db.execute(select(AppUser).order_by(AppUser.role, AppUser.full_name)).scalars().all()
        open_vals = [s.value for s in OPEN_STATUSES]
        counts_rows = db.execute(
            select(Submission.assigned_to_user_id, func.count(Submission.id))
            .where(Submission.status.in_(open_vals))
            .group_by(Submission.assigned_to_user_id)
        ).all()
        counts_map = {uid: int(c) for uid, c in counts_rows if uid is not None}
        team_rows = [{"user": u, "open_count": counts_map.get(u.id, 0)} for u in users]
        pool_users = [u for u in users if u.is_active and u.in_round_robin_pool]
        cfg_rows = {
            r.key: r.value
            for r in db.execute(
                select(AppSetting).where(
                    AppSetting.key.in_(
                        [
                            "email_provider",
                            "email_inbox_address",
                            "email_imap_host",
                            "email_imap_port",
                            "email_folder",
                        ]
                    )
                )
            ).scalars().all()
        }
        mail_settings = get_settings()
        ctx.update(
            {
                "team_rows": team_rows,
                "pool_count": len(pool_users),
                "all_roles": [r.value for r in UserRole],
                "email_cfg": {
                    "provider": cfg_rows.get("email_provider") or "gmail",
                    "address": cfg_rows.get("email_inbox_address") or mail_settings.imap_username,
                    "imap_host": cfg_rows.get("email_imap_host") or mail_settings.imap_host or "imap.gmail.com",
                    "imap_port": cfg_rows.get("email_imap_port") or str(mail_settings.imap_port or 993),
                    "folder": cfg_rows.get("email_folder") or mail_settings.imap_folder or "INBOX",
                },
                "imap_ready": mail_settings.imap_configured,
                "smtp_ready": bool(mail_settings.email_enabled and mail_settings.smtp_configured),
                "imap_password_set": bool(mail_settings.imap_password),
                "appetite_guides": db.execute(
                    select(AppetiteGuide).order_by(AppetiteGuide.created_at.desc())
                ).scalars().all(),
                "active_guide": db.execute(
                    select(AppetiteGuide).where(AppetiteGuide.is_active.is_(True)).limit(1)
                ).scalar_one_or_none(),
            }
        )
    return templates.TemplateResponse(request, "settings.html", _base_ctx(request, user, **ctx))


@app.post("/api/settings/profile", dependencies=[Depends(require_csrf)])
def api_settings_update_profile(
    full_name: str = Form(...),
    user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    clean_name = full_name.strip()[:120]
    if not clean_name:
        return RedirectResponse(url="/settings?err=Full+name+cannot+be+empty.", status_code=303)
    user.full_name = clean_name
    if user.neon_auth_user_id:
        try:
            db.execute(
                text('UPDATE neon_auth."user" SET name = :name, "updatedAt" = now() WHERE id::text = :uid'),
                {"name": clean_name, "uid": user.neon_auth_user_id},
            )
        except Exception:
            pass
    db.commit()
    return RedirectResponse(url="/settings?msg=Your+name+has+been+updated.", status_code=303)


@app.post("/api/settings/my-email", dependencies=[Depends(require_csrf)])
def api_settings_connect_my_email(
    provider: str = Form("google"),
    email: str = Form(...),
    user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    clean_provider = provider.strip().lower()
    if clean_provider not in {"google", "outlook"}:
        return RedirectResponse(url="/settings?err=Select+Google+or+Outlook.#my-email", status_code=303)
    clean_email = email.strip().lower()[:140]
    if not clean_email or "@" not in clean_email or "." not in clean_email.split("@")[-1]:
        return RedirectResponse(url="/settings?err=Enter+a+valid+email+address.#my-email", status_code=303)

    payload = json.dumps(
        {
            "provider": clean_provider,
            "email": clean_email,
            "connected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    )
    key = f"user_email_conn:{user.id}"
    row = db.get(AppSetting, key)
    if row is None:
        db.add(AppSetting(key=key, value=payload, updated_by_user_id=user.id))
    else:
        row.value = payload
        row.updated_by_user_id = user.id

    label = "Google" if clean_provider == "google" else "Outlook"
    db.add(
        AuditEvent(
            event_type="USER_EMAIL_CONNECTED",
            actor_user_id=user.id,
            actor_email=user.email,
            details_json={"summary": f"Connected {label} email account ({clean_email}) for broker follow-ups."},
        )
    )
    db.commit()
    return RedirectResponse(
        url=f"/settings?msg={quote_plus(f'{label} account connected ({clean_email}).')}#my-email",
        status_code=303,
    )


@app.post("/api/settings/my-email/disconnect", dependencies=[Depends(require_csrf)])
def api_settings_disconnect_my_email(
    user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    row = db.get(AppSetting, f"user_email_conn:{user.id}")
    if row is not None:
        db.delete(row)
        db.add(
            AuditEvent(
                event_type="USER_EMAIL_DISCONNECTED",
                actor_user_id=user.id,
                actor_email=user.email,
                details_json={"summary": "Disconnected personal email account."},
            )
        )
        db.commit()
    return RedirectResponse(url="/settings?msg=Email+account+disconnected.#my-email", status_code=303)


@app.post("/api/settings/timezone", dependencies=[Depends(require_csrf)])
def api_settings_update_timezone(
    timezone_val: str = Form(..., alias="timezone"),
    actor: AppUser = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
):
    tz_clean = timezone_val.strip()
    if tz_clean not in _ALLOWED_TIMEZONES:
        return RedirectResponse(url="/settings?err=Unsupported+timezone+selected.", status_code=303)
    setting = db.get(AppSetting, "workspace_timezone")
    if setting is None:
        setting = AppSetting(key="workspace_timezone", value=tz_clean, updated_by_user_id=actor.id)
        db.add(setting)
    else:
        setting.value = tz_clean
        setting.updated_by_user_id = actor.id
    db.add(
        AuditEvent(
            event_type="SETTINGS_UPDATED",
            actor_user_id=actor.id,
            actor_email=actor.email,
            details_json={"summary": f"Updated workspace timezone to {tz_clean}."},
        )
    )
    db.commit()
    _invalidate_workspace_tz_cache(tz_clean)
    return RedirectResponse(url=f"/settings?msg={quote_plus('Workspace timezone updated.')}", status_code=303)


def _upsert_app_setting(db: Session, key: str, value: str, actor_id: uuid.UUID) -> None:
    row = db.get(AppSetting, key)
    if row is None:
        db.add(AppSetting(key=key, value=value, updated_by_user_id=actor_id))
    else:
        row.value = value
        row.updated_by_user_id = actor_id


@app.post("/api/settings/email", dependencies=[Depends(require_csrf)])
def api_settings_update_email(
    provider: str = Form("gmail"),
    inbox_address: str = Form(""),
    imap_host: str = Form("imap.gmail.com"),
    imap_port: str = Form("993"),
    folder: str = Form("INBOX"),
    actor: AppUser = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
):
    clean_provider = provider.strip().lower()
    if clean_provider not in {"gmail", "outlook", "custom"}:
        clean_provider = "gmail"
    clean_addr = inbox_address.strip().lower()[:255]
    if clean_addr and "@" not in clean_addr:
        return RedirectResponse(url="/settings?err=Enter+a+valid+shared+inbox+email+address.#email", status_code=303)
    clean_host = imap_host.strip()[:255] or "imap.gmail.com"
    clean_port = imap_port.strip()
    if not clean_port.isdigit() or not (1 <= int(clean_port) <= 65535):
        return RedirectResponse(url="/settings?err=Enter+a+valid+IMAP+port+(e.g.+993).#email", status_code=303)
    clean_folder = folder.strip()[:120] or "INBOX"

    _upsert_app_setting(db, "email_provider", clean_provider, actor.id)
    _upsert_app_setting(db, "email_inbox_address", clean_addr, actor.id)
    _upsert_app_setting(db, "email_imap_host", clean_host, actor.id)
    _upsert_app_setting(db, "email_imap_port", clean_port, actor.id)
    _upsert_app_setting(db, "email_folder", clean_folder, actor.id)
    db.add(
        AuditEvent(
            event_type="EMAIL_INTEGRATION_UPDATED",
            actor_user_id=actor.id,
            actor_email=actor.email,
            details_json={
                "summary": f"Updated shared inbox config: provider={clean_provider}, address={clean_addr or '(unset)'}, host={clean_host}:{clean_port}, folder={clean_folder}."
            },
        )
    )
    db.commit()
    return RedirectResponse(url="/settings?msg=Email+integration+settings+saved.#email", status_code=303)


@app.post("/api/settings/email/test", dependencies=[Depends(require_csrf)])
def api_settings_test_email(
    _actor: AppUser = Depends(require_roles(UserRole.ADMIN)),
):
    import imaplib
    import ssl
    import certifi

    settings = get_settings()
    if not settings.imap_configured:
        return RedirectResponse(
            url="/settings?err="
            + quote_plus("Add IMAP_USERNAME and IMAP_PASSWORD in your environment to test live sync.")
            + "#email",
            status_code=303,
        )
    try:
        ctx = ssl.create_default_context(cafile=certifi.where())
        with imaplib.IMAP4_SSL(settings.imap_host, settings.imap_port, ssl_context=ctx, timeout=12) as client:
            client.login(settings.imap_username, settings.imap_password)
            client.noop()
    except Exception as exc:
        return RedirectResponse(
            url="/settings?err=" + quote_plus(f"Connection failed: {str(exc)[:140]}") + "#email",
            status_code=303,
        )
    return RedirectResponse(
        url="/settings?msg=" + quote_plus("Shared inbox connection verified.") + "#email",
        status_code=303,
    )


@app.get("/team", response_class=HTMLResponse)
def team_page(
    _user: AppUser = Depends(require_roles(UserRole.ADMIN)),
):
    return RedirectResponse(url="/settings#team", status_code=302)


@app.post("/api/team/add", dependencies=[Depends(require_csrf)])
def api_team_add(
    full_name: str = Form(...),
    email: str = Form(...),
    role: str = Form(...),
    in_round_robin_pool: bool = Form(False),
    actor: AppUser = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
):
    clean_email = email.strip().lower()
    if not clean_email or "@" not in clean_email:
        return RedirectResponse(url="/settings?err=Enter+a+valid+work+email+address.#team", status_code=303)
    exists = db.execute(select(AppUser).where(AppUser.email == clean_email)).scalar_one_or_none()
    if exists is not None:
        return RedirectResponse(url="/settings?err=A+team+member+with+that+email+already+exists.#team", status_code=303)
    new_role = UserRole(role).value
    u = AppUser(
        full_name=full_name.strip(),
        email=clean_email,
        role=new_role,
        is_active=True,
        in_round_robin_pool=in_round_robin_pool,
    )
    db.add(u)
    db.flush()
    db.add(
        AuditEvent(
            event_type="TEAM_ADDED",
            actor_user_id=actor.id,
            actor_email=actor.email,
            details_json={"summary": f"Added {u.full_name} ({u.email}) as {new_role}."},
        )
    )
    db.commit()
    return RedirectResponse(url="/settings?msg=Team+member+added.#team", status_code=303)


@app.post("/api/admin/users/{target_user_id}", dependencies=[Depends(require_csrf)])
def api_admin_update_user(
    target_user_id: uuid.UUID,
    role: str = Form(...),
    full_name: str = Form(""),
    email: str = Form(""),
    is_active: bool = Form(False),
    in_round_robin_pool: bool = Form(False),
    actor: AppUser = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
):
    target = db.get(AppUser, target_user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User not found.")
    new_role = UserRole(role).value

    # Safety rules (UI_FIXES_AND_SPEC.md T6)
    if target.role == UserRole.ADMIN.value and target.is_active and (not is_active or new_role != UserRole.ADMIN.value):
        other_admins = db.execute(
            select(func.count(AppUser.id)).where(
                AppUser.role == UserRole.ADMIN.value,
                AppUser.is_active.is_(True),
                AppUser.id != target.id,
            )
        ).scalar_one()
        if int(other_admins) == 0:
            return RedirectResponse(
                url="/settings?err=Cannot+remove+or+deactivate+the+last+active+Operations+Admin.#team",
                status_code=303,
            )

    if target.role == UserRole.CUO.value and target.is_active and (not is_active or new_role != UserRole.CUO.value):
        other_cuos = db.execute(
            select(func.count(AppUser.id)).where(
                AppUser.role == UserRole.CUO.value,
                AppUser.is_active.is_(True),
                AppUser.id != target.id,
            )
        ).scalar_one()
        if int(other_cuos) == 0:
            return RedirectResponse(
                url="/settings?err=Cannot+remove+or+deactivate+the+last+active+user+with+Above+%2450M+authority.#team",
                status_code=303,
            )

    clean_email = email.strip().lower()
    if clean_email and clean_email != target.email:
        if "@" not in clean_email:
            return RedirectResponse(url="/settings?err=Enter+a+valid+work+email+address.#team", status_code=303)
        dup = db.execute(
            select(AppUser.id).where(AppUser.email == clean_email, AppUser.id != target.id)
        ).first()
        if dup is not None:
            return RedirectResponse(
                url="/settings?err=Another+team+member+already+uses+that+email.#team",
                status_code=303,
            )
        target.email = clean_email
        if target.neon_auth_user_id:
            try:
                db.execute(
                    text('UPDATE neon_auth."user" SET email = :email, "updatedAt" = now() WHERE id::text = :uid'),
                    {"email": clean_email, "uid": target.neon_auth_user_id},
                )
            except Exception:
                pass

    if full_name.strip():
        target.full_name = full_name.strip()
        if target.neon_auth_user_id:
            try:
                db.execute(
                    text('UPDATE neon_auth."user" SET name = :name, "updatedAt" = now() WHERE id::text = :uid'),
                    {"name": target.full_name, "uid": target.neon_auth_user_id},
                )
            except Exception:
                pass

    target.role = new_role
    target.is_active = is_active
    target.in_round_robin_pool = in_round_robin_pool
    db.add(
        AuditEvent(
            event_type="TEAM_UPDATED",
            actor_user_id=actor.id,
            actor_email=actor.email,
            details_json={
                "summary": f"Updated {target.full_name} ({target.email}): role={new_role}, active={is_active}, rotation={in_round_robin_pool}."
            },
        )
    )
    db.commit()
    return RedirectResponse(url="/settings?msg=Team+member+updated.#team", status_code=303)


@app.get("/documents", response_class=HTMLResponse)
def documents_page(
    request: Request,
    doc: str = Query(""),
    user: AppUser = Depends(require_roles(UserRole.ADMIN, UserRole.CUO)),
    db: Session = Depends(get_db),
):
    guides = db.execute(select(AppetiteGuide).order_by(AppetiteGuide.created_at.desc())).scalars().all()
    docs: list[dict[str, Any]] = []
    for g in guides:
        docs.append(
            {
                "id": f"guide-{g.version}",
                "title": f"Property and GL appetite guide, version {g.version}",
                "doc_type": "Appetite guide",
                "version": g.version,
                "status": "Active" if g.is_active else "Archived",
                "updated_by": "Operations",
                "updated_at": g.created_at,
                "is_guide": True,
                "markdown": f"# {g.name}\n\nVersion: `{g.version}`\n\n```json\n{json.dumps(g.rules_json, indent=2)}\n```",
            }
        )

    for doc_id, title, doc_type, rel_path in [
        ("assumptions", "Assumptions and operational notes", "Assumptions", "CORRECTIONS.md"),
        ("how-it-works", "How this workbench works", "How this workbench works", "README.md"),
    ]:
        fpath = BASE_DIR / rel_path
        if fpath.exists():
            md_text = fpath.read_text(encoding="utf-8", errors="replace")
            docs.append(
                {
                    "id": doc_id,
                    "title": title,
                    "doc_type": doc_type,
                    "version": "1.0",
                    "status": "Active",
                    "updated_by": "Underwriting team",
                    "updated_at": None,
                    "is_guide": False,
                    "markdown": md_text,
                }
            )

    selected_doc = next((d for d in docs if d["id"] == doc), None) if doc else None
    selected_html = render_safe_markdown(selected_doc["markdown"]) if selected_doc else ""
    return templates.TemplateResponse(
        request,
        "documents.html",
        _base_ctx(request, user, docs=docs, selected_doc=selected_doc, selected_html=selected_html),
    )


@app.post("/api/admin/appetite-guides/{version}/activate", dependencies=[Depends(require_csrf)])
def api_admin_activate_guide(
    version: str,
    next_page: str = Form("", alias="next"),
    actor: AppUser = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
):
    target = db.execute(select(AppetiteGuide).where(AppetiteGuide.version == version)).scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=404, detail="Appetite guide version not found.")
    for g in db.execute(select(AppetiteGuide).where(AppetiteGuide.is_active.is_(True))).scalars().all():
        g.is_active = False
    db.flush()
    target.is_active = True
    db.add(
        AuditEvent(
            event_type="GUIDE_ACTIVATED",
            actor_user_id=actor.id,
            actor_email=actor.email,
            details_json={"version": version},
        )
    )
    db.commit()
    dest = "/settings" if next_page.strip() == "settings" else "/documents"
    anchor = "#appetite" if dest == "/settings" else ""
    return RedirectResponse(url=f"{dest}?msg=Activated+guide+{quote_plus(version)}.{anchor}", status_code=303)


def _split_csv_tokens(raw: str, *, upper: bool = False) -> list[str]:
    items = []
    for part in (raw or "").split(","):
        tok = part.strip()
        if not tok:
            continue
        if upper:
            tok = tok.upper()
        if tok not in items:
            items.append(tok)
    return items


@app.post("/api/admin/appetite-guides", dependencies=[Depends(require_csrf)])
def api_admin_create_guide(
    version: str = Form(...),
    name: str = Form(...),
    eligible_states: str = Form("OH, IN, MI, IL, PA"),
    refer_states: str = Form("FL, CA"),
    min_year_built: int = Form(1960),
    claim_threshold_usd: int = Form(100000),
    claim_lookback_years: int = Form(5),
    authority_underwriter_max_usd: int = Form(10000000),
    authority_senior_max_usd: int = Form(50000000),
    eligible_classes: str = Form(""),
    refer_classes: str = Form(""),
    excluded_classes: str = Form(""),
    open_file_cap: int = Form(8),
    actor: AppUser = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
):
    clean_ver = version.strip()[:32]
    clean_name = name.strip()[:120]
    if not clean_ver or not clean_name:
        return RedirectResponse(url="/settings?err=Version+and+title+are+required.#appetite", status_code=303)
    exists = db.execute(select(AppetiteGuide.id).where(AppetiteGuide.version == clean_ver)).first()
    if exists is not None:
        return RedirectResponse(
            url=f"/settings?err={quote_plus(f'Version {clean_ver} already exists. Use a new version number.')}#appetite",
            status_code=303,
        )
    if authority_underwriter_max_usd <= 0 or authority_senior_max_usd <= authority_underwriter_max_usd:
        return RedirectResponse(
            url="/settings?err=Senior+Underwriter+limit+must+be+greater+than+Underwriter+limit.#appetite",
            status_code=303,
        )

    current_active = db.execute(select(AppetiteGuide).where(AppetiteGuide.is_active.is_(True))).scalars().first()
    base_rules = dict(current_active.rules_json) if current_active and current_active.rules_json else {}

    new_rules = {
        "eligible_states": _split_csv_tokens(eligible_states, upper=True) or list(base_rules.get("eligible_states", [])),
        "refer_states": _split_csv_tokens(refer_states, upper=True),
        "min_year_built": int(min_year_built),
        "claim_threshold_usd": int(claim_threshold_usd),
        "claim_lookback_years": max(1, int(claim_lookback_years)),
        "authority_underwriter_max_usd": int(authority_underwriter_max_usd),
        "authority_senior_max_usd": int(authority_senior_max_usd),
        "eligible_classes": _split_csv_tokens(eligible_classes, upper=True) or list(base_rules.get("eligible_classes", [])),
        "refer_classes": _split_csv_tokens(refer_classes, upper=True) or list(base_rules.get("refer_classes", [])),
        "excluded_classes": _split_csv_tokens(excluded_classes, upper=True) or list(base_rules.get("excluded_classes", [])),
        "open_file_cap": max(1, int(open_file_cap)),
    }

    for g in db.execute(select(AppetiteGuide).where(AppetiteGuide.is_active.is_(True))).scalars().all():
        g.is_active = False
    db.flush()

    db.add(
        AppetiteGuide(
            version=clean_ver,
            name=clean_name,
            is_active=True,
            rules_json=new_rules,
        )
    )
    db.add(
        AuditEvent(
            event_type="GUIDE_ACTIVATED",
            actor_user_id=actor.id,
            actor_email=actor.email,
            details_json={"version": clean_ver, "name": clean_name},
        )
    )
    db.commit()
    return RedirectResponse(
        url=f"/settings?msg={quote_plus(f'Published and activated appetite guide {clean_ver}.')}#appetite",
        status_code=303,
    )


@app.post("/api/admin/appetite-guides/upload", dependencies=[Depends(require_csrf)])
async def api_admin_upload_guide(
    file: UploadFile = File(...),
    version_override: str = Form(""),
    actor: AppUser = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
):
    from app.services.agents import parse_appetite_guide_document

    orig_name = (file.filename or "appetite_guide.pdf").strip()
    lower_name = orig_name.lower()
    if not lower_name.endswith((".pdf", ".md", ".txt")):
        return RedirectResponse(
            url="/settings?err=Upload+a+PDF,+Markdown+(.md),+or+text+(.txt)+file.#appetite",
            status_code=303,
        )
    data = await file.read()
    if not data or len(data) > 10 * 1024 * 1024:
        return RedirectResponse(
            url="/settings?err=File+must+be+non-empty+and+under+10+MB.#appetite",
            status_code=303,
        )

    current_active = db.execute(select(AppetiteGuide).where(AppetiteGuide.is_active.is_(True))).scalars().first()
    base_rules = dict(current_active.rules_json) if current_active and current_active.rules_json else None

    try:
        parsed_ver, parsed_name, new_rules = parse_appetite_guide_document(
            db,
            filename=sanitize_filename(orig_name),
            content_bytes=data,
            mime_type=file.content_type or ("application/pdf" if lower_name.endswith(".pdf") else "text/plain"),
            base_rules=base_rules,
        )
    except Exception as exc:
        return RedirectResponse(
            url=f"/settings?err={quote_plus(f'Could not parse document with AI: {str(exc)[:160]}')}#appetite",
            status_code=303,
        )

    chosen_ver = (version_override.strip() or parsed_ver)[:32]
    if chosen_ver and chosen_ver[0].isdigit():
        chosen_ver = f"v{chosen_ver}"

    # Auto-bump suffix if this version already exists so uploads never fail unexpectedly
    existing_vers = {
        v for (v,) in db.execute(select(AppetiteGuide.version)).all()
    }
    final_ver = chosen_ver
    if final_ver in existing_vers:
        m = re.match(r"^(v?\d+)\.(\d+)$", chosen_ver, re.IGNORECASE)
        if m:
            major, minor = m.group(1), int(m.group(2))
            while f"{major}.{minor}" in existing_vers:
                minor += 1
            final_ver = f"{major}.{minor}"
        else:
            n = 2
            while f"{chosen_ver}-{n}"[:32] in existing_vers:
                n += 1
            final_ver = f"{chosen_ver}-{n}"[:32]

    for g in db.execute(select(AppetiteGuide).where(AppetiteGuide.is_active.is_(True))).scalars().all():
        g.is_active = False
    db.flush()

    db.add(
        AppetiteGuide(
            version=final_ver,
            name=parsed_name,
            is_active=True,
            rules_json=new_rules,
        )
    )
    db.add(
        AuditEvent(
            event_type="GUIDE_ACTIVATED",
            actor_user_id=actor.id,
            actor_email=actor.email,
            details_json={
                "version": final_ver,
                "name": parsed_name,
                "source_file": sanitize_filename(orig_name),
                "parsed_by": "AI",
            },
        )
    )
    db.commit()
    return RedirectResponse(
        url=f"/settings?msg={quote_plus(f'Parsed {sanitize_filename(orig_name)} and activated appetite guide {final_ver}.')}#appetite",
        status_code=303,
    )


@app.post("/api/admin/inbox/seed", dependencies=[Depends(require_csrf)])
def api_admin_seed_inbox(
    _user: AppUser = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
):
    added = seed_eval_inbox(db)
    noun = "sample email" if added == 1 else "sample emails"
    return RedirectResponse(url=f"/inbox?msg=Loaded+{added}+{noun}.", status_code=303)


@app.post("/api/admin/batches/run", dependencies=[Depends(require_csrf)])
def api_admin_run_batch(
    user: AppUser = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
):
    try:
        batch = run_batch_from_inbox(
            db,
            trigger_source="MANUAL",
            triggered_by=user,
            fetch_imap=True,
            auto_assign_assistants=True,
        )
    except ConflictError:
        return RedirectResponse(url="/inbox?err=A+batch+is+running.+Please+wait.", status_code=303)
    msg = quote_plus(
        f"Created {batch.submissions_created} (assigned to Assistants), duplicates {batch.emails_deduped}, failed {batch.submissions_failed}."
    )
    return RedirectResponse(url=f"/inbox?msg={msg}", status_code=303)


@app.post("/api/admin/sla-check", dependencies=[Depends(require_csrf)])
def api_admin_run_sla(
    user: AppUser = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
):
    stats = run_sla_check(db, actor=user)
    rem = stats["reminders_logged"]
    cls = stats["auto_closed"]
    msg = quote_plus(
        f"Follow-up check complete: {rem} {'reminder' if rem == 1 else 'reminders'}, {cls} closed."
    )
    return RedirectResponse(url=f"/inbox?msg={msg}", status_code=303)


@app.post("/api/admin/batches/{batch_id}/approve-assignments", dependencies=[Depends(require_csrf)])
async def api_admin_approve_batch(
    batch_id: uuid.UUID,
    request: Request,
    user: AppUser = Depends(require_roles(UserRole.ADMIN, UserRole.CUO, UserRole.SENIOR_UNDERWRITER, UserRole.ASSISTANT)),
    db: Session = Depends(get_db),
):
    batch = db.get(BatchRun, batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="Batch not found.")
    form = await request.form()
    expected_version = int(form.get("expected_version", batch.version))
    overrides: dict[str, str] = {}
    for k, v in form.items():
        if k.startswith("override_") and str(v).strip():
            overrides[k[len("override_") :]] = str(v).strip()
    try:
        res = gate_g0_approve_batch(db, batch, expected_version, user, overrides=overrides)
    except (ConflictError, DomainRuleError, ValueError) as exc:
        raise _handle_rule_err(exc) from exc
    a_cnt = res["assigned_count"]
    d_cnt = len(res["digests"])
    msg = quote_plus(
        f"Approved {a_cnt} {'assignment' if a_cnt == 1 else 'assignments'}. Sent {d_cnt} {'digest' if d_cnt == 1 else 'digests'}."
    )
    return RedirectResponse(url=f"/inbox?msg={msg}", status_code=303)


def _cron_batch_bg() -> None:
    with get_session_factory()() as db:
        run_batch_from_inbox(
            db,
            trigger_source="CRON",
            triggered_by=None,
            fetch_imap=True,
            auto_assign_assistants=True,
        )


@app.post("/api/cron/nightly-batch", status_code=202)
def api_cron_nightly_batch(
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    _verify_cron_token(request)
    from datetime import timedelta

    cutoff = datetime.now(timezone.utc) - timedelta(minutes=15)
    running = db.execute(
        select(BatchRun.id).where(BatchRun.status == "RUNNING", BatchRun.started_at >= cutoff)
    ).first()
    if running is not None:
        raise HTTPException(status_code=409, detail="Batch already RUNNING within last 15 minutes.")
    background_tasks.add_task(_cron_batch_bg)
    return {"accepted": True, "status": "QUEUED"}


@app.get("/api/cron/nightly-batch/{batch_id}")
def api_cron_batch_status(
    batch_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
):
    # Accept either Bearer CRON_TOKEN or authenticated ADMIN.
    authorized = False
    try:
        _verify_cron_token(request)
        authorized = True
    except HTTPException:
        pass
    if not authorized:
        u = _try_get_user(request, db)
        if u is None or u.role != UserRole.ADMIN.value:
            raise HTTPException(status_code=401, detail="Unauthorized.")
    batch = db.get(BatchRun, batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="Batch run not found.")
    return {
        "id": str(batch.id),
        "status": batch.status,
        "emails_scanned": batch.emails_scanned,
        "emails_deduped": batch.emails_deduped,
        "submissions_created": batch.submissions_created,
        "submissions_failed": batch.submissions_failed,
        "broker_reminders_logged": batch.broker_reminders_logged,
        "broker_auto_closed": batch.broker_auto_closed,
    }
