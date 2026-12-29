"""Canonical schema, CCPA/CPRA taxonomy, and CSV parser for the 2026 CA Data Broker Registry."""

from __future__ import annotations

import csv
import re
from io import StringIO
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlparse

CCPA_CATEGORIES: list[dict[str, str]] = [
    {
        "code": "A_identifiers",
        "label": "A. Identifiers",
        "short": "Personal & online identifiers",
        "examples": "Real name, alias, postal address, unique personal identifier, online identifier, IP address, email, account name, SSN, driver's license, passport",
    },
    {
        "code": "B_cal_civ_1798_80",
        "label": "B. Customer Records (Cal. Civ. Code §1798.80(e))",
        "short": "Customer contact & financial records",
        "examples": "Signature, physical characteristics, telephone number, bank/credit/debit card or financial info, medical or health insurance info",
    },
    {
        "code": "C_protected_classifications",
        "label": "C. Protected Classification Characteristics",
        "short": "Age, race, gender & protected traits",
        "examples": "Age (40+), race, color, ancestry, national origin, citizenship, religion, marital status, medical condition, disability, sex/gender, sexual orientation, veteran status",
    },
    {
        "code": "D_commercial",
        "label": "D. Commercial Information",
        "short": "Purchases, property & transactions",
        "examples": "Records of personal property, products or services purchased, obtained, or considered, purchasing or consuming histories or tendencies",
    },
    {
        "code": "E_biometric",
        "label": "E. Biometric Information",
        "short": "Biometric & physiological traits",
        "examples": "Genetic, physiological, behavioral, and biological characteristics, fingerprints, faceprints, voiceprints, iris/retina scans, keystroke/gait patterns",
    },
    {
        "code": "F_internet_network",
        "label": "F. Internet or Electronic Network Activity",
        "short": "Browsing, app & ad interactions",
        "examples": "Browsing history, search history, interaction with websites, applications, or advertisements",
    },
    {
        "code": "G_geolocation",
        "label": "G. Geolocation Data",
        "short": "Physical location & movements",
        "examples": "Physical location or movements, GPS coordinates, cell tower/Wi-Fi location, visits to points of interest",
    },
    {
        "code": "H_sensory",
        "label": "H. Sensory Data",
        "short": "Audio, visual & electronic info",
        "examples": "Audio, electronic, visual, thermal, olfactory, or similar information",
    },
    {
        "code": "I_professional_employment",
        "label": "I. Professional or Employment-Related Information",
        "short": "Employment, employer & licenses",
        "examples": "Current or past job history, employer, job title, professional licenses, performance evaluations",
    },
    {
        "code": "J_education",
        "label": "J. Non-Public Education Information (FERPA)",
        "short": "Non-public education records",
        "examples": "Education records directly related to a student maintained by an educational institution",
    },
    {
        "code": "K_inferences",
        "label": "K. Inferences Drawn from Other Personal Info",
        "short": "Consumer profiles & segments",
        "examples": "Profiles reflecting preferences, characteristics, psychological trends, predispositions, behavior, attitudes, intelligence, abilities, aptitudes",
    },
    {
        "code": "SPI_sensitive_personal_info",
        "label": "SPI. Sensitive Personal Information (CPRA)",
        "short": "Sensitive personal information",
        "examples": "SSN/DL/state ID/passport, account log-in with credentials, precise geolocation, racial/ethnic origin, religious/philosophical beliefs, union membership, mail/email/text contents, genetic/biometric ID, health, sex life/sexual orientation",
    },
]

CCPA_CODE_SET = {c["code"] for c in CCPA_CATEGORIES}

EVIDENCE_ROLES = [
    "official_privacy",
    "official_coverage",
    "official_product",
    "official_homepage",
    "official_other",
    "external_regulator",
    "external_media",
    "external_academic",
    "external_marketplace",
]

BROKER_STATUSES = [
    "pending",
    "draft_auto",
    "needs_manual",
    "in_review",
    "done",
]

COVERAGE_STATUSES = [
    "unknown",
    "disclosed",
    "not_disclosed",
    "gated",
    "inaccessible",
]

URL_REGEX = re.compile(
    r"(?:https?://|www\.)[^\s,;\"'<>()\[\]]+"
    r"|\b[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+\.(?:com|io|co|net|org|tv|ai|inc|us|gov|edu|uk|de|fr)(?:/[^\s,;\"'<>()\[\]]*)?",
    re.IGNORECASE,
)


