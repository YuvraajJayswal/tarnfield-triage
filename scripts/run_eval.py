"""Run the 10-file evaluation set once per file and persist metrics to Postgres (CORRECTIONS.md #8)."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import time
from typing import Any
import uuid

from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_session_factory
from app.domain.rules import compute_authority_tier, evaluate_appetite, open_discrepancies
from app.models import EvaluationResult, EvaluationRun
from app.services.agents import run_extraction_agent
from app.services.preprocessing import preprocess_document
from app.services.workflow import get_active_guide

ROOT_DIR = Path(__file__).resolve().parent.parent
EVAL_DIR = ROOT_DIR / "eval_set"


def _norm_str(val: Any) -> str:
    return " ".join(str(val or "").strip().lower().split())


def score_case(expected: dict[str, Any], actual_ext: dict[str, Any], app_eval: dict[str, Any], tier: str | None) -> dict[str, Any]:
    checks: list[bool] = []
    diffs: list[str] = []

    # 1. insured_name
    ok_name = _norm_str(expected.get("insured_name")) in _norm_str(actual_ext.get("insured_name"))
    checks.append(ok_name)
    if not ok_name:
        diffs.append(f"insured_name: expected {expected.get('insured_name')!r}, got {actual_ext.get('insured_name')!r}")

    # 2. canonical_business_class
    ok_cls = actual_ext.get("canonical_business_class") == expected.get("canonical_business_class")
    checks.append(ok_cls)
    if not ok_cls:
        diffs.append(f"class: expected {expected.get('canonical_business_class')}, got {actual_ext.get('canonical_business_class')}")

    # 3. total_insured_value_usd within +-1%
    exp_tiv = expected.get("total_insured_value_usd")
    act_tiv = actual_ext.get("total_insured_value_usd")
    if exp_tiv is None:
        ok_tiv = act_tiv is None
    elif act_tiv is None:
        ok_tiv = False
    else:
        ok_tiv = abs(float(act_tiv) - float(exp_tiv)) <= max(1.0, 0.01 * float(exp_tiv))
    checks.append(ok_tiv)
    if not ok_tiv:
        diffs.append(f"tiv: expected {exp_tiv}, got {act_tiv}")

    # 4. effective_date
    ok_eff = str(actual_ext.get("effective_date") or "")[:10] == str(expected.get("effective_date") or "")[:10]
    checks.append(ok_eff)
    if not ok_eff:
        diffs.append(f"effective_date: expected {expected.get('effective_date')}, got {actual_ext.get('effective_date')}")

    # 5. earliest_year_built
    ok_yb = actual_ext.get("earliest_year_built") == expected.get("earliest_year_built")
    checks.append(ok_yb)
    if not ok_yb:
        diffs.append(f"earliest_year_built: expected {expected.get('earliest_year_built')}, got {actual_ext.get('earliest_year_built')}")

    # 6. locations count
    act_loc_cnt = len(actual_ext.get("locations") or [])
    ok_locs = act_loc_cnt == expected.get("locations_count")
    checks.append(ok_locs)
    if not ok_locs:
        diffs.append(f"locations_count: expected {expected.get('locations_count')}, got {act_loc_cnt}")

    field_pct = round(100.0 * sum(1 for c in checks if c) / len(checks), 2)
    appetite_match = app_eval["result"] == expected.get("appetite_result")
    if not appetite_match:
        diffs.append(f"appetite: expected {expected.get('appetite_result')}, got {app_eval['result']}")

    routing_match = tier == expected.get("authority_tier")
    if not routing_match:
        diffs.append(f"routing: expected {expected.get('authority_tier')}, got {tier}")

    has_missing_yb = "earliest_year_built" in (actual_ext.get("missing_fields") or [])
    has_disc = len(open_discrepancies(actual_ext.get("discrepancies") or [])) > 0
    disc_match = (has_missing_yb == bool(expected.get("expect_missing_year_built"))) and (
        has_disc == bool(expected.get("expect_discrepancy"))
    )
    if not disc_match:
        diffs.append(
            f"flags: expected missing_yb={expected.get('expect_missing_year_built')}/disc={expected.get('expect_discrepancy')}, "
            f"got missing_yb={has_missing_yb}/disc={has_disc}"
        )

    overall = appetite_match and routing_match and disc_match and field_pct >= 85.0
    return {
        "field_score_pct": field_pct,
        "appetite_match": appetite_match,
        "routing_match": routing_match,
        "discrepancy_match": disc_match,
        "overall_pass": overall,
        "diff_notes": "; ".join(diffs) if diffs else None,
    }


def execute_evaluation_run(
    db: Session,
    run_by_user_id: uuid.UUID | None = None,
    throttle_seconds: float = 2.0,
) -> EvaluationRun:
    manifest = json.loads((EVAL_DIR / "manifest.json").read_text(encoding="utf-8"))
    guide = get_active_guide(db)
    settings = get_settings()

    run = EvaluationRun(
        run_by_user_id=run_by_user_id,
        appetite_guide_version=guide.version,
        model_name=settings.gemini_model,
        total_cases=len(manifest),
        passed_cases=0,
        status="RUNNING",
    )
    db.add(run)
    db.commit()

    field_scores: list[float] = []
    app_hits = 0
    route_hits = 0
    disc_hits = 0
    passed = 0

    for idx, case in enumerate(manifest):
        case_dir = EVAL_DIR / case["case_id"]
        docs = []
        for fname in case["files"]:
            fpath = case_dir / fname
            data = fpath.read_bytes()
            mime = (
                "application/pdf"
                if fname.lower().endswith(".pdf")
                else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            )
            docs.append(preprocess_document(fname, mime, data))

        started = time.monotonic()
        try:
            # At most ONE Gemini call per eval file (CORRECTIONS.md #8).
            actual_ext, _model, _lat = run_extraction_agent(
                db=db, submission_id=None, docs=docs, cover_note_text=None
            )
            app_eval = evaluate_appetite(actual_ext, guide.rules_json)
            tier = compute_authority_tier(actual_ext.get("total_insured_value_usd"), app_eval["result"])
            scored = score_case(case["expected"], actual_ext, app_eval, tier)
            actual_summary = {
                "insured_name": actual_ext.get("insured_name"),
                "canonical_business_class": actual_ext.get("canonical_business_class"),
                "total_insured_value_usd": actual_ext.get("total_insured_value_usd"),
                "effective_date": actual_ext.get("effective_date"),
                "earliest_year_built": actual_ext.get("earliest_year_built"),
                "locations_count": len(actual_ext.get("locations") or []),
                "missing_fields": actual_ext.get("missing_fields"),
                "discrepancies_count": len(actual_ext.get("discrepancies") or []),
                "unverified_fields": actual_ext.get("unverified_fields"),
                "appetite_result": app_eval["result"],
                "recommended_action": app_eval["recommended_action"],
                "authority_tier": tier,
            }
        except Exception as exc:
            scored = {
                "field_score_pct": 0.0,
                "appetite_match": False,
                "routing_match": False,
                "discrepancy_match": False,
                "overall_pass": False,
                "diff_notes": f"ERROR: {str(exc)[:300]}",
            }
            actual_summary = {"error": str(exc)[:300]}

        elapsed_ms = int((time.monotonic() - started) * 1000)
        field_scores.append(scored["field_score_pct"])
        if scored["appetite_match"]:
            app_hits += 1
        if scored["routing_match"]:
            route_hits += 1
        if scored["discrepancy_match"]:
            disc_hits += 1
        if scored["overall_pass"]:
            passed += 1

        db.add(
            EvaluationResult(
                evaluation_run_id=run.id,
                case_id=case["case_id"],
                case_name=case["case_name"],
                expected_json=case["expected"],
                actual_json=actual_summary,
                field_score_pct=Decimal(str(scored["field_score_pct"])),
                appetite_match=scored["appetite_match"],
                routing_match=scored["routing_match"],
                discrepancy_match=scored["discrepancy_match"],
                overall_pass=scored["overall_pass"],
                diff_notes=scored["diff_notes"],
                latency_ms=elapsed_ms,
            )
        )
        db.commit()
        if idx < len(manifest) - 1 and throttle_seconds > 0:
            time.sleep(throttle_seconds)

    n = len(manifest) or 1
    run.passed_cases = passed
    run.field_accuracy_pct = Decimal(str(round(sum(field_scores) / n, 2)))
    run.appetite_accuracy_pct = Decimal(str(round(100.0 * app_hits / n, 2)))
    run.routing_accuracy_pct = Decimal(str(round(100.0 * route_hits / n, 2)))
    run.discrepancy_accuracy_pct = Decimal(str(round(100.0 * disc_hits / n, 2)))
    run.status = "COMPLETED"
    run.finished_at = datetime.now(timezone.utc)
    db.commit()
    return run


if __name__ == "__main__":
    with get_session_factory()() as session:
        result = execute_evaluation_run(session)
        print(
            f"Eval {result.status}: {result.passed_cases}/{result.total_cases} passed | "
            f"field={result.field_accuracy_pct}% | appetite={result.appetite_accuracy_pct}% | "
            f"routing={result.routing_accuracy_pct}% | disc={result.discrepancy_accuracy_pct}%"
        )
