"""Add inbox email tagging columns and SMTP broker communication directions.

Revision ID: 0002_inbox_tags_and_mail
Revises: 0001_initial_schema
Create Date: 2026-12-31
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0002_inbox_tags_and_mail"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "inbox_messages",
        sa.Column("tag", sa.String(24), nullable=False, server_default=sa.text("'UNCLASSIFIED'")),
    )
    op.add_column("inbox_messages", sa.Column("tag_reason", sa.Text(), nullable=True))
    op.add_column("inbox_messages", sa.Column("tag_source", sa.String(16), nullable=True))
    op.add_column("inbox_messages", sa.Column("tagged_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("inbox_messages", sa.Column("imap_uid", sa.String(64), nullable=True))

    op.create_check_constraint(
        "ck_inbox_messages_tag",
        "inbox_messages",
        "tag IN ('UNCLASSIFIED','SUBMISSION','IRRELEVANT')",
    )
    op.create_check_constraint(
        "ck_inbox_messages_tag_source",
        "inbox_messages",
        "tag_source IS NULL OR tag_source IN ('AI','MANUAL','FALLBACK')",
    )

    op.drop_constraint("ck_batch_run_items_outcome", "batch_run_items", type_="check")
    op.create_check_constraint(
        "ck_batch_run_items_outcome",
        "batch_run_items",
        "outcome IN ('CREATED','SKIPPED_DUPLICATE','SKIPPED_NO_ATTACHMENTS','SKIPPED_IRRELEVANT','FAILED')",
    )

    op.drop_constraint("ck_broker_comms_direction", "broker_communications", type_="check")
    op.create_check_constraint(
        "ck_broker_comms_direction",
        "broker_communications",
        "direction IN ('OUTBOUND_SIMULATED','OUTBOUND_SENT','OUTBOUND_FAILED','REMINDER_SIMULATED','INBOUND_RECORDED')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_broker_comms_direction", "broker_communications", type_="check")
    op.create_check_constraint(
        "ck_broker_comms_direction",
        "broker_communications",
        "direction IN ('OUTBOUND_SIMULATED','REMINDER_SIMULATED','INBOUND_RECORDED')",
    )

    op.drop_constraint("ck_batch_run_items_outcome", "batch_run_items", type_="check")
    op.create_check_constraint(
        "ck_batch_run_items_outcome",
        "batch_run_items",
        "outcome IN ('CREATED','SKIPPED_DUPLICATE','SKIPPED_NO_ATTACHMENTS','FAILED')",
    )

    op.drop_constraint("ck_inbox_messages_tag_source", "inbox_messages", type_="check")
    op.drop_constraint("ck_inbox_messages_tag", "inbox_messages", type_="check")
    op.drop_column("inbox_messages", "imap_uid")
    op.drop_column("inbox_messages", "tagged_at")
    op.drop_column("inbox_messages", "tag_source")
    op.drop_column("inbox_messages", "tag_reason")
    op.drop_column("inbox_messages", "tag")
