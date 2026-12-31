"""Integration tests against FastAPI + Neon Postgres (no live Gemini calls)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select, text

from app.database import get_session_factory
from app.domain.constants import (
    CanonicalBusinessClass,
    DecisionType,
    GateName,
    NotificationKind,
    SubmissionStatus,
    UserRole,
)
from app.domain.rules import DomainRuleError
from app.main import app
from app.models import (
    AppUser,
    AuditEvent,
    AuditRecord,
    BatchRun,
    Notification,
    OutboxEntry,
    PolicySystemRecord,
    StageHistory,
    Submission,
    SubmissionFile,
)
from app.seed import seed_initial_data
from app.services.auth import get_current_user
from app.services.preprocessing import compute_sha256, preprocess_pdf, preprocess_xlsx
from app.services.workflow import (
    ConflictError,
    _persist_extraction_and_downstream,
    find_duplicate_submission,
    gate_g0_approve_batch,
    gate_g0_assign_single,
    gate_g1_accept_extraction,
    gate_g2_accept_appetite,
    gate_g3_send_broker_request,
    gate_g4_decide,
    gate_g5_write_policy_stub,
    next_submission_reference,
    resolve_submission_discrepancy,
)


ROOT = Path(__file__).resolve().parent.parent


def _get_user(db, role: UserRole) -> AppUser:
    u = db.execute(select(AppUser).where(AppUser.role == role.value).limit(1)).scalar_one()
    return u


def test_preprocessing_eval08_scanned_and_eval09_merged() -> None:
    d8 = preprocess_pdf("scanned_app.pdf", (ROOT / "eval_set/EVAL-08/scanned_app.pdf").read_bytes())
    assert d8.is_scanned_pdf is True
    assert d8.raw_pdf_bytes is not None

    d9 = preprocess_xlsx("merged_sov.xlsx", (ROOT / "eval_set/EVAL-09/merged_sov.xlsx").read_bytes())
    assert d9.is_scanned_pdf is False
    assert "Insured Values" in d9.extracted_text
    assert "merged_sov.xlsx:Sheet1!G3 = 3000000" in d9.extracted_text


def test_health_login_waking_and_rbac() -> None:
    client = TestClient(app)
    r_health = client.get("/health")
    assert r_health.status_code == 200
    body = r_health.json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    assert body["model"]

    assert client.get("/login").status_code == 200
    assert client.get("/waking").status_code == 200

    # Unauthenticated access to protected route returns 401
    assert client.get("/api/notifications/unread-count").status_code == 401

    # COMPLIANCE gets 403 on /admin and cannot mutate
    with get_session_factory()() as db:
        seed_initial_data(db)
        compliance = _get_user(db, UserRole.COMPLIANCE)
        uw = _get_user(db, UserRole.UNDERWRITER)
        admin = _get_user(db, UserRole.ADMIN)

    app.dependency_overrides[get_current_user] = lambda: compliance
    try:
        assert client.get("/dashboard").status_code == 200
        assert client.get("/audit").status_code == 200
        eval_resp = client.get("/evaluation")
        assert eval_resp.status_code == 200
        assert "Evaluation set authored by the team; not independent." in eval_resp.text
        assert client.get("/admin").status_code == 403
        assert client.get("/submissions/new").status_code == 403

        app.dependency_overrides[get_current_user] = lambda: uw
        assert client.get("/admin").status_code == 403

        app.dependency_overrides[get_current_user] = lambda: admin
        assert client.get("/admin").status_code == 200
        assert client.get("/admin/outbox").status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_sha256_dedup_discrepancy_guard_escalation_and_optimistic_lock() -> None:
    SessionLocal = get_session_factory()
    # Use a single connection + transaction rollback so Neon stays spotless.
    from app.database import get_engine

    conn = get_engine().connect()
    trans = conn.begin()
    db = SessionLocal(bind=conn, join_transaction_mode="create_savepoint")
    # Prevent workflow commits from releasing outer transaction.
    orig_commit = db.commit
    db.commit = db.flush  # type: ignore[method-assign]
    try:
        seed_initial_data(db)
        assistant = _get_user(db, UserRole.ASSISTANT)
        uw = _get_user(db, UserRole.UNDERWRITER)
        senior = _get_user(db, UserRole.SENIOR_UNDERWRITER)

        # 1. Create submission + attachment hash
        sample_bytes = b"%PDF-1.4 unique-test-" + uuid.uuid4().bytes
        sha = compute_sha256(sample_bytes)
        sub = Submission(
            reference_code=next_submission_reference(db),
            source="MANUAL",
            email_message_id=f"test-{uuid.uuid4()}@tarnfield.example",
            broker_name="Test Broker",
            broker_email="broker@test.example",
            status=SubmissionStatus.INGESTED.value,
            created_by_user_id=assistant.id,
        )
        db.add(sub)
        db.flush()
        db.add(
            SubmissionFile(
                submission_id=sub.id,
                filename="app.pdf",
                mime_type="application/pdf",
                file_size_bytes=len(sample_bytes),
                sha256_hash=sha,
                doc_category="APPLICATION",
                file_bytes=sample_bytes,
            )
        )
        db.flush()

        # Duplicate check by SHA-256 even with a different Message-ID (CORRECTIONS.md #9)
        dup, reason = find_duplicate_submission(db, "different-msg-id@example.com", [sha])
        assert dup is not None and dup.id == sub.id
        assert "SHA-256" in (reason or "")

        # Populate extraction with an OPEN discrepancy (TIV stated vs SOV sum)
        ext_dict = {
            "insured_name": "Hoosier Test Co",
            "business_description": "Retail stores",
            "canonical_business_class": CanonicalBusinessClass.RETAIL.value,
            "total_insured_value_usd": 7_500_000,
            "effective_date": "2027-03-01",
            "earliest_year_built": 2004,
            "locations": [
                {"location_number": 1, "state_code": "IN", "total_location_value_usd": 12_400_000, "year_built": 2004}
            ],
            "claims_json": [],
            "citations_json": {},
            "missing_fields": [],
            "discrepancies": [
                {
                    "field": "total_insured_value_usd",
                    "source_a": "cover.pdf",
                    "value_a": "7500000",
                    "source_b": "sov.xlsx",
                    "value_b": "12400000",
                    "note": "Mismatch",
                    "status": "OPEN",
                }
            ],
        }
        from app.domain.rules import post_extraction_verify

        verified_ext = post_extraction_verify(ext_dict)
        _persist_extraction_and_downstream(
            db=db,
            sub=sub,
            extracted_dict=verified_ext,
            source_type="AI_AGENT",
            model_name="TEST_MODEL",
            agent_version="extraction-v1.0",
        )
        sub.status = SubmissionStatus.ASSIGNMENT_PENDING.value
        db.flush()

        # G0 optimistic concurrency failure on stale version (CORRECTIONS.md #10)
        with pytest.raises(ConflictError):
            gate_g0_assign_single(db, sub, expected_version=999, actor=assistant, override_assignee_id=senior.id)

        # G0 authority check rejects UNDERWRITER on $12.4M file (requires SENIOR_UNDERWRITER)
        with pytest.raises(DomainRuleError):
            gate_g0_assign_single(db, sub, expected_version=sub.version, actor=assistant, override_assignee_id=uw.id)

        # G0 succeeds with SENIOR_UNDERWRITER and creates paired Notification + Outbox
        gate_g0_assign_single(db, sub, expected_version=sub.version, actor=assistant, override_assignee_id=senior.id)
        assert sub.status == SubmissionStatus.EXTRACTION_REVIEW.value

        # G1 blocked while discrepancy is OPEN (CORRECTIONS.md #14)
        with pytest.raises(DomainRuleError):
            gate_g1_accept_extraction(db, sub, expected_version=sub.version, actor=senior)

        # Resolve discrepancy with note -> G1 succeeds -> G2 succeeds -> G3 simulated -> G4 -> G5
        resolve_submission_discrepancy(db, sub, sub.version, senior, 0, "12400000", "Confirmed SOV schedule")
        gate_g1_accept_extraction(db, sub, sub.version, senior)
        assert sub.status == SubmissionStatus.APPETITE_REVIEW.value

        gate_g2_accept_appetite(db, sub, sub.version, senior)
        assert sub.status == SubmissionStatus.READY_FOR_DECISION.value

        # G4 REFER by SENIOR_UNDERWRITER escalates to CUO (assignee change + stage_history, NO status self-transition!)
        audit_ref = gate_g4_decide(
            db,
            sub,
            sub.version,
            senior,
            decision=DecisionType.REFER.value,
            decline_reason_code=None,
            decision_note="Escalating for executive review",
            override_reason="Escalating high-value retail submission to CUO",
        )
        assert audit_ref.decision == "REFER"
        assert sub.status == SubmissionStatus.READY_FOR_DECISION.value
        assert sub.escalation_level == 1
        esc_hist = db.execute(
            select(StageHistory).where(
                StageHistory.submission_id == sub.id,
                StageHistory.from_status == "READY_FOR_DECISION",
                StageHistory.to_status == "READY_FOR_DECISION",
            )
        ).first()
        assert esc_hist is not None

        # CUO quotes -> POLICY_STUB_PENDING -> G5 stub written
        cuo = _get_user(db, UserRole.CUO)
        gate_g4_decide(
            db,
            sub,
            sub.version,
            cuo,
            decision=DecisionType.QUOTE.value,
            decline_reason_code=None,
            decision_note="Approved offer terms only",
            override_reason="Executive approval after SOV confirmation",
        )
        assert sub.status == SubmissionStatus.POLICY_STUB_PENDING.value

        stub = gate_g5_write_policy_stub(db, sub, sub.version, cuo)
        assert stub.stub_reference_id.startswith("TCI-POL-2027-")
        assert sub.status == SubmissionStatus.DECIDED_QUOTED.value

        # Verify audit_records append-only trigger blocks UPDATE and DELETE
        for stmt in (
            text("UPDATE audit_records SET decision_note = 'TAMPER' WHERE id = :id"),
            text("DELETE FROM audit_records WHERE id = :id"),
        ):
            sp = db.begin_nested()
            with pytest.raises(Exception, match="append-only"):
                db.execute(stmt, {"id": audit_ref.id})
            sp.rollback()
    finally:
        db.commit = orig_commit  # type: ignore[method-assign]
        db.close()
        trans.rollback()
        conn.close()


def test_batch_g0_override_authority_and_single_digest() -> None:
    SessionLocal = get_session_factory()
    from app.database import get_engine

    conn = get_engine().connect()
    trans = conn.begin()
    db = SessionLocal(bind=conn, join_transaction_mode="create_savepoint")
    orig_commit = db.commit
    db.commit = db.flush  # type: ignore[method-assign]
    try:
        seed_initial_data(db)
        admin = _get_user(db, UserRole.ADMIN)
        uw = _get_user(db, UserRole.UNDERWRITER)

        batch = BatchRun(trigger_source="MANUAL", triggered_by_user_id=admin.id, status="PENDING_ASSIGNMENT_APPROVAL")
        db.add(batch)
        db.flush()

        for i in range(2):
            sub = Submission(
                reference_code=next_submission_reference(db),
                source="EMAIL_BATCH",
                batch_run_id=batch.id,
                status=SubmissionStatus.ASSIGNMENT_PENDING.value,
                required_authority_level=UserRole.UNDERWRITER.value,
                proposed_assignee_id=uw.id,
            )
            db.add(sub)
        db.flush()

        res = gate_g0_approve_batch(db, batch, batch.version, admin, overrides={})
        assert res["assigned_count"] == 2
        assert len(res["digests"]) == 1  # ONE digest per underwriter!

        notifs = db.execute(
            select(Notification).where(
                Notification.recipient_user_id == uw.id,
                Notification.kind == NotificationKind.BATCH_DIGEST.value,
            )
        ).scalars().all()
        assert len(notifs) == 1
        outboxes = db.execute(select(OutboxEntry).where(OutboxEntry.batch_run_id == batch.id)).scalars().all()
        assert len(outboxes) == 1
        assert outboxes[0].notification_id == notifs[0].id
        assert outboxes[0].status == "OUTBOX_ONLY"
    finally:
        db.commit = orig_commit  # type: ignore[method-assign]
        db.close()
        trans.rollback()
        conn.close()
