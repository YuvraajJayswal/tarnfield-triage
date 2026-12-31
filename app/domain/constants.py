"""Canonical enums, rule mappings, and US federal holidays for Tarnfield triage v1."""

from __future__ import annotations

from datetime import date
from enum import StrEnum


class UserRole(StrEnum):
    ASSISTANT = "ASSISTANT"
    UNDERWRITER = "UNDERWRITER"
    SENIOR_UNDERWRITER = "SENIOR_UNDERWRITER"
    CUO = "CUO"
    COMPLIANCE = "COMPLIANCE"
    ADMIN = "ADMIN"


class SubmissionStatus(StrEnum):
    INGESTED = "INGESTED"
    EXTRACTION_FAILED = "EXTRACTION_FAILED"
    ASSIGNMENT_PENDING = "ASSIGNMENT_PENDING"
    EXTRACTION_REVIEW = "EXTRACTION_REVIEW"
    APPETITE_REVIEW = "APPETITE_REVIEW"
    READY_FOR_DECISION = "READY_FOR_DECISION"
    WAITING_ON_BROKER = "WAITING_ON_BROKER"
    POLICY_STUB_PENDING = "POLICY_STUB_PENDING"
    DECIDED_QUOTED = "DECIDED_QUOTED"
    DECIDED_DECLINED = "DECIDED_DECLINED"
    DECIDED_REFERRED = "DECIDED_REFERRED"
    CLOSED_INCOMPLETE = "CLOSED_INCOMPLETE"


class AppetiteResult(StrEnum):
    ELIGIBLE = "ELIGIBLE"
    REFER = "REFER"
    OUTSIDE_APPETITE = "OUTSIDE_APPETITE"


class RecommendedAction(StrEnum):
    QUOTE = "QUOTE"
    DECLINE = "DECLINE"
    REFER = "REFER"
    REQUEST_INFO = "REQUEST_INFO"


class DecisionType(StrEnum):
    QUOTE = "QUOTE"
    DECLINE = "DECLINE"
    REFER = "REFER"


class DeclineReasonCode(StrEnum):
    OUT_CLASS = "OUT_CLASS"
    OUT_STATE = "OUT_STATE"
    OUT_PROPERTY = "OUT_PROPERTY"
    LOSS_HISTORY = "LOSS_HISTORY"
    INCOMPLETE = "INCOMPLETE"
    OTHER = "OTHER"


class GateName(StrEnum):
    G0_ASSIGNMENT = "G0_ASSIGNMENT"
    G1_EXTRACTION = "G1_EXTRACTION"
    G2_APPETITE = "G2_APPETITE"
    G3_BROKER_REQUEST = "G3_BROKER_REQUEST"
    G4_DECISION = "G4_DECISION"
    G5_POLICY_STUB = "G5_POLICY_STUB"


class NotificationKind(StrEnum):
    BATCH_DIGEST = "BATCH_DIGEST"
    FILE_ASSIGNED = "FILE_ASSIGNED"
    FILE_ESCALATED = "FILE_ESCALATED"
    BROKER_REMINDER = "BROKER_REMINDER"
    CLOSED_INCOMPLETE = "CLOSED_INCOMPLETE"


class CanonicalBusinessClass(StrEnum):
    OFFICES = "OFFICES"
    LIGHT_MANUFACTURING = "LIGHT_MANUFACTURING"
    NON_HAZARDOUS_WAREHOUSING = "NON_HAZARDOUS_WAREHOUSING"
    RETAIL = "RETAIL"
    COMMERCIAL_PRINTING = "COMMERCIAL_PRINTING"
    RESTAURANTS_HOSPITALITY = "RESTAURANTS_HOSPITALITY"
    CHEMICAL_PLASTICS_MANUFACTURING = "CHEMICAL_PLASTICS_MANUFACTURING"
    FIREWORKS_EXPLOSIVES = "FIREWORKS_EXPLOSIVES"
    CANNABIS = "CANNABIS"
    ADULT_ENTERTAINMENT = "ADULT_ENTERTAINMENT"
    HAZARDOUS_WASTE = "HAZARDOUS_WASTE"
    OTHER_UNLISTED = "OTHER_UNLISTED"


