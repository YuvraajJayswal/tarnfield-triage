"""Document preprocessing (PDF text/scanned detection, XLSX merged-header unmerger, upload validation)."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
from pathlib import Path
import re

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from pypdf import PdfReader

ALLOWED_EXTENSIONS = {".pdf", ".xlsx"}
PDF_MAGIC = b"%PDF"
XLSX_MAGIC = b"PK\x03\x04"

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def sanitize_filename(name: str) -> str:
    base = Path(name or "upload").name
    cleaned = _SAFE_NAME_RE.sub("_", base).strip("._")
    return cleaned or "upload"


def validate_upload_bytes(filename: str, data: bytes, max_file_bytes: int) -> str:
    """Validate extension, magic bytes, and size limit. Returns canonical mime_type."""
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f"Unsupported file extension for {filename}. Allowed: .pdf, .xlsx")
    if len(data) == 0:
        raise ValueError(f"File {filename} is empty.")
    if len(data) > max_file_bytes:
        raise ValueError(f"File {filename} exceeds max size of {max_file_bytes} bytes.")
    if ext == ".pdf":
        if not data.startswith(PDF_MAGIC):
            raise ValueError(f"File {filename} does not have valid PDF magic bytes.")
        return "application/pdf"
    if not data.startswith(XLSX_MAGIC):
        raise ValueError(f"File {filename} does not have valid XLSX/ZIP magic bytes.")
    return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def compute_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def guess_doc_category(filename: str) -> str:
    low = filename.lower()
    if "sov" in low or "schedule" in low or "location" in low or low.endswith(".xlsx"):
        return "SOV"
    if "claim" in low or "loss" in low:
        return "CLAIMS_HISTORY"
    if "cover" in low or "broker" in low or "email" in low:
        return "COVER_NOTE"
    if "app" in low or "application" in low:
        return "APPLICATION"
    return "UNKNOWN"


@dataclass
class ProcessedDocument:
    filename: str
    mime_type: str
    is_scanned_pdf: bool
    extracted_text: str
    raw_pdf_bytes: bytes | None = None


def preprocess_pdf(filename: str, data: bytes) -> ProcessedDocument:
    """Extract page-delimited text; flag scanned PDFs when mean non-whitespace chars/page < 50."""
    reader = PdfReader(io.BytesIO(data))
    pages_text: list[str] = []
    non_ws_counts: list[int] = []
    for idx, page in enumerate(reader.pages, start=1):
        txt = page.extract_text() or ""
        non_ws = sum(1 for ch in txt if not ch.isspace())
        non_ws_counts.append(non_ws)
        pages_text.append(f"--- FILE: {filename} | PAGE {idx} ---\n{txt.strip()}")

    mean_chars = (sum(non_ws_counts) / len(non_ws_counts)) if non_ws_counts else 0.0
    is_scanned = mean_chars < 50.0
    combined = "\n\n".join(pages_text)
    return ProcessedDocument(
        filename=filename,
        mime_type="application/pdf",
        is_scanned_pdf=is_scanned,
        extracted_text=combined,
        raw_pdf_bytes=data if is_scanned else None,
    )


def preprocess_xlsx(filename: str, data: bytes) -> ProcessedDocument:
    """Unmerge merged cells in memory and emit cell-addressed TSV with exact coordinates."""
    wb = load_workbook(io.BytesIO(data), data_only=True)
    sheet_blocks: list[str] = []

    for ws in wb.worksheets:
        # Unmerge in memory by propagating the top-left cell value across each merged range.
        merged_ranges = list(ws.merged_cells.ranges)
        for mrange in merged_ranges:
            top_val = ws.cell(row=mrange.min_row, column=mrange.min_col).value
            ws.unmerge_cells(str(mrange))
            for r in range(mrange.min_row, mrange.max_row + 1):
                for c in range(mrange.min_col, mrange.max_col + 1):
                    ws.cell(row=r, column=c, value=top_val)

        lines: list[str] = [f"--- FILE: {filename} | SHEET: {ws.title} ---"]
        for row_idx in range(1, ws.max_row + 1):
            row_cells: list[str] = []
            for col_idx in range(1, ws.max_column + 1):
                val = ws.cell(row=row_idx, column=col_idx).value
                if val is not None and str(val).strip() != "":
                    coord = f"{get_column_letter(col_idx)}{row_idx}"
                    row_cells.append(f"{filename}:{ws.title}!{coord} = {val}")
            if row_cells:
                lines.append(" | ".join(row_cells))
        sheet_blocks.append("\n".join(lines))

    return ProcessedDocument(
        filename=filename,
        mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        is_scanned_pdf=False,
        extracted_text="\n\n".join(sheet_blocks),
    )


def preprocess_document(filename: str, mime_type: str, data: bytes) -> ProcessedDocument:
    if mime_type == "application/pdf":
        return preprocess_pdf(filename, data)
    return preprocess_xlsx(filename, data)
