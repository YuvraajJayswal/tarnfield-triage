"""Gmail IMAP inbox fetcher and SMTP outbound broker email sender.

Uses Python standard library (`imaplib`, `smtplib`, `email`) with `certifi` CA
trust so it works identically on Linux (Render) and macOS without extra packages.
All credentials are read strictly from environment variables via `get_settings()`.
"""

from __future__ import annotations

from datetime import datetime, timezone
import email
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime
import html
import imaplib
import re
import smtplib
import ssl
from typing import Any

import certifi
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import InboxAttachment, InboxMessage
from app.services.preprocessing import compute_sha256, sanitize_filename

ALLOWED_ATTACHMENT_EXTS = (".pdf", ".xlsx", ".xls", ".csv", ".doc", ".docx", ".png", ".jpg", ".jpeg", ".txt")


class MailConfigError(RuntimeError):
    """Raised when IMAP/SMTP credentials are missing."""


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certifi.where())


def _decode_str(value: str | bytes | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value.decode("utf-8", "replace") if isinstance(value, bytes) else value))).strip()
    except Exception:
        return value.decode("utf-8", "replace").strip() if isinstance(value, bytes) else str(value).strip()


def _strip_html(raw_html: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw_html)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</p\s*>", "\n\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def _parse_email_date(raw_date: str | None) -> datetime:
    if not raw_date:
        return datetime.now(timezone.utc)
    try:
        dt = parsedate_to_datetime(raw_date)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return datetime.now(timezone.utc)


def _extract_body_and_attachments(
    msg: email.message.Message,
    max_file_bytes: int,
) -> tuple[str, list[tuple[str, str, bytes]]]:
    plain_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[tuple[str, str, bytes]] = []

    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_maintype() == "multipart":
                continue
            disp = (part.get("Content-Disposition") or "").lower()
            filename_raw = part.get_filename()
            filename = _decode_str(filename_raw) if filename_raw else ""
            ctype = (part.get_content_type() or "application/octet-stream").lower()

            if filename or "attachment" in disp:
                if not filename:
                    continue
                if not filename.lower().endswith(ALLOWED_ATTACHMENT_EXTS):
                    continue
                payload = part.get_payload(decode=True) or b""
                if not payload or len(payload) > max_file_bytes:
                    continue
                attachments.append((sanitize_filename(filename), ctype, payload))
                continue

            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except Exception:
                decoded = payload.decode("utf-8", errors="replace")
            if ctype == "text/plain":
                plain_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload is not None:
            charset = msg.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except Exception:
                decoded = payload.decode("utf-8", errors="replace")
            if (msg.get_content_type() or "").lower() == "text/html":
                html_parts.append(decoded)
            else:
                plain_parts.append(decoded)

    body_text = "\n\n".join(p.strip() for p in plain_parts if p.strip()).strip()
    if not body_text and html_parts:
        body_text = _strip_html("\n\n".join(html_parts))
    return body_text[:20000], attachments