# Per CORRECTIONS.md #3: open-file cap is 8, counting any status before DECIDED_* / CLOSED_INCOMPLETE.
OPEN_FILE_CAP = 8

OPEN_STATUSES: frozenset[SubmissionStatus] = frozenset(
    {
        SubmissionStatus.EXTRACTION_REVIEW,
        SubmissionStatus.APPETITE_REVIEW,
        SubmissionStatus.READY_FOR_DECISION,
        SubmissionStatus.WAITING_ON_BROKER,
        SubmissionStatus.POLICY_STUB_PENDING,
    }
)

TERMINAL_STATUSES: frozenset[SubmissionStatus] = frozenset(
    {
        SubmissionStatus.DECIDED_QUOTED,
        SubmissionStatus.DECIDED_DECLINED,
        SubmissionStatus.DECIDED_REFERRED,
        SubmissionStatus.CLOSED_INCOMPLETE,
    }
)

UNDERWRITING_ROLES: frozenset[UserRole] = frozenset(
    {
        UserRole.UNDERWRITER,
        UserRole.SENIOR_UNDERWRITER,
        UserRole.CUO,
    }
)

AUTHORITY_LIMIT_USD: dict[UserRole, int | None] = {
    UserRole.UNDERWRITER: 10_000_000,
    UserRole.SENIOR_UNDERWRITER: 50_000_000,
    UserRole.CUO: None,  # Unlimited
}

AUTHORITY_RANK: dict[str, int] = {
    UserRole.UNDERWRITER.value: 1,
    UserRole.SENIOR_UNDERWRITER.value: 2,
    UserRole.CUO.value: 3,
}

# Per CORRECTIONS.md #15: each decline reason code must match a stored rule result
# (an OUTSIDE_APPETITE result or a CLOSED_INCOMPLETE result).
DECLINE_REASON_REQUIRED_RULES: dict[DeclineReasonCode, dict[str, object]] = {
    DeclineReasonCode.OUT_CLASS: {
        "rule_ids": frozenset({"RULE_CLASS_EXCLUDED"}),
        "expected_outcome": "OUTSIDE_APPETITE",
        "allows_status": frozenset(),
    },
    DeclineReasonCode.OUT_STATE: {
        "rule_ids": frozenset({"RULE_STATE_OUTSIDE"}),
        "expected_outcome": "OUTSIDE_APPETITE",
        "allows_status": frozenset(),
    },
    DeclineReasonCode.OUT_PROPERTY: {
        "rule_ids": frozenset({"RULE_YEAR_BUILT_PRE_1960", "RULE_PROPERTY_EXCLUDED"}),
        "expected_outcome": "OUTSIDE_APPETITE",
        "allows_status": frozenset(),
    },
    DeclineReasonCode.LOSS_HISTORY: {
        "rule_ids": frozenset({"RULE_CLAIMS_OVER_100K_5YR"}),
        "expected_outcome": "OUTSIDE_APPETITE",
        "allows_status": frozenset(),
    },
    DeclineReasonCode.INCOMPLETE: {
        "rule_ids": frozenset(),
        "expected_outcome": None,
        "allows_status": frozenset({SubmissionStatus.CLOSED_INCOMPLETE.value}),
    },
    DeclineReasonCode.OTHER: {
        "rule_ids": frozenset({"RULE_OTHER_OUTSIDE_APPETITE"}),
        "expected_outcome": "OUTSIDE_APPETITE",
        "allows_status": frozenset({SubmissionStatus.CLOSED_INCOMPLETE.value}),
    },
}

