"""Export clean, human-readable Excel (.xlsx) and spreadsheet-compatible CSVs
from `output/brokers_detailed.jsonl`.

Features:
- Plain-English column headers and readable cell values (no snake_case underscores
  in granular data types, CCPA categories, scopes, metrics, or status labels)
- UTF-8 with BOM (`utf-8-sig`), RFC 4180 CRLF line endings, and formula-injection safety
- Exports `output/brokers_summary.csv`, 4 normalized CSVs in `output/spreadsheet/`,
  and a formatted multi-sheet Excel workbook at `output/data_broker_audit_2026.xlsx`:
    1. Brokers Overview       (116 rows + 12 color-coded Dual-Track CCPA columns)
    2. Coverage Claims        (1 row per coverage claim with provenance & quote)
    3. Data Types Provenance  (1 row per CCPA/specific data type with track & quote)
    4. External Sources       (1 row per external source URL with exact quote)

Usage:
  .venv/bin/python -m backend.export_spreadsheet
"""

from __future__ import annotations

import csv
import json
import os
import re
from io import StringIO
from pathlib import Path
from typing import Any

from .audit_taxonomy import (
    COMMERCIAL_DOMAINS,
    classify_commercial_domains,
    classify_coverage_ladder,
    map_granular_to_domain,
    summarize_external_sources,
)
from .schema import CCPA_CATEGORIES
from .storage import (
    DETAILED_JSONL_PATH,
    OUTPUT_DIR,
    SUMMARY_CSV_PATH,
    AuditStore,
    atomic_write_text,
    compute_url_audit_status,
    spreadsheet_safe_cell,
)

SPREADSHEET_DIR = OUTPUT_DIR / "spreadsheet"
XLSX_PATH = OUTPUT_DIR / "data_broker_audit_2026.xlsx"

_ILLEGAL_XML_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")

# Human-readable CCPA category labels (used in both column headers and cell lists)
CCPA_READABLE_LABELS: dict[str, str] = {
    "A_identifiers": "A. Identifiers",
    "B_cal_civ_1798_80": "B. Customer Records (1798.80)",
    "C_protected_classifications": "C. Protected Classifications",
    "D_commercial": "D. Commercial Info",
    "E_biometric": "E. Biometric Info",
    "F_internet_network": "F. Internet & Network Activity",
    "G_geolocation": "G. Geolocation",
    "H_sensory": "H. Sensory Data",
    "I_professional_employment": "I. Employment & Professional",
    "J_education": "J. Education",
    "K_inferences": "K. Inferences & Profiles",
    "SPI_sensitive_personal_info": "SPI. Sensitive Personal Info",
}

CCPA_COL_HEADERS: dict[str, str] = {
    "A_identifiers": "CCPA A: Identifiers",
    "B_cal_civ_1798_80": "CCPA B: Customer Records (1798.80)",
    "C_protected_classifications": "CCPA C: Protected Classifications",
    "D_commercial": "CCPA D: Commercial Info",
    "E_biometric": "CCPA E: Biometric Info",
    "F_internet_network": "CCPA F: Internet & Network Activity",
    "G_geolocation": "CCPA G: Geolocation",
    "H_sensory": "CCPA H: Sensory Data",
    "I_professional_employment": "CCPA I: Employment & Professional",
    "J_education": "CCPA J: Education",
    "K_inferences": "CCPA K: Inferences & Profiles",
    "SPI_sensitive_personal_info": "CCPA SPI: Sensitive Personal Info",
}

