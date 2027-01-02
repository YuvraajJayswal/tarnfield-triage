"""Deterministic business rules for Tarnfield underwriting triage v1.

All appetite math, authority tiers, round-robin assignment, citation checks,
decline rule matching, discrepancy guards, state transitions, and SLA
working-day calculations run in Python code — never in the LLM.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import re
from typing import Any

from app.domain.constants import (
    AUTHORITY_LIMIT_USD,
    AUTHORITY_RANK,
    DECLINE_REASON_REQUIRED_RULES,
    DEFAULT_APPETITE_GUIDE_V1_RULES,
    OPEN_FILE_CAP,
    US_FEDERAL_HOLIDAYS,
    AppetiteResult,
    DecisionType,
    DeclineReasonCode,
    RecommendedAction,
    SubmissionStatus,
    UserRole,
)

_WHITESPACE_RE = re.compile(r"\s+")


class DomainRuleError(ValueError):
    """Raised when a domain invariant or authorization rule fails."""


class StateTransitionError(ValueError):
    """Raised when an invalid submission state transition is attempted (HTTP 409)."""


def normalize_whitespace(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text).strip()


def verify_citation_verbatim(quote: str | None, source_text: str | None) -> bool:
    """Return True iff citation quote appears verbatim in source_text (whitespace normalised).

    Per CORRECTIONS.md #12: missing or non-matching quotes must be marked UNVERIFIED_CITATION.
    """
    if not quote or not source_text:
        return False
    norm_quote = normalize_whitespace(quote)
    if not norm_quote:
        return False
    norm_source = normalize_whitespace(source_text)
    return norm_quote in norm_source


def apply_citation_verification(
    citations_json: dict[str, Any],
    source_texts_by_filename: dict[str, str],
) -> tuple[dict[str, Any], list[str]]:
    """Annotate citations with VERIFIED / UNVERIFIED_CITATION status.

    Returns (updated_citations_json, unverified_field_names).
    """
    updated: dict[str, Any] = {}
    unverified: list[str] = []
    combined_source = "\n".join(source_texts_by_filename.values())

    for field_name, meta in (citations_json or {}).items():
        if not isinstance(meta, dict):
            updated[field_name] = {"status": "UNVERIFIED_CITATION", "raw": meta}
            unverified.append(field_name)
            continue

        filename = str(meta.get("filename") or "")
        quote = meta.get("quote")
        target_text = source_texts_by_filename.get(filename) or combined_source
        is_ok = verify_citation_verbatim(quote, target_text)
        entry = dict(meta)
        if is_ok:
            entry["status"] = "VERIFIED"
        else:
            entry["status"] = "UNVERIFIED_CITATION"
            unverified.append(field_name)
        updated[field_name] = entry

    return updated, unverified


def _to_decimal(val: Any) -> Decimal | None:
    if val is None or val == "":
        return None
    try:
        return Decimal(str(val))
    except Exception:
        return None


def _subtract_years(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year - years)
    except ValueError:
        # Feb 29 -> Feb 28
        return d.replace(month=2, day=28, year=d.year - years)


def post_extraction_verify(extraction: dict[str, Any]) -> dict[str, Any]:
    """Deterministic verification after Agent 1 extraction.

    - Re-sums location values (total_location_value_usd or building + contents + bi).
    - Flags TIV discrepancy if SOV sum differs from stated TIV by > $1.
    - Sets effective total_insured_value_usd = max(stated_tiv, sov_sum) (conservative routing).
    - Recomputes earliest_year_built across locations and flags missing if any location lacks it.
    """
    result = dict(extraction)
    locations = list(result.get("locations") or [])
    missing_fields = list(result.get("missing_fields") or [])
    discrepancies = list(result.get("discrepancies") or [])

    stated_tiv = _to_decimal(result.get("total_insured_value_usd"))
    sov_sum = Decimal("0")
    has_sov_values = False
    years: list[int] = []
    any_missing_year = False

    for loc in locations:
        loc_total = _to_decimal(loc.get("total_location_value_usd"))
        if loc_total is None:
            parts = [
                _to_decimal(loc.get("building_value_usd")),
                _to_decimal(loc.get("contents_value_usd")),
                _to_decimal(loc.get("bi_value_usd")),
            ]
            if any(p is not None for p in parts):
                loc_total = sum((p for p in parts if p is not None), Decimal("0"))
        if loc_total is not None:
            sov_sum += loc_total
            has_sov_values = True

        yb = loc.get("year_built")
        if yb is None:
            any_missing_year = True
        else:
            years.append(int(yb))

    if has_sov_values:
        if stated_tiv is not None and abs(sov_sum - stated_tiv) > Decimal("1"):
            already_flagged = any(
                d.get("field") == "total_insured_value_usd" for d in discrepancies
            )
            if not already_flagged:
                discrepancies.append(
                    {
                        "field": "total_insured_value_usd",
                        "source_a": "stated_submission",
                        "value_a": f"{stated_tiv:.2f}",
                        "source_b": "sov_sum",
                        "value_b": f"{sov_sum:.2f}",
                        "note": "Stated TIV differs from computed SOV sum by more than $1. Conservative routing uses higher value until resolved at G1.",
                        "status": "OPEN",
                    }
                )
            result["total_insured_value_usd"] = float(max(stated_tiv, sov_sum))
        elif stated_tiv is None:
            result["total_insured_value_usd"] = float(sov_sum)

    if years:
        result["earliest_year_built"] = min(years)
    elif result.get("earliest_year_built") is not None:
        result["earliest_year_built"] = int(result["earliest_year_built"])

    if (locations and any_missing_year) or result.get("earliest_year_built") is None:
        if "earliest_year_built" not in missing_fields:
            missing_fields.append("earliest_year_built")

    # Normalize any legacy "year_built" / "claims" names if returned by LLM.
    normalized_missing: list[str] = []
    for f in missing_fields:
        mapped = "earliest_year_built" if f == "year_built" else (
            "claims_json" if f in {"claims", "claims_history"} else f
        )
        if mapped not in normalized_missing:
            normalized_missing.append(mapped)

    # Ensure every discrepancy defaults to OPEN status.
    normalized_discrepancies: list[dict[str, Any]] = []
    for d in discrepancies:
        entry = dict(d)
        entry.setdefault("status", "OPEN")
        normalized_discrepancies.append(entry)

    result["missing_fields"] = normalized_missing
    result["discrepancies"] = normalized_discrepancies
    return result


def open_discrepancies(discrepancies: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Return discrepancies that have not been resolved by a human at G1."""
    return [
        d
        for d in (discrepancies or [])
        if str(d.get("status", "OPEN")).upper() != "RESOLVED"
    ]