# Appetite Guide v1.0 default rules JSON (seeded into appetite_guides table).
DEFAULT_APPETITE_GUIDE_V1_RULES: dict[str, object] = {
    "eligible_classes": [
        CanonicalBusinessClass.OFFICES.value,
        CanonicalBusinessClass.LIGHT_MANUFACTURING.value,
        CanonicalBusinessClass.NON_HAZARDOUS_WAREHOUSING.value,
        CanonicalBusinessClass.RETAIL.value,
        CanonicalBusinessClass.COMMERCIAL_PRINTING.value,
    ],
    "refer_classes": [
        CanonicalBusinessClass.RESTAURANTS_HOSPITALITY.value,
        CanonicalBusinessClass.CHEMICAL_PLASTICS_MANUFACTURING.value,
    ],
    "excluded_classes": [
        CanonicalBusinessClass.FIREWORKS_EXPLOSIVES.value,
        CanonicalBusinessClass.CANNABIS.value,
        CanonicalBusinessClass.ADULT_ENTERTAINMENT.value,
        CanonicalBusinessClass.HAZARDOUS_WASTE.value,
        CanonicalBusinessClass.OTHER_UNLISTED.value,
    ],
    "eligible_states": ["OH", "IN", "MI", "IL", "PA"],
    "refer_states": ["FL", "CA"],
    "min_year_built": 1960,
    "claim_threshold_usd": 100_000,
    "claim_lookback_years": 5,
    "authority_underwriter_max_usd": 10_000_000,
    "authority_senior_max_usd": 50_000_000,
    "open_file_cap": OPEN_FILE_CAP,
}

# Per CORRECTIONS.md #18: 10-day broker SLA excludes weekends AND US federal holidays.
# Observed dates for 2025-2028 (OPM official US federal holiday calendar).
US_FEDERAL_HOLIDAYS: frozenset[date] = frozenset(
    {
        # 2025
        date(2025, 1, 1),   # New Year's Day
        date(2025, 1, 20),  # MLK Jr. Day
        date(2025, 2, 17),  # Presidents' Day
        date(2025, 5, 26),  # Memorial Day
        date(2025, 6, 19),  # Juneteenth
        date(2025, 7, 4),   # Independence Day
        date(2025, 9, 1),   # Labor Day
        date(2025, 10, 13), # Columbus Day
        date(2025, 11, 11), # Veterans Day
        date(2025, 11, 27), # Thanksgiving
        date(2025, 12, 25), # Christmas
        # 2026
        date(2026, 1, 1),   # New Year's Day
        date(2026, 1, 19),  # MLK Jr. Day
        date(2026, 2, 16),  # Presidents' Day
        date(2026, 5, 25),  # Memorial Day
        date(2026, 6, 19),  # Juneteenth
        date(2026, 7, 3),   # Independence Day (observed)
        date(2026, 9, 7),   # Labor Day
        date(2026, 10, 12), # Columbus Day
        date(2026, 11, 11), # Veterans Day
        date(2026, 11, 26), # Thanksgiving
        date(2026, 12, 25), # Christmas
        # 2027
        date(2027, 1, 1),   # New Year's Day
        date(2027, 1, 18),  # MLK Jr. Day
        date(2027, 2, 15),  # Presidents' Day
        date(2027, 5, 31),  # Memorial Day
        date(2027, 6, 18),  # Juneteenth (observed)
        date(2027, 7, 5),   # Independence Day (observed)
        date(2027, 9, 6),   # Labor Day
        date(2027, 10, 11), # Columbus Day
        date(2027, 11, 11), # Veterans Day
        date(2027, 11, 25), # Thanksgiving
        date(2027, 12, 24), # Christmas (observed)
        # 2028
        date(2028, 1, 1),   # New Year's Day (observed Dec 31 2027 if applicable)
        date(2028, 1, 17),  # MLK Jr. Day
        date(2028, 2, 21),  # Presidents' Day
        date(2028, 5, 29),  # Memorial Day
        date(2028, 6, 19),  # Juneteenth
        date(2028, 7, 4),   # Independence Day
        date(2028, 9, 4),   # Labor Day
        date(2028, 10, 9),  # Columbus Day
        date(2028, 11, 10), # Veterans Day (observed)
        date(2028, 11, 23), # Thanksgiving
        date(2028, 12, 25), # Christmas
    }
)
