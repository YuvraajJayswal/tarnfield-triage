"""Add app_settings table for workspace configuration (timezone).

Revision ID: 0003_app_settings
Revises: 0002_inbox_tags_and_mail
Create Date: 2027-01-02
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0003_app_settings"
down_revision = "0002_inbox_tags_and_mail"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("value", sa.String(255), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column(
            "updated_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("app_users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.execute(
        "INSERT INTO app_settings (key, value) VALUES ('workspace_timezone', 'Asia/Kolkata') "
        "ON CONFLICT (key) DO NOTHING;"
    )


def downgrade() -> None:
    op.drop_table("app_settings")
