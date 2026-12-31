"""FastAPI application for Tarnfield Commercial Insurance — AI Underwriting Intake & Triage Workbench."""

from __future__ import annotations

from contextlib import asynccontextmanager
import csv
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import random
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
from app.models import (
    AppetiteEvaluation,
    AppetiteGuide,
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

from app.presentation import batch_status_label, register_template_helpers
from urllib.parse import quote_plus

APP_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(APP_DIR / "templates"))
templates.env.autoescape = True
register_template_helpers(templates.env)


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


app = FastAPI(title="Tarnfield Underwriting Triage Workbench", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")


def _try_get_user(request: Request, db: Session) -> AppUser | None:
    try:
        return get_current_user(request, db)
    except HTTPException:
        return None


def _base_ctx(request: Request, user: AppUser | None, **extra: Any) -> dict[str, Any]:
    ctx: dict[str, Any] = {
        "request": request,
        "user": user,
        "email_enabled": get_settings().email_enabled,
        "open_file_cap": OPEN_FILE_CAP,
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
    if _try_get_user(request, db) is not None:
        return RedirectResponse(url="/dashboard", status_code=302)
    return templates.TemplateResponse(
        request,
        "login.html",
        _base_ctx(request, None, demo_users=SEED_USERS, error=request.query_params.get("error")),
    )


@app.post("/auth/login")
async def auth_login(
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    token, user_info = await neon_auth_sign_in(email.strip().lower(), password)
    claims = verify_neon_auth_jwt(token)
    sub = str(claims.get("sub") or user_info.get("id") or "")
    normalized_email = str(claims.get("email") or email).strip().lower()

    user = db.execute(select(AppUser).where(AppUser.email == normalized_email)).scalar_one_or_none()
    if user is None:
        raise HTTPException(
            status_code=403,
            detail="Account authenticated with Neon Auth but not provisioned in Tarnfield app_users.",
        )
    if sub and not user.neon_auth_user_id:
        user.neon_auth_user_id = sub
        db.commit()

    csrf_token = generate_csrf_token(str(user.id)) if settings.app_session_secret else secrets.token_hex(16)
    resp = RedirectResponse(url="/dashboard", status_code=302)
    resp.set_cookie(
        SESSION_COOKIE_NAME,
        token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    resp.set_cookie(
        CSRF_COOKIE_NAME,
        csrf_token,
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


@app.get("/")
def root(request: Request, db: Session = Depends(get_db)):
    if _try_get_user(request, db) is None:
        return RedirectResponse(url="/login", status_code=302)
    return RedirectResponse(url="/dashboard", status_code=302)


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
    return templates.TemplateResponse(
        request,
        "outbox.html",
        _base_ctx(request, user, entries=entries),
    )


# ---------------------------------------------------------------------------
# Dashboard & Submission Pages
# ---------------------------------------------------------------------------

@app.get("/dashboard", response_class=HTMLResponse)
def dashboard_page(
    request: Request,
    status_filter: str | None = Query(None, alias="status"),
    user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    stage_counts_rows = db.execute(
        select(Submission.status, func.count(Submission.id)).group_by(Submission.status)
    ).all()
    stage_counts = {s: int(c) for s, c in stage_counts_rows}

    avg_stage_rows = db.execute(
        select(StageHistory.to_status, func.avg(StageHistory.duration_seconds))
        .where(StageHistory.duration_seconds.is_not(None))
        .group_by(StageHistory.to_status)
    ).all()
    avg_stage_minutes = {s: round(float(avg or 0) / 60.0, 1) for s, avg in avg_stage_rows}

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
    submissions = db.execute(sub_stmt.limit(100)).scalars().all()

    users_map = {u.id: u for u in db.execute(select(AppUser)).scalars().all()}
    now = datetime.now(timezone.utc)
    queue_rows = []
    waiting_rows = []
    for sub in submissions:
        ext = get_current_extraction(db, sub.id)
        app_eval = get_current_appetite(db, sub.id)
        elapsed_wd = (
            working_days_elapsed(sub.broker_request_sent_at, now)
            if sub.broker_request_sent_at
            else None
        )
        row = {
            "sub": sub,
            "insured_name": ext.insured_name if ext else None,
            "tiv": float(ext.total_insured_value_usd) if ext and ext.total_insured_value_usd is not None else None,
            "appetite": app_eval.result if app_eval else None,
            "assignee": users_map.get(sub.assigned_to_user_id),
            "elapsed_wd": elapsed_wd,
        }
        queue_rows.append(row)
        if sub.status == SubmissionStatus.WAITING_ON_BROKER.value:
            waiting_rows.append(row)

    return templates.TemplateResponse(
        request,
        "dashboard.html",
        _base_ctx(
            request,
            user,
            stage_counts=stage_counts,
            avg_stage_minutes=avg_stage_minutes,
            open_by_uw=open_by_uw_rows,
            queue_rows=queue_rows,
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
    return RedirectResponse(url=f"/submissions/{sub.id}", status_code=303)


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
            open_discs=open_discrepancies(ext.discrepancies_json if ext else []),
            business_classes=[c.value for c in CanonicalBusinessClass],
            decline_codes=[c.value for c in DeclineReasonCode],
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
        gate_g3_send_broker_request(db, sub, expected_version, user, subject, body)
    except (ConflictError, DomainRuleError, ValueError) as exc:
        raise _handle_rule_err(exc) from exc
    return RedirectResponse(url=f"/submissions/{sub_id}?msg=Follow-up+logged+(simulated)", status_code=303)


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


@app.get("/audit", response_class=HTMLResponse)
def audit_page(
    request: Request,
    sample_size: str | None = Query(None),
    seed: str | None = Query(None),
    user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    parsed_sample_size = _parse_optional_int(sample_size, "sample_size")
    parsed_seed = _parse_optional_int(seed, "seed")
    all_records = db.execute(select(AuditRecord).order_by(AuditRecord.decided_at.desc())).scalars().all()
    if parsed_sample_size is not None and parsed_sample_size > 0:
        n = min(parsed_sample_size, 50, len(all_records))
        rng = random.Random(parsed_seed) if parsed_seed is not None else random.SystemRandom()
        records = rng.sample(all_records, n) if n else []
        sample_ids = ",".join(str(r.id) for r in records)
    else:
        records = all_records
        sample_ids = ""
    return templates.TemplateResponse(
        request,
        "audit.html",
        _base_ctx(
            request,
            user,
            records=records,
            sample_size=parsed_sample_size,
            seed=parsed_seed,
            sample_ids=sample_ids,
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


def _filtered_audit_rows(db: Session, ids: str | None) -> list[AuditRecord]:
    stmt = select(AuditRecord).order_by(AuditRecord.decided_at.desc())
    if ids:
        id_list = [uuid.UUID(i.strip()) for i in ids.split(",") if i.strip()]
        stmt = stmt.where(AuditRecord.id.in_(id_list))
    return db.execute(stmt).scalars().all()


@app.get("/api/audit/export.csv")
def api_audit_export_csv(
    ids: str | None = Query(None),
    _user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = _filtered_audit_rows(db, ids)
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
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="tarnfield_audit.csv"'},
    )


@app.get("/api/audit/export.json")
def api_audit_export_json(
    ids: str | None = Query(None),
    _user: AppUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = _filtered_audit_rows(db, ids)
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
    return Response(
        content=json.dumps(payload, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="tarnfield_audit.json"'},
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
    return templates.TemplateResponse(
        request,
        "evaluation.html",
        _base_ctx(request, user, run=latest_run, results=results),
    )


@app.post("/api/evaluation/run", dependencies=[Depends(require_csrf)])
def api_run_evaluation(
    user: AppUser = Depends(require_roles(UserRole.ADMIN, UserRole.CUO)),
    db: Session = Depends(get_db),
):
    from scripts.run_eval import execute_evaluation_run

    execute_evaluation_run(db=db, run_by_user_id=user.id)
    return RedirectResponse(url="/evaluation", status_code=303)


# ---------------------------------------------------------------------------
# Admin & Cron Batch Endpoints (CORRECTIONS.md #11, #20, #21)
# ---------------------------------------------------------------------------

@app.get("/admin", response_class=HTMLResponse)
def admin_page(
    request: Request,
    user: AppUser = Depends(require_roles(UserRole.ADMIN, UserRole.CUO, UserRole.SENIOR_UNDERWRITER)),
    db: Session = Depends(get_db),
):
    users = db.execute(select(AppUser).order_by(AppUser.role, AppUser.full_name)).scalars().all()
    guides = db.execute(select(AppetiteGuide).order_by(AppetiteGuide.version)).scalars().all()
    batches = db.execute(select(BatchRun).order_by(BatchRun.started_at.desc()).limit(20)).scalars().all()
    pending_batch = db.execute(
        select(BatchRun)
        .where(BatchRun.status == "PENDING_ASSIGNMENT_APPROVAL")
        .order_by(BatchRun.started_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    pending_subs = []
    if pending_batch is not None:
        pending_subs = db.execute(
            select(Submission).where(
                Submission.batch_run_id == pending_batch.id,
                Submission.status == SubmissionStatus.ASSIGNMENT_PENDING.value,
            )
        ).scalars().all()
    inbox_count = db.execute(select(func.count(InboxMessage.id))).scalar_one()
    outbox_count = db.execute(select(func.count(OutboxEntry.id))).scalar_one()
    uw_users = [u for u in users if u.role in {"UNDERWRITER", "SENIOR_UNDERWRITER", "CUO"} and u.is_active]
    users_map = {u.id: u for u in users}
    pending_meta = {sub.id: get_current_extraction(db, sub.id) for sub in pending_subs}

    return templates.TemplateResponse(
        request,
        "admin.html",
        _base_ctx(
            request,
            user,
            users=users,
            users_map=users_map,
            uw_users=uw_users,
            guides=guides,
            batches=batches,
            pending_batch=pending_batch,
            pending_subs=pending_subs,
            pending_meta=pending_meta,
            inbox_count=int(inbox_count),
            outbox_count=int(outbox_count),
            all_roles=[r.value for r in UserRole],
            msg=request.query_params.get("msg"),
        ),
    )


@app.post("/api/admin/users/{target_user_id}", dependencies=[Depends(require_csrf)])
def api_admin_update_user(
    target_user_id: uuid.UUID,
    role: str = Form(...),
    is_active: bool = Form(False),
    in_round_robin_pool: bool = Form(False),
    _user: AppUser = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
):
    target = db.get(AppUser, target_user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="User not found.")
    target.role = UserRole(role).value
    target.is_active = is_active
    target.in_round_robin_pool = in_round_robin_pool
    db.commit()
    return RedirectResponse(url="/admin?msg=Team+member+updated", status_code=303)


@app.post("/api/admin/appetite-guides/{version}/activate", dependencies=[Depends(require_csrf)])
def api_admin_activate_guide(
    version: str,
    _user: AppUser = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
):
    target = db.execute(select(AppetiteGuide).where(AppetiteGuide.version == version)).scalar_one_or_none()
    if target is None:
        raise HTTPException(status_code=404, detail="Appetite guide version not found.")
    for g in db.execute(select(AppetiteGuide).where(AppetiteGuide.is_active.is_(True))).scalars().all():
        g.is_active = False
    db.flush()
    target.is_active = True
    db.commit()
    return RedirectResponse(url=f"/admin?msg=Activated+eligibility+guide+{quote_plus(version)}", status_code=303)


@app.post("/api/admin/inbox/seed", dependencies=[Depends(require_csrf)])
def api_admin_seed_inbox(
    _user: AppUser = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
):
    added = seed_eval_inbox(db)
    return RedirectResponse(url=f"/admin?msg=Added+{added}+sample+file(s)+to+the+intake+inbox", status_code=303)


@app.post("/api/admin/batches/run", dependencies=[Depends(require_csrf)])
def api_admin_run_batch(
    user: AppUser = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
):
    try:
        batch = run_batch_from_inbox(db, trigger_source="MANUAL", triggered_by=user)
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    status_text = quote_plus(batch_status_label(batch.status))
    return RedirectResponse(
        url=f"/admin?msg=Batch+finished:+{status_text}+({batch.submissions_created}+new+file(s))",
        status_code=303,
    )


@app.post("/api/admin/sla-check", dependencies=[Depends(require_csrf)])
def api_admin_run_sla(
    user: AppUser = Depends(require_roles(UserRole.ADMIN)),
    db: Session = Depends(get_db),
):
    stats = run_sla_check(db, actor=user)
    return RedirectResponse(
        url=f"/admin?msg=Follow-up+deadline+check+complete:+{stats['reminders_logged']}+reminder(s),+{stats['auto_closed']}+closed",
        status_code=303,
    )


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
    return RedirectResponse(
        url=f"/admin?msg=Approved+{res['assigned_count']}+assignment(s);+{len(res['digests'])}+summary+notification(s)+saved+to+the+outbox",
        status_code=303,
    )


def _cron_batch_bg() -> None:
    with get_session_factory()() as db:
        run_batch_from_inbox(db, trigger_source="CRON", triggered_by=None)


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