# Acronyms and domain tokens preserved cleanly when humanizing snake_case terms
_ACRONYMS: dict[str, str] = {
    "ip": "IP",
    "ips": "IPs",
    "id": "ID",
    "ids": "IDs",
    "gps": "GPS",
    "maid": "MAID",
    "maids": "MAIDs",
    "idfa": "IDFA",
    "aaid": "AAID",
    "gaid": "GAID",
    "ifa": "IFA",
    "ifas": "IFAs",
    "ctv": "CTV",
    "ott": "OTT",
    "tv": "TV",
    "acr": "ACR",
    "ssn": "SSN",
    "dob": "DOB",
    "vin": "VIN",
    "url": "URL",
    "urls": "URLs",
    "sdk": "SDK",
    "sdks": "SDKs",
    "api": "API",
    "apis": "APIs",
    "b2b": "B2B",
    "b2c": "B2C",
    "crm": "CRM",
    "cdp": "CDP",
    "dmp": "DMP",
    "dsp": "DSP",
    "ssp": "SSP",
    "rtb": "RTB",
    "pos": "POS",
    "poi": "POI",
    "pois": "POIs",
    "hem": "HEM",
    "hems": "HEMs",
    "npi": "NPI",
    "hcp": "HCP",
    "hcps": "HCPs",
    "us": "US",
    "usa": "USA",
    "uk": "UK",
    "eu": "EU",
    "eea": "EEA",
    "zip": "ZIP",
    "zip4": "ZIP+4",
    "ccpa": "CCPA",
    "cpra": "CPRA",
    "gdpr": "GDPR",
    "hipaa": "HIPAA",
    "fcra": "FCRA",
    "glba": "GLBA",
    "aca": "ACA",
    "sec": "SEC",
    "eeo": "EEO",
    "mac": "MAC",
    "imei": "IMEI",
    "imsi": "IMSI",
    "ssid": "SSID",
    "wifi": "Wi-Fi",
    "os": "OS",
    "ios": "iOS",
    "sku": "SKU",
    "skus": "SKUs",
    "cpg": "CPG",
    "dooh": "DOOH",
    "ooh": "OOH",
    "uid": "UID",
    "uid2": "UID2",
    "vcid": "VCID",
    "dms": "DMS",
    "osint": "OSINT",
    "cdr": "CDR",
    "cdrs": "CDRs",
    "sms": "SMS",
    "ai": "AI",
    "ml": "ML",
    "cvv": "CVV",
    "pii": "PII",
    "spi": "SPI",
    "rfid": "RFID",
    "nfc": "NFC",
    "adtech": "AdTech",
    "martech": "MarTech",
    "ecommerce": "E-Commerce",
    "naics": "NAICS",
    "dau": "DAU",
    "daus": "DAUs",
    "mau": "MAU",
    "maus": "MAUs",
    "isp": "ISP",
    "gps": "GPS",
    "dl": "Driver's License",
    "govt": "Government",
    "rx": "Rx",
    "hr": "HR",
    "ip6": "IPv6",
    "ipv4": "IPv4",
    "ipv6": "IPv6",
    "utc": "UTC",
}

_LOWER_JOINERS = {"and", "or", "of", "to", "in", "on", "for", "by", "from", "with", "at", "per", "the", "a"}

_STATUS_MAP: dict[str, str] = {
    "complete": "Complete",
    "partial complete": "Partial Complete",
    "failed": "Failed",
}

_CAPTURE_STATUS_MAP: dict[str, str] = {
    "captured_auto": "Auto Captured",
    "manual_saved": "Manually Saved",
    "all_captured": "All Captured",
    "partial": "Partial",
    "failed": "Failed",
    "pending": "Pending",
}

_COVERAGE_STATUS_MAP: dict[str, str] = {
    "disclosed": "Disclosed",
    "not_disclosed": "Not Disclosed",
    "unknown": "Unknown",
}

_SCOPE_MAP: dict[str, str] = {
    "legal_brokered": "Track A: Legal Disclosure (Brokered Data)",
    "commercial_brokered": "Track B: Commercial Claims (Product Data)",
    "website_visitor": "Track A: Corporate Website Visitors Only",
    "brokered": "Brokered Data (Combined)",
}

_RULE_KIND_MAP: dict[str, str] = {
    "ccpa_category": "CCPA Category",
    "granular_field": "Specific Data Type",
}

_ENTITY_SCOPE_MAP: dict[str, str] = {
    "official_claim": "Official Company Claim",
    "external_claim": "External Source Claim",
}

_EXT_SOURCE_TYPE_MAP: dict[str, str] = {
    "external_academic": "Academic Research",
    "external_marketplace": "Data Marketplace",
    "external_media": "News & Media",
    "external_regulator": "Regulator / Government",
}

_EXT_ARCHIVE_STATUS_MAP: dict[str, str] = {
    "url_quote_only": "URL & Exact Quote",
    "archived": "Archived",
}

_CPPA_FLAG_MAP: dict[str, str] = {
    "govt_ids": "Government IDs",
    "citizenship": "Citizenship / Immigration",
    "union_membership": "Union Membership",
    "sexual_orientation": "Sexual Orientation",
    "gender_identity": "Gender Identity",
    "biometric": "Biometric Data",
    "precise_geolocation": "Precise Geolocation",
    "reproductive_health": "Reproductive Health",
    "sold_foreign_actor": "Sold to Foreign Actor",
    "minors": "Minors' Data",
    "health_data": "Health Data",
}


def format_ccpa_label(code: str) -> str:
    return CCPA_READABLE_LABELS.get(code, humanize_slug(code))