def resolve_discrepancy(
    discrepancies: list[dict[str, Any]],
    index: int,
    chosen_value: str,
    note: str,
    user_id: str,
    resolved_at: datetime | None = None,
) -> list[dict[str, Any]]:
    """Resolve one discrepancy at G1 with a required human note (CORRECTIONS.md #14)."""
    if index < 0 or index >= len(discrepancies):
        raise DomainRuleError(f"Discrepancy index {index} out of range.")
    if not chosen_value or not chosen_value.strip():
        raise DomainRuleError("A chosen or corrected value is required to resolve a discrepancy.")
    if not note or not note.strip():
        raise DomainRuleError("A resolution note is required to resolve a discrepancy.")

    ts = (resolved_at or datetime.now(timezone.utc)).isoformat()
    updated = [dict(d) for d in discrepancies]
    updated[index]["status"] = "RESOLVED"
    updated[index]["resolved_value"] = chosen_value.strip()
    updated[index]["resolution_note"] = note.strip()
    updated[index]["resolved_by_user_id"] = user_id
    updated[index]["resolved_at"] = ts
    return updated


def evaluate_appetite(
    extraction: dict[str, Any],
    guide_rules: dict[str, Any] | None = None,
    reference_date: date | None = None,
) -> dict[str, Any]:
    """Deterministic Appetite Engine v1.0 (strictest-wins: OUTSIDE_APPETITE > REFER > ELIGIBLE).

    Per CORRECTIONS.md #13, appetite rules always run in Python code, never in the LLM.
    Uses canonical field names `earliest_year_built` and `claims_json` (CORRECTIONS.md #16).
    """
    rules = guide_rules or DEFAULT_APPETITE_GUIDE_V1_RULES
    eligible_classes = set(rules["eligible_classes"])  # type: ignore[arg-type]
    refer_classes = set(rules["refer_classes"])  # type: ignore[arg-type]
    excluded_classes = set(rules["excluded_classes"])  # type: ignore[arg-type]
    eligible_states = {s.upper() for s in rules["eligible_states"]}  # type: ignore[attr-defined]
    refer_states = {s.upper() for s in rules["refer_states"]}  # type: ignore[attr-defined]
    min_year_built = int(rules["min_year_built"])  # type: ignore[arg-type]
    claim_threshold = Decimal(str(rules["claim_threshold_usd"]))
    lookback_years = int(rules["claim_lookback_years"])  # type: ignore[arg-type]

    rules_applied: list[dict[str, Any]] = []
    outcomes: list[str] = []

    def _record(rule_id: str, rule_text: str, outcome: str, evaluated_value: str, citation: str | None = None) -> None:
        rules_applied.append(
            {
                "rule_id": rule_id,
                "rule_text": rule_text,
                "outcome": outcome,
                "evaluated_value": evaluated_value,
                "citation": citation,
            }
        )
        if outcome in {"ELIGIBLE", "REFER", "OUTSIDE_APPETITE"}:
            outcomes.append(outcome)

    citations = extraction.get("citations_json") or {}
    class_cit = None
    if isinstance(citations.get("canonical_business_class"), dict):
        class_cit = citations["canonical_business_class"].get("location")

    # 1. Business class rule
    biz_class = extraction.get("canonical_business_class")
    if biz_class in excluded_classes or biz_class is None:
        _record(
            "RULE_CLASS_EXCLUDED",
            "Business class must not be in excluded classes or unlisted.",
            "OUTSIDE_APPETITE",
            str(biz_class or "MISSING"),
            class_cit,
        )
    elif biz_class in refer_classes:
        _record(
            "RULE_CLASS_REFER",
            "Business class requires Senior/CUO referral.",
            "REFER",
            str(biz_class),
            class_cit,
        )
    elif biz_class in eligible_classes:
        _record(
            "RULE_CLASS_ELIGIBLE",
            "Business class is within standard appetite.",
            "ELIGIBLE",
            str(biz_class),
            class_cit,
        )
    else:
        _record(
            "RULE_CLASS_EXCLUDED",
            "Unrecognized business class treated as outside appetite.",
            "OUTSIDE_APPETITE",
            str(biz_class),
            class_cit,
        )

    # 2. State rule across all locations (strictest-wins)
    locations = extraction.get("locations") or []
    for loc in locations:
        st = (loc.get("state_code") or "").strip().upper()
        loc_cit = loc.get("citation_ref")
        if not st:
            _record(
                "RULE_STATE_MISSING",
                "Location state code is missing.",
                "INFO",
                f"Location #{loc.get('location_number', '?')}",
                loc_cit,
            )
            continue
        if st in eligible_states:
            _record(
                "RULE_STATE_ELIGIBLE",
                f"State {st} is eligible.",
                "ELIGIBLE",
                st,
                loc_cit,
            )
        elif st in refer_states:
            _record(
                "RULE_STATE_REFER",
                f"State {st} requires referral.",
                "REFER",
                st,
                loc_cit,
            )
        else:
            _record(
                "RULE_STATE_OUTSIDE",
                f"State {st} is outside Tarnfield appetite.",
                "OUTSIDE_APPETITE",
                st,
                loc_cit,
            )

    # 3. Earliest year built boundary (< 1960 = REFER, >= 1960 = ELIGIBLE)
    earliest_yb = extraction.get("earliest_year_built")
    yb_cit = None
    if isinstance(citations.get("earliest_year_built"), dict):
        yb_cit = citations["earliest_year_built"].get("location")
    if earliest_yb is not None:
        yb_int = int(earliest_yb)
        if yb_int < min_year_built:
            _record(
                "RULE_YEAR_BUILT_PRE_1960",
                f"Buildings built before {min_year_built} require referral.",
                "REFER",
                str(yb_int),
                yb_cit,
            )
        else:
            _record(
                "RULE_YEAR_BUILT_OK",
                f"Earliest building year built >= {min_year_built}.",
                "ELIGIBLE",
                str(yb_int),
                yb_cit,
            )
    else:
        _record(
            "RULE_YEAR_BUILT_MISSING",
            "earliest_year_built is missing; blocks QUOTE until provided.",
            "INFO",
            "MISSING",
            yb_cit,
        )

    # 4. Claims > $100,000 within lookback years of reference_date
    eff_date = extraction.get("effective_date")
    if reference_date is None:
        if isinstance(eff_date, date):
            reference_date = eff_date
        elif isinstance(eff_date, str) and eff_date:
            try:
                reference_date = date.fromisoformat(eff_date[:10])
            except ValueError:
                reference_date = date.today()
        else:
            reference_date = date.today()
    cutoff = _subtract_years(reference_date, lookback_years)

    claims = extraction.get("claims_json") or []
    triggered_large_claim = False
    for claim in claims:
        amount = _to_decimal(claim.get("amount_usd"))
        loss_raw = claim.get("loss_date")
        if amount is None or not loss_raw:
            continue
        try:
            loss_dt = loss_raw if isinstance(loss_raw, date) else date.fromisoformat(str(loss_raw)[:10])
        except ValueError:
            continue
        if amount > claim_threshold and loss_dt >= cutoff:
            triggered_large_claim = True
            _record(
                "RULE_CLAIMS_OVER_100K_5YR",
                f"Claim over ${claim_threshold:,.0f} within {lookback_years} years requires referral.",
                "REFER",
                f"${amount:,.2f} on {loss_dt.isoformat()}",
                claim.get("citation"),
            )
    if not triggered_large_claim:
        _record(
            "RULE_CLAIMS_OK",
            f"No claims over ${claim_threshold:,.0f} within {lookback_years} years.",
            "ELIGIBLE",
            f"{len(claims)} claim(s) checked",
            None,
        )

    # Strictest-wins aggregation
    if AppetiteResult.OUTSIDE_APPETITE.value in outcomes:
        overall = AppetiteResult.OUTSIDE_APPETITE.value
    elif AppetiteResult.REFER.value in outcomes:
        overall = AppetiteResult.REFER.value
    else:
        overall = AppetiteResult.ELIGIBLE.value

    missing_fields = extraction.get("missing_fields") or []
    discrepancies = open_discrepancies(extraction.get("discrepancies") or [])

    if overall == AppetiteResult.OUTSIDE_APPETITE.value:
        rec = RecommendedAction.DECLINE.value
    elif overall == AppetiteResult.REFER.value:
        rec = RecommendedAction.REFER.value
    elif missing_fields or discrepancies:
        rec = RecommendedAction.REQUEST_INFO.value
    else:
        rec = RecommendedAction.QUOTE.value

    triggered_ids = [
        r["rule_id"] for r in rules_applied if r["outcome"] in {"OUTSIDE_APPETITE", "REFER"}
    ]
    if triggered_ids:
        rationale = f"Appetite evaluated as {overall} triggered by: {', '.join(triggered_ids)}. Recommended action: {rec}."
    else:
        rationale = f"All evaluated rules passed ({overall}). Recommended action: {rec}."

    return {
        "result": overall,
        "recommended_action": rec,
        "rules_applied_json": rules_applied,
        "rationale": rationale,
    }