def slugify(text: str, max_len: int = 48) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "_", (text or "").strip().lower()).strip("_")
    return s[:max_len].strip("_") or "broker"


def normalize_url(raw: str) -> str | None:
    if not raw:
        return None
    u = raw.strip().strip("\"'<>()[]")
    # Strip trailing punctuation that frequently appears in CSV prose/typos
    u = re.sub(r"[.,;:!?]+$", "", u).strip()
    if not u or "@" in u.split("/")[0]:
        return None
    if not re.match(r"^https?://", u, re.IGNORECASE):
        u = "https://" + u
    parsed = urlparse(u)
    if not parsed.netloc or "." not in parsed.netloc:
        return None
    # Normalize scheme/host lowercase while preserving path case
    normalized = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}{parsed.path}"
    if parsed.query:
        normalized += f"?{parsed.query}"
    if parsed.fragment:
        normalized += f"#{parsed.fragment}"
    return normalized


def extract_urls_from_field(raw: str, source_tag: str) -> list[dict[str, Any]]:
    if not raw or not raw.strip():
        return []
    # First split by semicolons/newlines for structured URL columns, then regex fallback
    candidates: list[str] = []
    if source_tag in ("primary", "privacy_rights"):
        parts = re.split(r"[;\n]+", raw)
        for p in parts:
            p = p.strip()
            if not p:
                continue
            if " " in p:
                candidates.extend(URL_REGEX.findall(p))
            else:
                candidates.append(p)
    else:
        candidates.extend(URL_REGEX.findall(raw))

    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for c in candidates:
        norm = normalize_url(c)
        if not norm:
            continue
        key = norm.rstrip("/").lower()
        if key in seen:
            continue
        seen.add(key)
        is_pdf = urlparse(norm).path.lower().endswith(".pdf")
        results.append(
            {
                "url": norm,
                "source": source_tag,
                "is_pdf": is_pdf,
            }
        )
    return results


CPPA_FILTER_META: list[dict[str, str]] = [
    {"key": "precise_geolocation", "label": "Collects Precise Geolocation", "group": "sensitive"},
    {"key": "minors", "label": "Collects Minors' Info", "group": "sensitive"},
    {"key": "biometric", "label": "Collects Biometric Data", "group": "sensitive"},
    {"key": "reproductive_health", "label": "Collects Reproductive Health", "group": "sensitive"},
    {"key": "govt_ids", "label": "Collects Government IDs / SSN", "group": "sensitive"},
    {"key": "account_logins", "label": "Collects Account Logins", "group": "sensitive"},
    {"key": "sexual_orientation", "label": "Collects Sexual Orientation", "group": "sensitive"},
    {"key": "gender_identity", "label": "Collects Gender Identity", "group": "sensitive"},
    {"key": "citizenship", "label": "Collects Citizenship Data", "group": "sensitive"},
    {"key": "union_membership", "label": "Collects Union Membership", "group": "sensitive"},
    {"key": "sold_law_enforcement", "label": "Shared/Sold to Law Enforcement", "group": "sharing"},
    {"key": "sold_federal_gov", "label": "Shared/Sold to Federal Gov", "group": "sharing"},
    {"key": "sold_state_gov", "label": "Shared/Sold to State Gov", "group": "sharing"},
    {"key": "sold_foreign_actor", "label": "Shared/Sold to Foreign Actor", "group": "sharing"},
    {"key": "sold_genai", "label": "Shared/Sold to GenAI Developer", "group": "sharing"},
]


def _find_col(row: dict[str, str], prefix: str) -> str:
    for k, v in row.items():
        if k and k.startswith(prefix):
            return (v or "").strip()
    return ""


def _find_col_any(row: dict[str, str], candidates: tuple[str, ...]) -> str:
    lower_map = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k}
    for cand in candidates:
        val = lower_map.get(cand.lower())
        if val:
            return val
    return ""


