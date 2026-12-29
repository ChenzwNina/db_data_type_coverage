"""Structured extractor for data broker coverage claims, brokered vs visitor data types,
CCPA/CPRA 11+SPI category mapping, and high-signal internal link discovery."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

# ---------------------------------------------------------------------------
# 1. Granular Data Type Dictionary -> mapped to CCPA/CPRA categories
# ---------------------------------------------------------------------------

GRANULAR_RULES: list[tuple[str, str, str]] = [
    # (granular_tag, ccpa_code, regex)
    ("full_name", "A_identifiers", r"\b(?:full\s+name|real\s+name|first\s+and\s+last\s+name|name\s+and\s+(?:postal\s+)?address|names?,?\s+aliases)\b"),
    ("alias_maiden_name", "A_identifiers", r"\b(?:alias(?:es)?|maiden\s+name|former\s+name|nickname)\b"),
    ("postal_address", "A_identifiers", r"\b(?:postal\s+address|mailing\s+address|home\s+address|residential\s+address|street\s+address|physical\s+address)\b"),
    ("email_address", "A_identifiers", r"\b(?:e-?mail\s+address(?:es)?)\b"),
    ("hashed_email", "A_identifiers", r"\b(?:hashed\s+e-?mail|HEM|SHA-?256\s+e-?mail|MD5\s+e-?mail)\b"),
    ("phone_number", "B_cal_civ_1798_80", r"\b(?:phone\s+number|telephone\s+number|mobile\s+(?:phone\s+)?number|cell\s+number)\b"),
    ("ip_address", "A_identifiers", r"\b(?:IP\s+address(?:es)?|Internet\s+Protocol\s+address(?:es)?)\b"),
    ("mobile_advertising_id", "A_identifiers", r"\b(?:MAIDs?|mobile\s+ad(?:vertising)?\s+IDs?|IDFA|AAID|GAID|advertising\s+identifier|device\s+ID|unique\s+device\s+identifier)\b"),
    ("ctv_device_id", "A_identifiers", r"\b(?:CTV\s+ID|connected\s+TV\s+ID|OTT\s+ID|smart\s+TV\s+ID|ACR\s+data|automatic\s+content\s+recognition)\b"),
    ("cookie_online_id", "A_identifiers", r"\b(?:cookie\s+IDs?|online\s+identifier|unique\s+personal\s+identifier|pixel\s+tags?|web\s+beacons?|SDK\s+identifier)\b"),
    ("ssn", "SPI_sensitive_personal_info", r"\b(?:social\s+security\s+number|SSN)\b"),
    ("drivers_license_govt_id", "SPI_sensitive_personal_info", r"\b(?:driver'?s?\s+license|state\s+identification\s+card|passport\s+number|government-?issued\s+ID|taxpayer\s+ID)\b"),
    ("account_login_credentials", "SPI_sensitive_personal_info", r"\b(?:account\s+log-?in|username\s+and\s+password|security\s+code|access\s+code|credentials)\b"),
    ("date_of_birth_age", "C_protected_classifications", r"\b(?:date\s+of\s+birth|DOB|birth\s+date|age\s+(?:range|group|bracket|\(40\+\)))\b"),
    ("gender_sex", "C_protected_classifications", r"\b(?:gender(?:\s+identity)?|sex\b|male\s+and\s+female)\b"),
    ("race_ethnicity", "SPI_sensitive_personal_info", r"\b(?:race|racial\s+or\s+ethnic|ethnicity|ethnic\s+origin|ancestry|national\s+origin)\b"),
    ("religion_beliefs", "SPI_sensitive_personal_info", r"\b(?:religious\s+(?:or\s+philosophical\s+)?beliefs?|religion)\b"),
    ("citizenship_immigration", "C_protected_classifications", r"\b(?:citizenship|immigration\s+status)\b"),
    ("sexual_orientation", "SPI_sensitive_personal_info", r"\b(?:sexual\s+orientation|sex\s+life)\b"),
    ("union_membership", "SPI_sensitive_personal_info", r"\b(?:union\s+membership)\b"),
    ("marital_family_status", "C_protected_classifications", r"\b(?:marital\s+status|family\s+status|presence\s+of\s+children|household\s+composition|household\s+size|relatives|associates)\b"),
    ("veteran_military_status", "C_protected_classifications", r"\b(?:veteran\s+status|military\s+status)\b"),
    ("income_net_worth", "B_cal_civ_1798_80", r"\b(?:household\s+income|annual\s+income|estimated\s+income|net\s+worth|wealth\s+score|affluence)\b"),
    ("credit_financial_info", "B_cal_civ_1798_80", r"\b(?:credit\s+(?:score|history|report|card|header)|bank\s+account|financial\s+information|mortgage|loan|bankruptcy|liens?|judgments?)\b"),
    ("purchase_transaction_history", "D_commercial", r"\b(?:purchas(?:e|ing)\s+histor(?:y|ies)|transaction\s+(?:data|history|records)|commercial\s+information|products?\s+or\s+services?\s+purchased|receipt\s+data|retail\s+spend|buying\s+tendencies)\b"),
    ("property_real_estate", "D_commercial", r"\b(?:real\s+estate|property\s+(?:ownership|records|value|deeds?)|homeowner|home\s+value|housing\s+status|assessor\s+records?)\b"),
    ("vehicle_automotive_info", "D_commercial", r"\b(?:vehicle\s+(?:ownership|registration|history|identification\s+number|data)|VIN\b|auto(?:motive)?\s+ownership|driver\s+records?)\b"),
    ("precise_geolocation_gps", "SPI_sensitive_personal_info", r"\b(?:precise\s+geo-?location|GPS\s+coordinates?|latitude\s+and\s+longitude|lat/long|exact\s+location|location\s+pings?|device\s+location\s+signals?)\b"),
    ("geolocation_movement", "G_geolocation", r"\b(?:geo-?location\s+data|physical\s+location|location\s+history|mobility\s+data|foot\s+traffic|movement\s+data|place\s+visits?|POI\s+visits?|points?\s+of\s+interest|geofenc(?:e|ing))\b"),
    ("coarse_location_zip", "G_geolocation", r"\b(?:ZIP\s+code|postal\s+code|DMA|city\s+and\s+state|IP-?based\s+location|approximate\s+location)\b"),
    ("browsing_search_history", "F_internet_network", r"\b(?:browsing\s+history|search\s+history|clickstream|websites?\s+visited|online\s+activity|internet\s+or\s+other\s+electronic\s+network\s+activity)\b"),
    ("app_usage_mobile_activity", "F_internet_network", r"\b(?:app\s+usage|mobile\s+app(?:lication)?\s+(?:data|activity|installed)|installed\s+apps?|SDK\s+data|ad\s+interactions?|impressions?)\b"),
    ("social_media_profiles", "F_internet_network", r"\b(?:social\s+media\s+(?:profiles?|accounts?|handles?|posts?|activity))\b"),
    ("biometric_data", "E_biometric", r"\b(?:biometric\s+(?:data|information|identifiers?)|facial\s+recognition|faceprints?|fingerprints?|voiceprints?)\b"),
    ("sensory_audio_visual", "H_sensory", r"\b(?:audio,?\s+electronic,?\s+visual|voice\s+recordings?|call\s+recordings?|photos?|photographs?|images?\s+or\s+video|mugshots?)\b"),
    ("employment_occupation", "I_professional_employment", r"\b(?:employment\s+(?:history|status|information)|occupation|job\s+title|employer\s+name|professional\s+(?:licenses?|or\s+employment)|work\s+history|B2B\s+contact)\b"),
    ("education_info", "J_education", r"\b(?:education(?:al)?\s+(?:level|history|records?|information|attainment)|degrees?|alma\s+mater|school\s+attended)\b"),
    ("political_voter_data", "K_inferences", r"\b(?:voter\s+(?:registration|file|records?|history)|political\s+(?:affiliation|party|donations?|leaning|views?)|campaign\s+contributions?)\b"),
    ("health_medical_info", "SPI_sensitive_personal_info", r"\b(?:health\s+(?:information|conditions?|data|insurance)|medical\s+(?:records?|conditions?|information)|protected\s+health\s+information|HIPAA|reproductive\s+health|prescription|ailments?)\b"),
    ("criminal_court_public_records", "B_cal_civ_1798_80", r"\b(?:criminal\s+(?:records?|history|background)|arrest\s+records?|court\s+records?|felonies|misdemeanors|sex\s+offender|evictions?|civil\s+judgments?|public\s+records?)\b"),
    ("inferences_audience_segments", "K_inferences", r"\b(?:inferences?\s+drawn|audience\s+segments?|consumer\s+profiles?|behavioral\s+profiles?|interests?\s+and\s+preferences|lookalike|propensity\s+scores?|psychographic|lifestyle\s+(?:segments?|interests?)|brand\s+affinity)\b"),
    ("minors_data", "C_protected_classifications", r"\b(?:personal\s+information\s+of\s+minors|children\s+under\s+(?:16|18)|licensed\s+drivers?\s+who\s+are\s+minors)\b"),
]

# Additional CCPA category-level cues (for California Privacy Notices that list canonical categories)
CCPA_DIRECT_PATTERNS: list[tuple[str, str]] = [
    ("A_identifiers", r"\b(?:Identifiers|Category\s+A)\b"),
    ("B_cal_civ_1798_80", r"(?:1798\.80|Customer\s+Records\s+statute|Personal\s+information\s+categories\s+listed\s+in\s+the\s+California\s+Customer\s+Records)"),
    ("C_protected_classifications", r"(?:Protected\s+classification\s+characteristics|under\s+California\s+or\s+federal\s+law)"),
    ("D_commercial", r"(?:Commercial\s+information|records\s+of\s+personal\s+property)"),
    ("E_biometric", r"(?:Biometric\s+information)"),
    ("F_internet_network", r"(?:Internet\s+or\s+other\s+(?:similar|electronic)\s+network\s+activity)"),
    ("G_geolocation", r"(?:Geolocation\s+data)"),
    ("H_sensory", r"(?:Sensory\s+data|Audio,\s+electronic,\s+visual,\s+thermal)"),
    ("I_professional_employment", r"(?:Professional\s+or\s+employment-?related\s+information)"),
    ("J_education", r"(?:Non-?public\s+education\s+information|FERPA)"),
    ("K_inferences", r"(?:Inferences\s+drawn\s+from\s+other\s+personal\s+information)"),
    ("SPI_sensitive_personal_info", r"(?:Sensitive\s+Personal\s+Information)"),
]

# Explicit denial patterns so we don't mistakenly tag categories a policy says "we do NOT collect"
NEGATION_WINDOW_RE = re.compile(
    r"\b(?:do\s+not\s+(?:knowingly\s+)?collect|does\s+not\s+(?:knowingly\s+)?collect|never\s+collect|not\s+collected|we\s+do\s+not\s+sell\s+or\s+collect|zero\s+personally\s+identifiable)\b",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# 2. Coverage Claim Extraction
# ---------------------------------------------------------------------------

COVERAGE_NUM_UNIT_RE = re.compile(
    r"(?P<value>(?:over\s+|more\s+than\s+|nearly\s+|approx(?:imately)?\.?\s+|up\s+to\s+|~)?\d[\d,\.]*\s*(?:\+|million\+?|billion\+?|trillion\+?|thousand\+?|M\+?\b|B\+?\b|K\+?\b|%))(?:\s+(?:of|active|verified|unique|daily|monthly|annual|anonymous|pseudonymous|global|national|U\.?S\.?|US|United\s+States|American|consumer|adult|individual|residential|commercial|business|mobile|connected|deterministic|probabilistic|high-?precision|fresh|public|voter|automotive|property|criminal|court|phone|email|location|historical|real-?time)){0,4}\s+"
    r"(?P<unit>consumers?|households?|individuals?|adults?|people|persons?|profiles?|records?|identit(?:y|ies)|devices?|mobile\s+devices?|smartphones?|MAIDs?|emails?|e-?mail\s+addresses?|hashed\s+emails?|IP\s+addresses?|locations?|location\s+(?:signals?|pings?|events?|observations?|data\s+points?)|POIs?|points?\s+of\s+interest|places?|venues?|businesses?|companies|B2B\s+contacts?|voters?|properties|homes|vehicles?|attributes?|data\s+points?|data\s+elements?|data\s+sources?|sources?|segments?|signals?|events?|daily\s+active\s+users|DAUs?|MAUs?|CTV\s+households?|app\s+users?|SDK\s+users?|apps?)\b",
    re.IGNORECASE,
)

GEO_RE = re.compile(
    r"\b(U\.?S\.?|United\s+States|North\s+America|global(?:ly)?|worldwide|\d+\+?\s+countries|California|UK|Europe|EMEA|APAC)\b",
    re.IGNORECASE,
)

COVERAGE_NOISE_RE = re.compile(
    r"(?:requests?\s+to\s+(?:delete|know|opt-?out)|mean|median|complied|denied|\$[\d,]+|penalt(?:y|ies)|fine|settlement|years?\s+of\s+experience|employees?\s+worldwide|founded\s+in|copyright|all\s+rights\s+reserved|statute|section\s+1798)",
    re.IGNORECASE,
)


def clean_sentence(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def extract_coverage_claims_from_sections(
    sections: list[dict[str, Any]],
    evidence_file: str = "",
    evidence_sha256: str = "",
    source_url: str = "",
) -> list[dict[str, Any]]:
    """Extract verbatim coverage claims with exact section/page provenance."""
    claims: list[dict[str, Any]] = []
    seen_quotes: set[str] = set()

    for sec in sections:
        sec_id = sec.get("section_id", "")
        sec_heading = sec.get("heading", "")
        anchor_id = sec.get("anchor_id", "")
        page_number = sec.get("page_number")
        text = sec.get("text", "")
        if not text:
            continue

        raw_chunks = re.split(r"(?<=[.!?])\s+|\n{2,}", text)
        for chunk in raw_chunks:
            sent = clean_sentence(chunk)
            if len(sent) < 20 or len(sent) > 650:
                continue
            if COVERAGE_NOISE_RE.search(sent):
                continue

            matches = list(COVERAGE_NUM_UNIT_RE.finditer(sent))
            if not matches:
                continue

            for m in matches[:3]:
                val = clean_sentence(m.group("value"))
                unit = clean_sentence(m.group("unit"))
                num_only = re.search(r"[\d,\.]+", val)
                has_scale = bool(re.search(r"(?:million|billion|trillion|thousand|[MBK]\b|%|\+)", val, re.IGNORECASE))
                if num_only and not has_scale:
                    try:
                        n = float(num_only.group(0).replace(",", ""))
                        if n < 50:
                            continue
                    except ValueError:
                        continue

                geo_m = GEO_RE.search(sent)
                geo = geo_m.group(1) if geo_m else "unspecified"
                unit_low = unit.lower()
                if any(k in unit_low for k in ("household", "home")):
                    mtype = "households"
                elif any(k in unit_low for k in ("consumer", "individual", "adult", "people", "person", "voter", "profile", "identit")):
                    mtype = "consumers_profiles"
                elif any(k in unit_low for k in ("device", "maid", "dau", "mau", "app user", "sdk")):
                    mtype = "devices_maids"
                elif any(k in unit_low for k in ("poi", "place", "venue", "location", "signal", "ping", "event")):
                    mtype = "location_signals_pois"
                elif any(k in unit_low for k in ("attribute", "data point", "data element", "segment")):
                    mtype = "attributes_segments"
                elif any(k in unit_low for k in ("email", "ip")):
                    mtype = "identifiers_reach"
                elif any(k in unit_low for k in ("business", "compan", "b2b")):
                    mtype = "businesses_b2b"
                else:
                    mtype = "records_other"

                dedup_key = f"{val.lower()}|{unit_low}|{sent[:80].lower()}"
                if dedup_key in seen_quotes:
                    continue
                seen_quotes.add(dedup_key)

                claims.append(
                    {
                        "metric_type": mtype,
                        "value": val,
                        "unit": unit,
                        "geography": geo,
                        "entity_scope": "external_claim" if "external" in evidence_file else "official_claim",
                        "verbatim_quote": sent[:450],
                        "evidence_file": evidence_file,
                        "evidence_sha256": evidence_sha256,
                        "source_url": source_url,
                        "section_id": sec_id,
                        "section_heading": sec_heading,
                        "anchor_id": anchor_id,
                        "page_number": page_number,
                        "extraction_method": "rule",
                    }
                )
                if len(claims) >= 20:
                    return claims
    return claims


def extract_coverage_claims(text: str, evidence_file: str = "", source_url: str = "") -> list[dict[str, Any]]:
    """Backwards-compatible wrapper for plain text coverage extraction."""
    return extract_coverage_claims_from_sections(
        [{"section_id": "sec_01", "heading": "Document", "anchor_id": "", "page_number": None, "text": text}],
        evidence_file=evidence_file,
        source_url=source_url,
    )


# ---------------------------------------------------------------------------
# 3. Sectioning & Brokered vs Website Visitor Classification
# ---------------------------------------------------------------------------

VISITOR_SECTION_CUES = re.compile(
    r"(?:when\s+you\s+visit\s+our\s+website|corporate\s+website|website\s+visitors?|site\s+visitors?|contact\s+us|request\s+a\s+demo|job\s+applicants?|careers|recruiting|business\s+contacts?|b2b\s+prospects?|marketing\s+website\s+privacy|information\s+you\s+provide\s+directly\s+to\s+us\s+on\s+our\s+site)",
    re.IGNORECASE,
)

BROKERED_SECTION_CUES = re.compile(
    r"(?:data\s+broker|our\s+services|our\s+products|data\s+products|platform\s+privacy|advertising\s+(?:platform|services|products)|third-?party\s+(?:sources|data\s+partners|publishers|apps)|california\s+(?:consumer\s+)?privacy|notice\s+at\s+collection|categories\s+of\s+personal\s+information\s+(?:we\s+)?(?:collect|sell|share|disclose)|public\s+records|people\s+search|background\s+reports?|location\s+data\s+services?|identity\s+graph|audience\s+data|data\s+catalog|data\s+dictionary)",
    re.IGNORECASE,
)


def html_to_sections(html_bytes: bytes) -> tuple[str, list[dict[str, Any]]]:
    """Extract clean full text and numbered, anchor-aware heading sections from HTML."""
    soup = BeautifulSoup(html_bytes, "lxml")
    for tag in soup(["script", "style", "noscript", "svg", "iframe", "template"]):
        tag.decompose()

    sections: list[dict[str, Any]] = []
    current_heading = "Document Overview"
    current_anchor = ""
    current_parts: list[str] = []

    def _find_anchor(el: Any) -> str:
        if el.get("id"):
            return str(el.get("id")).strip()
        if el.get("name"):
            return str(el.get("name")).strip()
        parent_sec = el.find_parent(["section", "div", "article"])
        if parent_sec and parent_sec.get("id"):
            return str(parent_sec.get("id")).strip()
        return ""

    def _flush_section(sec_list: list[dict[str, Any]], heading: str, anchor: str, parts: list[str], pdf_refs: list[str]) -> None:
        if not parts and not pdf_refs:
            return
        combined = list(parts)
        for ref in pdf_refs:
            combined.append(ref)
        sec_list.append(
            {
                "section_id": f"sec_{len(sec_list) + 1:02d}",
                "heading": heading,
                "anchor_id": anchor,
                "page_number": None,
                "text": "\n".join(combined),
            }
        )

    # Try to read canonical base URL from SingleFile comment or <link rel="canonical">
    base_url_hint = ""
    head_snip = html_bytes[:8192].decode("utf-8", errors="ignore")
    m_sf = re.search(r"url:\s*(https?://[^\s\n]+)", head_snip)
    if m_sf:
        base_url_hint = m_sf.group(1).strip()
    else:
        canon = soup.find("link", rel="canonical", href=True)
        if canon:
            base_url_hint = str(canon.get("href", "")).strip()

    current_pdfs: list[str] = []
    seen_pdfs_in_sec: set[str] = set()

    body = soup.body or soup
    for el in body.descendants:
        name = getattr(el, "name", None)
        if name in ("h1", "h2", "h3", "h4"):
            _flush_section(sections, current_heading, current_anchor, current_parts, current_pdfs)
            current_parts = []
            current_pdfs = []
            seen_pdfs_in_sec = set()
            h_txt = clean_sentence(el.get_text(" ", strip=True))
            if h_txt:
                current_heading = h_txt[:180]
                current_anchor = _find_anchor(el)
        elif name == "a" and el.get("href"):
            href = str(el.get("href") or "").strip()
            if ".pdf" in href.lower():
                full_pdf = urljoin(base_url_hint, href).split("#")[0] if base_url_hint else href
                if full_pdf.startswith("http") and full_pdf.lower() not in seen_pdfs_in_sec:
                    seen_pdfs_in_sec.add(full_pdf.lower())
                    a_txt = clean_sentence(el.get_text(" ", strip=True)) or "PDF"
                    current_pdfs.append(f'[Embedded PDF Link: "{a_txt[:100]}" -> {full_pdf}]')
        elif name in ("p", "li", "td", "th", "dd"):
            if el.find_parent(["p", "li", "td", "th", "dd"]):
                continue
            txt = clean_sentence(el.get_text(" ", strip=True))
            if txt and len(txt) > 3:
                current_parts.append(txt)

    _flush_section(sections, current_heading, current_anchor, current_parts, current_pdfs)

    # Also capture flattened body text (preserves KPI stat cards inside <div>/<span> blocks!)
    body_flat = "\n".join(
        clean_sentence(line)
        for line in body.get_text("\n", strip=True).splitlines()
        if len(clean_sentence(line)) >= 2
    )
    kpi_joined = re.sub(
        r"\n(?=\d|over |more than |million|billion|records|consumers|households|devices|voters)",
        " ",
        body_flat,
        flags=re.IGNORECASE,
    )
    full_text = "\n".join(s["text"] for s in sections)
    if len(full_text) < 200:
        full_text = kpi_joined
        sections = [
            {
                "section_id": "sec_01",
                "heading": "Full Page",
                "anchor_id": "",
                "page_number": None,
                "text": kpi_joined,
            }
        ]
    else:
        # Append a KPI/cards section containing lines not already captured in <p>/<li> tags
        existing_low = full_text.lower()
        extra_lines = [ln for ln in kpi_joined.splitlines() if len(ln) >= 12 and ln[:40].lower() not in existing_low]
        if extra_lines:
            sections.append(
                {
                    "section_id": f"sec_{len(sections) + 1:02d}",
                    "heading": "Page Highlights / KPI Cards",
                    "anchor_id": "",
                    "page_number": None,
                    "text": "\n".join(extra_lines),
                }
            )
        full_text = full_text + "\n\n" + kpi_joined
    return full_text, sections


def pdf_pages_to_sections(pages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Convert extracted PDF pages into section objects with explicit page_number provenance."""
    sections: list[dict[str, Any]] = []
    for p in pages:
        pno = p["page_number"]
        txt = p["text"]
        # Use first short non-empty line as a hint heading
        first_line = next((clean_sentence(ln) for ln in txt.splitlines() if 4 <= len(ln.strip()) <= 100), f"PDF Page {pno}")
        sections.append(
            {
                "section_id": f"page_{pno:02d}",
                "heading": f"Page {pno}: {first_line[:120]}",
                "anchor_id": f"page={pno}",
                "page_number": pno,
                "text": txt,
            }
        )
    full_text = "\n\n".join(s["text"] for s in sections)
    return full_text, sections


