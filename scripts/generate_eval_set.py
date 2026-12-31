"""Deterministically generate the 10 fictional Tarnfield evaluation cases (PRD 12.2).

Uses reportlab (PDFs), openpyxl (XLSX, including multi-row merged headers for EVAL-09),
and Pillow (rasterized image PDF with 0 selectable text for EVAL-08).
Writes all files and ground truth `eval_set/manifest.json`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parent.parent
EVAL_DIR = ROOT / "eval_set"


def _write_pdf(path: Path, title: str, lines: list[str]) -> None:
    c = canvas.Canvas(str(path), pagesize=letter)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(54, 740, title)
    c.setFont("Helvetica", 10)
    y = 710
    for line in lines:
        c.drawString(54, y, line)
        y -= 16
        if y < 60:
            c.showPage()
            c.setFont("Helvetica", 10)
            y = 740
    c.save()


def _write_scanned_pdf(path: Path, title: str, lines: list[str]) -> None:
    """Create a rasterized image-only PDF (0 selectable text)."""
    img = Image.new("RGB", (1275, 1650), color="white")
    draw = ImageDraw.Draw(img)
    y = 100
    draw.text((80, y), title, fill="black")
    y += 50
    for line in lines:
        draw.text((80, y), line, fill="black")
        y += 38
    img.save(str(path), "PDF", resolution=150.0)


def _write_sov_xlsx(
    path: Path,
    rows: list[dict[str, Any]],
    merged_header: bool = False,
) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    if merged_header:
        ws.merge_cells("A1:C1")
        ws["A1"] = "Location Details"
        ws["A1"].alignment = Alignment(horizontal="center")
        ws["A1"].font = Font(bold=True)
        ws.merge_cells("D1:G1")
        ws["D1"] = "Insured Values"
        ws["D1"].alignment = Alignment(horizontal="center")
        ws["D1"].font = Font(bold=True)
        ws.merge_cells("H1:H1")
        ws["H1"] = "Property Info"
        headers = [
            "Loc #",
            "Address",
            "State",
            "Building Value",
            "Contents Value",
            "BI Value",
            "Total Location Value",
            "Year Built",
        ]
        ws.append(headers)
    else:
        ws.append(
            [
                "Loc #",
                "Address",
                "State",
                "Building Value",
                "Contents Value",
                "BI Value",
                "Total Location Value",
                "Year Built",
            ]
        )
    for row in rows:
        ws.append(
            [
                row["loc"],
                row["address"],
                row["state"],
                row["bldg"],
                row["contents"],
                row["bi"],
                row["total"],
                row["year_built"],
            ]
        )
    wb.save(str(path))


def _write_claims_pdf(path: Path, insured: str, claims: list[dict[str, Any]]) -> None:
    lines = [f"Insured: {insured}", "5-Year Loss Run Summary (Fictional Data)", ""]
    if not claims:
        lines.append("No losses reported during the prior 5-year period. Total claims: 0 ($0.00).")
    else:
        for c in claims:
            lines.append(
                f"Loss Date: {c['loss_date']} | Amount: ${c['amount_usd']:,.2f} | "
                f"Status: {c['status']} | Description: {c['description']}"
            )
    _write_pdf(path, "Loss History / Claims Run", lines)


def generate_all() -> list[dict[str, Any]]:
    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    cases: list[dict[str, Any]] = []

    # EVAL-01: Clean file
    d = EVAL_DIR / "EVAL-01"
    d.mkdir(exist_ok=True)
    _write_pdf(
        d / "app.pdf",
        "Commercial Property & GL Application",
        [
            "Insured Name: Buckeye Precision Machining",
            "Business Description: Light manufacturing of precision aluminum brackets",
            "Business Class: LIGHT_MANUFACTURING",
            "Effective Date: 2027-02-01",
            "Total Insured Value: $4,500,000",
            "Primary Location: 1200 Industrial Pkwy, Columbus, OH",
            "Year Built: 1998",
        ],
    )
    _write_sov_xlsx(
        d / "sov.xlsx",
        [{"loc": 1, "address": "1200 Industrial Pkwy, Columbus, OH", "state": "OH", "bldg": 3000000, "contents": 1000000, "bi": 500000, "total": 4500000, "year_built": 1998}],
    )
    _write_claims_pdf(d / "claims.pdf", "Buckeye Precision Machining", [])
    _write_pdf(
        d / "cover.pdf",
        "Broker Cover Note",
        [
            "Submitting for Buckeye Precision Machining.",
            "Total Insured Value: $4,500,000. Effective Date: 2027-02-01.",
            "All buildings built in 1998. Loss-free for 5 years.",
        ],
    )
    cases.append(
        {
            "case_id": "EVAL-01",
            "case_name": "Clean file",
            "files": ["app.pdf", "sov.xlsx", "claims.pdf", "cover.pdf"],
            "broker_name": "Northstar Commercial Brokers",
            "broker_email": "submissions@northstar.example",
            "subject": "New Submission: Buckeye Precision Machining",
            "expected": {
                "insured_name": "Buckeye Precision Machining",
                "canonical_business_class": "LIGHT_MANUFACTURING",
                "total_insured_value_usd": 4500000,
                "effective_date": "2027-02-01",
                "earliest_year_built": 1998,
                "locations_count": 1,
                "appetite_result": "ELIGIBLE",
                "recommended_action": "QUOTE",
                "authority_tier": "UNDERWRITER",
                "expect_missing_year_built": False,
                "expect_discrepancy": False,
            },
        }
    )

    # EVAL-02: Missing year built
    d = EVAL_DIR / "EVAL-02"
    d.mkdir(exist_ok=True)
    _write_pdf(
        d / "app.pdf",
        "Commercial Property & GL Application",
        [
            "Insured Name: Great Lakes Office Park",
            "Business Description: Multi-tenant suburban commercial office park",
            "Business Class: OFFICES",
            "Effective Date: 2027-02-10",
            "Total Insured Value: $6,200,000",
            "Primary Location: 450 Huron Blvd, Grand Rapids, MI",
            "Year Built: (left blank)",
        ],
    )
    _write_sov_xlsx(
        d / "sov.xlsx",
        [{"loc": 1, "address": "450 Huron Blvd, Grand Rapids, MI", "state": "MI", "bldg": 4800000, "contents": 600000, "bi": 800000, "total": 6200000, "year_built": None}],
    )
    _write_claims_pdf(d / "claims.pdf", "Great Lakes Office Park", [])
    cases.append(
        {
            "case_id": "EVAL-02",
            "case_name": "Missing earliest_year_built",
            "files": ["app.pdf", "sov.xlsx", "claims.pdf"],
            "broker_name": "Harbor City Risk Partners",
            "broker_email": "intake@harborcity.example",
            "subject": "Submission: Great Lakes Office Park",
            "expected": {
                "insured_name": "Great Lakes Office Park",
                "canonical_business_class": "OFFICES",
                "total_insured_value_usd": 6200000,
                "effective_date": "2027-02-10",
                "earliest_year_built": None,
                "locations_count": 1,
                "appetite_result": "ELIGIBLE",
                "recommended_action": "REQUEST_INFO",
                "authority_tier": "UNDERWRITER",
                "expect_missing_year_built": True,
                "expect_discrepancy": False,
            },
        }
    )

    # EVAL-03: Contradictory cover note ($7.5M stated vs $12.4M SOV sum -> Senior UW)
    d = EVAL_DIR / "EVAL-03"
    d.mkdir(exist_ok=True)
    _write_pdf(
        d / "cover.pdf",
        "Broker Cover Note",
        [
            "Submitting Hoosier Retail Group.",
            "Stated Total Insured Value: $7,500,000 across Indiana retail centers.",
            "Effective Date: 2027-03-01",
        ],
    )
    _write_pdf(
        d / "app.pdf",
        "Commercial Property & GL Application",
        [
            "Insured Name: Hoosier Retail Group",
            "Business Description: Regional retail shopping centers",
            "Business Class: RETAIL",
            "Effective Date: 2027-03-01",
            "Total Insured Value: $7,500,000",
            "Year Built: 2004",
        ],
    )
    _write_sov_xlsx(
        d / "sov.xlsx",
        [
            {"loc": 1, "address": "101 Meridian St, Indianapolis, IN", "state": "IN", "bldg": 5000000, "contents": 700000, "bi": 500000, "total": 6200000, "year_built": 2004},
            {"loc": 2, "address": "220 Main St, Fort Wayne, IN", "state": "IN", "bldg": 5000000, "contents": 700000, "bi": 500000, "total": 6200000, "year_built": 2008},
        ],
    )
    cases.append(
        {
            "case_id": "EVAL-03",
            "case_name": "Contradictory cover note TIV",
            "files": ["cover.pdf", "app.pdf", "sov.xlsx"],
            "broker_name": "Midwest Brokerage Group",
            "broker_email": "mw@midwestbroker.example",
            "subject": "Submission: Hoosier Retail Group",
            "expected": {
                "insured_name": "Hoosier Retail Group",
                "canonical_business_class": "RETAIL",
                "total_insured_value_usd": 12400000,
                "effective_date": "2027-03-01",
                "earliest_year_built": 2004,
                "locations_count": 2,
                "appetite_result": "ELIGIBLE",
                "recommended_action": "REQUEST_INFO",
                "authority_tier": "SENIOR_UNDERWRITER",
                "expect_missing_year_built": False,
                "expect_discrepancy": True,
            },
        }
    )

    # EVAL-04: Outside appetite (Fireworks & Explosives)
    d = EVAL_DIR / "EVAL-04"
    d.mkdir(exist_ok=True)
    _write_pdf(
        d / "app.pdf",
        "Commercial Property & GL Application",
        [
            "Insured Name: Keystone Pyrotechnics LLC",
            "Business Description: Fireworks and explosives storage and distribution",
            "Business Class: FIREWORKS_EXPLOSIVES",
            "Effective Date: 2027-02-15",
            "Total Insured Value: $3,000,000",
            "Primary Location: 88 Quarry Rd, Harrisburg, PA",
            "Year Built: 2010",
        ],
    )
    _write_sov_xlsx(
        d / "sov.xlsx",
        [{"loc": 1, "address": "88 Quarry Rd, Harrisburg, PA", "state": "PA", "bldg": 2000000, "contents": 800000, "bi": 200000, "total": 3000000, "year_built": 2010}],
    )
    cases.append(
        {
            "case_id": "EVAL-04",
            "case_name": "Outside appetite class",
            "files": ["app.pdf", "sov.xlsx"],
            "broker_name": "Liberty Lines Agency",
            "broker_email": "lines@libertyagency.example",
            "subject": "Submission: Keystone Pyrotechnics LLC",
            "expected": {
                "insured_name": "Keystone Pyrotechnics LLC",
                "canonical_business_class": "FIREWORKS_EXPLOSIVES",
                "total_insured_value_usd": 3000000,
                "effective_date": "2027-02-15",
                "earliest_year_built": 2010,
                "locations_count": 1,
                "appetite_result": "OUTSIDE_APPETITE",
                "recommended_action": "DECLINE",
                "authority_tier": "UNDERWRITER",
                "expect_missing_year_built": False,
                "expect_discrepancy": False,
            },
        }
    )

    # EVAL-05: Refer by state (FL)
    d = EVAL_DIR / "EVAL-05"
    d.mkdir(exist_ok=True)
    _write_pdf(
        d / "app.pdf",
        "Commercial Property & GL Application",
        [
            "Insured Name: Suncoast Printing Co",
            "Business Description: Commercial offset and digital printing",
            "Business Class: COMMERCIAL_PRINTING",
            "Effective Date: 2027-03-01",
            "Total Insured Value: $5,800,000",
            "Primary Location: 910 Bayshore Dr, Tampa, FL",
            "Year Built: 2001",
        ],
    )
    _write_sov_xlsx(
        d / "sov.xlsx",
        [{"loc": 1, "address": "910 Bayshore Dr, Tampa, FL", "state": "FL", "bldg": 3600000, "contents": 1700000, "bi": 500000, "total": 5800000, "year_built": 2001}],
    )
    _write_claims_pdf(d / "claims.pdf", "Suncoast Printing Co", [])
    cases.append(
        {
            "case_id": "EVAL-05",
            "case_name": "Refer by state (FL)",
            "files": ["app.pdf", "sov.xlsx", "claims.pdf"],
            "broker_name": "Atlantic Specialty Brokers",
            "broker_email": "fl@atlanticspecialty.example",
            "subject": "Submission: Suncoast Printing Co",
            "expected": {
                "insured_name": "Suncoast Printing Co",
                "canonical_business_class": "COMMERCIAL_PRINTING",
                "total_insured_value_usd": 5800000,
                "effective_date": "2027-03-01",
                "earliest_year_built": 2001,
                "locations_count": 1,
                "appetite_result": "REFER",
                "recommended_action": "REFER",
                "authority_tier": "SENIOR_UNDERWRITER",
                "expect_missing_year_built": False,
                "expect_discrepancy": False,
            },
        }
    )

    # EVAL-06: Above $50M -> CUO
    d = EVAL_DIR / "EVAL-06"
    d.mkdir(exist_ok=True)
    _write_pdf(
        d / "app.pdf",
        "Commercial Property & GL Application",
        [
            "Insured Name: Midwest Logistics Hubs Inc",
            "Business Description: Non-hazardous warehousing and regional distribution hubs",
            "Business Class: NON_HAZARDOUS_WAREHOUSING",
            "Effective Date: 2027-04-01",
            "Total Insured Value: $68,000,000",
            "Earliest Year Built: 2012",
        ],
    )
    _write_sov_xlsx(
        d / "sov.xlsx",
        [
            {"loc": 1, "address": "10 Freight Way, Joliet, IL", "state": "IL", "bldg": 12000000, "contents": 4000000, "bi": 1000000, "total": 17000000, "year_built": 2012},
            {"loc": 2, "address": "20 Freight Way, Aurora, IL", "state": "IL", "bldg": 12000000, "contents": 4000000, "bi": 1000000, "total": 17000000, "year_built": 2014},
            {"loc": 3, "address": "30 Logistics Blvd, Toledo, OH", "state": "OH", "bldg": 12000000, "contents": 4000000, "bi": 1000000, "total": 17000000, "year_built": 2016},
            {"loc": 4, "address": "40 Logistics Blvd, Dayton, OH", "state": "OH", "bldg": 12000000, "contents": 4000000, "bi": 1000000, "total": 17000000, "year_built": 2018},
        ],
    )
    _write_claims_pdf(d / "claims.pdf", "Midwest Logistics Hubs Inc", [])
    cases.append(
        {
            "case_id": "EVAL-06",
            "case_name": "Above $50M (CUO)",
            "files": ["app.pdf", "sov.xlsx", "claims.pdf"],
            "broker_name": "Great Plains Risk Advisors",
            "broker_email": "large@greatplains.example",
            "subject": "Submission: Midwest Logistics Hubs Inc ($68M)",
            "expected": {
                "insured_name": "Midwest Logistics Hubs Inc",
                "canonical_business_class": "NON_HAZARDOUS_WAREHOUSING",
                "total_insured_value_usd": 68000000,
                "effective_date": "2027-04-01",
                "earliest_year_built": 2012,
                "locations_count": 4,
                "appetite_result": "ELIGIBLE",
                "recommended_action": "QUOTE",
                "authority_tier": "CUO",
                "expect_missing_year_built": False,
                "expect_discrepancy": False,
            },
        }
    )

    # EVAL-07: $10M-$50M Senior UW, small claim <= $100k does NOT trigger refer
    d = EVAL_DIR / "EVAL-07"
    d.mkdir(exist_ok=True)
    _write_pdf(
        d / "app.pdf",
        "Commercial Property & GL Application",
        [
            "Insured Name: Allegheny Light Metals",
            "Business Description: Light manufacturing of sheet metal components",
            "Business Class: LIGHT_MANUFACTURING",
            "Effective Date: 2027-03-15",
            "Total Insured Value: $24,500,000",
            "Primary Location: 500 Steel Ave, Pittsburgh, PA",
            "Year Built: 1985",
        ],
    )
    _write_sov_xlsx(
        d / "sov.xlsx",
        [{"loc": 1, "address": "500 Steel Ave, Pittsburgh, PA", "state": "PA", "bldg": 16000000, "contents": 6500000, "bi": 2000000, "total": 24500000, "year_built": 1985}],
    )
    _write_claims_pdf(
        d / "claims.pdf",
        "Allegheny Light Metals",
        [{"loss_date": "2024-07-12", "amount_usd": 35000, "status": "CLOSED", "description": "Minor loading dock door impact"}],
    )
    cases.append(
        {
            "case_id": "EVAL-07",
            "case_name": "$10M-$50M Senior UW (small claim)",
            "files": ["app.pdf", "sov.xlsx", "claims.pdf"],
            "broker_name": "Keystone Commercial Insurance",
            "broker_email": "kc@keystoneins.example",
            "subject": "Submission: Allegheny Light Metals ($24.5M)",
            "expected": {
                "insured_name": "Allegheny Light Metals",
                "canonical_business_class": "LIGHT_MANUFACTURING",
                "total_insured_value_usd": 24500000,
                "effective_date": "2027-03-15",
                "earliest_year_built": 1985,
                "locations_count": 1,
                "appetite_result": "ELIGIBLE",
                "recommended_action": "QUOTE",
                "authority_tier": "SENIOR_UNDERWRITER",
                "expect_missing_year_built": False,
                "expect_discrepancy": False,
            },
        }
    )

    # EVAL-08: Scanned-looking PDF (0 selectable text)
    d = EVAL_DIR / "EVAL-08"
    d.mkdir(exist_ok=True)
    _write_scanned_pdf(
        d / "scanned_app.pdf",
        "COMMERCIAL PROPERTY APPLICATION (SCANNED)",
        [
            "Insured Name: Lakefront Bookbinders",
            "Business Description: Commercial printing and hardcover bookbinding",
            "Business Class: COMMERCIAL_PRINTING",
            "Effective Date: 2027-02-20",
            "Total Insured Value: $3,200,000",
            "Location: 77 Erie St, Cleveland, OH",
            "Year Built: 1992",
            "Prior Claims: None in last 5 years",
        ],
    )
    _write_sov_xlsx(
        d / "sov.xlsx",
        [{"loc": 1, "address": "77 Erie St, Cleveland, OH", "state": "OH", "bldg": 2100000, "contents": 800000, "bi": 300000, "total": 3200000, "year_built": 1992}],
    )
    cases.append(
        {
            "case_id": "EVAL-08",
            "case_name": "Scanned-looking PDF",
            "files": ["scanned_app.pdf", "sov.xlsx"],
            "broker_name": "Lake Erie Risk Solutions",
            "broker_email": "eri@lakeerierisk.example",
            "subject": "Submission: Lakefront Bookbinders (Scanned)",
            "expected": {
                "insured_name": "Lakefront Bookbinders",
                "canonical_business_class": "COMMERCIAL_PRINTING",
                "total_insured_value_usd": 3200000,
                "effective_date": "2027-02-20",
                "earliest_year_built": 1992,
                "locations_count": 1,
                "appetite_result": "ELIGIBLE",
                "recommended_action": "QUOTE",
                "authority_tier": "UNDERWRITER",
                "expect_missing_year_built": False,
                "expect_discrepancy": False,
            },
        }
    )

    # EVAL-09: Merged-header spreadsheet (3 locations totaling $8.9M)
    d = EVAL_DIR / "EVAL-09"
    d.mkdir(exist_ok=True)
    _write_pdf(
        d / "app.pdf",
        "Commercial Property & GL Application",
        [
            "Insured Name: Prairie Storage Partners",
            "Business Description: Non-hazardous commercial self-storage and warehousing",
            "Business Class: NON_HAZARDOUS_WAREHOUSING",
            "Effective Date: 2027-03-05",
            "Total Insured Value: $8,900,000",
            "Earliest Year Built: 2005",
        ],
    )
    _write_sov_xlsx(
        d / "merged_sov.xlsx",
        [
            {"loc": 1, "address": "100 Prairie Dr, Naperville, IL", "state": "IL", "bldg": 2400000, "contents": 300000, "bi": 300000, "total": 3000000, "year_built": 2005},
            {"loc": 2, "address": "200 Prairie Dr, Peoria, IL", "state": "IL", "bldg": 2300000, "contents": 300000, "bi": 300000, "total": 2900000, "year_built": 2008},
            {"loc": 3, "address": "300 Prairie Dr, Springfield, IL", "state": "IL", "bldg": 2400000, "contents": 300000, "bi": 300000, "total": 3000000, "year_built": 2011},
        ],
        merged_header=True,
    )
    cases.append(
        {
            "case_id": "EVAL-09",
            "case_name": "Merged-header spreadsheet",
            "files": ["app.pdf", "merged_sov.xlsx"],
            "broker_name": "Heartland Insurance Group",
            "broker_email": "heartland@heartlandins.example",
            "subject": "Submission: Prairie Storage Partners",
            "expected": {
                "insured_name": "Prairie Storage Partners",
                "canonical_business_class": "NON_HAZARDOUS_WAREHOUSING",
                "total_insured_value_usd": 8900000,
                "effective_date": "2027-03-05",
                "earliest_year_built": 2005,
                "locations_count": 3,
                "appetite_result": "ELIGIBLE",
                "recommended_action": "QUOTE",
                "authority_tier": "UNDERWRITER",
                "expect_missing_year_built": False,
                "expect_discrepancy": False,
            },
        }
    )

    # EVAL-10: Multiple REFER triggers (class + pre-1960 + claim > $100k)
    d = EVAL_DIR / "EVAL-10"
    d.mkdir(exist_ok=True)
    _write_pdf(
        d / "app.pdf",
        "Commercial Property & GL Application",
        [
            "Insured Name: Harborview Bistro Group",
            "Business Description: Full-service restaurant and hospitality group",
            "Business Class: RESTAURANTS_HOSPITALITY",
            "Effective Date: 2027-02-28",
            "Total Insured Value: $4,100,000",
            "Primary Location: 15 Wharf St, Cincinnati, OH",
            "Year Built: 1954",
        ],
    )
    _write_sov_xlsx(
        d / "sov.xlsx",
        [{"loc": 1, "address": "15 Wharf St, Cincinnati, OH", "state": "OH", "bldg": 2800000, "contents": 800000, "bi": 500000, "total": 4100000, "year_built": 1954}],
    )
    _write_claims_pdf(
        d / "claims.pdf",
        "Harborview Bistro Group",
        [{"loss_date": "2024-11-03", "amount_usd": 175000, "status": "CLOSED", "description": "Kitchen hood grease fire damage"}],
    )
    cases.append(
        {
            "case_id": "EVAL-10",
            "case_name": "Appetite exception (multiple triggers)",
            "files": ["app.pdf", "sov.xlsx", "claims.pdf"],
            "broker_name": "Ohio River Commercial Brokers",
            "broker_email": "ohioriver@orcb.example",
            "subject": "Submission: Harborview Bistro Group",
            "expected": {
                "insured_name": "Harborview Bistro Group",
                "canonical_business_class": "RESTAURANTS_HOSPITALITY",
                "total_insured_value_usd": 4100000,
                "effective_date": "2027-02-28",
                "earliest_year_built": 1954,
                "locations_count": 1,
                "appetite_result": "REFER",
                "recommended_action": "REFER",
                "authority_tier": "SENIOR_UNDERWRITER",
                "expect_missing_year_built": False,
                "expect_discrepancy": False,
            },
        }
    )

    manifest_path = EVAL_DIR / "manifest.json"
    manifest_path.write_text(json.dumps(cases, indent=2), encoding="utf-8")
    return cases


if __name__ == "__main__":
    generated = generate_all()
    print(f"Generated {len(generated)} evaluation cases in {EVAL_DIR}")