def parse_registry_rows(reader: csv.DictReader) -> list[dict[str, Any]]:
    """Parse rows from a California Data Broker Registry CSV (or custom CSV) into canonical seeds."""
    brokers: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, row in enumerate(reader, start=1):
        broker_id = (
            row.get("Broker ID")
            or _find_col_any(row, ("broker_id", "id", "registration id", "reg_id"))
            or str(idx)
        ).strip()
        name = (
            row.get("Data broker name:")
            or _find_col_any(row, ("data broker name", "broker_name", "broker name", "company", "company_name", "name"))
            or ""
        ).strip()
        if not name:
            continue
        if broker_id in seen_ids:
            broker_id = f"{broker_id}_{idx}"
        seen_ids.add(broker_id)

        dba = _find_col(row, "Doing Business As") or _find_col_any(row, ("dba", "doing business as"))
        if dba.lower() in ("yes", "no", "n/a", "none"):
            dba = ""
        primary_raw = (
            row.get("Data broker primary website:")
            or _find_col_any(row, ("primary_website", "primary website", "website", "url", "domain"))
            or ""
        ).strip()
        privacy_raw = (
            _find_col(row, "Data broker's primary website that contains details")
            or _find_col_any(row, ("privacy_website", "privacy website", "privacy_url", "privacy url", "privacy_policy"))
        )
        comments = _find_col(row, "Additional Context or Comments") or _find_col_any(row, ("comments", "notes"))

        seed_urls: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        for raw_val, tag in [
            (primary_raw, "primary"),
            (privacy_raw, "privacy_rights"),
            (comments, "comments"),
        ]:
            for item in extract_urls_from_field(raw_val, tag):
                key = item["url"].rstrip("/").lower()
                if key not in seen_keys:
                    seen_keys.add(key)
                    seed_urls.append(item)

        cppa_flags = {
            "minors": _find_col(row, "Data broker collects personal information of minors"),
            "account_logins": _find_col(row, "Data broker collects consumers’ account logins")
            or _find_col(row, "Data broker collects consumers' account logins"),
            "govt_ids": _find_col(row, "Data broker collects consumers’ government")
            or _find_col(row, "Data broker collects consumers' government"),
            "citizenship": _find_col(row, "Data broker collects consumers' citizenship")
            or _find_col(row, "Data broker collects consumers’ citizenship"),
            "union_membership": _find_col(row, "Data broker collects consumers' union")
            or _find_col(row, "Data broker collects consumers’ union"),
            "sexual_orientation": _find_col(row, "Data broker collects consumers' sexual orientation")
            or _find_col(row, "Data broker collects consumers’ sexual orientation"),
            "gender_identity": _find_col(row, "Data broker collects consumers' gender identity")
            or _find_col(row, "Data broker collects consumers’ gender identity"),
            "biometric": _find_col(row, "Data broker collects consumers' biometric")
            or _find_col(row, "Data broker collects consumers’ biometric"),
            "precise_geolocation": _find_col(row, "Data broker collects consumers' precise geolocation")
            or _find_col(row, "Data broker collects consumers’ precise geolocation"),
            "reproductive_health": _find_col(row, "Data broker collects consumers’ reproductive")
            or _find_col(row, "Data broker collects consumers' reproductive"),
            "sold_foreign_actor": _find_col(row, "Data broker shared or sold consumers' data to a foreign")
            or _find_col(row, "Data broker shared or sold consumers’ data to a foreign"),
            "sold_federal_gov": _find_col(row, "Data broker shared or sold consumers' data to the federal")
            or _find_col(row, "Data broker shared or sold consumers’ data to the federal"),
            "sold_state_gov": _find_col(row, "Data broker shared or sold consumers' data to other state")
            or _find_col(row, "Data broker shared or sold consumers’ data to other state"),
            "sold_law_enforcement": _find_col(row, "Data broker shared or sold consumers’ data to law")
            or _find_col(row, "Data broker shared or sold consumers' data to law"),
            "sold_genai": _find_col(row, "Data broker shared or sold consumers’ data to a developer")
            or _find_col(row, "Data broker shared or sold consumers' data to a developer"),
        }

        reg_disclosures: dict[str, dict[str, str]] = {}
        for reg_key, reg_match in [
            ("FCRA", "Fair Credit Reporting Act"),
            ("GLBA", "Gramm"),
            ("IIPPA", "Insurance Information"),
            ("CMIA", "Confidentiality of Medical"),
            ("HIPAA", "HIPAA privacy"),
        ]:
            flag = ""
            pi_desc = ""
            prod_desc = ""
            pct_desc = ""
            for k, v in row.items():
                val = (v or "").strip()
                if not val:
                    continue
                if reg_match in k and "regulated by" in k and not k.startswith("If "):
                    flag = val
                elif k.startswith("If the data broker") and reg_key in k:
                    if "types of personal information" in k:
                        pi_desc = val
                    elif "specific products or services" in k:
                        prod_desc = val
                    elif "percentage" in k:
                        pct_desc = val
            if flag.lower() == "yes" or pi_desc or prod_desc:
                reg_disclosures[reg_key] = {
                    "regulated": flag,
                    "personal_info_types": pi_desc,
                    "products_services": prod_desc,
                    "percentage": pct_desc,
                }

        folder_slug = f"{broker_id}_{slugify(name)}"
        brokers.append(
            {
                "row_index": idx,
                "broker_id": broker_id,
                "broker_name": name,
                "dba": dba,
                "slug": folder_slug,
                "primary_website_raw": primary_raw,
                "privacy_website_raw": privacy_raw,
                "contact_email": _find_col(row, "Data broker primary contact email"),
                "city": _find_col(row, "Data broker city"),
                "state": _find_col(row, "Data broker state"),
                "country": _find_col(row, "Data broker country"),
                "additional_context": comments,
                "seed_urls": seed_urls,
                "cppa_self_disclosed": {
                    "flags": cppa_flags,
                    "regulations": reg_disclosures,
                },
                "external_search_links": build_external_search_links(name, dba),
            }
        )
    return brokers