def classify_section_scope(heading: str, text: str, page_role: str, url: str = "") -> str:
    """Distinguish brokered/product consumer data from website visitor/corporate-site data."""
    url_low = (url or "").lower()
    if any(k in url_low for k in ("corporate-privacy", "website-privacy", "site-privacy")):
        return "website_visitor"
    if any(k in url_low for k in ("platform-privacy", "services-privacy", "advertising-privacy", "product-privacy", "data-privacy", "california", "ccpa", "state-privacy")):
        # Still allow an explicit visitor-only subsection inside a combined policy
        if VISITOR_SECTION_CUES.search(heading) and not BROKERED_SECTION_CUES.search(heading):
            return "website_visitor"
        return "brokered"

    if page_role in ("official_coverage", "official_product", "external_regulator", "external_media", "external_academic", "external_marketplace"):
        return "brokered"

    h_vis = bool(VISITOR_SECTION_CUES.search(heading))
    h_brok = bool(BROKERED_SECTION_CUES.search(heading))
    if h_vis and not h_brok:
        return "website_visitor"
    if h_brok and not h_vis:
        return "brokered"

    t_vis = len(VISITOR_SECTION_CUES.findall(text[:1500]))
    t_brok = len(BROKERED_SECTION_CUES.findall(text[:1500]))
    if t_vis > t_brok and t_brok == 0:
        return "website_visitor"
    return "brokered"


