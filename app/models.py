"""SQLAlchemy 2.x ORM models for Tarnfield underwriting triage v1.

Includes all 17 PRD tables plus:
- `notifications` and `outbox` (CORRECTIONS.md #1, #2, Notification module)
- `audit_events` (append-only log for G0 overrides, G1 discrepancy resolutions, reassignments, escalations)
- `inbox_messages` and `inbox_attachments` (CORRECTIONS.md #21 demo batch inbox in Postgres)
- Optimistic concurrency `version` columns on `submissions` and `batch_runs` (#10)
- Canonical field names `earliest_year_built` and `claims_json` (#16)
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import uuid

from sqlalchemy import (
    Boolean,
    CHAR,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, deferred, mapped_column, relationship

from app.database import Base


class AppUser(Base):
    __tablename__ = "app_users"
    __table_args__ = (
        CheckConstraint(
            "role IN ('ASSISTANT','UNDERWRITER','SENIOR_UNDERWRITER','CUO','COMPLIANCE','ADMIN')",
            name="ck_app_users_role",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    neon_auth_user_id: Mapped[str | None] = mapped_column(String(128), unique=True, nullable=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))
    in_round_robin_pool: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("FALSE")
    )
    last_assigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class AppetiteGuide(Base):
    __tablename__ = "appetite_guides"
    __table_args__ = (
        Index(
            "uq_appetite_guides_single_active",
            "is_active",
            unique=True,
            postgresql_where=text("is_active = TRUE"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    version: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("FALSE"))
    rules_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class BatchRun(Base):
    __tablename__ = "batch_runs"
    __table_args__ = (
        CheckConstraint("trigger_source IN ('CRON','MANUAL')", name="ck_batch_runs_trigger_source"),
        CheckConstraint(
            "status IN ('RUNNING','PENDING_ASSIGNMENT_APPROVAL','COMPLETED','COMPLETED_EMPTY','FAILED')",
            name="ck_batch_runs_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    trigger_source: Mapped[str] = mapped_column(String(24), nullable=False)
    triggered_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_users.id"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    emails_scanned: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    emails_deduped: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    submissions_created: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    submissions_failed: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    broker_reminders_logged: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    broker_auto_closed: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    assignment_approved_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_users.id"), nullable=True
    )
    assignment_approved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    notification_summary_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Submission(Base):
    __tablename__ = "submissions"
    __table_args__ = (
        CheckConstraint(
            "source IN ('MANUAL','EMAIL_BATCH','EVAL_SET')",
            name="ck_submissions_source",
        ),
        CheckConstraint(
            "status IN ('INGESTED','EXTRACTION_FAILED','ASSIGNMENT_PENDING','EXTRACTION_REVIEW',"
            "'APPETITE_REVIEW','READY_FOR_DECISION','WAITING_ON_BROKER','POLICY_STUB_PENDING',"
            "'DECIDED_QUOTED','DECIDED_DECLINED','DECIDED_REFERRED','CLOSED_INCOMPLETE')",
            name="ck_submissions_status",
        ),
        CheckConstraint(
            "required_authority_level IS NULL OR required_authority_level IN "
            "('UNDERWRITER','SENIOR_UNDERWRITER','CUO')",
            name="ck_submissions_authority_level",
        ),
        Index("idx_submissions_status", "status"),
        Index("idx_submissions_assigned_status", "assigned_to_user_id", "status"),
        Index("idx_submissions_batch_run", "batch_run_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    reference_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    source: Mapped[str] = mapped_column(String(24), nullable=False)
    batch_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("batch_runs.id"), nullable=True
    )
    email_message_id: Mapped[str | None] = mapped_column(String(512), unique=True, nullable=True)
    broker_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    broker_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    email_subject: Mapped[str | None] = mapped_column(String(500), nullable=True)
    email_body_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    extraction_failure_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    required_authority_level: Mapped[str | None] = mapped_column(String(32), nullable=True)
    escalation_level: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    proposed_assignee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_users.id"), nullable=True
    )
    assigned_to_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_users.id"), nullable=True
    )
    pool_saturated_at_proposal: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("FALSE")
    )
    broker_request_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    broker_reminder_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_users.id"), nullable=True
    )
    current_stage_entered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    files: Mapped[list[SubmissionFile]] = relationship(
        back_populates="submission", cascade="all, delete-orphan"
    )


class BatchRunItem(Base):
    __tablename__ = "batch_run_items"
    __table_args__ = (
        CheckConstraint(
            "outcome IN ('CREATED','SKIPPED_DUPLICATE','SKIPPED_NO_ATTACHMENTS','SKIPPED_IRRELEVANT','FAILED')",
            name="ck_batch_run_items_outcome",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    batch_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("batch_runs.id", ondelete="CASCADE"), nullable=False
    )
    email_message_id: Mapped[str] = mapped_column(String(512), nullable=False)
    sender_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    subject: Mapped[str | None] = mapped_column(String(500), nullable=True)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    submission_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("submissions.id"), nullable=True
    )
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SubmissionFile(Base):
    __tablename__ = "submission_files"
    __table_args__ = (Index("idx_submission_files_sha256", "sha256_hash"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    submission_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("submissions.id", ondelete="CASCADE"), nullable=False
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    doc_category: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=text("'UNKNOWN'")
    )
    is_scanned_pdf: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("FALSE")
    )
    file_bytes: Mapped[bytes] = deferred(mapped_column(LargeBinary, nullable=False))
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    submission: Mapped[Submission] = relationship(back_populates="files")


class ExtractionResult(Base):
    __tablename__ = "extraction_results"
    __table_args__ = (
        CheckConstraint(
            "source_type IN ('AI_AGENT','HUMAN_EDIT','MANUAL_FALLBACK')",
            name="ck_extraction_results_source_type",
        ),
        Index(
            "uq_extraction_results_current",
            "submission_id",
            unique=True,
            postgresql_where=text("is_current = TRUE"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    submission_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("submissions.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))
    source_type: Mapped[str] = mapped_column(String(24), nullable=False)
    insured_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    business_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    canonical_business_class: Mapped[str | None] = mapped_column(String(64), nullable=True)
    total_insured_value_usd: Mapped[Decimal | None] = mapped_column(Numeric(16, 2), nullable=True)
    effective_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    earliest_year_built: Mapped[int | None] = mapped_column(Integer, nullable=True)
    claims_json: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    citations_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    missing_fields_json: Mapped[list] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    discrepancies_json: Mapped[list] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    raw_agent_output_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    agent_version: Mapped[str] = mapped_column(String(32), nullable=False)
    model_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    edited_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    locations: Mapped[list[SubmissionLocation]] = relationship(
        back_populates="extraction_result", cascade="all, delete-orphan"
    )


class SubmissionLocation(Base):
    __tablename__ = "submission_locations"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    extraction_result_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("extraction_results.id", ondelete="CASCADE"), nullable=False
    )
    location_number: Mapped[int] = mapped_column(Integer, nullable=False)
    address: Mapped[str | None] = mapped_column(String(300), nullable=True)
    state_code: Mapped[str | None] = mapped_column(CHAR(2), nullable=True)
    building_value_usd: Mapped[Decimal | None] = mapped_column(Numeric(16, 2), nullable=True)
    contents_value_usd: Mapped[Decimal | None] = mapped_column(Numeric(16, 2), nullable=True)
    bi_value_usd: Mapped[Decimal | None] = mapped_column(Numeric(16, 2), nullable=True)
    total_location_value_usd: Mapped[Decimal | None] = mapped_column(Numeric(16, 2), nullable=True)
    year_built: Mapped[int | None] = mapped_column(Integer, nullable=True)
    construction_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    citation_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)

    extraction_result: Mapped[ExtractionResult] = relationship(back_populates="locations")


class AppetiteEvaluation(Base):
    __tablename__ = "appetite_evaluations"
    __table_args__ = (
        CheckConstraint(
            "result IN ('ELIGIBLE','REFER','OUTSIDE_APPETITE')",
            name="ck_appetite_evaluations_result",
        ),
        CheckConstraint(
            "recommended_action IN ('QUOTE','DECLINE','REFER','REQUEST_INFO')",
            name="ck_appetite_evaluations_recommended_action",
        ),
        Index(
            "uq_appetite_evaluations_current",
            "submission_id",
            unique=True,
            postgresql_where=text("is_current = TRUE"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    submission_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("submissions.id", ondelete="CASCADE"), nullable=False
    )
    extraction_result_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("extraction_results.id"), nullable=False
    )
    appetite_guide_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("appetite_guides.id"), nullable=False
    )
    appetite_guide_version: Mapped[str] = mapped_column(String(32), nullable=False)
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))
    result: Mapped[str] = mapped_column(String(24), nullable=False)
    recommended_action: Mapped[str] = mapped_column(String(24), nullable=False)
    rules_applied_json: Mapped[list] = mapped_column(JSONB, nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    agent_version: Mapped[str] = mapped_column(String(32), nullable=False)
    model_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class CompletenessCheck(Base):
    __tablename__ = "completeness_checks"
    __table_args__ = (
        Index(
            "uq_completeness_checks_current",
            "submission_id",
            unique=True,
            postgresql_where=text("is_current = TRUE"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    submission_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("submissions.id", ondelete="CASCADE"), nullable=False
    )
    extraction_result_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("extraction_results.id"), nullable=False
    )
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("TRUE"))
    is_complete: Mapped[bool] = mapped_column(Boolean, nullable=False)
    blocks_quote: Mapped[bool] = mapped_column(Boolean, nullable=False)
    gaps_json: Mapped[list] = mapped_column(JSONB, nullable=False)
    draft_subject: Mapped[str] = mapped_column(String(300), nullable=False)
    draft_body: Mapped[str] = mapped_column(Text, nullable=False)
    agent_version: Mapped[str] = mapped_column(String(32), nullable=False)
    model_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class BrokerCommunication(Base):
    __tablename__ = "broker_communications"
    __table_args__ = (
        CheckConstraint(
            "direction IN ('OUTBOUND_SIMULATED','OUTBOUND_SENT','OUTBOUND_FAILED','REMINDER_SIMULATED','INBOUND_RECORDED')",
            name="ck_broker_comms_direction",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    submission_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("submissions.id", ondelete="CASCADE"), nullable=False
    )
    direction: Mapped[str] = mapped_column(String(24), nullable=False)
    recipient_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    subject: Mapped[str] = mapped_column(String(300), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    sent_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class GateApproval(Base):
    __tablename__ = "gate_approvals"
    __table_args__ = (
        CheckConstraint(
            "gate_name IN ('G0_ASSIGNMENT','G1_EXTRACTION','G2_APPETITE',"
            "'G3_BROKER_REQUEST','G4_DECISION','G5_POLICY_STUB')",
            name="ck_gate_approvals_gate_name",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    submission_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("submissions.id", ondelete="CASCADE"), nullable=True
    )
    batch_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("batch_runs.id", ondelete="CASCADE"), nullable=True
    )
    gate_name: Mapped[str] = mapped_column(String(32), nullable=False)
    approved_by_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_users.id"), nullable=False
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    approved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class StageHistory(Base):
    __tablename__ = "stage_history"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    submission_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("submissions.id", ondelete="CASCADE"), nullable=False
    )
    from_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    to_status: Mapped[str] = mapped_column(String(32), nullable=False)
    changed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_users.id"), nullable=True
    )
    entered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    exited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)


class AuditRecord(Base):
    """Append-only underwriting decision ledger (protected by Postgres BEFORE UPDATE/DELETE trigger)."""

    __tablename__ = "audit_records"
    __table_args__ = (
        CheckConstraint("decision IN ('QUOTE','DECLINE','REFER')", name="ck_audit_records_decision"),
        CheckConstraint(
            "decline_reason_code IS NULL OR decline_reason_code IN "
            "('OUT_CLASS','OUT_STATE','OUT_PROPERTY','LOSS_HISTORY','INCOMPLETE','OTHER')",
            name="ck_audit_records_decline_reason_code",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    submission_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("submissions.id"), nullable=False
    )
    submission_reference: Mapped[str] = mapped_column(String(32), nullable=False)
    source_files_snapshot_json: Mapped[list] = mapped_column(JSONB, nullable=False)
    extracted_values_snapshot_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    appetite_guide_version: Mapped[str] = mapped_column(String(32), nullable=False)
    appetite_result: Mapped[str] = mapped_column(String(24), nullable=False)
    appetite_rules_snapshot_json: Mapped[list] = mapped_column(JSONB, nullable=False)
    agent_versions_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    agent_recommendation: Mapped[str] = mapped_column(String(24), nullable=False)
    decision: Mapped[str] = mapped_column(String(24), nullable=False)
    decline_reason_code: Mapped[str | None] = mapped_column(String(24), nullable=True)
    decision_note: Mapped[str] = mapped_column(Text, nullable=False)
    is_override: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("FALSE"))
    override_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_by_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_users.id"), nullable=False
    )
    decided_by_email: Mapped[str] = mapped_column(String(255), nullable=False)
    decided_by_role: Mapped[str] = mapped_column(String(32), nullable=False)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AuditEvent(Base):
    """Append-only log for non-decision audit events (G0 overrides, G1 discrepancy resolutions, reassignments, escalations)."""

    __tablename__ = "audit_events"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    submission_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("submissions.id"), nullable=True
    )
    batch_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("batch_runs.id"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_users.id"), nullable=True
    )
    actor_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    details_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class PolicySystemRecord(Base):
    __tablename__ = "policy_system_records"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    stub_reference_id: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    submission_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("submissions.id"), nullable=False
    )
    audit_record_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("audit_records.id"), unique=True, nullable=False
    )
    decision: Mapped[str] = mapped_column(String(24), nullable=False)
    payload_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    written_by_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_users.id"), nullable=False
    )
    written_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class AgentRun(Base):
    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('SUCCESS','RETRYING','FAILED','FALLBACK')",
            name="ck_agent_runs_status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    submission_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("submissions.id", ondelete="CASCADE"), nullable=True
    )
    agent_name: Mapped[str] = mapped_column(String(32), nullable=False)
    agent_version: Mapped[str] = mapped_column(String(32), nullable=False)
    model_name: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class EvaluationRun(Base):
    __tablename__ = "evaluation_runs"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    run_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_users.id"), nullable=True
    )
    appetite_guide_version: Mapped[str] = mapped_column(String(32), nullable=False)
    model_name: Mapped[str] = mapped_column(String(64), nullable=False)
    total_cases: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    passed_cases: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    field_accuracy_pct: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    appetite_accuracy_pct: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    routing_accuracy_pct: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    discrepancy_accuracy_pct: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EvaluationResult(Base):
    __tablename__ = "evaluation_results"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    evaluation_run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("evaluation_runs.id", ondelete="CASCADE"), nullable=False
    )
    case_id: Mapped[str] = mapped_column(String(32), nullable=False)
    case_name: Mapped[str] = mapped_column(String(120), nullable=False)
    expected_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    actual_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    field_score_pct: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    appetite_match: Mapped[bool] = mapped_column(Boolean, nullable=False)
    routing_match: Mapped[bool] = mapped_column(Boolean, nullable=False)
    discrepancy_match: Mapped[bool] = mapped_column(Boolean, nullable=False)
    overall_pass: Mapped[bool] = mapped_column(Boolean, nullable=False)
    diff_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)


class Notification(Base):
    """In-app notifications paired 1:1 with outbox entries (CORRECTIONS.md Notification module)."""

    __tablename__ = "notifications"
    __table_args__ = (
        Index("idx_notifications_recipient_created", "recipient_user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    recipient_user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_users.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    link: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OutboxEntry(Base):
    """Transactional email outbox (EMAIL_ENABLED=false in v1; no real SMTP sent)."""

    __tablename__ = "outbox"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    notification_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("notifications.id", ondelete="SET NULL"), nullable=True
    )
    batch_run_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("batch_runs.id", ondelete="SET NULL"), nullable=True
    )
    recipient_email: Mapped[str] = mapped_column(String(255), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    subject: Mapped[str] = mapped_column(String(300), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, server_default=text("'OUTBOX_ONLY'")
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class InboxMessage(Base):
    """Shared intake inbox stored in Postgres (populated by Gmail IMAP sync or sample seed)."""

    __tablename__ = "inbox_messages"
    __table_args__ = (
        CheckConstraint(
            "tag IN ('UNCLASSIFIED','SUBMISSION','IRRELEVANT')",
            name="ck_inbox_messages_tag",
        ),
        CheckConstraint(
            "tag_source IS NULL OR tag_source IN ('AI','MANUAL','FALLBACK')",
            name="ck_inbox_messages_tag_source",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    email_message_id: Mapped[str] = mapped_column(String(512), unique=True, nullable=False)
    sender_email: Mapped[str] = mapped_column(String(255), nullable=False)
    sender_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    subject: Mapped[str] = mapped_column(String(500), nullable=False)
    body_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    tag: Mapped[str] = mapped_column(
        String(24), nullable=False, server_default=text("'UNCLASSIFIED'")
    )
    tag_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    tag_source: Mapped[str | None] = mapped_column(String(16), nullable=True)
    tagged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    imap_uid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ingested_submission_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("submissions.id"), nullable=True
    )

    attachments: Mapped[list[InboxAttachment]] = relationship(
        back_populates="message", cascade="all, delete-orphan"
    )


class InboxAttachment(Base):
    __tablename__ = "inbox_attachments"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    inbox_message_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("inbox_messages.id", ondelete="CASCADE"), nullable=False
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    sha256_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    file_bytes: Mapped[bytes] = deferred(mapped_column(LargeBinary, nullable=False))

    message: Mapped[InboxMessage] = relationship(back_populates="attachments")


class AppSetting(Base):
    """Workspace-level key-value settings (e.g. workspace_timezone)."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(255), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    updated_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_users.id", ondelete="SET NULL"), nullable=True
    )