def load_registry_csv(csv_path: str | Path) -> list[dict[str, Any]]:
    """Parse the 2026 California Data Broker Registry CSV into canonical seed records."""
    path = Path(csv_path)
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return parse_registry_rows(csv.DictReader(f))


def load_registry_csv_text(csv_text: str) -> list[dict[str, Any]]:
    """Parse uploaded CSV text into canonical seed records."""
    clean = (csv_text or "").lstrip("\ufeff")
    return parse_registry_rows(csv.DictReader(StringIO(clean)))


def filter_registry_seeds(
    seeds: list[dict[str, Any]],
    required_flags: list[str] | None = None,
    match_mode: str = "all",
    search: str = "",
    broker_ids: list[str] | None = None,
    limit: int = 0,
) -> dict[str, Any]:
    """Filter registry seed records by CPPA Yes/No flags, search query, broker IDs, and optional limit."""
    flag_keys = [m["key"] for m in CPPA_FILTER_META]
    flag_counts: dict[str, int] = {k: 0 for k in flag_keys}
    for s in seeds:
        fl = (s.get("cppa_self_disclosed") or {}).get("flags") or {}
        for k in flag_keys:
            if str(fl.get(k, "")).strip().lower() == "yes":
                flag_counts[k] += 1

    active_flags = [f for f in (required_flags or []) if f in flag_counts]
    id_set = {str(x).strip() for x in (broker_ids or []) if str(x).strip()}
    q = (search or "").strip().lower()

    matched: list[dict[str, Any]] = []
    for s in seeds:
        if id_set and str(s["broker_id"]) not in id_set:
            continue
        if q:
            hay = f"{s['broker_id']} {s['broker_name']} {s.get('dba', '')} {s.get('primary_website_raw', '')}".lower()
            if q not in hay:
                continue
        if active_flags:
            fl = (s.get("cppa_self_disclosed") or {}).get("flags") or {}
            checks = [str(fl.get(k, "")).strip().lower() == "yes" for k in active_flags]
            if match_mode == "any":
                if not any(checks):
                    continue
            else:
                if not all(checks):
                    continue
        matched.append(s)

    total_matched_before_limit = len(matched)
    if limit and limit > 0:
        matched = matched[:limit]

    return {
        "total_rows": len(seeds),
        "matched_before_limit": total_matched_before_limit,
        "matched_count": len(matched),
        "flag_counts": flag_counts,
        "matched_seeds": matched,
    }