def extract_data_types_from_sections(
    sections: list[dict[str, Any]],
    page_role: str,
    evidence_file: str = "",
    evidence_sha256: str = "",
    source_url: str = "",
) -> dict[str, dict[str, Any]]:
    """Extract CCPA categories + granular fields separated into brokered vs website_visitor,
    storing exact per-section provenance (evidence_file, sha256, section_id, section_heading, anchor_id, page_number).
    """
    out = {
        "brokered": {"ccpa_categories": set(), "granular_types": set(), "quotes": [], "evidence_map": {}},
        "website_visitor": {"ccpa_categories": set(), "granular_types": set(), "quotes": [], "evidence_map": {}},
    }
    seen_quotes: set[str] = set()

    for sec in sections:
        sec_id = sec.get("section_id", "")
        heading = sec.get("heading", "")
        anchor_id = sec.get("anchor_id", "")
        page_number = sec.get("page_number")
        text = sec.get("text", "")
        if not text:
            continue
        scope = classify_section_scope(heading, text, page_role, source_url)
        bucket = out[scope]

        chunks = [clean_sentence(c) for c in re.split(r"\n+|(?<=[.!?])\s+", text) if len(c.strip()) >= 15]
        for chunk in chunks:
            if NEGATION_WINDOW_RE.search(chunk):
                continue

            matched_ccpa: set[str] = set()
            matched_gran: set[str] = set()

            for gran_tag, ccpa_code, pat in GRANULAR_RULES:
                if re.search(pat, chunk, re.IGNORECASE):
                    matched_gran.add(gran_tag)
                    matched_ccpa.add(ccpa_code)

            for ccpa_code, pat in CCPA_DIRECT_PATTERNS:
                if re.search(pat, chunk, re.IGNORECASE):
                    matched_ccpa.add(ccpa_code)

            if matched_ccpa or matched_gran:
                bucket["ccpa_categories"].update(matched_ccpa)
                bucket["granular_types"].update(matched_gran)
                prov = {
                    "evidence_file": evidence_file,
                    "evidence_sha256": evidence_sha256,
                    "source_url": source_url,
                    "section_id": sec_id,
                    "section_heading": heading[:140],
                    "anchor_id": anchor_id,
                    "page_number": page_number,
                    "verbatim_quote": chunk[:450],
                }
                # Map every matched CCPA category & granular rule to at least one concrete source provenance
                for key in list(matched_ccpa) + list(matched_gran):
                    refs = bucket["evidence_map"].setdefault(key, [])
                    if len(refs) < 3 and not any(
                        r["evidence_file"] == evidence_file and r["section_id"] == sec_id for r in refs
                    ):
                        refs.append(prov)

                if len(bucket["quotes"]) < 15 and (
                    len(matched_gran) >= 2
                    or len(matched_ccpa) >= 2
                    or "california" in heading.lower()
                    or "collect" in chunk.lower()
                ):
                    q_key = chunk[:100].lower()
                    if q_key not in seen_quotes:
                        seen_quotes.add(q_key)
                        bucket["quotes"].append(
                            {
                                "section": heading[:140],
                                "section_id": sec_id,
                                "anchor_id": anchor_id,
                                "page_number": page_number,
                                "quote": chunk[:450],
                                "ccpa_categories": sorted(matched_ccpa),
                                "granular_types": sorted(matched_gran),
                                "evidence_file": evidence_file,
                                "evidence_sha256": evidence_sha256,
                                "source_url": source_url,
                            }
                        )

    return {
        "brokered": {
            "ccpa_categories": sorted(out["brokered"]["ccpa_categories"]),
            "granular_types": sorted(out["brokered"]["granular_types"]),
            "quotes": out["brokered"]["quotes"],
            "evidence_map": out["brokered"]["evidence_map"],
        },
        "website_visitor": {
            "ccpa_categories": sorted(out["website_visitor"]["ccpa_categories"]),
            "granular_types": sorted(out["website_visitor"]["granular_types"]),
            "quotes": out["website_visitor"]["quotes"],
            "evidence_map": out["website_visitor"]["evidence_map"],
        },
    }