def humanize_slug(raw: str) -> str:
    """Convert snake_case identifiers into clean, readable English phrases with no underscores."""
    s = (raw or "").strip()
    if not s:
        return ""
    if s in CCPA_READABLE_LABELS:
        return CCPA_READABLE_LABELS[s]
    # Replace underscores with spaces and collapse whitespace
    s = re.sub(r"_+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    tokens = s.split(" ")
    out: list[str] = []
    for i, tok in enumerate(tokens):
        low = tok.lower()
        if low in _ACRONYMS:
            out.append(_ACRONYMS[low])
        elif i > 0 and low in _LOWER_JOINERS:
            out.append(low)
        elif re.match(r"^[a-z0-9]+$", low) and any(ch.isalpha() for ch in low):
            out.append(tok.capitalize())
        else:
            out.append(tok)
    # Fix special version pattern like "Unified ID 2 0" -> "Unified ID 2.0"
    res = " ".join(out)
    res = re.sub(r"\bUnified ID 2 0\b", "Unified ID 2.0", res)
    return res


def format_section_id(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    m = re.match(r"^(sec|page|ext)_(\d+)$", s, re.I)
    if m:
        prefix = {"sec": "Section", "page": "Page", "ext": "External"}[m.group(1).lower()]
        return f"{prefix} {int(m.group(2))}"
    return humanize_slug(s)


def format_unit(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if "_" in s:
        return re.sub(r"\s+", " ", s.replace("_", " ")).strip()
    return s


def format_geography(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if s.lower() == "not_disclosed":
        return "Not Disclosed"
    if "_" in s:
        return humanize_slug(s)
    return s


def format_cppa_flag(key: str) -> str:
    return _CPPA_FLAG_MAP.get(key, humanize_slug(key))


_INT_FIELDS = {
    "Coverage Claims Count",
    "Total Brokered CCPA Categories (Count)",
    "Track A (Legal): CCPA Count",
    "Track B (Commercial): CCPA Count",
    "Combined Brokered Data Types (Count)",
    "Commercial Functional Domains (Count)",
    "Corporate Website Visitors Only: CCPA Count",
    "Official Evidence Count",
    "External Sources Count",
    "Manual Saved Count",
    "Manual Needed Count",
    "Page Number",
}

_WIDE_FIELDS = {
    "Captured & Analyzed URLs",
    "Failed URLs",
    "Data Coverage Summary",
    "Key Coverage Claims",
    "Commercial Functional Domains (Summary)",
    "Track A (Legal): CCPA Categories",
    "Track A (Legal): Specific Data Types",
    "Track B (Commercial): CCPA Categories",
    "Track B (Commercial): Specific Data Types",
    "Discrepancy: Commercial Only CCPA",
    "Discrepancy: Legal Only CCPA",
    "Combined Brokered Specific Data Types",
    "Corporate Website Visitors Only: CCPA Categories",
    "Corporate Website Visitors Only: Specific Data Types",
    "Track A Legal Evidence Files",
    "Track B Commercial Evidence Files",
    "All Official Evidence Files",
    "External Sources URLs",
    "External Sources Summary",
    "External Sources Exact Quotes",
    "External Backfill (Missing Coverage / Types)",
    "External vs. Official Discrepancy",
    "External Sources Quotes",
    "Verbatim Quote",
    "Exact Quote",
    "Coverage Findings",
    "Data Type Findings",
    "Notes",
    "Source URL",
    "URL",
    "Title",
    "Primary Website",
    "Privacy Notice URL",
}


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    buf = StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writeheader()
    for row in rows:
        writer.writerow({k: spreadsheet_safe_cell(row.get(k, "")) for k in fieldnames})
    atomic_write_text(path, buf.getvalue(), encoding="utf-8-sig")


def _xlsx_cell_value(field: str, raw: Any) -> Any:
    if raw is None or raw == "":
        return ""
    if field in _INT_FIELDS:
        if isinstance(raw, int) and not isinstance(raw, bool):
            return raw
        s_num = str(raw).strip()
        if s_num.isdigit():
            return int(s_num)
    s = re.sub(r"[\r\n]+", " ", str(raw)).strip()
    s = _ILLEGAL_XML_RE.sub("", s)
    if len(s) > 30000:
        s = s[:29997] + "..."
    if s.startswith("="):
        s = "'" + s
    return s


def _write_xlsx(path: Path, sheets: list[tuple[str, list[str], list[dict[str, Any]]]]) -> bool:
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError:
        return False

    wb = Workbook()
    wb.remove(wb.active)

    header_fill = PatternFill(start_color="1F3864", end_color="1F3864", fill_type="solid")
    header_font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    header_align = Alignment(horizontal="left", vertical="center", wrap_text=True)

    body_font = Font(name="Calibri", size=10, color="111827")
    body_align = Alignment(horizontal="left", vertical="top", wrap_text=True)
    num_align = Alignment(horizontal="right", vertical="top")
    yes_fill = PatternFill(start_color="E6F4EA", end_color="E6F4EA", fill_type="solid")
    yes_font = Font(name="Calibri", size=10, bold=True, color="137333")
    legal_fill = PatternFill(start_color="E8F0FE", end_color="E8F0FE", fill_type="solid")
    legal_font = Font(name="Calibri", size=10, bold=True, color="1967D2")
    partial_fill = PatternFill(start_color="FEF7E0", end_color="FEF7E0", fill_type="solid")
    partial_font = Font(name="Calibri", size=10, bold=True, color="B06000")
    fail_fill = PatternFill(start_color="FCE8E6", end_color="FCE8E6", fill_type="solid")
    fail_font = Font(name="Calibri", size=10, bold=True, color="C5221F")
    zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")

    ccpa_matrix_headers = set(CCPA_COL_HEADERS.values())
    domain_matrix_headers = {col for col, _ in COMMERCIAL_DOMAINS}

    for sheet_name, fieldnames, rows in sheets:
        ws = wb.create_sheet(title=sheet_name)
        ws.freeze_panes = "A2"
        ws.views.sheetView[0].showGridLines = True

        ws.row_dimensions[1].height = 30
        for col_idx, field in enumerate(fieldnames, start=1):
            c = ws.cell(row=1, column=col_idx, value=field)
            c.fill = header_fill
            c.font = header_font
            c.alignment = header_align

        col_widths = [max(10, min(len(f) + 3, 28)) for f in fieldnames]

        for row_idx, row in enumerate(rows, start=2):
            is_zebra = row_idx % 2 == 1
            for col_idx, field in enumerate(fieldnames, start=1):
                val = _xlsx_cell_value(field, row.get(field, ""))
                cell = ws.cell(row=row_idx, column=col_idx)
                if isinstance(val, int):
                    cell.value = val
                    cell.alignment = num_align
                else:
                    cell.value = val
                    if isinstance(val, str):
                        cell.data_type = "s"
                    cell.alignment = body_align

                if field == "Audit Status" and val == "Complete":
                    cell.fill = yes_fill
                    cell.font = yes_font
                elif field == "Audit Status" and val == "Partial Complete":
                    cell.fill = partial_fill
                    cell.font = partial_font
                elif field == "Audit Status" and val == "Failed":
                    cell.fill = fail_fill
                    cell.font = fail_font
                elif field in ccpa_matrix_headers and val in ("Yes", "Both", "Yes (Legacy)"):
                    cell.fill = yes_fill
                    cell.font = yes_font
                elif field in ccpa_matrix_headers and val == "Legal Only":
                    cell.fill = legal_fill
                    cell.font = legal_font
                elif field in ccpa_matrix_headers and val == "Commercial Only":
                    cell.fill = partial_fill
                    cell.font = partial_font
                elif field in domain_matrix_headers and val == "Yes":
                    cell.fill = legal_fill
                    cell.font = legal_font
                elif field in ("Discrepancy: Commercial Only CCPA", "External vs. Official Discrepancy") and val:
                    cell.fill = partial_fill
                    cell.font = partial_font
                elif field == "External Backfill (Missing Coverage / Types)" and val:
                    cell.fill = legal_fill
                    cell.font = legal_font
                else:
                    cell.font = body_font
                    if is_zebra:
                        cell.fill = zebra_fill

                if row_idx <= 202:
                    vlen = len(str(val))
                    if vlen > col_widths[col_idx - 1]:
                        col_widths[col_idx - 1] = vlen

        for col_idx, field in enumerate(fieldnames, start=1):
            cap = 55 if field in _WIDE_FIELDS else (18 if field in ccpa_matrix_headers or field in domain_matrix_headers else 30)
            width = min(max(col_widths[col_idx - 1] + 2, 12), cap)
            ws.column_dimensions[get_column_letter(col_idx)].width = width

        last_col = get_column_letter(len(fieldnames))
        last_row = max(1, len(rows) + 1)
        ws.auto_filter.ref = f"A1:{last_col}{last_row}"

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    wb.save(tmp)
    os.replace(tmp, path)
    return True


def export_spreadsheet_csvs() -> dict[str, int]:
    SPREADSHEET_DIR.mkdir(parents=True, exist_ok=True)
    records = [
        json.loads(line)
        for line in DETAILED_JSONL_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    ccpa_codes = [c["code"] for c in CCPA_CATEGORIES]

    # 0. output/brokers_summary.csv (clean readable headers & values)
    summary_fields = [
        "Broker ID",
        "Broker Name",
        "DBA",
        "Audit Status",
        "Captured & Analyzed URLs",
        "Failed URLs",
        "Capture Method",
        "Has HTML Failure",
        "Manually Saved",
        "Manual Saved Count",
        "Manual Saved Files",
        "Analysis Status",
        "Primary Website",
        "Privacy Notice URL",
        "Data Coverage Status",
        "Data Coverage Summary",
        "Coverage Claims Count",
        "Key Coverage Claims",
        "Combined Brokered CCPA Categories",
        "Combined Brokered Specific Data Types",
        "Corporate Website Visitors Only: CCPA Categories",
        "Corporate Website Visitors Only: Specific Data Types",
        "CPPA Registry Sensitive Data (Yes)",
        "CPPA Registry Regulated Laws",
        "All Official Evidence Files",
        "External Sources Count",
        "External Sources URLs",
        "External Sources Quotes",
        "Notes",
        "Last Updated (UTC)",
    ]
    summary_rows: list[dict[str, Any]] = []

    # 1. 01_brokers_overview.csv / "Brokers Overview"
    overview_fields = [
        "Broker ID",
        "Broker Name",
        "DBA",
        "Audit Status",
        "Captured & Analyzed URLs",
        "Failed URLs",
        "Primary Website",
        "Privacy Notice URL",
        "Capture Method",
        "Manually Saved",
        "Analysis Status",
        "Data Coverage Status",
        "Coverage Evidence Tier",
        "Estimated US Reach",
        "Data Coverage Summary",
        "Coverage Claims Count",
        "Key Coverage Claims",
        "Data Type Analyzed",
        "Total Brokered CCPA Categories (Count)",
        *[CCPA_COL_HEADERS[c] for c in ccpa_codes],
        "Track A (Legal): CCPA Count",
        "Track A (Legal): CCPA Categories",
        "Track A (Legal): Specific Data Types",
        "Track B (Commercial): CCPA Count",
        "Track B (Commercial): CCPA Categories",
        "Track B (Commercial): Specific Data Types",
        "Discrepancy: Commercial Only CCPA",
        "Discrepancy: Legal Only CCPA",
        "Commercial Functional Domains (Count)",
        "Commercial Functional Domains (Summary)",
        *[col for col, _ in COMMERCIAL_DOMAINS],
        "Combined Brokered Data Types (Count)",
        "Combined Brokered Specific Data Types",
        "Corporate Website Visitors Only: CCPA Count",
        "Corporate Website Visitors Only: CCPA Categories",
        "Corporate Website Visitors Only: Specific Data Types",
        "CPPA Registry Sensitive Data (Yes)",
        "CPPA Registry Regulated Laws",
        "Official Evidence Count",
        "Track A Legal Evidence Files",
        "Track B Commercial Evidence Files",
        "All Official Evidence Files",
        "External Sources Count",
        "External Sources URLs",
        "External Sources Summary",
        "External Sources Exact Quotes",
        "External Backfill (Missing Coverage / Types)",
        "External vs. Official Discrepancy",
        "Notes",
        "Last Updated (UTC)",
    ]
    overview_rows: list[dict[str, Any]] = []

    # 2. 02_coverage_claims.csv / "Coverage Claims"
    claims_fields = [
        "Broker ID",
        "Broker Name",
        "DBA",
        "Data Coverage Status",
        "Claim Source",
        "Metric Type",
        "Value",
        "Unit",
        "Geography",
        "Evidence File",
        "Section ID",
        "Section Heading",
        "Page Number",
        "Source URL",
        "Verbatim Quote",
        "Quote Verified",
        "Evidence SHA256",
    ]
    claims_rows: list[dict[str, Any]] = []

    # 3. 03_data_types_provenance.csv / "Data Types Provenance"
    dt_fields = [
        "Broker ID",
        "Broker Name",
        "DBA",
        "Track / Scope",
        "Classification Level",
        "Data Type",
        "Functional Domain",
        "Evidence File",
        "Section ID",
        "Section Heading",
        "Page Number",
        "Source URL",
        "Verbatim Quote",
        "Quote Verified",
        "Evidence SHA256",
    ]
    dt_rows: list[dict[str, Any]] = []

    # 4. 04_external_sources.csv / "External Sources"
    ext_fields = [
        "Broker ID",
        "Broker Name",
        "DBA",
        "Source Type",
        "Publisher",
        "Title",
        "URL",
        "Archive Status",
        "Coverage Findings",
        "Data Type Findings",
        "Exact Quote",
        "Notes",
    ]
    ext_rows: list[dict[str, Any]] = []

    for r in records:
        flags = AuditStore.compute_tracking_flags(r)
        url_audit = compute_url_audit_status(r)
        cov = r.get("coverage", {})
        claims = cov.get("claims", [])
        claims_brief = " | ".join(
            f"{c.get('value', '')} {format_unit(c.get('unit', ''))} ({format_geography(c.get('geography', ''))})".strip()
            for c in claims[:5]
        )
        dt = r.get("data_types", {})
        brok = dt.get("brokered", {})
        vis = dt.get("website_visitor", {})
        leg_b = dt.get("legal_brokered")
        com_b = dt.get("commercial_brokered")
        has_dual = isinstance(leg_b, dict) or isinstance(com_b, dict)

        leg_ccpa_set = set((leg_b or {}).get("ccpa_categories", []))
        com_ccpa_set = set((com_b or {}).get("ccpa_categories", []))
        brok_ccpa_set = set(brok.get("ccpa_categories", [])) | leg_ccpa_set | com_ccpa_set
        only_com_ccpa = sorted(com_ccpa_set - leg_ccpa_set) if has_dual else []
        only_leg_ccpa = sorted(leg_ccpa_set - com_ccpa_set) if has_dual else []

        leg_gran_clean = sorted({humanize_slug(g) for g in (leg_b or {}).get("granular_types", []) if g})
        com_gran_clean = sorted({humanize_slug(g) for g in (com_b or {}).get("granular_types", []) if g})
        brok_gran_clean = sorted({humanize_slug(g) for g in brok.get("granular_types", []) if g})
        vis_gran_clean = sorted({humanize_slug(g) for g in vis.get("granular_types", []) if g})

        cppa_flags = r.get("cppa_self_disclosed", {}).get("flags", {})
        cppa_yes = [format_cppa_flag(k) for k, v in cppa_flags.items() if str(v).lower() == "yes"]
        cppa_regs = [humanize_slug(k) if "_" in k else k for k in r.get("cppa_self_disclosed", {}).get("regulations", {}).keys()]

        evs = r.get("evidence_files", [])
        off_files = [e["rel_path"] for e in evs if not e.get("role", "").startswith("external_")]
        track_a_files = [e["rel_path"] for e in evs if e.get("track") == "track_a_legal"]
        track_b_files = [e["rel_path"] for e in evs if e.get("track") == "track_b_commercial"]
        exts = r.get("external_sources", [])

        status_clean = _STATUS_MAP.get(url_audit["status"], humanize_slug(url_audit["status"]))
        capture_clean = _CAPTURE_STATUS_MAP.get(flags["capture_status"], humanize_slug(flags["capture_status"]))
        llm_clean = humanize_slug(flags["llm_status"])
        cov_status_clean = _COVERAGE_STATUS_MAP.get(cov.get("status", "unknown"), humanize_slug(cov.get("status", "")))
        cov_summary_clean = re.sub(r"\b([a-z]+_[a-z0-9_]+)\b", lambda m: m.group(1).replace("_", " "), cov.get("summary", ""))
        cov_ladder = classify_coverage_ladder(r)
        comm_domains = classify_commercial_domains(r)
        ext_info = summarize_external_sources(r)

        summary_rows.append(
            {
                "Broker ID": r["broker_id"],
                "Broker Name": r["broker_name"],
                "DBA": r["dba"],
                "Audit Status": status_clean,
                "Captured & Analyzed URLs": "; ".join(url_audit["proof_analyzed_urls"]),
                "Failed URLs": "; ".join(url_audit["failed_urls"]),
                "Capture Method": capture_clean,
                "Has HTML Failure": "Yes" if flags["has_html_failure"] else "No",
                "Manually Saved": "Yes" if flags["manually_saved"] else "No",
                "Manual Saved Count": flags["manual_saved_count"],
                "Manual Saved Files": "; ".join(flags["manual_saved_files"]),
                "Analysis Status": llm_clean,
                "Primary Website": r["primary_website_raw"],
                "Privacy Notice URL": r["privacy_website_raw"],
                "Data Coverage Status": cov_status_clean,
                "Data Coverage Summary": cov_summary_clean,
                "Coverage Claims Count": len(claims),
                "Key Coverage Claims": claims_brief,
                "Combined Brokered CCPA Categories": "; ".join(format_ccpa_label(c) for c in sorted(brok_ccpa_set)),
                "Combined Brokered Specific Data Types": ", ".join(brok_gran_clean),
                "Corporate Website Visitors Only: CCPA Categories": "; ".join(format_ccpa_label(c) for c in vis.get("ccpa_categories", [])),
                "Corporate Website Visitors Only: Specific Data Types": ", ".join(vis_gran_clean),
                "CPPA Registry Sensitive Data (Yes)": ", ".join(cppa_yes),
                "CPPA Registry Regulated Laws": ", ".join(cppa_regs),
                "All Official Evidence Files": "; ".join(off_files),
                "External Sources Count": len(exts),
                "External Sources URLs": "; ".join(x.get("url", "") for x in exts if x.get("url")),
                "External Sources Quotes": " | ".join(
                    (x.get("exact_quote") or " / ".join(x.get("exact_quotes") or [])).replace("\n", " ")[:240]
                    for x in exts
                    if x.get("exact_quote") or x.get("exact_quotes")
                ),
                "Notes": r.get("notes", ""),
                "Last Updated (UTC)": r.get("updated_at_utc", ""),
            }
        )

        ov_row: dict[str, Any] = {
            "Broker ID": r["broker_id"],
            "Broker Name": r["broker_name"],
            "DBA": r["dba"],
            "Audit Status": status_clean,
            "Captured & Analyzed URLs": "; ".join(url_audit["proof_analyzed_urls"]),
            "Failed URLs": "; ".join(url_audit["failed_urls"]),
            "Primary Website": r["primary_website_raw"],
            "Privacy Notice URL": r["privacy_website_raw"],
            "Capture Method": capture_clean,
            "Manually Saved": "Yes" if flags["manually_saved"] else "No",
            "Analysis Status": llm_clean,
            "Data Coverage Status": cov_status_clean,
            "Coverage Evidence Tier": cov_ladder["tier_label"],
            "Estimated US Reach": cov_ladder["est_us_reach"],
            "Data Coverage Summary": cov_summary_clean,
            "Coverage Claims Count": len(claims),
            "Key Coverage Claims": claims_brief,
            "Data Type Analyzed": "Yes (Dual-Track)" if has_dual else "Yes (Legacy)",
            "Total Brokered CCPA Categories (Count)": len(brok_ccpa_set),
            "Track A (Legal): CCPA Count": len(leg_ccpa_set) if has_dual else "",
            "Track A (Legal): CCPA Categories": "; ".join(format_ccpa_label(c) for c in sorted(leg_ccpa_set)) if has_dual else "",
            "Track A (Legal): Specific Data Types": ", ".join(leg_gran_clean) if has_dual else "",
            "Track B (Commercial): CCPA Count": len(com_ccpa_set) if has_dual else "",
            "Track B (Commercial): CCPA Categories": "; ".join(format_ccpa_label(c) for c in sorted(com_ccpa_set)) if has_dual else "",
            "Track B (Commercial): Specific Data Types": ", ".join(com_gran_clean) if has_dual else "",
            "Discrepancy: Commercial Only CCPA": "; ".join(format_ccpa_label(c) for c in only_com_ccpa),
            "Discrepancy: Legal Only CCPA": "; ".join(format_ccpa_label(c) for c in only_leg_ccpa),
            "Commercial Functional Domains (Count)": comm_domains["count"],
            "Commercial Functional Domains (Summary)": comm_domains["summary"],
            **comm_domains["flags"],
            "Combined Brokered Data Types (Count)": len(brok_gran_clean),
            "Combined Brokered Specific Data Types": ", ".join(brok_gran_clean),
            "Corporate Website Visitors Only: CCPA Count": len(vis.get("ccpa_categories", [])),
            "Corporate Website Visitors Only: CCPA Categories": "; ".join(format_ccpa_label(c) for c in vis.get("ccpa_categories", [])),
            "Corporate Website Visitors Only: Specific Data Types": ", ".join(vis_gran_clean),
            "CPPA Registry Sensitive Data (Yes)": ", ".join(cppa_yes),
            "CPPA Registry Regulated Laws": ", ".join(cppa_regs),
            "Official Evidence Count": len(off_files),
            "Track A Legal Evidence Files": "; ".join(track_a_files),
            "Track B Commercial Evidence Files": "; ".join(track_b_files),
            "All Official Evidence Files": "; ".join(off_files),
            "External Sources Count": len(exts),
            "External Sources URLs": "; ".join(x.get("url", "") for x in exts if x.get("url")),
            "External Sources Summary": ext_info["summary"],
            "External Sources Exact Quotes": ext_info["quotes"],
            "External Backfill (Missing Coverage / Types)": ext_info["backfill"],
            "External vs. Official Discrepancy": ext_info["discrepancy"],
            "Notes": r.get("notes", ""),
            "Last Updated (UTC)": r.get("updated_at_utc", ""),
        }
        for c in ccpa_codes:
            col_name = CCPA_COL_HEADERS[c]
            if has_dual:
                in_l = c in leg_ccpa_set
                in_c = c in com_ccpa_set
                if in_l and in_c:
                    ov_row[col_name] = "Both"
                elif in_l:
                    ov_row[col_name] = "Legal Only"
                elif in_c:
                    ov_row[col_name] = "Commercial Only"
                else:
                    ov_row[col_name] = "No"
            else:
                ov_row[col_name] = "Yes (Legacy)" if c in brok_ccpa_set else "No"
        overview_rows.append(ov_row)

        for c in claims:
            claims_rows.append(
                {
                    "Broker ID": r["broker_id"],
                    "Broker Name": r["broker_name"],
                    "DBA": r["dba"],
                    "Data Coverage Status": cov_status_clean,
                    "Claim Source": _ENTITY_SCOPE_MAP.get(c.get("entity_scope", ""), humanize_slug(c.get("entity_scope", ""))),
                    "Metric Type": humanize_slug(c.get("metric_type", "")),
                    "Value": c.get("value", ""),
                    "Unit": format_unit(c.get("unit", "")),
                    "Geography": format_geography(c.get("geography", "")),
                    "Evidence File": c.get("evidence_file", ""),
                    "Section ID": format_section_id(c.get("section_id", "")),
                    "Section Heading": c.get("section_heading", ""),
                    "Page Number": c.get("page_number") or "",
                    "Source URL": c.get("source_url", ""),
                    "Verbatim Quote": c.get("verbatim_quote", ""),
                    "Quote Verified": "Yes" if c.get("quote_verified") else ("No" if c.get("quote_verified") is False else ""),
                    "Evidence SHA256": c.get("evidence_sha256", ""),
                }
            )

        dt_scopes = ("legal_brokered", "commercial_brokered", "website_visitor") if has_dual else ("brokered", "website_visitor")
        for scope in dt_scopes:
            bucket = dt.get(scope) or {}
            ev_map = bucket.get("evidence_map") or {}
            for rule_kind, names in [
                ("ccpa_category", bucket.get("ccpa_categories", [])),
                ("granular_field", bucket.get("granular_types", [])),
            ]:
                for name in names:
                    refs = ev_map.get(name) or [{}]
                    ref = refs[0]
                    readable_name = format_ccpa_label(name) if rule_kind == "ccpa_category" else humanize_slug(name)
                    func_dom = "CCPA Statutory Category" if rule_kind == "ccpa_category" else map_granular_to_domain(name)
                    dt_rows.append(
                        {
                            "Broker ID": r["broker_id"],
                            "Broker Name": r["broker_name"],
                            "DBA": r["dba"],
                            "Track / Scope": _SCOPE_MAP.get(scope, humanize_slug(scope)),
                            "Classification Level": _RULE_KIND_MAP.get(rule_kind, humanize_slug(rule_kind)),
                            "Data Type": readable_name,
                            "Functional Domain": func_dom,
                            "Evidence File": ref.get("evidence_file", ""),
                            "Section ID": format_section_id(ref.get("section_id", "")),
                            "Section Heading": ref.get("section_heading", ""),
                            "Page Number": ref.get("page_number") or "",
                            "Source URL": ref.get("source_url", ""),
                            "Verbatim Quote": ref.get("verbatim_quote", ""),
                            "Quote Verified": "Yes" if ref.get("quote_verified") else ("No" if ref.get("quote_verified") is False else ""),
                            "Evidence SHA256": ref.get("evidence_sha256", ""),
                        }
                    )

        for x in exts:
            ext_rows.append(
                {
                    "Broker ID": r["broker_id"],
                    "Broker Name": r["broker_name"],
                    "DBA": r["dba"],
                    "Source Type": _EXT_SOURCE_TYPE_MAP.get(x.get("source_type", ""), humanize_slug(x.get("source_type", ""))),
                    "Publisher": x.get("publisher", ""),
                    "Title": x.get("title", ""),
                    "URL": x.get("url", ""),
                    "Archive Status": _EXT_ARCHIVE_STATUS_MAP.get(x.get("archive_status", ""), humanize_slug(x.get("archive_status", ""))),
                    "Coverage Findings": x.get("findings_coverage", ""),
                    "Data Type Findings": x.get("findings_data_types", ""),
                    "Exact Quote": x.get("exact_quote") or " | ".join(x.get("exact_quotes") or []),
                    "Notes": x.get("notes", ""),
                }
            )

    _write_csv(SUMMARY_CSV_PATH, summary_fields, summary_rows)
    _write_csv(SPREADSHEET_DIR / "01_brokers_overview.csv", overview_fields, overview_rows)
    _write_csv(SPREADSHEET_DIR / "02_coverage_claims.csv", claims_fields, claims_rows)
    _write_csv(SPREADSHEET_DIR / "03_data_types_provenance.csv", dt_fields, dt_rows)
    _write_csv(SPREADSHEET_DIR / "04_external_sources.csv", ext_fields, ext_rows)

    xlsx_written = _write_xlsx(
        XLSX_PATH,
        [
            ("Brokers Overview", overview_fields, overview_rows),
            ("Coverage Claims", claims_fields, claims_rows),
            ("Data Types Provenance", dt_fields, dt_rows),
            ("External Sources", ext_fields, ext_rows),
        ],
    )

    result = {
        "brokers_summary": len(summary_rows),
        "01_brokers_overview": len(overview_rows),
        "02_coverage_claims": len(claims_rows),
        "03_data_types_provenance": len(dt_rows),
        "04_external_sources": len(ext_rows),
    }
    if xlsx_written:
        result["data_broker_audit_2026.xlsx"] = (
            len(overview_rows) + len(claims_rows) + len(dt_rows) + len(ext_rows)
        )
    return result


if __name__ == "__main__":
    counts = export_spreadsheet_csvs()
    for name, cnt in counts.items():
        print(f"Exported {name}: {cnt} rows")