def compute_authority_tier(
    total_insured_value_usd: Decimal | float | int | None,
    appetite_result: str | None,
) -> str | None:
    """Return required authority tier (`UNDERWRITER`, `SENIOR_UNDERWRITER`, `CUO`), or None if TIV null."""
    tiv = _to_decimal(total_insured_value_usd)
    if tiv is None:
        return None
    if tiv > Decimal("50000000"):
        return UserRole.CUO.value
    if tiv > Decimal("10000000") or appetite_result == AppetiteResult.REFER.value:
        return UserRole.SENIOR_UNDERWRITER.value
    return UserRole.UNDERWRITER.value


def check_override_authority(
    assignee_role: str,
    required_tier: str | None,
) -> None:
    """Ensure assignee role meets required authority tier (used by single G0 AND batch G0 overrides, #11)."""
    if required_tier is None:
        if assignee_role not in AUTHORITY_RANK:
            raise DomainRuleError(f"Role {assignee_role} cannot hold underwriting assignments.")
        return
    if assignee_role not in AUTHORITY_RANK:
        raise DomainRuleError(f"Role {assignee_role} cannot be assigned a submission.")
    if AUTHORITY_RANK[assignee_role] < AUTHORITY_RANK[required_tier]:
        raise DomainRuleError(
            f"Authority check failed: {assignee_role} cannot be assigned a file requiring {required_tier}."
        )