def analyze_document(
    content_bytes: bytes | None = None,
    raw_text: str = "",
    pdf_pages: list[dict[str, Any]] | None = None,
    is_html: bool = True,
    page_role: str = "official_other",
    evidence_file: str = "",
    evidence_sha256: str = "",
    source_url: str = "",
) -> dict[str, Any]:
    """Run full section-provenance coverage + data-type extraction on an archived HTML or PDF."""
    if is_html and content_bytes:
        full_text, sections = html_to_sections(content_bytes)
    elif pdf_pages:
        full_text, sections = pdf_pages_to_sections(pdf_pages)
    else:
        full_text = raw_text or ""
        sections = [
            {
                "section_id": "sec_01",
                "heading": "Document",
                "anchor_id": "",
                "page_number": None,
                "text": full_text,
            }
        ]

    coverage_claims = extract_coverage_claims_from_sections(
        sections,
        evidence_file=evidence_file,
        evidence_sha256=evidence_sha256,
        source_url=source_url,
    )
    data_types = extract_data_types_from_sections(
        sections,
        page_role=page_role,
        evidence_file=evidence_file,
        evidence_sha256=evidence_sha256,
        source_url=source_url,
    )
    return {
        "text_length": len(full_text),
        "sections_count": len(sections),
        "coverage_claims": coverage_claims,
        "data_types": data_types,
    }


