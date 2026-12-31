"""Initial Tarnfield underwriting triage v1 schema.

Creates all PRD tables, sequences, partial unique indexes, optimistic-locking
`version` columns, `notifications` + `outbox`, `audit_events`, seeded inbox
tables, and append-only triggers on `audit_records` and `audit_events`.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-31
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto;")
    op.execute("CREATE SEQUENCE IF NOT EXISTS submission_ref_seq START WITH 1 INCREMENT BY 1;")
    op.execute("CREATE SEQUENCE IF NOT EXISTS policy_stub_ref_seq START WITH 1 INCREMENT BY 1;")

    op.create_table(
        "app_users",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("neon_auth_user_id", sa.String(128), unique=True, nullable=True),
        sa.Column("email", sa.String(255), unique=True, nullable=False),
        sa.Column("full_name", sa.String(120), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("TRUE")),
        sa.Column("in_round_robin_pool", sa.Boolean(), nullable=False, server_default=sa.text("FALSE")),
        sa.Column("last_assigned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "role IN ('ASSISTANT','UNDERWRITER','SENIOR_UNDERWRITER','CUO','COMPLIANCE','ADMIN')",
            name="ck_app_users_role",
        ),
    )

    op.create_table(
        "appetite_guides",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("version", sa.String(32), unique=True, nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("FALSE")),
        sa.Column("rules_json", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index(
        "uq_appetite_guides_single_active",
        "appetite_guides",
        ["is_active"],
        unique=True,
        postgresql_where=sa.text("is_active = TRUE"),
    )

    op.create_table(
        "batch_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("trigger_source", sa.String(24), nullable=False),
        sa.Column("triggered_by_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("app_users.id"), nullable=True),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("emails_scanned", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("emails_deduped", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("submissions_created", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("submissions_failed", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("broker_reminders_logged", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("broker_auto_closed", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("assignment_approved_by", postgresql.UUID(as_uuid=True), sa.ForeignKey("app_users.id"), nullable=True),
        sa.Column("assignment_approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notification_summary_json", postgresql.JSONB(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("trigger_source IN ('CRON','MANUAL')", name="ck_batch_runs_trigger_source"),
        sa.CheckConstraint(
            "status IN ('RUNNING','PENDING_ASSIGNMENT_APPROVAL','COMPLETED','COMPLETED_EMPTY','FAILED')",
            name="ck_batch_runs_status",
        ),
    )

    op.create_table(
        "submissions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("reference_code", sa.String(32), unique=True, nullable=False),
        sa.Column("source", sa.String(24), nullable=False),
        sa.Column("batch_run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("batch_runs.id"), nullable=True),
        sa.Column("email_message_id", sa.String(512), unique=True, nullable=True),
        sa.Column("broker_name", sa.String(200), nullable=True),
        sa.Column("broker_email", sa.String(255), nullable=True),
        sa.Column("email_subject", sa.String(500), nullable=True),
        sa.Column("email_body_text", sa.Text(), nullable=True),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("extraction_failure_reason", sa.String(64), nullable=True),
        sa.Column("required_authority_level", sa.String(32), nullable=True),
        sa.Column("escalation_level", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("proposed_assignee_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("app_users.id"), nullable=True),
        sa.Column("assigned_to_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("app_users.id"), nullable=True),
        sa.Column("pool_saturated_at_proposal", sa.Boolean(), nullable=False, server_default=sa.text("FALSE")),
        sa.Column("broker_request_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("broker_reminder_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("app_users.id"), nullable=True),
        sa.Column("current_stage_entered_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("source IN ('MANUAL','EMAIL_BATCH','EVAL_SET')", name="ck_submissions_source"),
        sa.CheckConstraint(
            "status IN ('INGESTED','EXTRACTION_FAILED','ASSIGNMENT_PENDING','EXTRACTION_REVIEW',"
            "'APPETITE_REVIEW','READY_FOR_DECISION','WAITING_ON_BROKER','POLICY_STUB_PENDING',"
            "'DECIDED_QUOTED','DECIDED_DECLINED','DECIDED_REFERRED','CLOSED_INCOMPLETE')",
            name="ck_submissions_status",
        ),
        sa.CheckConstraint(
            "required_authority_level IS NULL OR required_authority_level IN "
            "('UNDERWRITER','SENIOR_UNDERWRITER','CUO')",
            name="ck_submissions_authority_level",
        ),
    )
    op.create_index("idx_submissions_status", "submissions", ["status"])
    op.create_index("idx_submissions_assigned_status", "submissions", ["assigned_to_user_id", "status"])
    op.create_index("idx_submissions_batch_run", "submissions", ["batch_run_id"])

    op.create_table(
        "batch_run_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("batch_run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("batch_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("email_message_id", sa.String(512), nullable=False),
        sa.Column("sender_email", sa.String(255), nullable=True),
        sa.Column("subject", sa.String(500), nullable=True),
        sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("submission_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("submissions.id"), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "outcome IN ('CREATED','SKIPPED_DUPLICATE','SKIPPED_NO_ATTACHMENTS','FAILED')",
            name="ck_batch_run_items_outcome",
        ),
    )

    op.create_table(
        "submission_files",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("submission_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("submissions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("mime_type", sa.String(128), nullable=False),
        sa.Column("file_size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256_hash", sa.CHAR(64), nullable=False),
        sa.Column("doc_category", sa.String(32), nullable=False, server_default=sa.text("'UNKNOWN'")),
        sa.Column("is_scanned_pdf", sa.Boolean(), nullable=False, server_default=sa.text("FALSE")),
        sa.Column("file_bytes", sa.LargeBinary(), nullable=False),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("idx_submission_files_sha256", "submission_files", ["sha256_hash"])

    op.create_table(
        "extraction_results",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("submission_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("submissions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default=sa.text("TRUE")),
        sa.Column("source_type", sa.String(24), nullable=False),
        sa.Column("insured_name", sa.String(255), nullable=True),
        sa.Column("business_description", sa.Text(), nullable=True),
        sa.Column("canonical_business_class", sa.String(64), nullable=True),
        sa.Column("total_insured_value_usd", sa.Numeric(16, 2), nullable=True),
        sa.Column("effective_date", sa.Date(), nullable=True),
        sa.Column("earliest_year_built", sa.Integer(), nullable=True),
        sa.Column("claims_json", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("citations_json", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("missing_fields_json", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("discrepancies_json", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("raw_agent_output_json", postgresql.JSONB(), nullable=True),
        sa.Column("agent_version", sa.String(32), nullable=False),
        sa.Column("model_name", sa.String(64), nullable=True),
        sa.Column("edited_by_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("app_users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "source_type IN ('AI_AGENT','HUMAN_EDIT','MANUAL_FALLBACK')",
            name="ck_extraction_results_source_type",
        ),
    )
    op.create_index(
        "uq_extraction_results_current",
        "extraction_results",
        ["submission_id"],
        unique=True,
        postgresql_where=sa.text("is_current = TRUE"),
    )

    op.create_table(
        "submission_locations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("extraction_result_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("extraction_results.id", ondelete="CASCADE"), nullable=False),
        sa.Column("location_number", sa.Integer(), nullable=False),
        sa.Column("address", sa.String(300), nullable=True),
        sa.Column("state_code", sa.CHAR(2), nullable=True),
        sa.Column("building_value_usd", sa.Numeric(16, 2), nullable=True),
        sa.Column("contents_value_usd", sa.Numeric(16, 2), nullable=True),
        sa.Column("bi_value_usd", sa.Numeric(16, 2), nullable=True),
        sa.Column("total_location_value_usd", sa.Numeric(16, 2), nullable=True),
        sa.Column("year_built", sa.Integer(), nullable=True),
        sa.Column("construction_type", sa.String(100), nullable=True),
        sa.Column("citation_ref", sa.String(255), nullable=True),
    )

    op.create_table(
        "appetite_evaluations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("submission_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("submissions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("extraction_result_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("extraction_results.id"), nullable=False),
        sa.Column("appetite_guide_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("appetite_guides.id"), nullable=False),
        sa.Column("appetite_guide_version", sa.String(32), nullable=False),
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default=sa.text("TRUE")),
        sa.Column("result", sa.String(24), nullable=False),
        sa.Column("recommended_action", sa.String(24), nullable=False),
        sa.Column("rules_applied_json", postgresql.JSONB(), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("agent_version", sa.String(32), nullable=False),
        sa.Column("model_name", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("result IN ('ELIGIBLE','REFER','OUTSIDE_APPETITE')", name="ck_appetite_evaluations_result"),
        sa.CheckConstraint(
            "recommended_action IN ('QUOTE','DECLINE','REFER','REQUEST_INFO')",
            name="ck_appetite_evaluations_recommended_action",
        ),
    )
    op.create_index(
        "uq_appetite_evaluations_current",
        "appetite_evaluations",
        ["submission_id"],
        unique=True,
        postgresql_where=sa.text("is_current = TRUE"),
    )

    op.create_table(
        "completeness_checks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("submission_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("submissions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("extraction_result_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("extraction_results.id"), nullable=False),
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default=sa.text("TRUE")),
        sa.Column("is_complete", sa.Boolean(), nullable=False),
        sa.Column("blocks_quote", sa.Boolean(), nullable=False),
        sa.Column("gaps_json", postgresql.JSONB(), nullable=False),
        sa.Column("draft_subject", sa.String(300), nullable=False),
        sa.Column("draft_body", sa.Text(), nullable=False),
        sa.Column("agent_version", sa.String(32), nullable=False),
        sa.Column("model_name", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index(
        "uq_completeness_checks_current",
        "completeness_checks",
        ["submission_id"],
        unique=True,
        postgresql_where=sa.text("is_current = TRUE"),
    )

    op.create_table(
        "broker_communications",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("submission_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("submissions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("direction", sa.String(24), nullable=False),
        sa.Column("recipient_email", sa.String(255), nullable=True),
        sa.Column("subject", sa.String(300), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("sent_by_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("app_users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "direction IN ('OUTBOUND_SIMULATED','REMINDER_SIMULATED','INBOUND_RECORDED')",
            name="ck_broker_comms_direction",
        ),
    )

    op.create_table(
        "gate_approvals",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("submission_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("submissions.id", ondelete="CASCADE"), nullable=True),
        sa.Column("batch_run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("batch_runs.id", ondelete="CASCADE"), nullable=True),
        sa.Column("gate_name", sa.String(32), nullable=False),
        sa.Column("approved_by_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("app_users.id"), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "gate_name IN ('G0_ASSIGNMENT','G1_EXTRACTION','G2_APPETITE',"
            "'G3_BROKER_REQUEST','G4_DECISION','G5_POLICY_STUB')",
            name="ck_gate_approvals_gate_name",
        ),
    )

    op.create_table(
        "stage_history",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("submission_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("submissions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("from_status", sa.String(32), nullable=True),
        sa.Column("to_status", sa.String(32), nullable=False),
        sa.Column("changed_by_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("app_users.id"), nullable=True),
        sa.Column("entered_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("exited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_seconds", sa.Integer(), nullable=True),
    )

    op.create_table(
        "audit_records",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("submission_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("submissions.id"), nullable=False),
        sa.Column("submission_reference", sa.String(32), nullable=False),
        sa.Column("source_files_snapshot_json", postgresql.JSONB(), nullable=False),
        sa.Column("extracted_values_snapshot_json", postgresql.JSONB(), nullable=False),
        sa.Column("appetite_guide_version", sa.String(32), nullable=False),
        sa.Column("appetite_result", sa.String(24), nullable=False),
        sa.Column("appetite_rules_snapshot_json", postgresql.JSONB(), nullable=False),
        sa.Column("agent_versions_json", postgresql.JSONB(), nullable=False),
        sa.Column("agent_recommendation", sa.String(24), nullable=False),
        sa.Column("decision", sa.String(24), nullable=False),
        sa.Column("decline_reason_code", sa.String(24), nullable=True),
        sa.Column("decision_note", sa.Text(), nullable=False),
        sa.Column("is_override", sa.Boolean(), nullable=False, server_default=sa.text("FALSE")),
        sa.Column("override_reason", sa.Text(), nullable=True),
        sa.Column("decided_by_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("app_users.id"), nullable=False),
        sa.Column("decided_by_email", sa.String(255), nullable=False),
        sa.Column("decided_by_role", sa.String(32), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("decision IN ('QUOTE','DECLINE','REFER')", name="ck_audit_records_decision"),
        sa.CheckConstraint(
            "decline_reason_code IS NULL OR decline_reason_code IN "
            "('OUT_CLASS','OUT_STATE','OUT_PROPERTY','LOSS_HISTORY','INCOMPLETE','OTHER')",
            name="ck_audit_records_decline_reason_code",
        ),
    )

    op.create_table(
        "audit_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("submission_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("submissions.id"), nullable=True),
        sa.Column("batch_run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("batch_runs.id"), nullable=True),
        sa.Column("event_type", sa.String(48), nullable=False),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("app_users.id"), nullable=True),
        sa.Column("actor_email", sa.String(255), nullable=True),
        sa.Column("details_json", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "policy_system_records",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("stub_reference_id", sa.String(32), unique=True, nullable=False),
        sa.Column("submission_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("submissions.id"), nullable=False),
        sa.Column("audit_record_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("audit_records.id"), unique=True, nullable=False),
        sa.Column("decision", sa.String(24), nullable=False),
        sa.Column("payload_json", postgresql.JSONB(), nullable=False),
        sa.Column("written_by_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("app_users.id"), nullable=False),
        sa.Column("written_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "agent_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("submission_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("submissions.id", ondelete="CASCADE"), nullable=True),
        sa.Column("agent_name", sa.String(32), nullable=False),
        sa.Column("agent_version", sa.String(32), nullable=False),
        sa.Column("model_name", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('SUCCESS','RETRYING','FAILED','FALLBACK')", name="ck_agent_runs_status"),
    )

    op.create_table(
        "evaluation_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("run_by_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("app_users.id"), nullable=True),
        sa.Column("appetite_guide_version", sa.String(32), nullable=False),
        sa.Column("model_name", sa.String(64), nullable=False),
        sa.Column("total_cases", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("passed_cases", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("field_accuracy_pct", sa.Numeric(5, 2), nullable=True),
        sa.Column("appetite_accuracy_pct", sa.Numeric(5, 2), nullable=True),
        sa.Column("routing_accuracy_pct", sa.Numeric(5, 2), nullable=True),
        sa.Column("discrepancy_accuracy_pct", sa.Numeric(5, 2), nullable=True),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "evaluation_results",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("evaluation_run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("evaluation_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("case_id", sa.String(32), nullable=False),
        sa.Column("case_name", sa.String(120), nullable=False),
        sa.Column("expected_json", postgresql.JSONB(), nullable=False),
        sa.Column("actual_json", postgresql.JSONB(), nullable=False),
        sa.Column("field_score_pct", sa.Numeric(5, 2), nullable=True),
        sa.Column("appetite_match", sa.Boolean(), nullable=False),
        sa.Column("routing_match", sa.Boolean(), nullable=False),
        sa.Column("discrepancy_match", sa.Boolean(), nullable=False),
        sa.Column("overall_pass", sa.Boolean(), nullable=False),
        sa.Column("diff_notes", sa.Text(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
    )

    op.create_table(
        "notifications",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("recipient_user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("app_users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("link", sa.String(300), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("idx_notifications_recipient_created", "notifications", ["recipient_user_id", "created_at"])

    op.create_table(
        "outbox",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("notification_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("notifications.id", ondelete="SET NULL"), nullable=True),
        sa.Column("batch_run_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("batch_runs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("recipient_email", sa.String(255), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("subject", sa.String(300), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default=sa.text("'OUTBOX_ONLY'")),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    op.create_table(
        "inbox_messages",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("email_message_id", sa.String(512), unique=True, nullable=False),
        sa.Column("sender_email", sa.String(255), nullable=False),
        sa.Column("sender_name", sa.String(200), nullable=True),
        sa.Column("subject", sa.String(500), nullable=False),
        sa.Column("body_text", sa.Text(), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("ingested_submission_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("submissions.id"), nullable=True),
    )

    op.create_table(
        "inbox_attachments",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("inbox_message_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("inbox_messages.id", ondelete="CASCADE"), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("mime_type", sa.String(128), nullable=False),
        sa.Column("sha256_hash", sa.CHAR(64), nullable=False),
        sa.Column("file_bytes", sa.LargeBinary(), nullable=False),
    )

    # Append-only trigger on audit_records (PRD 5.2 #14) and audit_events.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION enforce_append_only()
        RETURNS TRIGGER AS $$
        BEGIN
            RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_audit_records_append_only
        BEFORE UPDATE OR DELETE ON audit_records
        FOR EACH ROW EXECUTE FUNCTION enforce_append_only();
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_audit_events_append_only
        BEFORE UPDATE OR DELETE ON audit_events
        FOR EACH ROW EXECUTE FUNCTION enforce_append_only();
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_audit_events_append_only ON audit_events;")
    op.execute("DROP TRIGGER IF EXISTS trg_audit_records_append_only ON audit_records;")
    op.execute("DROP FUNCTION IF EXISTS enforce_append_only();")
    for table in [
        "inbox_attachments",
        "inbox_messages",
        "outbox",
        "notifications",
        "evaluation_results",
        "evaluation_runs",
        "agent_runs",
        "policy_system_records",
        "audit_events",
        "audit_records",
        "stage_history",
        "gate_approvals",
        "broker_communications",
        "completeness_checks",
        "appetite_evaluations",
        "submission_locations",
        "extraction_results",
        "submission_files",
        "batch_run_items",
        "submissions",
        "batch_runs",
        "appetite_guides",
        "app_users",
    ]:
        op.drop_table(table)
    op.execute("DROP SEQUENCE IF EXISTS policy_stub_ref_seq;")
    op.execute("DROP SEQUENCE IF EXISTS submission_ref_seq;")