@dataclass(frozen=True)
class PoolCandidate:
    id: str
    role: str
    is_active: bool
    in_round_robin_pool: bool
    open_count: int
    last_assigned_at: datetime | None


def propose_assignee(
    candidates: list[PoolCandidate],
    required_tier: str | None,
    batch_proposed_counts: dict[str, int] | None = None,
    open_file_cap: int = OPEN_FILE_CAP,
) -> tuple[str | None, bool, bool]:
    """Select next round-robin assignee using open-file cap (default 8, CORRECTIONS.md #3).

    Returns (proposed_user_id, pool_saturated, requires_manual_assignment).
    """
    if required_tier is None:
        return None, False, True

    batch_counts = batch_proposed_counts or {}
    tier_order = [UserRole.UNDERWRITER.value, UserRole.SENIOR_UNDERWRITER.value, UserRole.CUO.value]
    start_idx = tier_order.index(required_tier) if required_tier in tier_order else 0

    for tier in tier_order[start_idx:]:
        pool = [
            c
            for c in candidates
            if c.role == tier and c.is_active and c.in_round_robin_pool
        ]
        if not pool:
            continue

        def _effective_open(c: PoolCandidate) -> int:
            return c.open_count + batch_counts.get(c.id, 0)

        def _sort_key_rr(c: PoolCandidate) -> tuple[int, float, str]:
            # NULLS FIRST on last_assigned_at
            if c.last_assigned_at is None:
                return (0, 0.0, c.id)
            return (1, c.last_assigned_at.timestamp(), c.id)

        eligible = [c for c in pool if _effective_open(c) < open_file_cap]
        if tier == UserRole.CUO.value and len(pool) == 1 and not eligible:
            # Single CUO always receives >$50M escalations.
            return pool[0].id, True, False

        if eligible:
            # Prefer least-recently-assigned; also avoid doubling within a batch when idle peers exist.
            min_batch = min(batch_counts.get(c.id, 0) for c in eligible)
            preferred = [c for c in eligible if batch_counts.get(c.id, 0) == min_batch]
            preferred.sort(key=_sort_key_rr)
            return preferred[0].id, False, False

        # Saturated-pool fallback (all active pool members at >= cap): fewest open files, oldest last_assigned_at.
        pool.sort(key=lambda c: (_effective_open(c), *_sort_key_rr(c)))
        return pool[0].id, True, False

    return None, False, True