def build_external_search_links(broker_name: str, dba: str = "") -> list[dict[str, str]]:
    """Build curated high-priority external source search URLs for interactive auditing."""
    # Clean legal suffixes for better search recall
    clean = re.sub(
        r",?\s*\b(Inc\.?|LLC|Ltd\.?|Corp\.?|Corporation|L\.?L\.?C\.?|Pvt\.?\s*Ltd\.?|GmbH|SAS|Pte\.?\s*Ltd\.?|FL\s+Inc\.?)\b",
        "",
        broker_name,
        flags=re.IGNORECASE,
    ).strip(" ,.")
    primary_term = clean or broker_name
    dba_first = dba.split(";")[0].split(",")[0].strip() if dba else ""
    query_name = f'"{primary_term}"'
    if dba_first and dba_first.lower() != primary_term.lower():
        query_name = f'("{primary_term}" OR "{dba_first}")'

    return [
        {
            "id": "regulator",
            "label": "Regulators (FTC / CPPA / AG / Congress)",
            "source_type": "external_regulator",
            "url": "https://www.google.com/search?q="
            + quote_plus(
                f"{query_name} (site:ftc.gov OR site:cppa.ca.gov OR site:oag.ca.gov OR site:senate.gov OR site:congress.gov) (data OR location OR privacy OR broker)"
            ),
        },
        {
            "id": "investigative_media",
            "label": "Investigative Media & NGOs (Markup / EFF / 404 / Wired / CR)",
            "source_type": "external_media",
            "url": "https://www.google.com/search?q="
            + quote_plus(
                f"{query_name} (site:themarkup.org OR site:eff.org OR site:404media.co OR site:wired.com OR site:vice.com OR site:consumerreports.org OR site:privacyrights.org)"
            ),
        },
        {
            "id": "data_marketplaces",
            "label": "Data Marketplaces (Datarade / AWS / Snowflake)",
            "source_type": "external_marketplace",
            "url": "https://www.google.com/search?q="
            + quote_plus(
                f"{query_name} (site:datarade.ai OR site:aws.amazon.com/marketplace OR site:app.snowflake.com/marketplace OR site:liveRamp.com)"
            ),
        },
        {
            "id": "academic",
            "label": "Academic / Research Papers (Scholar / arXiv)",
            "source_type": "external_academic",
            "url": "https://scholar.google.com/scholar?q="
            + quote_plus(f'"{primary_term}" "data broker" OR "location data" OR "personal data"'),
        },
    ]


def create_empty_broker_record(seed: dict[str, Any]) -> dict[str, Any]:
    """Initialize a structured audit record for a broker."""
    return {
        "broker_id": seed["broker_id"],
        "broker_name": seed["broker_name"],
        "dba": seed["dba"],
        "slug": seed["slug"],
        "row_index": seed["row_index"],
        "status": "pending",
        "seed_urls": seed["seed_urls"],
        "primary_website_raw": seed["primary_website_raw"],
        "privacy_website_raw": seed["privacy_website_raw"],
        "additional_context": seed["additional_context"],
        "cppa_self_disclosed": seed["cppa_self_disclosed"],
        "external_search_links": seed["external_search_links"],
        "coverage": {
            "status": "unknown",
            "summary": "",
            "claims": [],
            # Each claim: {metric_type, value, unit, geography, entity_scope, verbatim_quote, evidence_file, source_url}
        },
        "data_types": {
            "brokered": {
                "ccpa_categories": [],
                "granular_types": [],
                "quotes": [],
                "evidence_map": {},
                # evidence_map[ccpa_code_or_granular_field] -> [{evidence_file, evidence_sha256, source_url, section_id, section_heading, anchor_id, page_number, verbatim_quote}]
            },
            "website_visitor": {
                "ccpa_categories": [],
                "granular_types": [],
                "quotes": [],
                "evidence_map": {},
            },
        },
        "external_sources": [
            # Each item: {source_type, title, url, publisher, archive_status, evidence_file, findings_coverage, findings_data_types, notes}
        ],
        "evidence_files": [
            # Mirrors evidence/<slug>/manifest.json entries
        ],
        "manual_needed": [
            # Each item: {url, reason, role, detected_at_utc}
        ],
        "failed_captures": [
            # Persistent audit log of every failed HTML/PDF capture attempt:
            # {url, role, reason, failed_at_utc, resolved_by_manual: bool}
        ],
        "llm_extraction": {
            "status": "not_analyzed",  # not_analyzed | analyzed | failed
            "completed": False,
            "provider": "",
            "model": "",
            "verified_quotes": 0,
            "unverified_quotes": 0,
            "error": "",
            "extracted_at_utc": "",
        },
        "notes": "",
        "updated_at_utc": "",
    }
