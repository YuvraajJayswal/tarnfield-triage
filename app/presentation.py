"""Human-readable display labels, status pill classes, formatting, and safe markdown helpers.

Centralizes all user-facing terminology for Tarnfield Underwriting so internal enum values,
column names, and gate codes never appear in the product interface.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import html
import json
import re
from typing import Any

from jinja2 import Environment

# ---------------------------------------------------------------------------
# Submission Statuses (single consistent label & 4-color + grey pill system)
# ---------------------------------------------------------------------------

STATUS_META: dict[str, tuple[str, str]] = {
    # code: (friendly_label, pill_class)
    "INGESTED": ("Received", "pill-blue"),
    "EXTRACTION_FAILED": ("Needs manual reading", "pill-red"),
    "ASSIGNMENT_PENDING": ("Awaiting assignment", "pill-amber"),
    "EXTRACTION_REVIEW": ("Verifying data", "pill-amber"),
    "APPETITE_REVIEW": ("Needs senior review", "pill-amber"),
    "READY_FOR_DECISION": ("Ready for decision", "pill-blue"),
    "WAITING_ON_BROKER": ("Waiting on broker", "pill-amber"),
    "POLICY_STUB_PENDING": ("Ready to record", "pill-blue"),
    "DECIDED_QUOTED": ("Quoted", "pill-blue"),
    "DECIDED_DECLINED": ("Declined", "pill-gray"),
    "DECIDED_REFERRED": ("Referred", "pill-blue"),
    "CLOSED_INCOMPLETE": ("Closed (incomplete)", "pill-gray"),
}

# ---------------------------------------------------------------------------
# Roles & Authority Limits
# ---------------------------------------------------------------------------

ROLE_LABELS: dict[str, str] = {
    "ASSISTANT": "Underwriting Assistant",
    "UNDERWRITER": "Underwriter",
    "SENIOR_UNDERWRITER": "Senior Underwriter",
    "CUO": "Chief Underwriting Officer",
    "COMPLIANCE": "Compliance (read-only)",
    "ADMIN": "Operations Admin",
}

ROLE_DESCRIPTIONS: dict[str, str] = {
    "ASSISTANT": "Prepares and reviews files, cannot decide.",
    "UNDERWRITER": "Decides files up to $10M.",
    "SENIOR_UNDERWRITER": "Decides files up to $50M.",
    "CUO": "Decides files above $50M and handles appetite exceptions.",
    "COMPLIANCE": "Views the audit log and samples, cannot change anything.",
    "ADMIN": "Manages people, guides, batches, and the intake mailbox.",
}

AUTHORITY_LIMIT_LABELS: dict[str, str] = {
    "UNDERWRITER": "Up to $10M",
    "SENIOR_UNDERWRITER": "Up to $50M",
    "CUO": "Above $50M",
}

# ---------------------------------------------------------------------------
# Eligibility / Appetite, Actions, Decisions, Decline Reasons
# ---------------------------------------------------------------------------

APPETITE_META: dict[str, tuple[str, str]] = {
    "ELIGIBLE": ("Eligible", "pill-green"),
    "REFER": ("Needs senior review", "pill-amber"),
    "OUTSIDE_APPETITE": ("Outside guidelines", "pill-red"),
}

ACTION_LABELS: dict[str, str] = {
    "QUOTE": "Quote (offer terms)",
    "DECLINE": "Decline",
    "REFER": "Refer to senior review",
    "REQUEST_INFO": "Request missing info",
}

DECISION_META: dict[str, tuple[str, str]] = {
    "QUOTE": ("Quoted", "pill-blue"),
    "DECLINE": ("Declined", "pill-gray"),
    "REFER": ("Referred", "pill-blue"),
}

DECLINE_LABELS: dict[str, str] = {
    "OUT_CLASS": "Excluded business type",
    "OUT_STATE": "Unsupported state",
    "OUT_PROPERTY": "Property condition or age",
    "LOSS_HISTORY": "Claims history",
    "INCOMPLETE": "Missing broker information",
    "OTHER": "Other verified exclusion",
}

# ---------------------------------------------------------------------------
# Business Classes & Field Names
# ---------------------------------------------------------------------------

CLASS_LABELS: dict[str, str] = {
    "OFFICES": "Commercial offices",
    "LIGHT_MANUFACTURING": "Light manufacturing",
    "NON_HAZARDOUS_WAREHOUSING": "Non-hazardous warehousing",
    "RETAIL": "Retail stores",
    "COMMERCIAL_PRINTING": "Commercial printing",
    "RESTAURANTS_HOSPITALITY": "Restaurants & hospitality",
    "CHEMICAL_PLASTICS_MANUFACTURING": "Chemical & plastics manufacturing",
    "FIREWORKS_EXPLOSIVES": "Fireworks & explosives",
    "CANNABIS": "Cannabis operations",
    "ADULT_ENTERTAINMENT": "Adult entertainment",
    "HAZARDOUS_WASTE": "Hazardous waste",
    "OTHER_UNLISTED": "Other / unlisted class",
}

FIELD_LABELS: dict[str, str] = {
    "insured_name": "Business name",
    "business_description": "Business description",
    "canonical_business_class": "Business category",
    "total_insured_value_usd": "Insured value",
    "effective_date": "Policy start date",
    "earliest_year_built": "Year built",
    "year_built": "Year built",
    "locations": "Locations",
    "claims_json": "Claims",
    "claims_history": "Claims",
}

# ---------------------------------------------------------------------------
# Rule IDs & Misc Labels
# ---------------------------------------------------------------------------

RULE_LABELS: dict[str, str] = {
    "RULE_CLASS_ELIGIBLE": "Business category approved",
    "RULE_CLASS_REFER": "Business category referral",
    "RULE_CLASS_EXCLUDED": "Business category excluded",
    "RULE_STATE_ELIGIBLE": "Territory approved",
    "RULE_STATE_REFER": "Territory referral",
    "RULE_STATE_OUTSIDE": "Territory unsupported",
    "RULE_STATE_MISSING": "State missing",
    "RULE_YEAR_BUILT_OK": "Building age approved",
    "RULE_YEAR_BUILT_PRE_1960": "Pre-1960 building referral",
    "RULE_YEAR_BUILT_MISSING": "Year built missing",
    "RULE_CLAIMS_OK": "Claims history approved",
    "RULE_CLAIMS_OVER_100K_5YR": "Large recent claim referral",
}

SOURCE_LABELS: dict[str, str] = {
    "MANUAL": "Manual upload",
    "EMAIL_BATCH": "Daily intake",
    "EVAL_SET": "Evaluation set",
}

DOC_CATEGORY_LABELS: dict[str, str] = {
    "APPLICATION": "Application form",
    "SOV": "Schedule of values",
    "CLAIMS_HISTORY": "Claims / loss runs",
    "COVER_NOTE": "Broker cover note",
    "BROKER_FOLLOWUP": "Broker follow-up",
    "UNKNOWN": "Supporting document",
}

COMM_DIRECTION_META: dict[str, tuple[str, str]] = {
    "OUTBOUND_SENT": ("Email sent to broker", "pill-green"),
    "OUTBOUND_FAILED": ("Email failed to send", "pill-red"),
    "OUTBOUND_SIMULATED": ("Logged only, not sent to broker", "pill-amber"),
    "REMINDER_SIMULATED": ("Day-5 reminder (logged only)", "pill-amber"),
    "INBOUND_RECORDED": ("Broker reply recorded", "pill-green"),
}

NOTIF_KIND_LABELS: dict[str, str] = {
    "BATCH_DIGEST": "Intake digest",
    "FILE_ASSIGNED": "Assigned to you",
    "FILE_ESCALATED": "Escalated",
    "BROKER_REMINDER": "Broker follow-up",
    "CLOSED_INCOMPLETE": "Closed (incomplete)",
}

EVENT_TYPE_LABELS: dict[str, str] = {
    "G0_OVERRIDE": "Assignment changed",
    "G0_BATCH_OVERRIDE": "Batch assignment changed",
    "DISCREPANCY_RESOLVED": "Conflict resolved",
    "REASSIGNED": "Reassigned",
    "ESCALATED": "Escalated",
    "TEAM_UPDATED": "Team updated",
    "TEAM_ADDED": "Team member added",
    "GUIDE_ACTIVATED": "Appetite guide updated",
}

EXTRACTION_SOURCE_LABELS: dict[str, str] = {
    "AI_AGENT": "Extracted from documents",
    "HUMAN_EDIT": "Edited by reviewer",
    "MANUAL_FALLBACK": "Manual entry",
}

MODEL_LABELS: dict[str, str] = {
    "HUMAN_EDIT": "Manual edit",
    "MANUAL_FALLBACK": "Manual entry",
    "DETERMINISTIC_FALLBACK": "Rules engine",
    "TEMPLATE_FALLBACK": "Built-in template",
}

BATCH_STATUS_META: dict[str, tuple[str, str]] = {
    "RUNNING": ("Running", "pill-blue"),
    "PENDING_ASSIGNMENT_APPROVAL": ("Awaiting approval", "pill-amber"),
    "COMPLETED": ("Completed", "pill-green"),
    "COMPLETED_EMPTY": ("No new mail", "pill-gray"),
    "FAILED": ("Failed", "pill-red"),
}

TRIGGER_LABELS: dict[str, str] = {
    "CRON": "Scheduled run (every 3 hrs)",
    "MANUAL": "Manual run",
}

CITATION_META: dict[str, tuple[str, str]] = {
    "VERIFIED": ("Verified quote", "pill-green"),
    "UNVERIFIED_CITATION": ("Check source file", "pill-amber"),
}

SEVERITY_META: dict[str, tuple[str, str]] = {
    "BLOCKING": ("Blocks quote", "pill-red"),
    "WARNING": ("Review note", "pill-amber"),
}

FAILURE_REASON_LABELS: dict[str, str] = {
    "QUOTA": "Daily AI limit reached — retry later or enter details manually",
    "TIMEOUT": "Document reading timed out — please retry",
    "SCHEMA": "Unexpected response format — please retry",
    "ERROR": "Could not read documents automatically — retry or enter manually",
}

# Plain-English evaluation case names (E2)
EVAL_CASE_LABELS: dict[str, str] = {
    "EVAL-01": "Standard eligible office",
    "EVAL-02": "Pre-1960 building referral",
    "EVAL-03": "Excluded business type",
    "EVAL-04": "Unsupported state",
    "EVAL-05": "Large recent claim",
    "EVAL-06": "Year built missing",
    "EVAL-07": "Conflicting insured values",
    "EVAL-08": "Scanned PDF application",
    "EVAL-09": "Merged Excel schedule of values",
    "EVAL-10": "High-value risk above $50M",
}


# ---------------------------------------------------------------------------
# Filter Helpers
# ---------------------------------------------------------------------------

def status_label(code: str | None) -> str:
    if not code:
        return "—"
    return STATUS_META.get(code, (code.replace("_", " ").capitalize(), "pill-gray"))[0]


def status_badge_class(code: str | None) -> str:
    if not code:
        return "pill-gray"
    return STATUS_META.get(code, (code, "pill-gray"))[1]


def role_label(code: str | None) -> str:
    if not code:
        return "—"
    return ROLE_LABELS.get(code, code.replace("_", " ").title())


def role_desc(code: str | None) -> str:
    return ROLE_DESCRIPTIONS.get(code or "", "")


def authority_limit_label(role_code: str | None) -> str:
    if not role_code:
        return "—"
    return AUTHORITY_LIMIT_LABELS.get(role_code, "—")


def appetite_label(code: str | None) -> str:
    if not code:
        return "Pending"
    return APPETITE_META.get(code, (code.replace("_", " ").capitalize(), "pill-gray"))[0]


def appetite_badge_class(code: str | None) -> str:
    if not code:
        return "pill-gray"
    return APPETITE_META.get(code, (code, "pill-gray"))[1]


def action_label(code: str | None) -> str:
    if not code:
        return "—"
    return ACTION_LABELS.get(code, code.replace("_", " ").capitalize())


def decision_label(code: str | None) -> str:
    if not code:
        return "—"
    return DECISION_META.get(code, (code.replace("_", " ").capitalize(), "pill-gray"))[0]


def decision_badge_class(code: str | None) -> str:
    if not code:
        return "pill-gray"
    return DECISION_META.get(code, (code, "pill-gray"))[1]


def decline_label(code: str | None) -> str:
    if not code:
        return "—"
    return DECLINE_LABELS.get(code, code.replace("_", " ").capitalize())


def class_label(code: str | None) -> str:
    if not code:
        return "Not identified"
    return CLASS_LABELS.get(code, code.replace("_", " ").capitalize())


def field_label(code: str | None) -> str:
    if not code:
        return "—"
    return FIELD_LABELS.get(code, code.replace("_", " ").capitalize())


def rule_label(code: str | None) -> str:
    if not code:
        return "—"
    return RULE_LABELS.get(code, code.replace("_", " ").capitalize())


def source_label(code: str | None) -> str:
    return SOURCE_LABELS.get(code or "", (code or "—").replace("_", " ").capitalize())


def doc_category_label(code: str | None) -> str:
    return DOC_CATEGORY_LABELS.get(code or "", (code or "Document").replace("_", " ").capitalize())


def comm_direction_label(code: str | None) -> str:
    return COMM_DIRECTION_META.get(code or "", ((code or "").replace("_", " ").capitalize(), "pill-gray"))[0]


def comm_direction_class(code: str | None) -> str:
    return COMM_DIRECTION_META.get(code or "", ("", "pill-gray"))[1]


def notif_kind_label(code: str | None) -> str:
    return NOTIF_KIND_LABELS.get(code or "", (code or "Notification").replace("_", " ").capitalize())


def event_type_label(code: str | None) -> str:
    return EVENT_TYPE_LABELS.get(code or "", (code or "Update").replace("_", " ").capitalize())


def extraction_source_label(code: str | None) -> str:
    return EXTRACTION_SOURCE_LABELS.get(code or "", (code or "—").replace("_", " ").capitalize())


def model_label(code: str | None) -> str:
    if not code:
        return "—"
    return MODEL_LABELS.get(code, code)


def batch_status_label(code: str | None) -> str:
    return BATCH_STATUS_META.get(code or "", ((code or "—").replace("_", " ").capitalize(), "pill-gray"))[0]


def batch_status_class(code: str | None) -> str:
    return BATCH_STATUS_META.get(code or "", ("", "pill-gray"))[1]


def trigger_label(code: str | None) -> str:
    return TRIGGER_LABELS.get(code or "", (code or "—").replace("_", " ").capitalize())


def citation_status_label(code: str | None) -> str:
    if not code:
        return "Not checked"
    return CITATION_META.get(code, (code.replace("_", " ").capitalize(), "pill-gray"))[0]


def citation_status_class(code: str | None) -> str:
    if not code:
        return "pill-gray"
    return CITATION_META.get(code, ("", "pill-gray"))[1]


def severity_label(code: str | None) -> str:
    return SEVERITY_META.get(code or "", ((code or "Note").replace("_", " ").capitalize(), "pill-gray"))[0]


def severity_class(code: str | None) -> str:
    return SEVERITY_META.get(code or "", ("", "pill-gray"))[1]


def failure_reason_label(code: str | None) -> str:
    if not code:
        return "Could not read documents automatically"
    return FAILURE_REASON_LABELS.get(code, code.replace("_", " ").capitalize())


def eval_case_label(case_id: str | None, fallback: str | None = None) -> str:
    if case_id and case_id in EVAL_CASE_LABELS:
        return EVAL_CASE_LABELS[case_id]
    text = (fallback or case_id or "Test case").replace("earliest_year_built", "year built").replace("claims_json", "claims")
    return text


def initials(name: str | None) -> str:
    if not name:
        return "TU"
    parts = [p for p in str(name).strip().split() if p]
    if not parts:
        return "TU"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def pluralize(count: int, singular: str, plural: str | None = None) -> str:
    word = singular if count == 1 else (plural or f"{singular}s")
    return f"{count} {word}"


def fmt_currency(val: Any, decimals: int = 0) -> str:
    if val is None or val == "":
        return "—"
    try:
        num = float(Decimal(str(val)))
        return f"${num:,.{decimals}f}"
    except Exception:
        return str(val)


def fmt_date(val: Any) -> str:
    if val is None or val == "":
        return "Missing"
    if isinstance(val, (datetime, date)):
        return val.strftime("%d %b %Y")
    s = str(val)
    try:
        return date.fromisoformat(s[:10]).strftime("%d %b %Y")
    except ValueError:
        return s


TIMEZONE_OPTIONS: list[tuple[str, str]] = [
    ("Asia/Kolkata", "India Standard Time (IST — Asia/Kolkata)"),
    ("UTC", "Coordinated Universal Time (UTC)"),
    ("America/New_York", "Eastern Time (America/New_York)"),
    ("America/Chicago", "Central Time (America/Chicago)"),
    ("America/Denver", "Mountain Time (America/Denver)"),
    ("America/Los_Angeles", "Pacific Time (America/Los_Angeles)"),
    ("Europe/London", "London (Europe/London)"),
    ("Europe/Paris", "Central Europe (Europe/Paris)"),
    ("Asia/Dubai", "Dubai (Asia/Dubai)"),
    ("Asia/Singapore", "Singapore (Asia/Singapore)"),
    ("Australia/Sydney", "Sydney (Australia/Sydney)"),
]


def fmt_datetime(val: Any, tz_name: str = "Asia/Kolkata") -> str:
    if val is None:
        return "—"
    if isinstance(val, datetime):
        from zoneinfo import ZoneInfo

        utc_dt = val.astimezone(timezone.utc) if val.tzinfo else val.replace(tzinfo=timezone.utc)
        try:
            local_dt = utc_dt.astimezone(ZoneInfo(tz_name or "Asia/Kolkata"))
        except Exception:
            local_dt = utc_dt.astimezone(ZoneInfo("Asia/Kolkata"))
        return local_dt.strftime("%d %b, %I:%M %p").replace(" 0", " ").lstrip("0")
    return str(val)


def utc_iso(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, datetime):
        dt = val.astimezone(timezone.utc) if val.tzinfo else val.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    return str(val)


def fmt_bytes(size: int | None) -> str:
    if size is None:
        return "—"
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def clean_notif_title(title: str | None) -> str:
    """Strip internal email prefixes and normalize plurals for in-app notifications."""
    if not title:
        return "Notification"
    out = str(title).strip()
    out = re.sub(r"^\[Tarnfield (?:Underwriting|Commercial Insurance)\]\s*", "", out, flags=re.I)
    out = re.sub(r"\s*-\s*Batch\s+\d{4}-\d{2}-\d{2}$", "", out)
    out = out.replace("New Submission(s) Assigned", "new submissions assigned")
    out = out.replace("1 new submissions assigned", "1 new submission assigned")
    out = re.sub(r"^(\d+)\s+new\s+submission\(s\)\s+assigned", lambda m: f"{m.group(1)} new submission assigned" if m.group(1) == "1" else f"{m.group(1)} new submissions assigned", out, flags=re.I)
    out = out.replace("File assigned: ", "Assigned: ")
    out = out.replace("File escalated/returned: ", "Escalated: ")
    out = out.replace("File auto-closed incomplete", "Closed incomplete")
    out = out.replace("broker reminder logged", "broker follow-up due")
    return out.strip()


def clean_notif_body(text: str | None) -> str:
    """Remove legacy simulated footers, gate codes, and internal identifiers from stored message bodies."""
    if not text:
        return ""
    out = str(text)
    out = re.sub(r"\[Simulated\s*/\s*outbox-only[^\]]*\]", "", out, flags=re.I)
    out = out.replace("Open the dashboard to review and approve Gates G1-G5.", "Open your queue to review these submissions.")
    out = out.replace("Open the dashboard to review and approve Gates G1–G5.", "Open your queue to review these submissions.")
    out = out.replace("A simulated reminder was logged in broker_communications.", "A follow-up reminder was logged (not sent to broker).")
    out = out.replace("Missing: 0", "No missing fields")
    out = out.replace("1 new submission(s)", "1 new submission")
    out = re.sub(r"(\d+)\s+new\s+submission\(s\)", lambda m: f"{m.group(1)} new submission" if m.group(1) == "1" else f"{m.group(1)} new submissions", out)
    out = humanize_text(out)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out


def humanize_text(text: str | None) -> str:
    """Replace raw internal rule IDs, field names, and status/appetite codes in prose."""
    if not text:
        return ""
    out = str(text)
    out = out.replace("Appetite evaluated as ", "Eligibility result: ")
    out = out.replace("Appetite:", "Eligibility:")
    out = out.replace("TIV:", "Insured value:")
    for code, label in RULE_LABELS.items():
        out = out.replace(code, label)
    for code, (label, _cls) in APPETITE_META.items():
        out = out.replace(code, label)
    for code, (label, _cls) in STATUS_META.items():
        out = out.replace(code, label)
    for code, label in FIELD_LABELS.items():
        if "_" in code:
            out = out.replace(code, label)
    return out


def format_event_summary(event_type: str, details: dict[str, Any] | None, users_map: dict[Any, Any] | None = None) -> str:
    d = details or {}
    if event_type == "DISCREPANCY_RESOLVED":
        fname = field_label(str(d.get("field") or ""))
        return f"Resolved conflict on {fname} to {d.get('chosen_value')} — “{d.get('note')}”"
    if event_type in {"G0_OVERRIDE", "G0_BATCH_OVERRIDE"}:
        req = role_label(str(d.get("required_authority_level") or ""))
        return f"Assignment changed (minimum level required: {req or 'Standard'})."
    if event_type == "REASSIGNED":
        return f"Reassigned to {d.get('to_name') or d.get('to_email') or 'another underwriter'}."
    if event_type == "ESCALATED":
        nxt = role_label(str(d.get("next_tier") or ""))
        return f"Escalated to {nxt} (level {d.get('escalation_level', 1)}) — “{d.get('note')}”"
    if event_type == "TEAM_UPDATED":
        return str(d.get("summary") or "Updated team member settings.")
    if event_type == "TEAM_ADDED":
        return str(d.get("summary") or "Added a new team member.")
    if event_type == "GUIDE_ACTIVATED":
        return f"Activated appetite guide version {d.get('version') or ''}."
    if event_type in {"BROKER_FOLLOWUP_SENT", "USER_EMAIL_CONNECTED", "USER_EMAIL_DISCONNECTED", "EMAIL_INTEGRATION_UPDATED", "SETTINGS_UPDATED"}:
        return str(d.get("summary") or event_type_label(event_type))
    return event_type_label(event_type)


def render_safe_markdown(md_text: str | None) -> str:
    """Escape ALL raw HTML first, then apply minimal safe Markdown formatting."""
    if not md_text:
        return ""
    escaped = html.escape(str(md_text))
    lines = escaped.splitlines()
    out: list[str] = []
    in_list = False
    in_code = False

    def inline_fmt(s: str) -> str:
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", s)
        return s

    for line in lines:
        if line.strip().startswith("```"):
            if in_list:
                out.append("</ul>")
                in_list = False
            if not in_code:
                out.append('<pre class="md-pre"><code>')
                in_code = True
            else:
                out.append("</code></pre>")
                in_code = False
            continue
        if in_code:
            out.append(line)
            continue
        stripped = line.strip()
        if not stripped:
            if in_list:
                out.append("</ul>")
                in_list = False
            continue
        if stripped.startswith("### "):
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<h4>{inline_fmt(stripped[4:])}</h4>")
        elif stripped.startswith("## "):
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<h3>{inline_fmt(stripped[3:])}</h3>")
        elif stripped.startswith("# "):
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<h2>{inline_fmt(stripped[2:])}</h2>")
        elif stripped.startswith(("- ", "* ")):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{inline_fmt(stripped[2:])}</li>")
        elif re.match(r"^\d+\.\s+", stripped):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{inline_fmt(re.sub(r'^\d+\.\s+', '', stripped))}</li>")
        else:
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<p>{inline_fmt(stripped)}</p>")

    if in_list:
        out.append("</ul>")
    if in_code:
        out.append("</code></pre>")
    return "\n".join(out)


def pretty_json(val: Any) -> str:
    try:
        return json.dumps(val, indent=2, default=str)
    except Exception:
        return str(val)


def register_template_helpers(env: Environment) -> None:
    """Register all friendly display filters & globals on the Jinja2 environment."""
    filters = {
        "status_label": status_label,
        "status_badge_class": status_badge_class,
        "role_label": role_label,
        "role_desc": role_desc,
        "authority_limit_label": authority_limit_label,
        "appetite_label": appetite_label,
        "appetite_badge_class": appetite_badge_class,
        "action_label": action_label,
        "decision_label": decision_label,
        "decision_badge_class": decision_badge_class,
        "decline_label": decline_label,
        "class_label": class_label,
        "field_label": field_label,
        "rule_label": rule_label,
        "source_label": source_label,
        "doc_category_label": doc_category_label,
        "comm_direction_label": comm_direction_label,
        "comm_direction_class": comm_direction_class,
        "notif_kind_label": notif_kind_label,
        "event_type_label": event_type_label,
        "extraction_source_label": extraction_source_label,
        "model_label": model_label,
        "batch_status_label": batch_status_label,
        "batch_status_class": batch_status_class,
        "trigger_label": trigger_label,
        "citation_status_label": citation_status_label,
        "citation_status_class": citation_status_class,
        "severity_label": severity_label,
        "severity_class": severity_class,
        "failure_reason_label": failure_reason_label,
        "eval_case_label": eval_case_label,
        "initials": initials,
        "fmt_currency": fmt_currency,
        "fmt_date": fmt_date,
        "fmt_datetime": fmt_datetime,
        "utc_iso": utc_iso,
        "fmt_bytes": fmt_bytes,
        "clean_notif_title": clean_notif_title,
        "clean_notif_body": clean_notif_body,
        "humanize_text": humanize_text,
        "pretty_json": pretty_json,
    }
    env.filters.update(filters)
    env.globals["format_event_summary"] = format_event_summary
    env.globals["pluralize"] = pluralize
    env.globals["render_safe_markdown"] = render_safe_markdown