def check_decline_matches_rule(
    decline_reason_code: str,
    rules_applied_json: list[dict[str, Any]],
    submission_status: str,
) -> bool:
    """Verify decline reason code matches a stored rule result (CORRECTIONS.md #15)."""
    try:
        code = DeclineReasonCode(decline_reason_code)
    except ValueError:
        return False

    spec = DECLINE_REASON_REQUIRED_RULES[code]
    allowed_statuses: frozenset[str] = spec["allows_status"]  # type: ignore[assignment]
    if submission_status in allowed_statuses:
        return True

    required_rule_ids: frozenset[str] = spec["rule_ids"]  # type: ignore[assignment]
    expected_outcome = spec["expected_outcome"]
    for rule in rules_applied_json or []:
        if (
            rule.get("rule_id") in required_rule_ids
            and rule.get("outcome") == expected_outcome
        ):
            return True
    return False


def validate_decision(
    *,
    user_role: str,
    decision: str,
    decline_reason_code: str | None,
    decision_note: str,
    override_reason: str | None,
    extraction: dict[str, Any],
    appetite_result: str,
    rules_applied_json: list[dict[str, Any]],
    agent_recommendation: str,
    submission_status: str,
    g1_approved: bool,
    g2_approved: bool,
) -> dict[str, Any]:
    """Enforce all server-side Gate G4 decision guardrails.

    Returns {"is_override": bool, "requires_escalation": bool, "next_tier": str | None}.
    """
    if user_role not in AUTHORITY_LIMIT_USD:
        raise DomainRuleError(f"Role {user_role} is not authorized to make underwriting decisions.")

    role_enum = UserRole(user_role)
    if decision not in {d.value for d in DecisionType}:
        raise DomainRuleError(f"Invalid decision: {decision}")

    if not decision_note or not decision_note.strip():
        raise DomainRuleError("decision_note is required.")

    tiv = _to_decimal(extraction.get("total_insured_value_usd"))
    earliest_yb = extraction.get("earliest_year_built")
    missing_fields = set(extraction.get("missing_fields") or [])
    is_override = decision != agent_recommendation

    if decision == DecisionType.QUOTE.value:
        if not g1_approved or not g2_approved:
            raise DomainRuleError("QUOTE requires both Gate G1 (Extraction) and Gate G2 (Appetite) approvals.")
        if open_discrepancies(extraction.get("discrepancies") or []):
            raise DomainRuleError("QUOTE is blocked while open discrepancies remain.")
        if earliest_yb is None or "earliest_year_built" in missing_fields:
            raise DomainRuleError("QUOTE is blocked when earliest_year_built is missing.")
        limit = AUTHORITY_LIMIT_USD[role_enum]
        if limit is not None and (tiv is None or tiv > Decimal(str(limit))):
            raise DomainRuleError(
                f"{user_role} cannot QUOTE TIV above ${limit:,.0f} (current: {tiv})."
            )
        if appetite_result != AppetiteResult.ELIGIBLE.value:
            is_override = True
            if role_enum == UserRole.UNDERWRITER:
                raise DomainRuleError("UNDERWRITER can QUOTE only ELIGIBLE submissions.")
            if role_enum == UserRole.SENIOR_UNDERWRITER and appetite_result == AppetiteResult.OUTSIDE_APPETITE.value:
                raise DomainRuleError("SENIOR_UNDERWRITER cannot QUOTE OUTSIDE_APPETITE submissions.")

    elif decision == DecisionType.DECLINE.value:
        if not decline_reason_code:
            raise DomainRuleError("decline_reason_code is required for DECLINE.")
        if decline_reason_code == DeclineReasonCode.OUT_PROPERTY.value and earliest_yb is None:
            raise DomainRuleError(
                "DECLINE(OUT_PROPERTY) is blocked when earliest_year_built is missing."
            )
        if not check_decline_matches_rule(decline_reason_code, rules_applied_json, submission_status):
            raise DomainRuleError(
                f"Decline reason {decline_reason_code} does not match any stored OUTSIDE_APPETITE rule result or CLOSED_INCOMPLETE status."
            )

    if is_override:
        if not override_reason or len(override_reason.strip()) < 15:
            raise DomainRuleError(
                "Overriding the agent recommendation or appetite requires override_reason (min 15 characters)."
            )

    requires_escalation = False
    next_tier: str | None = None
    if decision == DecisionType.REFER.value and role_enum != UserRole.CUO:
        requires_escalation = True
        next_tier = (
            UserRole.SENIOR_UNDERWRITER.value
            if role_enum == UserRole.UNDERWRITER
            else UserRole.CUO.value
        )

    return {
        "is_override": is_override,
        "requires_escalation": requires_escalation,
        "next_tier": next_tier,
    }


