"""Submission pipeline, Gates G0-G5, optimistic locking, SLA check, and demo batch runner."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import time
from typing import Any
import uuid

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session, load_only

from app.domain.constants import (
    OPEN_FILE_CAP,
    OPEN_STATUSES,
    TERMINAL_STATUSES,
    DecisionType,
    GateName,
    NotificationKind,
    SubmissionStatus,
    UserRole,
)
from app.domain.rules import (
    DomainRuleError,
    PoolCandidate,
    StateTransitionError,
    can_leave_extraction_review,
    check_override_authority,
    compute_authority_tier,
    evaluate_appetite,
    post_extraction_verify,
    propose_assignee,
    resolve_discrepancy,
    validate_decision,
    validate_state_transition,
    working_days_elapsed,
)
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
    ExtractionResult,
    GateApproval,
    InboxAttachment,
    InboxMessage,
    PolicySystemRecord,
    StageHistory,
    Submission,
    SubmissionFile,
    SubmissionLocation,
)
from app.config import get_settings
from app.services.agents import (
    APPETITE_AGENT_VERSION,
    COMPLETENESS_AGENT_VERSION,
    EXTRACTION_AGENT_VERSION,
    QuotaExceededError,
    classify_inbox_email,
    run_appetite_rationale,
    run_completeness_agent,
    run_extraction_agent,
)
from app.services.email_service import fetch_shared_inbox, send_broker_smtp_email
from app.services.notifications import send_email
from app.services.preprocessing import (
    compute_sha256,
    guess_doc_category,
    preprocess_document,
    sanitize_filename,
)

ROOT_DIR = Path(__file__).resolve().parent.parent.parent


class ConflictError(Exception):
    """HTTP 409 conflict (optimistic lock failure, invalid state transition, or concurrent batch)."""


def next_submission_reference(db: Session) -> str:
    n = db.execute(text("SELECT nextval('submission_ref_seq')")).scalar_one()
    return f"SUB-2027-{int(n):04d}"


def next_policy_stub_reference(db: Session) -> str:
    n = db.execute(text("SELECT nextval('policy_stub_ref_seq')")).scalar_one()
    return f"TCI-POL-2027-{int(n):04d}"


def get_active_guide(db: Session) -> AppetiteGuide:
    guide = db.execute(
        select(AppetiteGuide).where(AppetiteGuide.is_active.is_(True))
    ).scalar_one_or_none()
    if guide is None:
        raise RuntimeError("No active appetite guide found. Run seed_initial_data().")
    return guide


def get_current_extraction(db: Session, sub_id: uuid.UUID) -> ExtractionResult | None:
    return db.execute(
        select(ExtractionResult).where(
            ExtractionResult.submission_id == sub_id,
            ExtractionResult.is_current.is_(True),
        )
    ).scalar_one_or_none()


def get_current_appetite(db: Session, sub_id: uuid.UUID) -> AppetiteEvaluation | None:
    return db.execute(
        select(AppetiteEvaluation).where(
            AppetiteEvaluation.submission_id == sub_id,
            AppetiteEvaluation.is_current.is_(True),
        )
    ).scalar_one_or_none()


def get_current_completeness(db: Session, sub_id: uuid.UUID) -> CompletenessCheck | None:
    return db.execute(
        select(CompletenessCheck).where(
            CompletenessCheck.submission_id == sub_id,
            CompletenessCheck.is_current.is_(True),
        )
    ).scalar_one_or_none()


def has_gate_approval(db: Session, sub_id: uuid.UUID, gate_name: GateName) -> bool:
    row = db.execute(
        select(GateApproval.id).where(
            GateApproval.submission_id == sub_id,
            GateApproval.gate_name == gate_name.value,
        )
    ).first()
    return row is not None


def _extraction_to_dict(ext: ExtractionResult) -> dict[str, Any]:
    return {
        "insured_name": ext.insured_name,
        "business_description": ext.business_description,
        "canonical_business_class": ext.canonical_business_class,
        "total_insured_value_usd": float(ext.total_insured_value_usd)
        if ext.total_insured_value_usd is not None
        else None,
        "effective_date": ext.effective_date.isoformat() if ext.effective_date else None,
        "earliest_year_built": ext.earliest_year_built,
        "claims_json": list(ext.claims_json or []),
        "citations_json": dict(ext.citations_json or {}),
        "missing_fields": list(ext.missing_fields_json or []),
        "discrepancies": list(ext.discrepancies_json or []),
        "locations": [
            {
                "location_number": loc.location_number,
                "address": loc.address,
                "state_code": loc.state_code.strip() if loc.state_code else None,
                "building_value_usd": float(loc.building_value_usd)
                if loc.building_value_usd is not None
                else None,
                "contents_value_usd": float(loc.contents_value_usd)
                if loc.contents_value_usd is not None
                else None,
                "bi_value_usd": float(loc.bi_value_usd) if loc.bi_value_usd is not None else None,
                "total_location_value_usd": float(loc.total_location_value_usd)
                if loc.total_location_value_usd is not None
                else None,
                "year_built": loc.year_built,
                "construction_type": loc.construction_type,
                "citation_ref": loc.citation_ref,
            }
            for loc in sorted(ext.locations, key=lambda l: l.location_number)
        ],
    }


def _bump_submission_version(db: Session, sub: Submission, expected_version: int) -> None:
    """Optimistic concurrency check (CORRECTIONS.md #10)."""
    res = db.execute(
        update(Submission)
        .where(Submission.id == sub.id, Submission.version == expected_version)
        .values(version=expected_version + 1, updated_at=func.now())
    )
    if res.rowcount != 1:
        raise ConflictError(
            "This submission was modified by another user or process. Please refresh and try again."
        )
    sub.version = expected_version + 1


def _bump_batch_version(db: Session, batch: BatchRun, expected_version: int) -> None:
    res = db.execute(
        update(BatchRun)
        .where(BatchRun.id == batch.id, BatchRun.version == expected_version)
        .values(version=expected_version + 1)
    )
    if res.rowcount != 1:
        raise ConflictError(
            "This batch run was modified by another user. Please refresh and try again."
        )
    batch.version = expected_version + 1


def _record_stage_history(
    db: Session,
    sub: Submission,
    to_status: str,
    actor_id: uuid.UUID | None,
    *,
    allow_same_for_escalation: bool = False,
) -> None:
    now = datetime.now(timezone.utc)
    prev = db.execute(
        select(StageHistory)
        .where(StageHistory.submission_id == sub.id, StageHistory.exited_at.is_(None))
        .order_by(StageHistory.entered_at.desc())
    ).scalars().first()
    if prev is not None:
        prev.exited_at = now
        prev.duration_seconds = max(0, int((now - prev.entered_at).total_seconds()))

    db.add(
        StageHistory(
            submission_id=sub.id,
            from_status=sub.status,
            to_status=to_status,
            changed_by_user_id=actor_id,
            entered_at=now,
        )
    )
    if not allow_same_for_escalation:
        sub.status = to_status
    sub.current_stage_entered_at = now


def transition_submission(
    db: Session,
    sub: Submission,
    target_status: str,
    actor_id: uuid.UUID | None,
) -> None:
    """Centralized transition validator (raises ConflictError -> HTTP 409)."""
    try:
        validate_state_transition(sub.status, target_status)
    except StateTransitionError as exc:
        raise ConflictError(str(exc)) from exc
    _record_stage_history(db, sub, target_status, actor_id)


def find_duplicate_submission(
    db: Session,
    email_message_id: str | None,
    attachment_hashes: list[str],
) -> tuple[Submission | None, str | None]:
    """Check duplicate by Message-ID OR any attachment SHA-256 hash (CORRECTIONS.md #9)."""
    if email_message_id:
        existing = db.execute(
            select(Submission).where(Submission.email_message_id == email_message_id)
        ).scalar_one_or_none()
        if existing is not None:
            return existing, f"Duplicate Message-ID ({email_message_id})"

    for h in attachment_hashes:
        row = db.execute(
            select(Submission)
            .join(SubmissionFile, SubmissionFile.submission_id == Submission.id)
            .where(SubmissionFile.sha256_hash == h)
            .limit(1)
        ).scalar_one_or_none()
        if row is not None:
            return row, f"Duplicate attachment SHA-256 ({h[:12]}...)"

    return None, None


def load_pool_candidates(db: Session) -> list[PoolCandidate]:
    open_status_values = [s.value for s in OPEN_STATUSES]
    counts_rows = db.execute(
        select(Submission.assigned_to_user_id, func.count(Submission.id))
        .where(
            Submission.assigned_to_user_id.is_not(None),
            Submission.status.in_(open_status_values),
        )
        .group_by(Submission.assigned_to_user_id)
    ).all()
    open_counts = {str(uid): int(cnt) for uid, cnt in counts_rows if uid is not None}

    users = db.execute(
        select(AppUser).where(
            AppUser.role.in_(
                [
                    UserRole.UNDERWRITER.value,
                    UserRole.SENIOR_UNDERWRITER.value,
                    UserRole.CUO.value,
                ]
            )
        )
    ).scalars().all()
    return [
        PoolCandidate(
            id=str(u.id),
            role=u.role,
            is_active=u.is_active,
            in_round_robin_pool=u.in_round_robin_pool,
            open_count=open_counts.get(str(u.id), 0),
            last_assigned_at=u.last_assigned_at,
        )
        for u in users
    ]


def pick_next_assistant(
    db: Session,
    batch_counts: dict[str, int] | None = None,
) -> AppUser | None:
    """Pick the least-loaded, least-recently-assigned active Underwriting Assistant."""
    open_status_values = [s.value for s in OPEN_STATUSES]
    counts_rows = db.execute(
        select(Submission.assigned_to_user_id, func.count(Submission.id))
        .where(
            Submission.assigned_to_user_id.is_not(None),
            Submission.status.in_(open_status_values),
        )
        .group_by(Submission.assigned_to_user_id)
    ).all()
    open_counts = {str(uid): int(cnt) for uid, cnt in counts_rows if uid is not None}
    extra = batch_counts or {}

    assistants = db.execute(
        select(AppUser).where(
            AppUser.role == UserRole.ASSISTANT.value,
            AppUser.is_active.is_(True),
        )
    ).scalars().all()
    if not assistants:
        return None

    def _sort_key(u: AppUser) -> tuple[int, int, float, str]:
        uid = str(u.id)
        load = open_counts.get(uid, 0) + extra.get(uid, 0)
        ts_flag = 0 if u.last_assigned_at is None else 1
        ts_val = 0.0 if u.last_assigned_at is None else u.last_assigned_at.timestamp()
        return (load, ts_flag, ts_val, uid)

    assistants.sort(key=_sort_key)
    return assistants[0]


def _persist_extraction_and_downstream(
    *,
    db: Session,
    sub: Submission,
    extracted_dict: dict[str, Any],
    source_type: str,
    model_name: str,
    agent_version: str,
    edited_by_user_id: uuid.UUID | None = None,
    use_llm_for_draft: bool = False,
    batch_proposed_counts: dict[str, int] | None = None,
) -> tuple[ExtractionResult, AppetiteEvaluation, CompletenessCheck]:
    # Deactivate prior current records
    prev_ext = get_current_extraction(db, sub.id)
    next_version = (prev_ext.version + 1) if prev_ext else 1
    if prev_ext is not None:
        prev_ext.is_current = False
        db.flush()

    eff_date = None
    raw_eff = extracted_dict.get("effective_date")
    if isinstance(raw_eff, date):
        eff_date = raw_eff
    elif isinstance(raw_eff, str) and raw_eff:
        try:
            eff_date = date.fromisoformat(raw_eff[:10])
        except ValueError:
            eff_date = None

    ext = ExtractionResult(
        submission_id=sub.id,
        version=next_version,
        is_current=True,
        source_type=source_type,
        insured_name=extracted_dict.get("insured_name"),
        business_description=extracted_dict.get("business_description"),
        canonical_business_class=extracted_dict.get("canonical_business_class"),
        total_insured_value_usd=Decimal(str(extracted_dict["total_insured_value_usd"]))
        if extracted_dict.get("total_insured_value_usd") is not None
        else None,
        effective_date=eff_date,
        earliest_year_built=int(extracted_dict["earliest_year_built"])
        if extracted_dict.get("earliest_year_built") is not None
        else None,
        claims_json=list(extracted_dict.get("claims_json") or []),
        citations_json=dict(extracted_dict.get("citations_json") or {}),
        missing_fields_json=list(extracted_dict.get("missing_fields") or []),
        discrepancies_json=list(extracted_dict.get("discrepancies") or []),
        raw_agent_output_json=extracted_dict.get("raw_agent_output_json"),
        agent_version=agent_version,
        model_name=model_name,
        edited_by_user_id=edited_by_user_id,
    )
    db.add(ext)
    db.flush()

    for idx, loc in enumerate(extracted_dict.get("locations") or [], start=1):
        st = (loc.get("state_code") or "").strip().upper()[:2] or None
        db.add(
            SubmissionLocation(
                extraction_result_id=ext.id,
                location_number=int(loc.get("location_number") or idx),
                address=loc.get("address"),
                state_code=st,
                building_value_usd=Decimal(str(loc["building_value_usd"]))
                if loc.get("building_value_usd") is not None
                else None,
                contents_value_usd=Decimal(str(loc["contents_value_usd"]))
                if loc.get("contents_value_usd") is not None
                else None,
                bi_value_usd=Decimal(str(loc["bi_value_usd"]))
                if loc.get("bi_value_usd") is not None
                else None,
                total_location_value_usd=Decimal(str(loc["total_location_value_usd"]))
                if loc.get("total_location_value_usd") is not None
                else None,
                year_built=int(loc["year_built"]) if loc.get("year_built") is not None else None,
                construction_type=loc.get("construction_type"),
                citation_ref=loc.get("citation_ref"),
            )
        )
    db.flush()

    # Deterministic Appetite Engine v1.0
    prev_app = get_current_appetite(db, sub.id)
    if prev_app is not None:
        prev_app.is_current = False
        db.flush()

    guide = get_active_guide(db)
    app_det = evaluate_appetite(extracted_dict, guide.rules_json)
    rationale, app_model = run_appetite_rationale(
        db=db,
        submission_id=sub.id,
        appetite_result=app_det,
        extraction=extracted_dict,
        use_llm=use_llm_for_draft,
    )
    app_eval = AppetiteEvaluation(
        submission_id=sub.id,
        extraction_result_id=ext.id,
        appetite_guide_id=guide.id,
        appetite_guide_version=guide.version,
        is_current=True,
        result=app_det["result"],
        recommended_action=app_det["recommended_action"],
        rules_applied_json=app_det["rules_applied_json"],
        rationale=rationale,
        agent_version=APPETITE_AGENT_VERSION,
        model_name=app_model,
    )
    db.add(app_eval)
    db.flush()

    # Completeness check + broker draft
    prev_comp = get_current_completeness(db, sub.id)
    if prev_comp is not None:
        prev_comp.is_current = False
        db.flush()

    comp_data, comp_model = run_completeness_agent(
        db=db,
        submission_id=sub.id,
        reference_code=sub.reference_code,
        broker_name=sub.broker_name,
        insured_name=ext.insured_name,
        extraction=extracted_dict,
        appetite_result=app_eval.result,
        use_llm=use_llm_for_draft,
    )
    comp = CompletenessCheck(
        submission_id=sub.id,
        extraction_result_id=ext.id,
        is_current=True,
        is_complete=comp_data["is_complete"],
        blocks_quote=comp_data["blocks_quote"],
        gaps_json=comp_data["gaps_json"],
        draft_subject=comp_data["draft_subject"],
        draft_body=comp_data["draft_body"],
        agent_version=COMPLETENESS_AGENT_VERSION,
        model_name=comp_model,
    )
    db.add(comp)
    db.flush()

    # Authority tier & round-robin proposal (if not yet assigned)
    tier = compute_authority_tier(extracted_dict.get("total_insured_value_usd"), app_eval.result)
    sub.required_authority_level = tier
    if sub.assigned_to_user_id is None:
        candidates = load_pool_candidates(db)
        proposed_id, saturated, _manual = propose_assignee(
            candidates,
            tier,
            batch_proposed_counts=batch_proposed_counts,
            open_file_cap=OPEN_FILE_CAP,
        )
        sub.proposed_assignee_id = uuid.UUID(proposed_id) if proposed_id else None
        sub.pool_saturated_at_proposal = saturated
        if batch_proposed_counts is not None and proposed_id is not None:
            batch_proposed_counts[proposed_id] = batch_proposed_counts.get(proposed_id, 0) + 1

    return ext, app_eval, comp


def run_submission_pipeline(
    db: Session,
    sub: Submission,
    *,
    actor_id: uuid.UUID | None = None,
    use_llm_for_draft: bool = False,
    batch_proposed_counts: dict[str, int] | None = None,
) -> Submission:
    """Preprocess files, run Agent 1 -> Appetite -> Completeness -> Round-Robin proposal."""
    files = db.execute(
        select(SubmissionFile).where(SubmissionFile.submission_id == sub.id)
    ).scalars().all()

    docs = []
    for f in files:
        doc = preprocess_document(f.filename, f.mime_type, f.file_bytes)
        f.is_scanned_pdf = doc.is_scanned_pdf
        docs.append(doc)
    db.flush()

    try:
        extracted_dict, model_name, _latency = run_extraction_agent(
            db=db,
            submission_id=sub.id,
            docs=docs,
            cover_note_text=sub.email_body_text,
        )
    except QuotaExceededError:
        sub.extraction_failure_reason = "QUOTA"
        if sub.status == SubmissionStatus.INGESTED.value:
            transition_submission(db, sub, SubmissionStatus.EXTRACTION_FAILED.value, actor_id)
        db.flush()
        return sub
    except Exception:
        sub.extraction_failure_reason = "ERROR"
        if sub.status == SubmissionStatus.INGESTED.value:
            transition_submission(db, sub, SubmissionStatus.EXTRACTION_FAILED.value, actor_id)
        db.flush()
        return sub

    sub.extraction_failure_reason = None
    _persist_extraction_and_downstream(
        db=db,
        sub=sub,
        extracted_dict=extracted_dict,
        source_type="AI_AGENT",
        model_name=model_name,
        agent_version=EXTRACTION_AGENT_VERSION,
        edited_by_user_id=actor_id,
        use_llm_for_draft=use_llm_for_draft,
        batch_proposed_counts=batch_proposed_counts,
    )
    if sub.status == SubmissionStatus.INGESTED.value:
        transition_submission(db, sub, SubmissionStatus.ASSIGNMENT_PENDING.value, actor_id)
    db.flush()
    return sub


def save_manual_extraction_fallback(
    db: Session,
    sub: Submission,
    expected_version: int,
    actor: AppUser,
    payload: dict[str, Any],
) -> Submission:
    """Manual fallback when Gemini fails / hits quota."""
    _bump_submission_version(db, sub, expected_version)
    verified = post_extraction_verify(payload)
    _persist_extraction_and_downstream(
        db=db,
        sub=sub,
        extracted_dict=verified,
        source_type="MANUAL_FALLBACK",
        model_name="MANUAL_FALLBACK",
        agent_version="manual-v1.0",
        edited_by_user_id=actor.id,
    )
    sub.extraction_failure_reason = None
    transition_submission(db, sub, SubmissionStatus.ASSIGNMENT_PENDING.value, actor.id)
    db.commit()
    return sub


def gate_g0_assign_single(
    db: Session,
    sub: Submission,
    expected_version: int,
    actor: AppUser,
    override_assignee_id: uuid.UUID | None = None,
) -> Submission:
    """Gate G0 single submission assignment approval."""
    target_id = override_assignee_id or sub.proposed_assignee_id
    if target_id is None:
        raise DomainRuleError("An assignee must be selected before approving Gate G0.")

    assignee = db.get(AppUser, target_id)
    if assignee is None or not assignee.is_active:
        raise DomainRuleError("Selected assignee does not exist or is inactive.")

    is_override = sub.proposed_assignee_id is not None and target_id != sub.proposed_assignee_id
    if is_override or sub.required_authority_level is not None:
        check_override_authority(assignee.role, sub.required_authority_level)

    _bump_submission_version(db, sub, expected_version)

    if is_override:
        db.add(
            AuditEvent(
                submission_id=sub.id,
                event_type="G0_OVERRIDE",
                actor_user_id=actor.id,
                actor_email=actor.email,
                details_json={
                    "previous_proposed_id": str(sub.proposed_assignee_id),
                    "override_assignee_id": str(assignee.id),
                    "required_authority_level": sub.required_authority_level,
                },
            )
        )

    sub.assigned_to_user_id = assignee.id
    assignee.last_assigned_at = datetime.now(timezone.utc)
    db.add(
        GateApproval(
            submission_id=sub.id,
            gate_name=GateName.G0_ASSIGNMENT.value,
            approved_by_user_id=actor.id,
            notes=f"Assigned to {assignee.email}" + (" (override)" if is_override else ""),
        )
    )
    transition_submission(db, sub, SubmissionStatus.EXTRACTION_REVIEW.value, actor.id)
    ext = get_current_extraction(db, sub.id)
    send_email(
        db,
        recipient=assignee,
        kind=NotificationKind.FILE_ASSIGNED,
        context={
            "reference_code": sub.reference_code,
            "insured_name": ext.insured_name if ext else None,
            "submission_id": str(sub.id),
        },
        commit=False,
    )
    db.commit()
    return sub


def gate_g0_approve_batch(
    db: Session,
    batch: BatchRun,
    expected_version: int,
    actor: AppUser,
    overrides: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Gate G0 Batch Approval (CORRECTIONS.md #2, #10, #11).

    - Enforces authority check on every override (same as single assignment).
    - Logs every override in `audit_events`.
    - Commits all assignments atomically.
    - Writes ONE digest notification + outbox row per underwriter.
    """
    _bump_batch_version(db, batch, expected_version)
    if batch.status != "PENDING_ASSIGNMENT_APPROVAL":
        raise ConflictError(f"Batch status is {batch.status}, expected PENDING_ASSIGNMENT_APPROVAL.")

    overrides = overrides or {}
    subs = db.execute(
        select(Submission).where(
            Submission.batch_run_id == batch.id,
            Submission.status == SubmissionStatus.ASSIGNMENT_PENDING.value,
        )
    ).scalars().all()
    if not subs:
        raise ConflictError("No pending submissions found in this batch.")

    digest_items: dict[uuid.UUID, list[dict[str, Any]]] = defaultdict(list)
    users_by_id: dict[uuid.UUID, AppUser] = {}
    now = datetime.now(timezone.utc)

    for sub in subs:
        override_str = overrides.get(str(sub.id))
        target_id = uuid.UUID(override_str) if override_str else sub.proposed_assignee_id
        if target_id is None:
            raise DomainRuleError(f"Submission {sub.reference_code} requires an assignee before approval.")
        assignee = db.get(AppUser, target_id)
        if assignee is None or not assignee.is_active:
            raise DomainRuleError(f"Invalid assignee for {sub.reference_code}.")

        # Always enforce authority check on batch overrides (CORRECTIONS.md #11)
        check_override_authority(assignee.role, sub.required_authority_level)

        if sub.proposed_assignee_id is not None and target_id != sub.proposed_assignee_id:
            db.add(
                AuditEvent(
                    submission_id=sub.id,
                    batch_run_id=batch.id,
                    event_type="G0_BATCH_OVERRIDE",
                    actor_user_id=actor.id,
                    actor_email=actor.email,
                    details_json={
                        "previous_proposed_id": str(sub.proposed_assignee_id),
                        "override_assignee_id": str(assignee.id),
                        "required_authority_level": sub.required_authority_level,
                    },
                )
            )

        sub.assigned_to_user_id = assignee.id
        sub.version += 1
        assignee.last_assigned_at = now
        users_by_id[assignee.id] = assignee

        transition_submission(db, sub, SubmissionStatus.EXTRACTION_REVIEW.value, actor.id)
        ext = get_current_extraction(db, sub.id)
        app_eval = get_current_appetite(db, sub.id)
        digest_items[assignee.id].append(
            {
                "submission_id": str(sub.id),
                "reference_code": sub.reference_code,
                "insured_name": ext.insured_name if ext else None,
                "tiv": f"${float(ext.total_insured_value_usd):,.0f}"
                if ext and ext.total_insured_value_usd is not None
                else "N/A",
                "appetite_result": app_eval.result if app_eval else "PENDING",
                "missing_count": len(ext.missing_fields_json or []) if ext else 0,
            }
        )

    db.add(
        GateApproval(
            batch_run_id=batch.id,
            gate_name=GateName.G0_ASSIGNMENT.value,
            approved_by_user_id=actor.id,
            notes=f"Batch approved ({len(subs)} submission(s))",
        )
    )

    # ONE digest notification + outbox row per underwriter (CORRECTIONS.md #2).
    summary: list[dict[str, Any]] = []
    batch_date = now.strftime("%Y-%m-%d")
    for uid, items in digest_items.items():
        uw = users_by_id[uid]
        notif, outbox = send_email(
            db,
            recipient=uw,
            kind=NotificationKind.BATCH_DIGEST,
            context={
                "recipient_name": uw.full_name,
                "count": len(items),
                "batch_date": batch_date,
                "items": items,
            },
            batch_run_id=batch.id,
            commit=False,
        )
        summary.append(
            {
                "user_id": str(uw.id),
                "email": uw.email,
                "count": len(items),
                "status": outbox.status,
                "notification_id": str(notif.id),
            }
        )

    batch.status = "COMPLETED"
    batch.assignment_approved_by = actor.id
    batch.assignment_approved_at = now
    batch.notification_summary_json = {"digests": summary}
    db.commit()
    return {"assigned_count": len(subs), "digests": summary}


def resolve_submission_discrepancy(
    db: Session,
    sub: Submission,
    expected_version: int,
    actor: AppUser,
    index: int,
    chosen_value: str,
    note: str,
) -> ExtractionResult:
    """Resolve one open discrepancy at G1 with a required note and audit log (#14)."""
    if sub.status != SubmissionStatus.EXTRACTION_REVIEW.value:
        raise ConflictError("Discrepancies can only be resolved while in EXTRACTION_REVIEW.")
    ext = get_current_extraction(db, sub.id)
    if ext is None:
        raise ConflictError("No extraction result found.")
    _bump_submission_version(db, sub, expected_version)

    updated = resolve_discrepancy(
        list(ext.discrepancies_json or []),
        index=index,
        chosen_value=chosen_value,
        note=note,
        user_id=str(actor.id),
    )
    ext.discrepancies_json = updated
    if updated[index].get("field") == "total_insured_value_usd":
        try:
            ext.total_insured_value_usd = Decimal(chosen_value.replace(",", "").replace("$", "").strip())
        except Exception:
            pass

    # Re-run deterministic appetite evaluation so recommended_action reflects resolved discrepancy.
    app_eval = get_current_appetite(db, sub.id)
    if app_eval is not None:
        guide = get_active_guide(db)
        refreshed = evaluate_appetite(_extraction_to_dict(ext), guide.rules_json)
        app_eval.result = refreshed["result"]
        app_eval.recommended_action = refreshed["recommended_action"]
        app_eval.rules_applied_json = refreshed["rules_applied_json"]
        app_eval.rationale = refreshed["rationale"]

    db.add(
        AuditEvent(
            submission_id=sub.id,
            event_type="DISCREPANCY_RESOLVED",
            actor_user_id=actor.id,
            actor_email=actor.email,
            details_json={
                "field": updated[index].get("field"),
                "chosen_value": chosen_value.strip(),
                "note": note.strip(),
            },
        )
    )
    db.commit()
    return ext


def gate_g1_accept_extraction(
    db: Session,
    sub: Submission,
    expected_version: int,
    actor: AppUser,
    edits: dict[str, Any] | None = None,
    notes: str | None = None,
) -> Submission:
    """Gate G1 (Accept Extraction): blocks if open discrepancies remain (#14)."""
    ext = get_current_extraction(db, sub.id)
    if ext is None:
        raise ConflictError("No extraction result available to approve.")

    ok, msg = can_leave_extraction_review(ext.discrepancies_json)
    if not ok:
        raise DomainRuleError(msg or "Open discrepancies must be resolved before G1 approval.")

    _bump_submission_version(db, sub, expected_version)
    if edits:
        merged = _extraction_to_dict(ext)
        changed = False
        for key in (
            "insured_name",
            "business_description",
            "canonical_business_class",
            "total_insured_value_usd",
            "effective_date",
            "earliest_year_built",
        ):
            if key in edits and edits[key] not in (None, ""):
                if str(merged.get(key)) != str(edits[key]):
                    merged[key] = edits[key]
                    changed = True
        if changed:
            verified = post_extraction_verify(merged)
            # Preserve already-resolved discrepancies
            verified["discrepancies"] = list(ext.discrepancies_json or [])
            _persist_extraction_and_downstream(
                db=db,
                sub=sub,
                extracted_dict=verified,
                source_type="HUMAN_EDIT",
                model_name="HUMAN_EDIT",
                agent_version=ext.agent_version,
                edited_by_user_id=actor.id,
            )

    db.add(
        GateApproval(
            submission_id=sub.id,
            gate_name=GateName.G1_EXTRACTION.value,
            approved_by_user_id=actor.id,
            notes=notes,
        )
    )
    transition_submission(db, sub, SubmissionStatus.APPETITE_REVIEW.value, actor.id)
    db.commit()
    return sub


def gate_g2_accept_appetite(
    db: Session,
    sub: Submission,
    expected_version: int,
    actor: AppUser,
    notes: str | None = None,
) -> Submission:
    _bump_submission_version(db, sub, expected_version)
    db.add(
        GateApproval(
            submission_id=sub.id,
            gate_name=GateName.G2_APPETITE.value,
            approved_by_user_id=actor.id,
            notes=notes,
        )
    )
    transition_submission(db, sub, SubmissionStatus.READY_FOR_DECISION.value, actor.id)
    db.commit()
    return sub


def gate_g3_send_broker_request(
    db: Session,
    sub: Submission,
    expected_version: int,
    actor: AppUser,
    subject: str,
    body: str,
    *,
    cc_email: str | None = None,
    sender_email: str | None = None,
    sender_provider: str | None = None,
) -> tuple[Submission, str, str | None]:
    """Send broker follow-up via SMTP when enabled, or log for manual/mail-app sending.

    Always passes the shared inbox as CC when configured so broker replies stay tracked.
    Returns (submission, direction, error_message).
    """
    _bump_submission_version(db, sub, expected_version)
    cc_clean = (cc_email or "").strip() or None
    from_clean = (sender_email or actor.email or "").strip() or None
    sent, direction, smtp_error = send_broker_smtp_email(
        to_email=sub.broker_email or "",
        subject=subject[:300],
        body=body,
        cc_email=cc_clean,
        reply_to_email=from_clean,
        in_reply_to=sub.email_message_id,
    )
    db.add(
        BrokerCommunication(
            submission_id=sub.id,
            direction=direction,
            recipient_email=sub.broker_email,
            subject=subject[:300],
            body=body,
            sent_by_user_id=actor.id,
        )
    )
    if direction == "OUTBOUND_FAILED":
        db.commit()
        return sub, direction, smtp_error

    sub.broker_request_sent_at = datetime.now(timezone.utc)
    cc_suffix = f" (CC: {cc_clean})" if cc_clean else ""
    note = (
        f"Broker follow-up email sent from {from_clean or 'system'}{cc_suffix}."
        if sent
        else f"Broker follow-up marked sent from {from_clean or actor.email}{cc_suffix}."
    )
    db.add(
        GateApproval(
            submission_id=sub.id,
            gate_name=GateName.G3_BROKER_REQUEST.value,
            approved_by_user_id=actor.id,
            notes=note,
        )
    )
    db.add(
        AuditEvent(
            submission_id=sub.id,
            event_type="BROKER_FOLLOWUP_SENT",
            actor_user_id=actor.id,
            actor_email=actor.email,
            details_json={
                "summary": note,
                "from_email": from_clean,
                "to_email": sub.broker_email,
                "cc_email": cc_clean,
                "provider": sender_provider,
                "mode": "SMTP_SENT" if sent else "USER_EMAIL_LOGGED",
            },
        )
    )
    transition_submission(db, sub, SubmissionStatus.WAITING_ON_BROKER.value, actor.id)
    db.commit()
    return sub, direction, None


def handoff_to_underwriter(
    db: Session,
    sub: Submission,
    expected_version: int,
    actor: AppUser,
    *,
    target_user_id: uuid.UUID | None = None,
    notes: str | None = None,
) -> AppUser:
    """Pass a reviewed submission from an Assistant (or Admin/CUO) to an Underwriter / Senior UW / CUO."""
    if sub.status in {s.value for s in TERMINAL_STATUSES}:
        raise DomainRuleError("Closed submissions cannot be handed off.")

    ext = get_current_extraction(db, sub.id)
    if ext is not None and sub.status == SubmissionStatus.EXTRACTION_REVIEW.value:
        ok, msg = can_leave_extraction_review(ext.discrepancies_json)
        if not ok:
            raise DomainRuleError(msg or "Resolve open discrepancies before passing to an underwriter.")

    comp = get_current_completeness(db, sub.id)
    if actor.role == UserRole.ASSISTANT.value and comp is not None and comp.blocks_quote:
        raise DomainRuleError(
            "Complete all required details (or wait for the broker's reply) before passing this submission to an underwriter."
        )

    required_tier = sub.required_authority_level or UserRole.UNDERWRITER.value
    if target_user_id is not None:
        assignee = db.get(AppUser, target_user_id)
        if assignee is None or not assignee.is_active:
            raise DomainRuleError("Selected underwriter is not active.")
        if assignee.role not in {
            UserRole.UNDERWRITER.value,
            UserRole.SENIOR_UNDERWRITER.value,
            UserRole.CUO.value,
        }:
            raise DomainRuleError("Submissions must be passed to an Underwriter, Senior Underwriter, or CUO.")
        check_override_authority(assignee.role, required_tier)
    else:
        candidates = load_pool_candidates(db)
        proposed_id, _saturated, _manual = propose_assignee(
            candidates,
            required_tier,
            open_file_cap=OPEN_FILE_CAP,
        )
        if proposed_id is None:
            raise DomainRuleError("No eligible Underwriter is available. Please select one manually.")
        assignee = db.get(AppUser, uuid.UUID(proposed_id))
        if assignee is None:
            raise DomainRuleError("Could not load selected underwriter.")

    _bump_submission_version(db, sub, expected_version)
    prev_id = sub.assigned_to_user_id
    sub.assigned_to_user_id = assignee.id
    sub.proposed_assignee_id = assignee.id
    assignee.last_assigned_at = datetime.now(timezone.utc)

    # Advance from EXTRACTION_REVIEW to APPETITE_REVIEW if still waiting on intake review.
    if sub.status == SubmissionStatus.EXTRACTION_REVIEW.value:
        db.add(
            GateApproval(
                submission_id=sub.id,
                gate_name=GateName.G1_EXTRACTION.value,
                approved_by_user_id=actor.id,
                notes=notes or f"Reviewed and passed to {assignee.full_name}.",
            )
        )
        transition_submission(db, sub, SubmissionStatus.APPETITE_REVIEW.value, actor.id)

    db.add(
        AuditEvent(
            submission_id=sub.id,
            event_type="ASSISTANT_HANDOFF",
            actor_user_id=actor.id,
            actor_email=actor.email,
            details_json={
                "from_user_id": str(prev_id) if prev_id else None,
                "to_user_id": str(assignee.id),
                "to_role": assignee.role,
                "required_authority_level": required_tier,
                "notes": (notes or "").strip(),
            },
        )
    )
    send_email(
        db,
        recipient=assignee,
        kind=NotificationKind.FILE_ASSIGNED,
        context={
            "submission_id": str(sub.id),
            "reference_code": sub.reference_code,
            "insured_name": ext.insured_name if ext else None,
        },
        commit=False,
    )
    db.commit()
    return assignee


def record_broker_response(
    db: Session,
    sub: Submission,
    expected_version: int,
    actor: AppUser,
    reply_text: str,
    uploaded_files: list[tuple[str, str, bytes]] | None = None,
) -> Submission:
    """Record simulated broker reply + optional docs, re-run pipeline -> EXTRACTION_REVIEW."""
    _bump_submission_version(db, sub, expected_version)
    db.add(
        BrokerCommunication(
            submission_id=sub.id,
            direction="INBOUND_RECORDED",
            recipient_email=sub.broker_email,
            subject=f"Broker reply for {sub.reference_code}",
            body=reply_text or "(Attachment(s) uploaded)",
            sent_by_user_id=actor.id,
        )
    )
    for fname, mime, data in uploaded_files or []:
        safe = sanitize_filename(fname)
        db.add(
            SubmissionFile(
                submission_id=sub.id,
                filename=safe,
                mime_type=mime,
                file_size_bytes=len(data),
                sha256_hash=compute_sha256(data),
                doc_category="BROKER_FOLLOWUP",
                file_bytes=data,
            )
        )
    if reply_text:
        sub.email_body_text = ((sub.email_body_text or "") + "\n\n--- BROKER REPLY ---\n" + reply_text).strip()
    db.flush()

    transition_submission(db, sub, SubmissionStatus.EXTRACTION_REVIEW.value, actor.id)
    run_submission_pipeline(db, sub, actor_id=actor.id)
    db.commit()
    return sub


def gate_g4_decide(
    db: Session,
    sub: Submission,
    expected_version: int,
    actor: AppUser,
    *,
    decision: str,
    decline_reason_code: str | None,
    decision_note: str,
    override_reason: str | None,
) -> AuditRecord:
    """Gate G4 decision with all guardrails; non-CUO REFER escalates via assignee change (#17)."""
    ext = get_current_extraction(db, sub.id)
    app_eval = get_current_appetite(db, sub.id)
    if ext is None or app_eval is None:
        raise ConflictError("Submission is missing extraction or appetite evaluation.")

    ext_dict = _extraction_to_dict(ext)
    g1_ok = has_gate_approval(db, sub.id, GateName.G1_EXTRACTION)
    g2_ok = has_gate_approval(db, sub.id, GateName.G2_APPETITE)

    check = validate_decision(
        user_role=actor.role,
        decision=decision,
        decline_reason_code=decline_reason_code,
        decision_note=decision_note,
        override_reason=override_reason,
        extraction=ext_dict,
        appetite_result=app_eval.result,
        rules_applied_json=list(app_eval.rules_applied_json or []),
        agent_recommendation=app_eval.recommended_action,
        submission_status=sub.status,
        g1_approved=g1_ok,
        g2_approved=g2_ok,
    )

    _bump_submission_version(db, sub, expected_version)

    files = db.execute(
        select(SubmissionFile)
        .options(load_only(SubmissionFile.filename, SubmissionFile.sha256_hash, SubmissionFile.mime_type, SubmissionFile.uploaded_at))
        .where(SubmissionFile.submission_id == sub.id)
    ).scalars().all()
    comp = get_current_completeness(db, sub.id)

    audit = AuditRecord(
        submission_id=sub.id,
        submission_reference=sub.reference_code,
        source_files_snapshot_json=[
            {
                "filename": f.filename,
                "sha256_hash": f.sha256_hash,
                "mime_type": f.mime_type,
                "uploaded_at": f.uploaded_at.isoformat() if f.uploaded_at else None,
            }
            for f in files
        ],
        extracted_values_snapshot_json=ext_dict,
        appetite_guide_version=app_eval.appetite_guide_version,
        appetite_result=app_eval.result,
        appetite_rules_snapshot_json=list(app_eval.rules_applied_json or []),
        agent_versions_json={
            "extraction": ext.agent_version,
            "appetite": app_eval.agent_version,
            "completeness": comp.agent_version if comp else COMPLETENESS_AGENT_VERSION,
            "model_name": ext.model_name,
        },
        agent_recommendation=app_eval.recommended_action,
        decision=decision,
        decline_reason_code=decline_reason_code if decision == DecisionType.DECLINE.value else None,
        decision_note=decision_note.strip(),
        is_override=bool(check["is_override"]),
        override_reason=override_reason.strip() if override_reason else None,
        decided_by_user_id=actor.id,
        decided_by_email=actor.email,
        decided_by_role=actor.role,
        decided_at=datetime.now(timezone.utc),
    )
    db.add(audit)
    db.flush()

    db.add(
        GateApproval(
            submission_id=sub.id,
            gate_name=GateName.G4_DECISION.value,
            approved_by_user_id=actor.id,
            notes=f"{decision}" + (f" ({decline_reason_code})" if decline_reason_code else ""),
        )
    )

    if check["requires_escalation"]:
        # CORRECTIONS.md #17: Escalation changes assignee + writes stage_history (NOT a status self-transition).
        next_tier = str(check["next_tier"])
        candidates = load_pool_candidates(db)
        new_uid_str, _, _ = propose_assignee(candidates, next_tier, open_file_cap=OPEN_FILE_CAP)
        new_assignee = db.get(AppUser, uuid.UUID(new_uid_str)) if new_uid_str else None
        sub.escalation_level += 1
        sub.required_authority_level = next_tier
        if new_assignee is not None:
            sub.assigned_to_user_id = new_assignee.id
            new_assignee.last_assigned_at = datetime.now(timezone.utc)
            send_email(
                db,
                recipient=new_assignee,
                kind=NotificationKind.FILE_ESCALATED,
                context={
                    "reference_code": sub.reference_code,
                    "submission_id": str(sub.id),
                    "reason": decision_note.strip(),
                },
                commit=False,
            )
        _record_stage_history(
            db, sub, sub.status, actor.id, allow_same_for_escalation=True
        )
        db.add(
            AuditEvent(
                submission_id=sub.id,
                event_type="ESCALATED",
                actor_user_id=actor.id,
                actor_email=actor.email,
                details_json={
                    "next_tier": next_tier,
                    "escalation_level": sub.escalation_level,
                    "new_assignee_id": str(new_assignee.id) if new_assignee else None,
                    "note": decision_note.strip(),
                },
            )
        )
    else:
        transition_submission(db, sub, SubmissionStatus.POLICY_STUB_PENDING.value, actor.id)

    db.commit()
    return audit


def gate_g5_write_policy_stub(
    db: Session,
    sub: Submission,
    expected_version: int,
    actor: AppUser,
) -> PolicySystemRecord:
    """Gate G5: write idempotent policy-system stub record after human audit_records row exists."""
    latest_audit = db.execute(
        select(AuditRecord)
        .where(AuditRecord.submission_id == sub.id)
        .order_by(AuditRecord.decided_at.desc())
    ).scalars().first()
    if latest_audit is None:
        raise DomainRuleError("Policy stub write requires an existing human decision in audit_records.")

    existing = db.execute(
        select(PolicySystemRecord).where(PolicySystemRecord.audit_record_id == latest_audit.id)
    ).scalar_one_or_none()
    if existing is not None:
        return existing

    if latest_audit.decision == DecisionType.REFER.value and actor.role != UserRole.CUO.value:
        raise DomainRuleError("Only CUO can finalize a terminal REFER decision to the policy stub.")

    _bump_submission_version(db, sub, expected_version)
    stub = PolicySystemRecord(
        stub_reference_id=next_policy_stub_reference(db),
        submission_id=sub.id,
        audit_record_id=latest_audit.id,
        decision=latest_audit.decision,
        payload_json={
            "simulated_policy_system": True,
            "submission_reference": sub.reference_code,
            "decision": latest_audit.decision,
            "decline_reason_code": latest_audit.decline_reason_code,
            "decision_note": latest_audit.decision_note,
            "extracted": latest_audit.extracted_values_snapshot_json,
            "appetite_guide_version": latest_audit.appetite_guide_version,
            "appetite_result": latest_audit.appetite_result,
        },
        written_by_user_id=actor.id,
    )
    db.add(stub)
    db.add(
        GateApproval(
            submission_id=sub.id,
            gate_name=GateName.G5_POLICY_STUB.value,
            approved_by_user_id=actor.id,
            notes=f"Stub written: {stub.stub_reference_id}",
        )
    )
    terminal = {
        DecisionType.QUOTE.value: SubmissionStatus.DECIDED_QUOTED.value,
        DecisionType.DECLINE.value: SubmissionStatus.DECIDED_DECLINED.value,
        DecisionType.REFER.value: SubmissionStatus.DECIDED_REFERRED.value,
    }[latest_audit.decision]
    transition_submission(db, sub, terminal, actor.id)
    db.commit()
    return stub


def reassign_submission(
    db: Session,
    sub: Submission,
    expected_version: int,
    actor: AppUser,
    target_user_id: uuid.UUID | None = None,
) -> AppUser:
    """One-click reassignment (next available or explicit user with authority check)."""
    _bump_submission_version(db, sub, expected_version)
    prev_uid = sub.assigned_to_user_id
    if target_user_id is None:
        candidates = [c for c in load_pool_candidates(db) if c.id != str(prev_uid)]
        tier = sub.required_authority_level or UserRole.UNDERWRITER.value
        chosen_id, _, _ = propose_assignee(candidates, tier, open_file_cap=OPEN_FILE_CAP)
        if not chosen_id:
            raise DomainRuleError("No eligible underwriter available for reassignment.")
        new_assignee = db.get(AppUser, uuid.UUID(chosen_id))
    else:
        new_assignee = db.get(AppUser, target_user_id)
        if new_assignee is None or not new_assignee.is_active:
            raise DomainRuleError("Target user not found or inactive.")
        check_override_authority(new_assignee.role, sub.required_authority_level)

    assert new_assignee is not None
    sub.assigned_to_user_id = new_assignee.id
    new_assignee.last_assigned_at = datetime.now(timezone.utc)
    db.add(
        AuditEvent(
            submission_id=sub.id,
            event_type="REASSIGNED",
            actor_user_id=actor.id,
            actor_email=actor.email,
            details_json={
                "from_user_id": str(prev_uid) if prev_uid else None,
                "to_user_id": str(new_assignee.id),
                "to_email": new_assignee.email,
            },
        )
    )
    ext = get_current_extraction(db, sub.id)
    send_email(
        db,
        recipient=new_assignee,
        kind=NotificationKind.FILE_ASSIGNED,
        context={
            "reference_code": sub.reference_code,
            "insured_name": ext.insured_name if ext else None,
            "submission_id": str(sub.id),
        },
        commit=False,
    )
    db.commit()
    return new_assignee


def run_sla_check(
    db: Session,
    actor: AppUser | None = None,
    now: datetime | None = None,
) -> dict[str, int]:
    """Run day-5 reminder / day-10 CLOSED_INCOMPLETE SLA check (CORRECTIONS.md #18, #20)."""
    current_time = now or datetime.now(timezone.utc)
    waiting = db.execute(
        select(Submission).where(
            Submission.status == SubmissionStatus.WAITING_ON_BROKER.value,
            Submission.broker_request_sent_at.is_not(None),
        )
    ).scalars().all()

    reminders = 0
    closed = 0
    for sub in waiting:
        elapsed = working_days_elapsed(sub.broker_request_sent_at, current_time)  # type: ignore[arg-type]
        owner = db.get(AppUser, sub.assigned_to_user_id) if sub.assigned_to_user_id else None

        if elapsed >= 10:
            sub.version += 1
            transition_submission(
                db, sub, SubmissionStatus.CLOSED_INCOMPLETE.value, actor.id if actor else None
            )
            if owner is not None:
                send_email(
                    db,
                    recipient=owner,
                    kind=NotificationKind.CLOSED_INCOMPLETE,
                    context={
                        "reference_code": sub.reference_code,
                        "submission_id": str(sub.id),
                        "working_days": elapsed,
                    },
                    commit=False,
                )
            closed += 1
        elif elapsed >= 5 and sub.broker_reminder_sent_at is None:
            db.add(
                BrokerCommunication(
                    submission_id=sub.id,
                    direction="REMINDER_SIMULATED",
                    recipient_email=sub.broker_email,
                    subject=f"[Day-5 Reminder] {sub.reference_code}",
                    body=f"Simulated working-day-{elapsed} reminder logged for {sub.reference_code}. Never sent externally.",
                    sent_by_user_id=actor.id if actor else None,
                )
            )
            sub.broker_reminder_sent_at = current_time
            if owner is not None:
                send_email(
                    db,
                    recipient=owner,
                    kind=NotificationKind.BROKER_REMINDER,
                    context={
                        "reference_code": sub.reference_code,
                        "submission_id": str(sub.id),
                        "working_days": elapsed,
                    },
                    commit=False,
                )
            reminders += 1

    db.commit()
    return {"checked": len(waiting), "reminders_logged": reminders, "auto_closed": closed}


def seed_eval_inbox(db: Session) -> int:
    """Seed intake inbox with the 10 evaluation files (CORRECTIONS.md #21)."""
    manifest_path = ROOT_DIR / "eval_set" / "manifest.json"
    if not manifest_path.exists():
        return 0
    cases = json.loads(manifest_path.read_text(encoding="utf-8"))
    added = 0
    for case in cases:
        msg_id = f"eval-inbox-{case['case_id'].lower()}@tarnfield.example"
        exists = db.execute(
            select(InboxMessage.id).where(InboxMessage.email_message_id == msg_id)
        ).first()
        if exists is not None:
            continue
        msg = InboxMessage(
            email_message_id=msg_id,
            sender_email=case["broker_email"],
            sender_name=case["broker_name"],
            subject=case["subject"],
            body_text=f"Please review the attached underwriting submission for {case['case_name']}.",
        )
        db.add(msg)
        db.flush()
        case_dir = ROOT_DIR / "eval_set" / case["case_id"]
        for fname in case["files"]:
            fpath = case_dir / fname
            data = fpath.read_bytes()
            mime = (
                "application/pdf"
                if fname.lower().endswith(".pdf")
                else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            )
            db.add(
                InboxAttachment(
                    inbox_message_id=msg.id,
                    filename=fname,
                    mime_type=mime,
                    sha256_hash=compute_sha256(data),
                    file_bytes=data,
                )
            )
        added += 1
    db.commit()
    return added


def run_batch_from_inbox(
    db: Session,
    *,
    trigger_source: str,
    triggered_by: AppUser | None = None,
    throttle_seconds: float = 0.5,
    fetch_imap: bool = False,
    auto_assign_assistants: bool = False,
    use_llm_classify: bool = True,
) -> BatchRun:
    """Idempotent batch processor: optional IMAP sync, AI tagging, extraction, Assistant routing, and SLA check."""
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=15)
    active = db.execute(
        select(BatchRun.id).where(BatchRun.status == "RUNNING", BatchRun.started_at >= cutoff)
    ).first()
    if active is not None:
        raise ConflictError("Another batch run is already in progress.")

    batch = BatchRun(
        trigger_source=trigger_source,
        triggered_by_user_id=triggered_by.id if triggered_by else None,
        status="RUNNING",
    )
    db.add(batch)
    db.commit()

    batch_proposed_counts: dict[str, int] = {}
    assistant_batch_counts: dict[str, int] = {}
    assistant_digests: dict[uuid.UUID, list[dict[str, Any]]] = defaultdict(list)
    assistants_by_id: dict[uuid.UUID, AppUser] = {}
    imap_warning: str | None = None

    try:
        if fetch_imap and get_settings().imap_configured:
            try:
                fetch_shared_inbox(db)
            except Exception as exc:
                imap_warning = f"Mail sync issue: {str(exc)[:220]}"

        messages = db.execute(select(InboxMessage).order_by(InboxMessage.received_at.asc())).scalars().all()
        for msg in messages:
            batch.emails_scanned += 1
            attachments = db.execute(
                select(InboxAttachment).where(InboxAttachment.inbox_message_id == msg.id)
            ).scalars().all()

            # Classify any email that hasn't been tagged yet (AI or deterministic fallback).
            if msg.tag == "UNCLASSIFIED":
                att_names = [a.filename for a in attachments]
                tag, reason, source = classify_inbox_email(
                    db,
                    sender_email=msg.sender_email,
                    subject=msg.subject,
                    body_text=msg.body_text,
                    attachment_names=att_names,
                    use_llm=use_llm_classify,
                )
                msg.tag = tag
                msg.tag_reason = reason
                msg.tag_source = source
                msg.tagged_at = datetime.now(timezone.utc)
                db.commit()

            # Skip non-submission emails tagged IRRELEVANT.
            if msg.tag == "IRRELEVANT":
                db.add(
                    BatchRunItem(
                        batch_run_id=batch.id,
                        email_message_id=msg.email_message_id,
                        sender_email=msg.sender_email,
                        subject=msg.subject,
                        outcome="SKIPPED_IRRELEVANT",
                        error_detail=msg.tag_reason,
                    )
                )
                continue

            if not attachments and len((msg.body_text or "").strip()) < 40:
                db.add(
                    BatchRunItem(
                        batch_run_id=batch.id,
                        email_message_id=msg.email_message_id,
                        sender_email=msg.sender_email,
                        subject=msg.subject,
                        outcome="SKIPPED_NO_ATTACHMENTS",
                    )
                )
                continue

            hashes = [a.sha256_hash for a in attachments]
            dup, dup_reason = find_duplicate_submission(db, msg.email_message_id, hashes)
            if dup is not None:
                batch.emails_deduped += 1
                db.add(
                    BatchRunItem(
                        batch_run_id=batch.id,
                        email_message_id=msg.email_message_id,
                        sender_email=msg.sender_email,
                        subject=msg.subject,
                        outcome="SKIPPED_DUPLICATE",
                        submission_id=dup.id,
                        error_detail=dup_reason,
                    )
                )
                continue

            try:
                sub = Submission(
                    reference_code=next_submission_reference(db),
                    source="EMAIL_BATCH",
                    batch_run_id=batch.id,
                    email_message_id=msg.email_message_id,
                    broker_name=msg.sender_name,
                    broker_email=msg.sender_email,
                    email_subject=msg.subject,
                    email_body_text=msg.body_text,
                    status=SubmissionStatus.INGESTED.value,
                    created_by_user_id=triggered_by.id if triggered_by else None,
                )
                db.add(sub)
                db.flush()
                db.add(
                    StageHistory(
                        submission_id=sub.id,
                        from_status=None,
                        to_status=SubmissionStatus.INGESTED.value,
                        changed_by_user_id=triggered_by.id if triggered_by else None,
                    )
                )
                for att in attachments:
                    db.add(
                        SubmissionFile(
                            submission_id=sub.id,
                            filename=sanitize_filename(att.filename),
                            mime_type=att.mime_type,
                            file_size_bytes=len(att.file_bytes),
                            sha256_hash=att.sha256_hash,
                            doc_category=guess_doc_category(att.filename),
                            file_bytes=att.file_bytes,
                        )
                    )
                db.flush()
                run_submission_pipeline(
                    db,
                    sub,
                    actor_id=triggered_by.id if triggered_by else None,
                    use_llm_for_draft=True,
                    batch_proposed_counts=batch_proposed_counts,
                )

                # Assign parsed submission straight to an Underwriting Assistant for review.
                if auto_assign_assistants and sub.status == SubmissionStatus.ASSIGNMENT_PENDING.value:
                    assistant = pick_next_assistant(db, batch_counts=assistant_batch_counts)
                    if assistant is not None:
                        sub.assigned_to_user_id = assistant.id
                        assistant.last_assigned_at = datetime.now(timezone.utc)
                        assistant_batch_counts[str(assistant.id)] = assistant_batch_counts.get(str(assistant.id), 0) + 1
                        assistants_by_id[assistant.id] = assistant
                        transition_submission(
                            db,
                            sub,
                            SubmissionStatus.EXTRACTION_REVIEW.value,
                            triggered_by.id if triggered_by else None,
                        )
                        ext = get_current_extraction(db, sub.id)
                        app_eval = get_current_appetite(db, sub.id)
                        assistant_digests[assistant.id].append(
                            {
                                "submission_id": str(sub.id),
                                "reference_code": sub.reference_code,
                                "insured_name": ext.insured_name if ext else None,
                                "tiv": f"${float(ext.total_insured_value_usd):,.0f}"
                                if ext and ext.total_insured_value_usd is not None
                                else "N/A",
                                "appetite_result": app_eval.result if app_eval else "PENDING",
                                "missing_count": len(ext.missing_fields_json or []) if ext else 0,
                            }
                        )

                msg.ingested_submission_id = sub.id
                batch.submissions_created += 1
                db.add(
                    BatchRunItem(
                        batch_run_id=batch.id,
                        email_message_id=msg.email_message_id,
                        sender_email=msg.sender_email,
                        subject=msg.subject,
                        outcome="CREATED",
                        submission_id=sub.id,
                    )
                )
                db.commit()
                if throttle_seconds > 0:
                    time.sleep(throttle_seconds)
            except Exception as exc:
                db.rollback()
                batch = db.get(BatchRun, batch.id)  # type: ignore[assignment]
                batch.submissions_failed += 1
                db.add(
                    BatchRunItem(
                        batch_run_id=batch.id,
                        email_message_id=msg.email_message_id,
                        sender_email=msg.sender_email,
                        subject=msg.subject,
                        outcome="FAILED",
                        error_detail=str(exc)[:500],
                    )
                )
                db.commit()

        # Send ONE digest notification per Assistant receiving submissions in this batch.
        if assistant_digests:
            batch_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            summary: dict[str, int] = {}
            for a_id, items in assistant_digests.items():
                recipient = assistants_by_id[a_id]
                send_email(
                    db,
                    recipient=recipient,
                    kind=NotificationKind.BATCH_DIGEST,
                    context={
                        "count": len(items),
                        "batch_date": batch_date,
                        "recipient_name": recipient.full_name,
                        "items": items,
                    },
                    batch_run_id=batch.id,
                    commit=False,
                )
                summary[recipient.email] = len(items)
            batch.notification_summary_json = summary

        sla_stats = run_sla_check(db, actor=triggered_by)
        batch.broker_reminders_logged = sla_stats["reminders_logged"]
        batch.broker_auto_closed = sla_stats["auto_closed"]
        if imap_warning:
            batch.error_message = imap_warning
        if auto_assign_assistants:
            batch.status = "COMPLETED" if batch.submissions_created > 0 else "COMPLETED_EMPTY"
        else:
            batch.status = (
                "PENDING_ASSIGNMENT_APPROVAL" if batch.submissions_created > 0 else "COMPLETED_EMPTY"
            )
        batch.finished_at = datetime.now(timezone.utc)
        db.commit()
    except Exception as exc:
        batch.status = "FAILED"
        batch.error_message = str(exc)[:500]
        batch.finished_at = datetime.now(timezone.utc)
        db.commit()
    return batch
