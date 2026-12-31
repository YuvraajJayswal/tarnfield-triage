"""Human-readable display labels, badge classes, and hover explanations for Tarnfield UI.

Centralizes all user-facing terminology so raw internal enum values, column names,
and gate codes (G0-G5) never appear in the product interface.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
import json
from typing import Any

from jinja2 import Environment

# ---------------------------------------------------------------------------
# Submission Statuses
# ---------------------------------------------------------------------------

STATUS_META: dict[str, tuple[str, str, str]] = {
    # code: (friendly_label, badge_class, tooltip_explanation)
    "INGESTED": (
        "Received — Processing",
        "badge-info",
        "Files have been safely saved and the AI is reading the documents.",
    ),
    "EXTRACTION_FAILED": (
        "Needs Manual Reading",
        "badge-bad",
        "The AI could not read the uploaded files (outage, unreadable scan, or daily quota limit). Retry or enter details manually.",
    ),
    "ASSIGNMENT_PENDING": (
        "Awaiting Assignment",
        "badge-warn",
        "Initial review is complete. A manager or assistant needs to confirm which underwriter owns this file.",
    ),
    "EXTRACTION_REVIEW": (
        "Verify Extracted Data",
        "badge-warn",
        "Check the extracted business details against source quotes and resolve any conflicting figures before continuing.",
    ),
    "APPETITE_REVIEW": (
        "Confirm Eligibility",
        "badge-warn",
        "Review the automatic eligibility rules result (Eligible, Needs Review, or Outside Guidelines) and confirm it.",
    ),
    "READY_FOR_DECISION": (
        "Ready for Decision",
        "badge-info",
        "Data and eligibility are verified. An authorized underwriter can quote, decline, refer, or request missing broker details.",
    ),
    "WAITING_ON_BROKER": (
        "Waiting on Broker",
        "badge-warn",
        "A simulated follow-up request was logged. The 10-US-working-day clock is running (reminder on day 5, auto-close on day 10).",
    ),
    "POLICY_STUB_PENDING": (
        "Ready for Policy System",
        "badge-info",
        "A final decision has been recorded. Confirm transfer to create the simulated policy-system record.",
    ),
    "DECIDED_QUOTED": (
        "Quoted (Terms Offered)",
        "badge-ok",
        "Offer terms were approved and transferred to the simulated policy system. No pricing or rating is calculated in v1.",
    ),
    "DECIDED_DECLINED": (
        "Declined",
        "badge-bad",
        "Declined with a verified rule-matched reason and recorded in the simulated policy system.",
    ),
    "DECIDED_REFERRED": (
        "Referred to Leadership",
        "badge-warn",
        "Final Chief Underwriting Officer referral recorded and sent to the simulated policy system.",
    ),
    "CLOSED_INCOMPLETE": (
        "Closed — Missing Info",
        "badge-bad",
        "Automatically closed after 10 US working days without a broker reply. Authorized staff can reopen it if a late reply arrives.",
    ),
}

# ---------------------------------------------------------------------------
# Roles & Authority Tiers
# ---------------------------------------------------------------------------

ROLE_META: dict[str, tuple[str, str]] = {
    "ASSISTANT": (
        "Underwriting Assistant",
        "Uploads files, verifies extracted details and eligibility, logs broker follow-ups, and proposes assignments. Cannot issue decisions.",
    ),
    "UNDERWRITER": (
        "Underwriter",
        "Handles standard eligible risks up to $10M Total Insured Value.",
    ),
    "SENIOR_UNDERWRITER": (
        "Senior Underwriter",
        "Handles risks up to $50M Total Insured Value and eligibility referrals up to $50M.",
    ),
    "CUO": (
        "Chief Underwriting Officer",
        "Unlimited authority: handles risks above $50M and executive escalations.",
    ),
    "COMPLIANCE": (
        "Compliance (Read-Only)",
        "Inspects audit history, draws random compliance samples, and exports records. Cannot edit or approve files.",
    ),
    "ADMIN": (
        "Operations Admin",
        "Manages team roles, workload pool participation, eligibility guides, intake batches, SLA checks, and the email outbox.",
    ),
}

# ---------------------------------------------------------------------------
# Eligibility / Appetite Results & Recommended Actions
# ---------------------------------------------------------------------------

APPETITE_META: dict[str, tuple[str, str, str]] = {
    "ELIGIBLE": (
        "Eligible",
        "badge-ok",
        "All underwriting rules passed. Standard eligible risk (subject to data completeness and authority limits).",
    ),
    "REFER": (
        "Needs Senior Review",
        "badge-warn",
        "One or more rules triggered a referral (e.g. state, older building, larger recent claim, or specialty class). Routed to Senior Underwriter or CUO.",
    ),
    "OUTSIDE_APPETITE": (
        "Outside Guidelines",
        "badge-bad",
        "One or more strict exclusions triggered (excluded class or unsupported state). Recommended for decline.",
    ),
}

ACTION_META: dict[str, tuple[str, str]] = {
    "QUOTE": ("Quote (Offer Terms)", "File is eligible and complete enough to proceed to offering terms."),
    "DECLINE": ("Decline", "Outside Tarnfield's underwriting guidelines based on rule checks."),
    "REFER": ("Refer / Escalate", "Requires Senior Underwriter or Chief Underwriting Officer review."),
    "REQUEST_INFO": ("Request Missing Info", "Missing required details or conflicting values must be clarified before quoting."),
}

DECISION_META: dict[str, str] = {
    "QUOTE": "Quoted (Offer Terms)",
    "DECLINE": "Declined",
    "REFER": "Referred / Escalated",
}

DECLINE_META: dict[str, tuple[str, str]] = {
    "OUT_CLASS": (
        "Excluded Business Type",
        "Allowed only when the Business Type Exclusion rule triggered Outside Guidelines.",
    ),
    "OUT_STATE": (
        "Unsupported State",
        "Allowed only when a location state is outside Tarnfield's supported territory.",
    ),
    "OUT_PROPERTY": (
        "Property Condition / Age",
        "Requires building year to be known and flagged outside guidelines.",
    ),
    "LOSS_HISTORY": (
        "Claims History",
        "Allowed only when a large recent claim rule flagged the file outside guidelines.",
    ),
    "INCOMPLETE": (
        "Missing Broker Information",
        "Allowed only after a file is Closed — Missing Info following the 10-working-day window.",
    ),
    "OTHER": (
        "Other Verified Exclusion",
        "Requires an Outside Guidelines exclusion rule or Closed — Missing Info status.",
    ),
}

# ---------------------------------------------------------------------------
# Business Classes
# ---------------------------------------------------------------------------

CLASS_LABELS: dict[str, str] = {
    "OFFICES": "Commercial Offices",
    "LIGHT_MANUFACTURING": "Light Manufacturing",
    "NON_HAZARDOUS_WAREHOUSING": "Non-Hazardous Warehousing",
    "RETAIL": "Retail Stores",
    "COMMERCIAL_PRINTING": "Commercial Printing",
    "RESTAURANTS_HOSPITALITY": "Restaurants & Hospitality",
    "CHEMICAL_PLASTICS_MANUFACTURING": "Chemical & Plastics Manufacturing",
    "FIREWORKS_EXPLOSIVES": "Fireworks & Explosives",
    "CANNABIS": "Cannabis Operations",
    "ADULT_ENTERTAINMENT": "Adult Entertainment",
    "HAZARDOUS_WASTE": "Hazardous Waste",
    "OTHER_UNLISTED": "Other / Unlisted Class",
}

# ---------------------------------------------------------------------------
# Extracted Fields
# ---------------------------------------------------------------------------

FIELD_META: dict[str, tuple[str, str]] = {
    "insured_name": ("Business Name", "Legal or operating name of the insured company."),
    "business_description": ("Business Description", "Summary of what the business does."),
    "canonical_business_class": (
        "Business Category",
        "Standardized category used by Tarnfield's eligibility rules. Please confirm this matches the quoted source text.",
    ),
    "total_insured_value_usd": (
        "Total Insured Value (TIV)",
        "Combined value of all buildings, contents, and business interruption. If documents disagree, routing uses the higher figure until resolved.",
    ),
    "effective_date": ("Policy Start Date", "Requested date coverage begins."),
    "earliest_year_built": (
        "Oldest Building Year",
        "Earliest construction year across all property locations. Buildings built before 1960 require senior review; if missing, quoting is blocked.",
    ),
    "year_built": (
        "Oldest Building Year",
        "Earliest construction year across all property locations. Buildings built before 1960 require senior review.",
    ),
    "locations": ("Property Locations", "Schedule of Values (SOV) listing each covered address and insured value."),
    "claims_json": ("Claims History", "Prior 5-year loss runs and reported insurance claims."),
    "claims_history": ("Claims History", "Prior 5-year loss runs and reported insurance claims."),
}

# ---------------------------------------------------------------------------
# Eligibility Rule IDs
# ---------------------------------------------------------------------------

RULE_META: dict[str, tuple[str, str]] = {
    "RULE_CLASS_ELIGIBLE": ("Business Category Approved", "Standard business class within Tarnfield guidelines."),
    "RULE_CLASS_REFER": ("Business Category Referral", "Class needs Senior Underwriter or CUO review."),
    "RULE_CLASS_EXCLUDED": ("Business Category Excluded", "Class is not accepted under Tarnfield guidelines."),
    "RULE_STATE_ELIGIBLE": ("Territory Approved", "State is inside Tarnfield's core territory (OH, IN, MI, IL, PA)."),
    "RULE_STATE_REFER": ("Territory Referral", "Coastal/catastrophe-exposed state (FL, CA) requires senior review."),
    "RULE_STATE_OUTSIDE": ("Territory Unsupported", "State is outside Tarnfield's licensed appetite."),
    "RULE_STATE_MISSING": ("State Missing", "Location did not include a 2-letter US state code."),
    "RULE_YEAR_BUILT_OK": ("Building Age Approved", "Oldest building was built in 1960 or later."),
    "RULE_YEAR_BUILT_PRE_1960": ("Pre-1960 Building Referral", "Buildings constructed before 1960 require senior review."),
    "RULE_YEAR_BUILT_MISSING": ("Building Year Missing", "Oldest building year is blank; quoting is blocked until provided."),
    "RULE_CLAIMS_OK": ("Claims History Approved", "No claim above $100,000 in the past 5 years."),
    "RULE_CLAIMS_OVER_100K_5YR": ("Large Recent Claim Referral", "Claim above $100,000 within 5 years triggers senior review."),
}

# ---------------------------------------------------------------------------
# Miscellaneous Enums
# ---------------------------------------------------------------------------

SOURCE_LABELS: dict[str, str] = {
    "MANUAL": "Manual Upload",
    "EMAIL_BATCH": "Daily Intake Inbox",
    "EVAL_SET": "Evaluation Set",
}

DOC_CATEGORY_LABELS: dict[str, str] = {
    "APPLICATION": "Application Form",
    "SOV": "Schedule of Values",
    "CLAIMS_HISTORY": "Claims / Loss Runs",
    "COVER_NOTE": "Broker Cover Note",
    "BROKER_FOLLOWUP": "Broker Follow-Up",
    "UNKNOWN": "Supporting Document",
}

COMM_DIRECTION_LABELS: dict[str, tuple[str, str]] = {
    "OUTBOUND_SIMULATED": ("Follow-Up Sent (Simulated)", "badge-warn"),
    "REMINDER_SIMULATED": ("Day-5 Reminder (Simulated)", "badge-warn"),
    "INBOUND_RECORDED": ("Broker Reply Recorded", "badge-ok"),
}

NOTIF_KIND_LABELS: dict[str, str] = {
    "BATCH_DIGEST": "Daily Assignment Digest",
    "FILE_ASSIGNED": "Submission Assigned",
    "FILE_ESCALATED": "Escalated / Returned",
    "BROKER_REMINDER": "Broker Follow-Up Reminder",
    "CLOSED_INCOMPLETE": "Closed — Missing Info",
}

EVENT_TYPE_LABELS: dict[str, str] = {
    "G0_OVERRIDE": "Assignment Overridden",
    "G0_BATCH_OVERRIDE": "Batch Assignment Overridden",
    "DISCREPANCY_RESOLVED": "Conflict Resolved",
    "REASSIGNED": "Submission Reassigned",
    "ESCALATED": "Escalated to Higher Authority",
}

EXTRACTION_SOURCE_LABELS: dict[str, str] = {
    "AI_AGENT": "AI Extracted",
    "HUMAN_EDIT": "Edited by Reviewer",
    "MANUAL_FALLBACK": "Manual Entry",
}

MODEL_LABELS: dict[str, str] = {
    "HUMAN_EDIT": "Manual edit",
    "MANUAL_FALLBACK": "Manual entry",
    "DETERMINISTIC_FALLBACK": "Rule engine",
    "TEMPLATE_FALLBACK": "Built-in template",
}

BATCH_STATUS_META: dict[str, tuple[str, str]] = {
    "RUNNING": ("Running", "badge-info"),
    "PENDING_ASSIGNMENT_APPROVAL": ("Awaiting Assignment Approval", "badge-warn"),
    "COMPLETED": ("Completed", "badge-ok"),
    "COMPLETED_EMPTY": ("Completed (No New Files)", "badge"),
    "FAILED": ("Failed", "badge-bad"),
}

TRIGGER_LABELS: dict[str, str] = {
    "CRON": "Scheduled Daily Run",
    "MANUAL": "Manual Run",
}

OUTBOX_STATUS_LABELS: dict[str, str] = {
    "OUTBOX_ONLY": "Saved in Outbox (Simulated)",
    "SENT": "Sent",
    "FAILED": "Failed",
}

CITATION_META: dict[str, tuple[str, str, str]] = {
    "VERIFIED": (
        "Source Verified",
        "badge-ok",
        "This exact quote was found verbatim in the uploaded document text.",
    ),
    "UNVERIFIED_CITATION": (
        "Needs Manual Check",
        "badge-warn",
        "This quote could not be matched verbatim in the extracted document text (for example, on a scanned PDF). Please double-check the source file.",
    ),
}

SEVERITY_META: dict[str, tuple[str, str]] = {
    "BLOCKING": ("Blocks Quote", "badge-bad"),
    "WARNING": ("Review Note", "badge-warn"),
}

FAILURE_REASON_LABELS: dict[str, str] = {
    "QUOTA": "Daily AI limit reached — retry tomorrow or enter details manually",
    "TIMEOUT": "AI took too long to respond — please retry",
    "SCHEMA": "AI response format was unexpected — please retry",
    "ERROR": "Could not read documents automatically — retry or enter manually",
}


# ---------------------------------------------------------------------------
# Filter Functions
# ---------------------------------------------------------------------------

def status_label(code: str | None) -> str:
    if not code:
        return "—"
    return STATUS_META.get(code, (code.replace("_", " ").title(), "badge", ""))[0]


def status_badge_class(code: str | None) -> str:
    if not code:
        return "badge"
    return STATUS_META.get(code, (code, "badge", ""))[1]


def status_help(code: str | None) -> str:
    if not code:
        return ""
    return STATUS_META.get(code, (code, "badge", ""))[2]


def role_label(code: str | None) -> str:
    if not code:
        return "—"
    return ROLE_META.get(code, (code.replace("_", " ").title(), ""))[0]


def role_help(code: str | None) -> str:
    if not code:
        return ""
    return ROLE_META.get(code, (code, ""))[1]


def appetite_label(code: str | None) -> str:
    if not code:
        return "Pending"
    return APPETITE_META.get(code, (code.replace("_", " ").title(), "badge", ""))[0]


def appetite_badge_class(code: str | None) -> str:
    if not code:
        return "badge"
    return APPETITE_META.get(code, (code, "badge", ""))[1]


def appetite_help(code: str | None) -> str:
    if not code:
        return ""
    return APPETITE_META.get(code, (code, "badge", ""))[2]


def action_label(code: str | None) -> str:
    if not code:
        return "—"
    return ACTION_META.get(code, (code.replace("_", " ").title(), ""))[0]


def action_help(code: str | None) -> str:
    if not code:
        return ""
    return ACTION_META.get(code, (code, ""))[1]


def decision_label(code: str | None) -> str:
    if not code:
        return "—"
    return DECISION_META.get(code, code.replace("_", " ").title())


def decline_label(code: str | None) -> str:
    if not code:
        return "—"
    return DECLINE_META.get(code, (code.replace("_", " ").title(), ""))[0]


def decline_help(code: str | None) -> str:
    if not code:
        return ""
    return DECLINE_META.get(code, (code, ""))[1]


def class_label(code: str | None) -> str:
    if not code:
        return "Not identified"
    return CLASS_LABELS.get(code, code.replace("_", " ").title())


def field_label(code: str | None) -> str:
    if not code:
        return "—"
    return FIELD_META.get(code, (code.replace("_", " ").title(), ""))[0]


def field_help(code: str | None) -> str:
    if not code:
        return ""
    return FIELD_META.get(code, (code, ""))[1]


def rule_label(code: str | None) -> str:
    if not code:
        return "—"
    return RULE_META.get(code, (code.replace("_", " ").title(), ""))[0]


def rule_help(code: str | None) -> str:
    if not code:
        return ""
    return RULE_META.get(code, (code, ""))[1]


def source_label(code: str | None) -> str:
    return SOURCE_LABELS.get(code or "", (code or "—").replace("_", " ").title())


def doc_category_label(code: str | None) -> str:
    return DOC_CATEGORY_LABELS.get(code or "", (code or "Document").replace("_", " ").title())


def comm_direction_label(code: str | None) -> str:
    return COMM_DIRECTION_LABELS.get(code or "", ((code or "").replace("_", " ").title(), "badge"))[0]


def comm_direction_class(code: str | None) -> str:
    return COMM_DIRECTION_LABELS.get(code or "", ("", "badge"))[1]


def notif_kind_label(code: str | None) -> str:
    return NOTIF_KIND_LABELS.get(code or "", (code or "Notification").replace("_", " ").title())


def event_type_label(code: str | None) -> str:
    return EVENT_TYPE_LABELS.get(code or "", (code or "Event").replace("_", " ").title())


def extraction_source_label(code: str | None) -> str:
    return EXTRACTION_SOURCE_LABELS.get(code or "", (code or "—").replace("_", " ").title())


def model_label(code: str | None) -> str:
    if not code:
        return "—"
    if code in MODEL_LABELS:
        return MODEL_LABELS[code]
    return code


def batch_status_label(code: str | None) -> str:
    return BATCH_STATUS_META.get(code or "", ((code or "—").replace("_", " ").title(), "badge"))[0]


def batch_status_class(code: str | None) -> str:
    return BATCH_STATUS_META.get(code or "", ("", "badge"))[1]


def trigger_label(code: str | None) -> str:
    return TRIGGER_LABELS.get(code or "", (code or "—").replace("_", " ").title())


def outbox_status_label(code: str | None) -> str:
    return OUTBOX_STATUS_LABELS.get(code or "", (code or "—").replace("_", " ").title())


def citation_status_label(code: str | None) -> str:
    if not code:
        return "Not checked"
    return CITATION_META.get(code, (code.replace("_", " ").title(), "badge", ""))[0]


def citation_status_class(code: str | None) -> str:
    if not code:
        return "badge"
    return CITATION_META.get(code, ("", "badge", ""))[1]


def citation_status_help(code: str | None) -> str:
    if not code:
        return "No citation text recorded for this field."
    return CITATION_META.get(code, ("", "badge", ""))[2]


def severity_label(code: str | None) -> str:
    return SEVERITY_META.get(code or "", ((code or "Note").replace("_", " ").title(), "badge"))[0]


def severity_class(code: str | None) -> str:
    return SEVERITY_META.get(code or "", ("", "badge"))[1]


def failure_reason_label(code: str | None) -> str:
    if not code:
        return "Could not read documents automatically"
    return FAILURE_REASON_LABELS.get(code, code.replace("_", " ").title())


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
    if isinstance(val, datetime):
        return val.strftime("%d %b %Y")
    if isinstance(val, date):
        return val.strftime("%d %b %Y")
    s = str(val)
    try:
        return date.fromisoformat(s[:10]).strftime("%d %b %Y")
    except ValueError:
        return s


def fmt_datetime(val: Any) -> str:
    if val is None:
        return "—"
    if isinstance(val, datetime):
        return val.strftime("%d %b %Y, %H:%M UTC")
    return str(val)


def fmt_bytes(size: int | None) -> str:
    if size is None:
        return "—"
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def format_event_summary(event_type: str, details: dict[str, Any] | None, users_map: dict[Any, Any] | None = None) -> str:
    d = details or {}
    if event_type == "DISCREPANCY_RESOLVED":
        fname = field_label(str(d.get("field") or ""))
        return f"Resolved conflict on {fname} to {d.get('chosen_value')} — “{d.get('note')}”"
    if event_type in {"G0_OVERRIDE", "G0_BATCH_OVERRIDE"}:
        req = role_label(str(d.get("required_authority_level") or ""))
        return f"Assignment overridden (minimum level required: {req or 'Standard'})."
    if event_type == "REASSIGNED":
        return f"Reassigned to {d.get('to_email') or 'another underwriter'}."
    if event_type == "ESCALATED":
        nxt = role_label(str(d.get("next_tier") or ""))
        return f"Escalated to {nxt} (level {d.get('escalation_level', 1)}) — “{d.get('note')}”"
    return event_type_label(event_type)


def humanize_text(text: str | None) -> str:
    """Replace raw internal rule IDs and status/appetite codes in stored prose strings."""
    if not text:
        return ""
    out = str(text)
    out = out.replace("Appetite evaluated as ", "Eligibility result: ")
    out = out.replace("Appetite:", "Eligibility:")
    out = out.replace("TIV:", "Insured Value:")
    for code, (label, _help) in RULE_META.items():
        out = out.replace(code, label)
    for code, (label, _cls, _help) in APPETITE_META.items():
        out = out.replace(code, label)
    for code, (label, _cls, _help) in STATUS_META.items():
        out = out.replace(code, label)
    return out


def pretty_json(val: Any) -> str:
    try:
        return json.dumps(val, indent=2, default=str)
    except Exception:
        return str(val)


def register_template_helpers(env: Environment) -> None:
    """Register all friendly display filters & helpers on the Jinja2 environment."""
    filters = {
        "status_label": status_label,
        "status_badge_class": status_badge_class,
        "status_help": status_help,
        "role_label": role_label,
        "role_help": role_help,
        "appetite_label": appetite_label,
        "appetite_badge_class": appetite_badge_class,
        "appetite_help": appetite_help,
        "action_label": action_label,
        "action_help": action_help,
        "decision_label": decision_label,
        "decline_label": decline_label,
        "decline_help": decline_help,
        "class_label": class_label,
        "field_label": field_label,
        "field_help": field_help,
        "rule_label": rule_label,
        "rule_help": rule_help,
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
        "outbox_status_label": outbox_status_label,
        "citation_status_label": citation_status_label,
        "citation_status_class": citation_status_class,
        "citation_status_help": citation_status_help,
        "severity_label": severity_label,
        "severity_class": severity_class,
        "failure_reason_label": failure_reason_label,
        "fmt_currency": fmt_currency,
        "fmt_date": fmt_date,
        "fmt_datetime": fmt_datetime,
        "fmt_bytes": fmt_bytes,
        "humanize_text": humanize_text,
        "pretty_json": pretty_json,
    }
    env.filters.update(filters)
    env.globals["format_event_summary"] = format_event_summary