def can_leave_extraction_review(
    discrepancies: list[dict[str, Any]] | None,
) -> tuple[bool, str | None]:
    """Per CORRECTIONS.md #14: files with open discrepancies cannot leave EXTRACTION_REVIEW."""
    remaining = open_discrepancies(discrepancies)
    if remaining:
        fields = ", ".join(str(d.get("field", "unknown")) for d in remaining)
        return False, f"Cannot approve G1 while open discrepancies remain: {fields}."
    return True, None


# Allowed transitions across the 12 PRD states.
# Note CORRECTIONS.md #17: escalation in READY_FOR_DECISION is an assignee change
# + stage_history row, NOT a status self-transition!
ALLOWED_TRANSITIONS: dict[SubmissionStatus, frozenset[SubmissionStatus]] = {
    SubmissionStatus.INGESTED: frozenset(
        {SubmissionStatus.ASSIGNMENT_PENDING, SubmissionStatus.EXTRACTION_FAILED}
    ),
    SubmissionStatus.EXTRACTION_FAILED: frozenset(
        {SubmissionStatus.INGESTED, SubmissionStatus.ASSIGNMENT_PENDING}
    ),
    SubmissionStatus.ASSIGNMENT_PENDING: frozenset({SubmissionStatus.EXTRACTION_REVIEW}),
    SubmissionStatus.EXTRACTION_REVIEW: frozenset(
        {SubmissionStatus.APPETITE_REVIEW, SubmissionStatus.WAITING_ON_BROKER}
    ),
    SubmissionStatus.APPETITE_REVIEW: frozenset(
        {
            SubmissionStatus.READY_FOR_DECISION,
            SubmissionStatus.EXTRACTION_REVIEW,
            SubmissionStatus.WAITING_ON_BROKER,
        }
    ),
    SubmissionStatus.READY_FOR_DECISION: frozenset(
        {SubmissionStatus.WAITING_ON_BROKER, SubmissionStatus.POLICY_STUB_PENDING}
    ),
    SubmissionStatus.WAITING_ON_BROKER: frozenset(
        {
            SubmissionStatus.EXTRACTION_REVIEW,
            SubmissionStatus.POLICY_STUB_PENDING,
            SubmissionStatus.CLOSED_INCOMPLETE,
        }
    ),
    SubmissionStatus.POLICY_STUB_PENDING: frozenset(
        {
            SubmissionStatus.DECIDED_QUOTED,
            SubmissionStatus.DECIDED_DECLINED,
            SubmissionStatus.DECIDED_REFERRED,
        }
    ),
    SubmissionStatus.CLOSED_INCOMPLETE: frozenset({SubmissionStatus.EXTRACTION_REVIEW}),
    SubmissionStatus.DECIDED_QUOTED: frozenset(),
    SubmissionStatus.DECIDED_DECLINED: frozenset(),
    SubmissionStatus.DECIDED_REFERRED: frozenset(),
}


