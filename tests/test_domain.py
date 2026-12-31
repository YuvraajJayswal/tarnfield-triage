"""Unit tests for Stage 1 domain rules, flat Gemini schemas, and config normalization.

Runs with stdlib `unittest` (no DB or network required).
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
import unittest

from app.config import normalize_database_url
from app.domain.constants import (
    DEFAULT_APPETITE_GUIDE_V1_RULES,
    OPEN_FILE_CAP,
    AppetiteResult,
    CanonicalBusinessClass,
    DecisionType,
    DeclineReasonCode,
    RecommendedAction,
    SubmissionStatus,
    UserRole,
)
from app.domain.rules import (
    DomainRuleError,
    PoolCandidate,
    StateTransitionError,
    apply_citation_verification,
    can_leave_extraction_review,
    check_decline_matches_rule,
    check_override_authority,
    compute_authority_tier,
    evaluate_appetite,
    post_extraction_verify,
    propose_assignee,
    resolve_discrepancy,
    validate_decision,
    validate_state_transition,
    verify_citation_verbatim,
    working_days_elapsed,
)
from app.schemas.agents import (
    Agent1ExtractionOutput,
    Agent2RationaleOutput,
    Agent3CompletenessOutput,
    to_gemini_flat_schema,
)


def _assert_no_forbidden_schema_keys(node: object, path: str = "$") -> None:
    if isinstance(node, dict):
        for k, v in node.items():
            if k in {"$ref", "$defs", "anyOf", "oneOf", "allOf"}:
                raise AssertionError(f"Forbidden schema keyword {k!r} at {path}")
            if k == "type" and isinstance(v, list):
                raise AssertionError(f"Union type array {v!r} at {path}")
            _assert_no_forbidden_schema_keys(v, f"{path}.{k}")
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _assert_no_forbidden_schema_keys(item, f"{path}[{idx}]")


class TestConfigAndSchemas(unittest.TestCase):
    def test_normalize_database_url(self) -> None:
        self.assertEqual(
            normalize_database_url("postgresql://user:pass@host/db?sslmode=require"),
            "postgresql+psycopg://user:pass@host/db?sslmode=require",
        )
        self.assertEqual(
            normalize_database_url("postgres://user:pass@host/db"),
            "postgresql+psycopg://user:pass@host/db",
        )
        self.assertEqual(
            normalize_database_url("postgresql+psycopg://user:pass@host/db"),
            "postgresql+psycopg://user:pass@host/db",
        )

    def test_gemini_flat_schemas_have_no_refs_defs_or_unions(self) -> None:
        for model in (Agent1ExtractionOutput, Agent2RationaleOutput, Agent3CompletenessOutput):
            schema = to_gemini_flat_schema(model)
            _assert_no_forbidden_schema_keys(schema)
            self.assertEqual(schema.get("type"), "OBJECT")

        agent1 = to_gemini_flat_schema(Agent1ExtractionOutput)
        self.assertIn("earliest_year_built", agent1["properties"])
        self.assertIn("claims_json", agent1["properties"])


class TestAppetiteEngine(unittest.TestCase):
    def test_clean_eligible_file(self) -> None:
        ext = {
            "canonical_business_class": CanonicalBusinessClass.LIGHT_MANUFACTURING.value,
            "locations": [{"location_number": 1, "state_code": "OH", "year_built": 1998}],
            "earliest_year_built": 1998,
            "claims_json": [],
            "effective_date": "2027-01-15",
            "missing_fields": [],
            "discrepancies": [],
        }
        res = evaluate_appetite(ext, DEFAULT_APPETITE_GUIDE_V1_RULES)
        self.assertEqual(res["result"], AppetiteResult.ELIGIBLE.value)
        self.assertEqual(res["recommended_action"], RecommendedAction.QUOTE.value)

    def test_year_built_boundaries(self) -> None:
        base = {
            "canonical_business_class": CanonicalBusinessClass.OFFICES.value,
            "locations": [{"location_number": 1, "state_code": "OH", "year_built": 1959}],
            "earliest_year_built": 1959,
            "claims_json": [],
            "effective_date": "2027-01-15",
            "missing_fields": [],
            "discrepancies": [],
        }
        self.assertEqual(evaluate_appetite(base)["result"], AppetiteResult.REFER.value)

        base["earliest_year_built"] = 1960
        base["locations"][0]["year_built"] = 1960
        self.assertEqual(evaluate_appetite(base)["result"], AppetiteResult.ELIGIBLE.value)

        base["earliest_year_built"] = None
        base["missing_fields"] = ["earliest_year_built"]
        missing_res = evaluate_appetite(base)
        self.assertEqual(missing_res["result"], AppetiteResult.ELIGIBLE.value)
        self.assertEqual(missing_res["recommended_action"], RecommendedAction.REQUEST_INFO.value)

    def test_claims_boundaries(self) -> None:
        ext = {
            "canonical_business_class": CanonicalBusinessClass.RETAIL.value,
            "locations": [{"location_number": 1, "state_code": "PA", "year_built": 2005}],
            "earliest_year_built": 2005,
            "effective_date": "2027-01-01",
            "claims_json": [{"loss_date": "2025-06-01", "amount_usd": 100000}],
            "missing_fields": [],
            "discrepancies": [],
        }
        self.assertEqual(evaluate_appetite(ext)["result"], AppetiteResult.ELIGIBLE.value)

        ext["claims_json"] = [{"loss_date": "2025-06-01", "amount_usd": 100001}]
        self.assertEqual(evaluate_appetite(ext)["result"], AppetiteResult.REFER.value)

        ext["claims_json"] = [{"loss_date": "2020-12-31", "amount_usd": 250000}]
        self.assertEqual(evaluate_appetite(ext)["result"], AppetiteResult.ELIGIBLE.value)

    def test_multi_state_strictest_wins(self) -> None:
        ext = {
            "canonical_business_class": CanonicalBusinessClass.NON_HAZARDOUS_WAREHOUSING.value,
            "locations": [
                {"location_number": 1, "state_code": "OH", "year_built": 2010},
                {"location_number": 2, "state_code": "FL", "year_built": 2010},
            ],
            "earliest_year_built": 2010,
            "claims_json": [],
            "effective_date": "2027-01-01",
            "missing_fields": [],
            "discrepancies": [],
        }
        self.assertEqual(evaluate_appetite(ext)["result"], AppetiteResult.REFER.value)

        ext["locations"].append({"location_number": 3, "state_code": "TX", "year_built": 2010})
        self.assertEqual(evaluate_appetite(ext)["result"], AppetiteResult.OUTSIDE_APPETITE.value)
        self.assertEqual(evaluate_appetite(ext)["recommended_action"], RecommendedAction.DECLINE.value)


class TestRoutingAndOverrides(unittest.TestCase):
    def test_authority_tiers(self) -> None:
        self.assertIsNone(compute_authority_tier(None, "ELIGIBLE"))
        self.assertEqual(compute_authority_tier(10_000_000, "ELIGIBLE"), "UNDERWRITER")
        self.assertEqual(compute_authority_tier(10_000_001, "ELIGIBLE"), "SENIOR_UNDERWRITER")
        self.assertEqual(compute_authority_tier(5_000_000, "REFER"), "SENIOR_UNDERWRITER")
        self.assertEqual(compute_authority_tier(50_000_000, "ELIGIBLE"), "SENIOR_UNDERWRITER")
        self.assertEqual(compute_authority_tier(50_000_001, "ELIGIBLE"), "CUO")

    def test_open_file_cap_is_8_and_saturated_fallback(self) -> None:
        self.assertEqual(OPEN_FILE_CAP, 8)
        candidates = [
            PoolCandidate("u1", "UNDERWRITER", True, True, 7, datetime(2026, 12, 1, tzinfo=timezone.utc)),
            PoolCandidate("u2", "UNDERWRITER", True, True, 8, None),
        ]
        chosen, saturated, manual = propose_assignee(candidates, "UNDERWRITER")
        self.assertEqual(chosen, "u1")
        self.assertFalse(saturated)
        self.assertFalse(manual)

        # Both at cap 8 or above -> saturated fallback picks fewest open files (u1=8 vs u2=10)
        saturated_pool = [
            PoolCandidate("u1", "UNDERWRITER", True, True, 8, datetime(2026, 12, 2, tzinfo=timezone.utc)),
            PoolCandidate("u2", "UNDERWRITER", True, True, 10, datetime(2026, 12, 1, tzinfo=timezone.utc)),
        ]
        chosen, saturated, manual = propose_assignee(saturated_pool, "UNDERWRITER")
        self.assertEqual(chosen, "u1")
        self.assertTrue(saturated)
        self.assertFalse(manual)

    def test_batch_override_authority_check(self) -> None:
        with self.assertRaises(DomainRuleError):
            check_override_authority("UNDERWRITER", "SENIOR_UNDERWRITER")
        with self.assertRaises(DomainRuleError):
            check_override_authority("SENIOR_UNDERWRITER", "CUO")
        check_override_authority("SENIOR_UNDERWRITER", "SENIOR_UNDERWRITER")
        check_override_authority("CUO", "SENIOR_UNDERWRITER")


class TestCitationsDiscrepanciesAndDecisions(unittest.TestCase):
    def test_verbatim_citation_check(self) -> None:
        src = "Total Insured Value:\n  $4,500,000\nLocation 1: Columbus, OH"
        self.assertTrue(verify_citation_verbatim("Total Insured Value: $4,500,000", src))
        self.assertFalse(verify_citation_verbatim("Total Insured Value: $9,000,000", src))

        updated, unverified = apply_citation_verification(
            {
                "total_insured_value_usd": {
                    "filename": "app.pdf",
                    "location": "Page 1",
                    "quote": "Total Insured Value: $4,500,000",
                },
                "insured_name": {
                    "filename": "app.pdf",
                    "location": "Page 1",
                    "quote": "Fabricated quote not in document",
                },
            },
            {"app.pdf": src},
        )
        self.assertEqual(updated["total_insured_value_usd"]["status"], "VERIFIED")
        self.assertEqual(updated["insured_name"]["status"], "UNVERIFIED_CITATION")
        self.assertEqual(unverified, ["insured_name"])

    def test_post_extraction_discrepancy_and_resolution_guard(self) -> None:
        ext = post_extraction_verify(
            {
                "total_insured_value_usd": 7_500_000,
                "locations": [
                    {"location_number": 1, "total_location_value_usd": 6_200_000, "year_built": 2004},
                    {"location_number": 2, "total_location_value_usd": 6_200_000, "year_built": 2008},
                ],
                "missing_fields": [],
                "discrepancies": [],
            }
        )
        self.assertEqual(ext["total_insured_value_usd"], 12_400_000.0)
        self.assertEqual(ext["earliest_year_built"], 2004)
        self.assertEqual(len(ext["discrepancies"]), 1)

        ok, msg = can_leave_extraction_review(ext["discrepancies"])
        self.assertFalse(ok)
        self.assertIn("total_insured_value_usd", msg or "")

        with self.assertRaises(DomainRuleError):
            resolve_discrepancy(ext["discrepancies"], 0, "12400000", "", "user-1")

        resolved = resolve_discrepancy(
            ext["discrepancies"], 0, "12400000", "Confirmed SOV schedule with broker", "user-1"
        )
        ok_after, _ = can_leave_extraction_review(resolved)
        self.assertTrue(ok_after)

    def test_decline_reason_must_match_stored_rule_result(self) -> None:
        rules = [{"rule_id": "RULE_CLASS_EXCLUDED", "outcome": "OUTSIDE_APPETITE"}]
        self.assertTrue(check_decline_matches_rule("OUT_CLASS", rules, "READY_FOR_DECISION"))
        self.assertFalse(check_decline_matches_rule("OUT_STATE", rules, "READY_FOR_DECISION"))
        self.assertFalse(check_decline_matches_rule("INCOMPLETE", rules, "READY_FOR_DECISION"))
        self.assertTrue(check_decline_matches_rule("INCOMPLETE", [], "CLOSED_INCOMPLETE"))

    def test_decision_guardrails(self) -> None:
        # Missing earliest_year_built blocks QUOTE and OUT_PROPERTY
        with self.assertRaises(DomainRuleError):
            validate_decision(
                user_role=UserRole.UNDERWRITER.value,
                decision=DecisionType.QUOTE.value,
                decline_reason_code=None,
                decision_note="Offer terms",
                override_reason=None,
                extraction={"total_insured_value_usd": 4_000_000, "earliest_year_built": None, "missing_fields": ["earliest_year_built"], "discrepancies": []},
                appetite_result="ELIGIBLE",
                rules_applied_json=[],
                agent_recommendation="REQUEST_INFO",
                submission_status="READY_FOR_DECISION",
                g1_approved=True,
                g2_approved=True,
            )
        # Underwriter cannot quote >$10M
        with self.assertRaises(DomainRuleError):
            validate_decision(
                user_role=UserRole.UNDERWRITER.value,
                decision=DecisionType.QUOTE.value,
                decline_reason_code=None,
                decision_note="Offer terms",
                override_reason=None,
                extraction={"total_insured_value_usd": 15_000_000, "earliest_year_built": 2000, "missing_fields": [], "discrepancies": []},
                appetite_result="ELIGIBLE",
                rules_applied_json=[],
                agent_recommendation="QUOTE",
                submission_status="READY_FOR_DECISION",
                g1_approved=True,
                g2_approved=True,
            )
        # Unmatched decline reason rejected
        with self.assertRaises(DomainRuleError):
            validate_decision(
                user_role=UserRole.UNDERWRITER.value,
                decision=DecisionType.DECLINE.value,
                decline_reason_code=DeclineReasonCode.OUT_STATE.value,
                decision_note="Out of territory",
                override_reason="Override rationale that is long enough",
                extraction={"total_insured_value_usd": 4_000_000, "earliest_year_built": 2000, "missing_fields": [], "discrepancies": []},
                appetite_result="ELIGIBLE",
                rules_applied_json=[{"rule_id": "RULE_STATE_ELIGIBLE", "outcome": "ELIGIBLE"}],
                agent_recommendation="QUOTE",
                submission_status="READY_FOR_DECISION",
                g1_approved=True,
                g2_approved=True,
            )


class TestStateMachineAndWorkingDays(unittest.TestCase):
    def test_state_machine_rejects_escalation_self_transition(self) -> None:
        validate_state_transition(
            SubmissionStatus.EXTRACTION_REVIEW.value,
            SubmissionStatus.APPETITE_REVIEW.value,
        )
        with self.assertRaises(StateTransitionError):
            validate_state_transition(
                SubmissionStatus.READY_FOR_DECISION.value,
                SubmissionStatus.READY_FOR_DECISION.value,
            )
        with self.assertRaises(StateTransitionError):
            validate_state_transition(
                SubmissionStatus.EXTRACTION_REVIEW.value,
                SubmissionStatus.POLICY_STUB_PENDING.value,
            )

    def test_working_days_excludes_weekends_and_us_federal_holidays(self) -> None:
        # Wed Dec 31, 2026 -> Fri Jan 1, 2027 is New Year's Day (federal holiday!), Sat Jan 2, Sun Jan 3 -> Mon Jan 4 is day 1!
        start = datetime(2026, 12, 31, 10, 0, tzinfo=timezone.utc)
        self.assertEqual(working_days_elapsed(start, datetime(2027, 1, 1, 10, 0, tzinfo=timezone.utc)), 0)
        self.assertEqual(working_days_elapsed(start, datetime(2027, 1, 3, 10, 0, tzinfo=timezone.utc)), 0)
        self.assertEqual(working_days_elapsed(start, datetime(2027, 1, 4, 10, 0, tzinfo=timezone.utc)), 1)
        # Normal week with MLK Jr. Day (Mon Jan 18, 2027) excluded
        mlk_start = datetime(2027, 1, 15, 10, 0, tzinfo=timezone.utc)  # Fri
        self.assertEqual(working_days_elapsed(mlk_start, datetime(2027, 1, 19, 10, 0, tzinfo=timezone.utc)), 1)


if __name__ == "__main__":
    unittest.main()