# ---------------------------------------------------------------------------
# 4. High-Signal Same-Domain Link Discovery (Slot A Privacy + Slot B Data/Coverage)
# ---------------------------------------------------------------------------

PRIVACY_LINK_PAT = re.compile(
    r"(?:privacy|california|ccpa|cpra|state-?privacy|notice-?at-?collection|data-?policy|platform-?privacy|services-?privacy|advertising-?privacy|consumer-?privacy|legal/privacy)",
    re.IGNORECASE,
)

PRODUCT_COVERAGE_LINK_PAT = re.compile(
    r"(?:/data(?:-?catalog|-?dictionary|-?solutions|-?products|-?coverage|-?sets?|-?graph|-?directory)?\b|/products?\b|/solutions?\b|/audience|/identity|/location|/mobility|/platform\b|/about\b|/who-we-are|/data-sheet|datasheet|catalog|dictionary)",
    re.IGNORECASE,
)

SKIP_LINK_PAT = re.compile(
    r"(?:/blog/|/news/|/press|/careers|/jobs|/login|/sign-?in|/register|/contact|/demo|/events|/webinar|/author/|/tag/|/category/|opt-?out|do-?not-?sell|mailto:|tel:|javascript:|#)",
    re.IGNORECASE,
)


def _base_domain(netloc: str) -> str:
    host = netloc.lower().split(":")[0]
    parts = host.split(".")
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return host