def validate_state_transition(from_status: str, to_status: str) -> None:
    """Raise StateTransitionError (HTTP 409) on invalid transition."""
    try:
        src = SubmissionStatus(from_status)
        dst = SubmissionStatus(to_status)
    except ValueError as exc:
        raise StateTransitionError(f"Unknown status in transition: {from_status} -> {to_status}") from exc

    if dst not in ALLOWED_TRANSITIONS[src]:
        raise StateTransitionError(
            f"Invalid state transition: {src.value} -> {dst.value}"
        )


def is_working_day(d: date, holidays: frozenset[date] = US_FEDERAL_HOLIDAYS) -> bool:
    """True for Mon-Fri excluding US federal holidays (CORRECTIONS.md #18)."""
    return d.weekday() < 5 and d not in holidays


def working_days_elapsed(
    start_dt: datetime,
    end_dt: datetime,
    holidays: frozenset[date] = US_FEDERAL_HOLIDAYS,
) -> int:
    """Count full US working days elapsed strictly after start_dt.date() through end_dt.date()."""
    start_d = start_dt.astimezone(timezone.utc).date()
    end_d = end_dt.astimezone(timezone.utc).date()
    if end_d <= start_d:
        return 0
    count = 0
    cursor = start_d + timedelta(days=1)
    while cursor <= end_d:
        if is_working_day(cursor, holidays):
            count += 1
        cursor += timedelta(days=1)
    return count
