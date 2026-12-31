"""Transactional outbox + in-app notification service (CORRECTIONS.md #1, #2).

All outbound emails flow through `send_email()`. In v1, `EMAIL_ENABLED=false`
so no real SMTP email is ever sent; every call writes an `outbox` row and a
paired `notifications` row inside a single database transaction.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
import uuid

from sqlalchemy.orm import Session

from app.domain.constants import NotificationKind
from app.models import AppUser, Notification, OutboxEntry


def _plural_sub(count: int) -> str:
    return f"{count} new submission" if count == 1 else f"{count} new submissions"


def render_notification_template(kind: NotificationKind, context: dict[str, Any]) -> tuple[str, str, str]:
    """Return (title, body, link) using one canonical template per notification kind."""
    if kind == NotificationKind.BATCH_DIGEST:
        count = int(context.get("count", 0))
        batch_date = context.get("batch_date", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        recipient_name = context.get("recipient_name", "Underwriter")
        items = context.get("items", [])
        lines = [
            f"Hi {recipient_name},",
            "",
            f"You have {_plural_sub(count)} assigned from the {batch_date} intake batch:",
            "",
        ]
        for item in items:
            missing_count = int(item.get("missing_count", 0) or 0)
            missing_text = "No missing fields" if missing_count == 0 else (
                "1 missing field" if missing_count == 1 else f"{missing_count} missing fields"
            )
            lines.append(
                f"- {item.get('reference_code')} | {item.get('insured_name') or 'Unnamed'} "
                f"| Insured value: {item.get('tiv') or 'N/A'} | Eligibility: {item.get('appetite_result') or 'Pending'} "
                f"| {missing_text}"
            )
        lines.extend(["", "Open your queue to review these submissions."])
        title = f"{_plural_sub(count)} assigned"
        return title, "\n".join(lines), "/dashboard"

    if kind == NotificationKind.FILE_ASSIGNED:
        ref = context.get("reference_code", "Submission")
        sub_id = context.get("submission_id", "")
        title = f"Assigned: {ref}"
        body = (
            f"Submission {ref} ({context.get('insured_name') or 'Unnamed'}) has been assigned to you "
            f"for review."
        )
        return title, body, f"/submissions/{sub_id}" if sub_id else "/dashboard"

    if kind == NotificationKind.FILE_ESCALATED:
        ref = context.get("reference_code", "Submission")
        sub_id = context.get("submission_id", "")
        reason = context.get("reason", "Escalated for higher authority review")
        title = f"Escalated: {ref}"
        body = f"Submission {ref} has been escalated or returned to you.\nReason: {reason}"
        return title, body, f"/submissions/{sub_id}" if sub_id else "/dashboard"

    if kind == NotificationKind.BROKER_REMINDER:
        ref = context.get("reference_code", "Submission")
        sub_id = context.get("submission_id", "")
        days = context.get("working_days", 5)
        title = f"Broker follow-up due ({days} days): {ref}"
        body = (
            f"No broker reply received after {days} US working days for {ref}. "
            f"A follow-up reminder was logged (not sent to broker)."
        )
        return title, body, f"/submissions/{sub_id}" if sub_id else "/dashboard"

    if kind == NotificationKind.CLOSED_INCOMPLETE:
        ref = context.get("reference_code", "Submission")
        sub_id = context.get("submission_id", "")
        days = context.get("working_days", 10)
        title = f"Closed (incomplete): {ref}"
        body = (
            f"Submission {ref} reached {days} US working days without a broker reply and was "
            f"closed as incomplete. Authorized staff can reopen it if a late reply arrives."
        )
        return title, body, f"/submissions/{sub_id}" if sub_id else "/dashboard"

    raise ValueError(f"Unsupported notification kind: {kind}")


def send_email(
    db: Session,
    *,
    recipient: AppUser,
    kind: NotificationKind,
    context: dict[str, Any],
    batch_run_id: uuid.UUID | None = None,
    commit: bool = False,
) -> tuple[Notification, OutboxEntry]:
    """Write a paired Notification + OutboxEntry in ONE database transaction.

    If either insert fails, the caller's transaction rolls back both.
    Real SMTP sending is intentionally disabled in v1 (EMAIL_ENABLED=false).
    """
    title, body, link = render_notification_template(kind, context)
    notification = Notification(
        recipient_user_id=recipient.id,
        kind=kind.value,
        title=title,
        body=body,
        link=link,
    )
    db.add(notification)
    db.flush()

    email_subject = f"[Tarnfield Commercial Insurance] {title}"
    outbox_entry = OutboxEntry(
        notification_id=notification.id,
        batch_run_id=batch_run_id,
        recipient_email=recipient.email,
        kind=kind.value,
        subject=email_subject,
        body=body,
        status="OUTBOX_ONLY",
    )
    db.add(outbox_entry)
    db.flush()

    if commit:
        db.commit()
    return notification, outbox_entry