def discover_internal_candidates(html_bytes: bytes, base_url: str) -> dict[str, list[dict[str, Any]]]:
    """Find ranked same-domain candidate links for Slot A (privacy) and Slot B (data/coverage)."""
    soup = BeautifulSoup(html_bytes, "lxml")
    base_parsed = urlparse(base_url)
    base_dom = _base_domain(base_parsed.netloc)

    privacy_map: dict[str, dict[str, Any]] = {}
    coverage_map: dict[str, dict[str, Any]] = {}

    for a in soup.find_all("a", href=True):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        full = urljoin(base_url, href).split("#")[0]
        p = urlparse(full)
        if p.scheme not in ("http", "https"):
            continue
        is_pdf = p.path.lower().endswith(".pdf")
        host_low = p.netloc.lower()
        # Allow cross-domain PDFs hosted on CDNs/CMSs (e.g. HubSpot, pcdn, CloudFront, S3),
        # while still excluding unrelated third-party .gov / Big Tech links.
        is_cdn_pdf = is_pdf and not any(
            host_low.endswith(ext_dom)
            for ext_dom in (".gov", "google.com", "apple.com", "microsoft.com", "adobe.com", "facebook.com", "aboutads.info", "networkadvertising.org")
        )
        if _base_domain(p.netloc) != base_dom and not is_cdn_pdf:
            continue
        anchor = clean_sentence(a.get_text(" ", strip=True))
        combined = f"{p.path} {anchor}"
        key = full.rstrip("/").lower()
        if key == base_url.rstrip("/").lower():
            continue

        # Slot A: Privacy & CCPA notices (even if path has privacy-rights, exclude pure opt-out forms unless no privacy policy)
        if PRIVACY_LINK_PAT.search(combined) and not re.search(r"(?:opt-?out|do-?not-?sell|dsar|request-?form|webform)", p.path, re.IGNORECASE):
            score = 1
            if re.search(r"california|ccpa|cpra|state-?privacy|notice-?at-?collection", combined, re.IGNORECASE):
                score += 5
            if re.search(r"platform|service|product|advertising|data-?broker|consumer", combined, re.IGNORECASE):
                score += 4
            if re.search(r"privacy-?policy|privacy-?notice|privacy-?statement|/privacy/?$", p.path, re.IGNORECASE):
                score += 3
            if p.path.lower().endswith(".pdf"):
                score += 2
            if key not in privacy_map or score > privacy_map[key]["score"]:
                privacy_map[key] = {"url": full, "anchor": anchor[:80], "score": score}
            continue

        if SKIP_LINK_PAT.search(full):
            continue

        # Slot B: Data / Product / Coverage pages
        if PRODUCT_COVERAGE_LINK_PAT.search(combined):
            score = 1
            if re.search(r"data-?catalog|data-?dictionary|datasets?|coverage|identity-?graph|data-?directory|datasheet", combined, re.IGNORECASE):
                score += 6
            if re.search(r"/data/?$|/data-|location|audience|mobility|people-?search|public-?records", combined, re.IGNORECASE):
                score += 4
            if re.search(r"/products?/?$|/solutions?/?$|/platform/?$", p.path, re.IGNORECASE):
                score += 3
            if re.search(r"/about/?$", p.path, re.IGNORECASE):
                score += 1
            # Prefer shallower paths (avoid deep nested SEO pages)
            depth = len([seg for seg in p.path.split("/") if seg])
            if depth > 3:
                score -= 2
            if key not in coverage_map or score > coverage_map[key]["score"]:
                coverage_map[key] = {"url": full, "anchor": anchor[:80], "score": score}

    priv_sorted = sorted(privacy_map.values(), key=lambda x: -x["score"])
    cov_sorted = sorted(coverage_map.values(), key=lambda x: -x["score"])
    return {
        "privacy": priv_sorted[:6],
        "coverage": cov_sorted[:8],
    }