def fetch_shared_inbox(db: Session, *, limit: int = 50) -> dict[str, int]:
    """Fetch recent emails from the configured Gmail/IMAP shared inbox into Postgres.

    Deduplicates strictly by `email_message_id` (falling back to a deterministic UID ID).
    Never deletes or modifies messages on the remote mailbox (read-only select).
    """
    settings = get_settings()
    if not settings.imap_configured:
        raise MailConfigError(
            "Shared inbox IMAP credentials are not configured (IMAP_USERNAME / IMAP_PASSWORD)."
        )

    fetched = 0
    skipped = 0
    scanned = 0

    with imaplib.IMAP4_SSL(
        settings.imap_host,
        settings.imap_port,
        ssl_context=_ssl_context(),
        timeout=30,
    ) as client:
        client.login(settings.imap_username, settings.imap_password)
        status, _ = client.select(settings.imap_folder, readonly=True)
        if status != "OK":
            raise RuntimeError(f"Could not open mailbox folder '{settings.imap_folder}'.")

        status, data = client.uid("search", None, "ALL")
        if status != "OK" or not data or not data[0]:
            return {"scanned": 0, "fetched": 0, "skipped_existing": 0}

        uids = data[0].split()
        recent_uids = list(reversed(uids[-limit:]))

        for raw_uid in recent_uids:
            uid_str = raw_uid.decode("ascii", errors="ignore").strip()
            if not uid_str:
                continue
            scanned += 1
            f_status, msg_data = client.uid("fetch", uid_str, "(BODY.PEEK[])")
            if f_status != "OK" or not msg_data:
                continue
            raw_bytes = None
            for item in msg_data:
                if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray)):
                    raw_bytes = bytes(item[1])
                    break
            if not raw_bytes:
                continue

            parsed = email.message_from_bytes(raw_bytes)
            msg_id_header = _decode_str(parsed.get("Message-ID"))
            email_message_id = (
                msg_id_header[:500]
                if msg_id_header
                else f"imap-{settings.imap_username}-{settings.imap_folder}-{uid_str}"
            )

            exists = db.execute(
                select(InboxMessage.id).where(InboxMessage.email_message_id == email_message_id)
            ).first()
            if exists is not None:
                skipped += 1
                continue

            sender_name_raw, sender_addr = parseaddr(_decode_str(parsed.get("From")))
            sender_email = (sender_addr or "unknown@sender").strip().lower()[:255]
            sender_name = sender_name_raw.strip()[:200] or None
            subject = (_decode_str(parsed.get("Subject")) or "(No subject)")[:500]
            received_at = _parse_email_date(parsed.get("Date"))
            body_text, attachments = _extract_body_and_attachments(parsed, settings.max_file_bytes)

            inbox_msg = InboxMessage(
                email_message_id=email_message_id,
                sender_email=sender_email,
                sender_name=sender_name,
                subject=subject,
                body_text=body_text,
                received_at=received_at,
                tag="UNCLASSIFIED",
                imap_uid=uid_str,
            )
            db.add(inbox_msg)
            db.flush()

            for fname, ctype, data_bytes in attachments:
                db.add(
                    InboxAttachment(
                        inbox_message_id=inbox_msg.id,
                        filename=fname,
                        mime_type=ctype[:128],
                        sha256_hash=compute_sha256(data_bytes),
                        file_bytes=data_bytes,
                    )
                )
            fetched += 1

        if fetched > 0:
            db.commit()

    return {"scanned": scanned, "fetched": fetched, "skipped_existing": skipped}


def send_broker_smtp_email(
    *,
    to_email: str,
    subject: str,
    body: str,
    cc_email: str | None = None,
    reply_to_email: str | None = None,
    in_reply_to: str | None = None,
) -> tuple[bool, str, str | None]:
    """Send a real broker follow-up email via SMTP when EMAIL_ENABLED=true and configured.

    Returns (sent, direction, error_message):
    - (True, "OUTBOUND_SENT", None) when delivered to SMTP server.
    - (False, "OUTBOUND_SIMULATED", None) when EMAIL_ENABLED=false or SMTP not configured.
    - (False, "OUTBOUND_FAILED", "<reason>") when delivery fails.
    """
    settings = get_settings()
    recipient = (to_email or "").strip()
    if not settings.email_enabled or not settings.smtp_configured or not recipient or "@" not in recipient:
        return False, "OUTBOUND_SIMULATED", None

    msg = EmailMessage()
    msg["From"] = settings.smtp_from_email
    msg["To"] = recipient
    cc_clean = (cc_email or "").strip()
    if cc_clean and "@" in cc_clean and cc_clean.lower() != recipient.lower():
        msg["Cc"] = cc_clean
    reply_to_clean = (reply_to_email or "").strip()
    if reply_to_clean and "@" in reply_to_clean:
        msg["Reply-To"] = reply_to_clean
    msg["Subject"] = subject[:300]
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(body)

    try:
        if settings.smtp_port == 465:
            with smtplib.SMTP_SSL(
                settings.smtp_host,
                settings.smtp_port,
                context=_ssl_context(),
                timeout=30,
            ) as server:
                server.login(settings.smtp_username, settings.smtp_password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as server:
                server.starttls(context=_ssl_context())
                server.login(settings.smtp_username, settings.smtp_password)
                server.send_message(msg)
        return True, "OUTBOUND_SENT", None
    except Exception as exc:
        return False, "OUTBOUND_FAILED", str(exc)[:400]
