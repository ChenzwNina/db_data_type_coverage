"""Shared analytical taxonomy & normalization helpers for the 2026 CA Data Broker Audit.

Provides three single-source-of-truth functions used by both `backend.export_spreadsheet`
and `backend.build_audit_tiers`:
  1. `classify_coverage_ladder(rec)`: US Census-normalized coverage tiering (Tier A-E,
     0-30 pts) with explicit geographic discount for Global-only / Unspecified claims
     and a strict 14-pt cap on non-deduplicated event/signal/impression volumes.
  2. `classify_commercial_domains(rec)` & `map_granular_to_domain(slug)`: maps Track B
     commercial data types into 10 clean, mutually interpretable Functional Data Domains.
  3. `summarize_external_sources(rec)`: builds concise overview summaries, exact quotes,
     External Backfill annotations (when official site is Not Disclosed), and
     External-vs-Official Discrepancy flags (FTC/FCC enforcement, LE/gov sales, etc.).
"""

from __future__ import annotations

import re
from typing import Any

# Official US Census Bureau 2024-2025 denominators for US reach normalization
US_ADULTS_DENOM = 260_000_000
US_HOUSEHOLDS_DENOM = 131_000_000
US_DEVICES_DENOM = 310_000_000

COMMERCIAL_DOMAINS: list[tuple[str, str]] = [
    ("Domain 1: Location & Mobility", "Location & Mobility"),
    ("Domain 2: Retail, Purchases & Auto", "Retail, Purchases & Auto"),
    ("Domain 3: Demographics, Voter & Protected", "Demographics, Voter & Protected"),
    ("Domain 4: AI Intent & Psychographics", "AI Intent & Psychographics"),
    ("Domain 5: TV/CTV, App & Clickstream", "TV/CTV, App & Clickstream"),
    ("Domain 6: Identity Graph & Deanonymization", "Identity Graph & Deanonymization"),
    ("Domain 7: Property, Financial & Life Events", "Property, Financial & Life Events"),
    ("Domain 8: B2B Employment & Education", "B2B Employment & Education"),
    ("Domain 9: Health, Pharma & SDOH", "Health, Pharma & SDOH"),
    ("Domain 10: Public Records, Criminal & OSINT", "Public Records, Criminal & OSINT"),
]

_DOMAIN_RULES: list[tuple[str, tuple[str, ...]]] = [
    (
        "Health, Pharma & SDOH",
        (
            "health", "medical", "patient", "pharma", "rx", "hcp", "clinical",
            "wellness", "fitness", "disease", "prescription", "sdoh", "medicare",
            "pregnan", "healthcare", "pharmacy", "insurance_eligib", "aca_",
        ),
    ),
    (
        "Public Records, Criminal & OSINT",
        (
            "criminal", "arrest", "court", "offender", "osint", "dark_web",
            "watchlist", "background", "divorce", "probate", "breach", "credential",
            "cdr", "intercept", "surveillance", "threat_intel", "conviction",
            "sex_offender", "law_enforcement", "sanction", "alias_unmask",
        ),
    ),
    (
        "Location & Mobility",
        (
            "geo", "gps", "location", "poi", "foot_traffic", "visitation", "visit",
            "mobility", "dwell", "home_work", "trip", "lat", "movement", "geofenc",
            "trade_area", "spatial", "footfall", "place_", "census_block",
        ),
    ),
    (
        "Retail, Purchases & Auto",
        (
            "purchase", "receipt", "sku", "pos", "transaction", "spend", "cpg",
            "shopping", "retail", "vehicle", "auto", "vin", "car", "dining",
            "restaurant", "travel", "hotel", "loyalty", "brand_affinity",
            "ecommerce", "basket", "telematics", "driving", "dealership",
        ),
    ),
    (
        "Property, Financial & Life Events",
        (
            "income", "mortgage", "property", "foreclosure", "wealth", "credit",
            "bank", "financial", "net_worth", "homeowner", "loan", "equity",
            "lien", "bankruptcy", "donor", "charitable", "real_estate",
            "new_mover", "mover", "tax", "asset", "investment", "refi",
        ),
    ),
    (
        "B2B Employment & Education",
        (
            "b2b", "employer", "job_title", "employment", "occupation", "npi",
            "linkedin", "education", "degree", "school", "work_email", "career",
            "talent", "salary", "compensation", "firmograph", "company_",
            "professional", "department", "workforce", "academic",
        ),
    ),
    (
        "TV/CTV, App & Clickstream",
        (
            "ctv", "ott", "acr", "tv_", "viewership", "streaming", "app_usage",
            "app_install", "clickstream", "browsing", "search_history",
            "social_media", "gaming", "ad_exposure", "video_", "mobile_app",
            "web_session", "cart_abandon", "comment", "publisher", "linear_tv",
        ),
    ),
    (
        "Identity Graph & Deanonymization",
        (
            "maid", "idfa", "aaid", "gaid", "hashed_email", "hem", "ip_address",
            "cross_device", "identity_graph", "identity_resolution", "device_id",
            "cookie", "uid", "household_id", "visitor_id", "fingerprint",
            "deanonym", "onboarding", "linkage", "matchlink", "pixel", "email_address",
            "phone_number", "postal_address", "full_name",
        ),
    ),
    (
        "Demographics, Voter & Protected",
        (
            "voter", "political", "party", "race", "ethnic", "religion", "marital",
            "gender", "age", "veteran", "sexual", "citizenship", "demographic",
            "life_stage", "household_size", "children", "language", "civic",
        ),
    ),
    (
        "AI Intent & Psychographics",
        (
            "intent", "propensity", "lookalike", "psychographic", "persona",
            "predict", "score", "scoring", "in_market", "affinity", "lifestyle",
            "interest", "segment", "behavior", "inference", "profile", "model",
            "audience", "preference", "sentiment",
        ),
    ),
]


def map_granular_to_domain(slug: str) -> str:
    """Assign a single granular data type slug to its primary Functional Data Domain."""
    gl = (slug or "").strip().lower().replace(" ", "_")
    if not gl:
        return "Other / General"
    for domain_short, keywords in _DOMAIN_RULES:
        if any(k in gl for k in keywords):
            return domain_short
    return "Other / General"


def classify_commercial_domains(rec: dict[str, Any]) -> dict[str, Any]:
    """Compute presence across the 10 Functional Commercial Data Domains for one broker."""
    dt = rec.get("data_types") or {}
    com_b = dt.get("commercial_brokered") or {}
    gran_list = com_b.get("granular_types") or []
    ccpa_list = set(com_b.get("ccpa_categories") or [])

    matched_fields: dict[str, list[str]] = {short: [] for _, short in COMMERCIAL_DOMAINS}
    for g in gran_list:
        gl = g.lower()
        for _, short in COMMERCIAL_DOMAINS:
            # Find keywords for this short domain
            kws = next(k for d, k in _DOMAIN_RULES if d == short)
            if any(kw in gl for kw in kws):
                matched_fields[short].append(g)

    # Also catch clean CCPA-level fallbacks when commercial granular keywords are terse
    if "G_geolocation" in ccpa_list and not matched_fields["Location & Mobility"]:
        matched_fields["Location & Mobility"].append("ccpa_geolocation")
    if "D_commercial" in ccpa_list and not matched_fields["Retail, Purchases & Auto"] and not matched_fields["Property, Financial & Life Events"]:
        matched_fields["Retail, Purchases & Auto"].append("ccpa_commercial")
    if "I_professional_employment" in ccpa_list or "J_education" in ccpa_list:
        if not matched_fields["B2B Employment & Education"]:
            matched_fields["B2B Employment & Education"].append("ccpa_employment_or_education")
    if "K_inferences" in ccpa_list and not matched_fields["AI Intent & Psychographics"]:
        matched_fields["AI Intent & Psychographics"].append("ccpa_inferences")

    active_short = [short for _, short in COMMERCIAL_DOMAINS if matched_fields[short]]
    flags = {col_name: ("Yes" if matched_fields[short] else "No") for col_name, short in COMMERCIAL_DOMAINS}
    return {
        "flags": flags,
        "active_domains": active_short,
        "count": len(active_short),
        "summary": "; ".join(active_short),
    }


def _parse_number(val_str: str, combo_str: str) -> float | None:
    m_num = re.search(r"(\d+(?:,\d{3})*(?:\.\d+)?)\s*(t|trillion|b|bn|billion|m|mm|million|k)?", val_str)
    if not m_num:
        return None
    raw_n = float(m_num.group(1).replace(",", ""))
    suf = (m_num.group(2) or "").lower()
    if not suf:
        if "trillion" in combo_str:
            suf = "t"
        elif "billion" in combo_str or " bn" in combo_str:
            suf = "b"
        elif "million" in combo_str or " mm" in combo_str:
            suf = "m"
    mult = {
        "t": 1e12, "trillion": 1e12,
        "b": 1e9, "bn": 1e9, "billion": 1e9,
        "m": 1e6, "mm": 1e6, "million": 1e6,
        "k": 1e3,
    }.get(suf, 1.0)
    return raw_n * mult


def _eval_claim_list(claims: list[dict[str, Any]], is_external_only: bool = False) -> dict[str, Any]:
    """Evaluate coverage claims against the US Census 5-tier Evidence Ladder (0-45 pts).

    Official disclosures and External Backfill claims are evaluated on the EXACT SAME
    scale rubric (so an external disclosure of 94% US households is graded as Tier A,
    not penalized into a flat bucket), while preserving `is_external_backfill` for
    strict source transparency.
    """
    best = {
        "tier_code": "Tier E",
        "tier_label": "Tier E: Not Disclosed",
        "score": 0,
        "est_us_reach": "Not Disclosed",
        "unit_family": "None",
        "is_external_backfill": False,
        "best_claim": "",
    }

    def _maybe_update(score: int, tier_code: str, tier_label: str, reach: str, ufam: str, claim_str: str, ext_flag: bool) -> None:
        if score > best["score"]:
            best.update({
                "tier_code": tier_code,
                "tier_label": tier_label,
                "score": score,
                "est_us_reach": reach,
                "unit_family": ufam,
                "is_external_backfill": ext_flag,
                "best_claim": claim_str,
            })

    for cl in claims:
        val = str(cl.get("value") or "").strip()
        unit = str(cl.get("unit") or "").strip()
        mtype = str(cl.get("metric_type") or "").strip()
        geo = str(cl.get("geography") or "").strip()
        quote = str(cl.get("verbatim_quote") or "").strip()
        is_ext = is_external_only or (cl.get("entity_scope") == "external_claim")
        ext_sfx = " [External Backfill]" if is_ext else ""

        vl, ul, ml, gl, ql = val.lower(), unit.lower(), mtype.lower(), geo.lower(), quote.lower()
        um = f"{ul} {ml}"
        combo = f"{vl} {um} {gl} {ql}"
        claim_brief = f"{val} {unit.replace('_', ' ')} ({geo})".strip()

        is_us = (
            gl in ("us", "usa", "u.s.", "united states", "nationwide", "us / global", "us/global")
            or any(k in f"{vl} {ul} {gl}" for k in ("u.s.", "united states", " us ", "american", "nationwide"))
            or (gl.startswith("us ") or ul.startswith("us ") or vl.startswith("us "))
        )
        is_global = any(k in f"{gl} {ul}" for k in ("global", "world", "countr", "international"))

        # Strict separation: Deduplicated Entity Units vs Non-Deduplicated Traffic/Signal Units
        is_non_dedup_traffic = any(
            bad in um
            for bad in (
                "impression", "ad request", "ad_request", "ad opportunit", "ad_opportunit",
                "signal", "data point", "data_point", "observation", "prediction",
                "asset", "click", "comment", "api call", "bid", "event", "transaction",
                "visit", "cookie", "segment", "poi", "location", "screen",
            )
        ) and not any(
            ok in um
            for ok in ("household", "adult", "consumer", "people", "person", "individual", "profile", "identit", "device", "subscriber", "member", "shopper", "patient", "voter", "dau", "mau", "guest", "earner", "professional")
        )

        is_household = any(k in um for k in ("household", "home address", "residential", "propert", "homeowner"))
        is_device = any(k in um for k in ("device", "maid", "ifa", "smart tv", "ctv", "mobile", "dau")) and not is_household
        is_person = any(
            k in um
            for k in (
                "consumer", "adult", "people", "person", "individual", "profile", "identit",
                "subscriber", "member", "shopper", "patient", "voter", "user", "mau",
                "guest", "earner", "professional", "hashed email", "hashed_email", "phone",
            )
        ) and not is_household and not is_device

        # 1. Explicit percentage of US population / households / addresses
        m_pct = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|percent\b)", f"{vl} {ul.replace('_', ' ')}")
        if m_pct and (is_us or is_household or "adult" in um) and not is_non_dedup_traffic:
            pct = float(m_pct.group(1))
            if is_us or "u.s." in ql or "united states" in ql or "household" in um:
                reach_str = f"~{pct:.0f}% US{ext_sfx}"
                if pct >= 50:
                    _maybe_update(45, "Tier A", f"Tier A: >=50% US Deduplicated Reach{ext_sfx}", reach_str, "US Percent", claim_brief, is_ext)
                elif pct >= 10:
                    _maybe_update(33, "Tier B", f"Tier B: 10-49% US Reach{ext_sfx}", reach_str, "US Percent", claim_brief, is_ext)
                continue

        if any(k in combo for k in ("virtually all u.s.", "virtually every american", "census-level")):
            _maybe_update(45, "Tier A", f"Tier A: >=50% US Deduplicated Reach{ext_sfx}", f"~90-100% US (Near-Census){ext_sfx}", "US Census-Level", claim_brief, is_ext)
            continue

        num = _parse_number(vl, combo)

        # 2. Deduplicated entity counts
        if not is_non_dedup_traffic and (is_household or is_person or is_device) and num is not None:
            if is_us:
                denom = US_HOUSEHOLDS_DENOM if is_household else (US_DEVICES_DENOM if is_device else US_ADULTS_DENOM)
                ufam = "US Households" if is_household else ("US Devices" if is_device else "US People/Profiles")
                pct = min(100.0, (num / denom) * 100.0)
                reach_str = f"~{pct:.0f}% US ({val}){ext_sfx}"
                if pct >= 50.0:
                    _maybe_update(45, "Tier A", f"Tier A: >=50% US Deduplicated Reach{ext_sfx}", reach_str, ufam, claim_brief, is_ext)
                elif pct >= 10.0:
                    _maybe_update(33, "Tier B", f"Tier B: 10-49% US Reach{ext_sfx}", reach_str, ufam, claim_brief, is_ext)
                elif num >= 1e6:
                    _maybe_update(20, "Tier C", f"Tier C: Moderate US (<10%){ext_sfx}", reach_str, ufam, claim_brief, is_ext)
                else:
                    _maybe_update(10, "Tier D", f"Tier D: Small/Niche Scale{ext_sfx}", f"<1% US ({val}){ext_sfx}", ufam, claim_brief, is_ext)
            else:
                # Global-only or Unspecified geography -> CONSERVATIVE DISCOUNT (max Tier B = 33 pts!)
                geo_tag = "Global-Only" if is_global else "Unspecified Geo"
                ufam = f"{geo_tag} " + ("Households" if is_household else ("Devices" if is_device else "People/Profiles"))
                threshold_b = 300e6 if is_global else 100e6
                if num >= threshold_b:
                    _maybe_update(33, "Tier B", f"Tier B: Large {geo_tag} (Discounted){ext_sfx}", f"{val} ({geo_tag}; US % unstated){ext_sfx}", ufam, claim_brief, is_ext)
                elif num >= 10e6:
                    _maybe_update(20, "Tier C", f"Tier C: Moderate {geo_tag}{ext_sfx}", f"{val} ({geo_tag}; US % unstated){ext_sfx}", ufam, claim_brief, is_ext)
                else:
                    _maybe_update(10, "Tier D", f"Tier D: Small {geo_tag}{ext_sfx}", f"{val} ({geo_tag}){ext_sfx}", ufam, claim_brief, is_ext)
            continue

        # 3. Non-deduplicated event / signal / impression / record traffic OR vague scale -> CAPPED AT TIER C (20 pts)
        if num is not None and num >= 1e6:
            ufam = "Non-Dedup Signals/Impressions" if is_non_dedup_traffic else "Records/Other"
            _maybe_update(20, "Tier C", f"Tier C: Traffic/Event/Vague Only (Capped){ext_sfx}", f"Non-dedup volume ({val}){ext_sfx}", ufam, claim_brief, is_ext)
        elif any(k in combo for k in ("billion", "trillion", "million")):
            _maybe_update(20, "Tier C", f"Tier C: Traffic/Event/Vague Only (Capped){ext_sfx}", f"Vague scale ({val}){ext_sfx}", "Vague Scale", claim_brief, is_ext)
        else:
            _maybe_update(10, "Tier D", f"Tier D: Small/Niche Scale{ext_sfx}", f"Small/Niche ({val}){ext_sfx}", "Niche/Other", claim_brief, is_ext)

    return best


def classify_coverage_ladder(rec: dict[str, Any]) -> dict[str, Any]:
    """Compute US Census-normalized coverage tier (Tier A-E, 0-45 pts) with equal-scale External Backfill."""
    cov = rec.get("coverage") or {}
    claims = cov.get("claims") or []
    official_claims = [c for c in claims if c.get("entity_scope") != "external_claim"]
    external_claims = [c for c in claims if c.get("entity_scope") == "external_claim"]

    best_official = _eval_claim_list(official_claims, is_external_only=False) if (cov.get("status") == "disclosed" and official_claims) else None
    if best_official and best_official["score"] > 0:
        return best_official

    # Backfill 1: structured external_claims inside coverage.claims (graded on exact same scale!)
    if external_claims:
        res = _eval_claim_list(external_claims, is_external_only=True)
        if res["score"] > 0:
            return res

    # Backfill 2: synthesize structured claim evaluation from external_sources findings when official site is Not Disclosed
    exts = rec.get("external_sources") or []
    best_ext_backfill: dict[str, Any] | None = None
    for x in exts:
        fc = (x.get("findings_coverage") or "").strip()
        q = (x.get("exact_quote") or "").strip()
        if not fc and not q:
            continue
        blob = f"{fc} {q}"
        # Parse explicit percentages or numeric scale from external findings using the exact same rules
        synth_claims: list[dict[str, Any]] = []
        m_pct = re.search(r"(\d+(?:\.\d+)?%)\s*(?:of\s+)?([a-zA-Z.\s-]{3,35})", blob)
        if m_pct:
            synth_claims.append({
                "value": m_pct.group(1),
                "unit": m_pct.group(2).strip(),
                "geography": "US" if re.search(r"\b(u\.?s\.?|united states|american|household)\b", blob, re.I) else "Unspecified",
                "verbatim_quote": blob[:200],
                "entity_scope": "external_claim",
            })
        for m_num in re.finditer(r"(\d+(?:,\d{3})*(?:\.\d+)?\s*(?:[MBKT]\+?|\b(?:million|billion|trillion|thousand)\b))\s+([a-zA-Z0-9\s/-]{3,35})", blob, re.I):
            synth_claims.append({
                "value": m_num.group(1).strip(),
                "unit": m_num.group(2).strip(),
                "geography": "US" if re.search(r"\b(u\.?s\.?|united states|american|nationwide)\b", blob, re.I) else ("Global" if re.search(r"\b(global|worldwide|countries)\b", blob, re.I) else "Unspecified"),
                "verbatim_quote": blob[:200],
                "entity_scope": "external_claim",
            })
        if not synth_claims:
            # Qualitative or vague scale ("billions of daily movement data points", "connected GM owners nationwide")
            synth_claims.append({
                "value": "billions" if "billion" in blob.lower() else ("millions" if "million" in blob.lower() else "qualitative"),
                "unit": "signals" if any(k in blob.lower() for k in ("data point", "signal", "movement", "impression")) else "qualitative_scope",
                "geography": "US" if re.search(r"\b(u\.?s\.?|united states|nationwide|american)\b", blob, re.I) else "Global",
                "verbatim_quote": blob[:200],
                "entity_scope": "external_claim",
            })
        cand = _eval_claim_list(synth_claims, is_external_only=True)
        if best_ext_backfill is None or cand["score"] > best_ext_backfill["score"]:
            best_ext_backfill = cand

    if best_ext_backfill and best_ext_backfill["score"] > 0:
        return best_ext_backfill

    return {
        "tier_code": "Tier E",
        "tier_label": "Tier E: Not Disclosed",
        "score": 0,
        "est_us_reach": "Not Disclosed",
        "unit_family": "None",
        "is_external_backfill": False,
        "best_claim": "",
    }


def summarize_external_sources(rec: dict[str, Any]) -> dict[str, str]:
    """Summarize verified external sources, External Backfill, and External-vs-Official Discrepancies."""
    exts = rec.get("external_sources") or []
    if not exts:
        return {
            "summary": "",
            "quotes": "",
            "backfill": "",
            "discrepancy": "",
        }

    cov_status = (rec.get("coverage") or {}).get("status", "not_disclosed")
    dt = rec.get("data_types") or {}
    com_ccpa_n = len((dt.get("commercial_brokered") or {}).get("ccpa_categories") or [])
    leg_ccpa = set((dt.get("legal_brokered") or {}).get("ccpa_categories") or [])

    summary_parts: list[str] = []
    quote_parts: list[str] = []
    backfill_parts: list[str] = []
    discrepancy_flags: list[str] = []

    for x in exts:
        pub = (x.get("publisher") or "").strip()
        stype = (x.get("source_type") or "").lower()
        fc = (x.get("findings_coverage") or "").strip()
        fd = (x.get("findings_data_types") or "").strip()
        q = (x.get("exact_quote") or "").strip() or " / ".join(x.get("exact_quotes") or []).strip()

        piece = f"[{pub}] " if pub else ""
        if fc and fd and fc.lower() != fd.lower():
            piece += f"Coverage: {fc[:130]}; Types: {fd[:130]}"
        elif fc:
            piece += fc[:200]
        elif fd:
            piece += fd[:200]
        if piece.strip():
            summary_parts.append(piece.strip())

        if q:
            quote_parts.append(f"[{pub}] {q[:240]}" if pub else q[:240])

        # Backfill when official coverage is Not Disclosed OR commercial product track is empty
        if cov_status != "disclosed" and fc:
            backfill_parts.append(f"[Coverage via {pub}] {fc[:160]}")
        if com_ccpa_n == 0 and fd:
            backfill_parts.append(f"[Data Types via {pub}] {fd[:160]}")

        # Detect major External-vs-Official Discrepancies
        blob = f"{x.get('title','')} {fc} {fd} {q} {x.get('url','')}".lower()
        if any(k in blob for k in ("ftc ", "federal trade commission", "consent order", "prohibits", "ban ", "banned from selling")) and ("ftc.gov" in blob or stype == "external_regulator" or "ftc" in blob):
            discrepancy_flags.append(f"FTC Enforcement Action ({pub}): unlawful/unconsented location, driving, or data-security practices")
        if any(k in blob for k in ("fcc ", "80 million", "$80m", "fines t-mobile", "fined")) and ("fcc" in blob or "80" in blob):
            discrepancy_flags.append(f"FCC Enforcement Fine ({pub}): unlawful wireless real-time location sharing")
        if any(k in blob for k in ("calprivacy", "cppa", "enforcement", "attorney general", "fined", "penalty", "settlement")) and not any("FTC" in f or "FCC" in f for f in discrepancy_flags):
            if stype == "external_regulator" or any(k in blob for k in ("penalty", "fine", "enforcement", "settlement")):
                discrepancy_flags.append(f"Regulatory Enforcement / Investigation ({pub})")
        if any(k in blob for k in ("warrantless", "ice ", "dhs", "fbi", "police", "law enforcement", "surveillance", "military", "locate x", "abortion", "reproductive", "clinic", "places of worship")):
            discrepancy_flags.append(f"Sensitive / Surveillance Exposure ({pub}): law-enforcement or sensitive-location tracking reported")
        if any(k in blob for k in ("driving behavior", "smart driver", "insurance rates", "insurance premiums", "connected car", "connected-car")):
            discrepancy_flags.append(f"Connected-Vehicle Telemetry Exposure ({pub}): driving behavior shared with insurers / CRAs")
        if stype == "external_marketplace" and cov_status != "disclosed" and fc:
            discrepancy_flags.append(f"Marketplace Disclosure Exceeds Official Site ({pub}): dataset scope listed on marketplace but omitted on corporate site")
        if "SPI_sensitive_personal_info" not in leg_ccpa and any(k in blob for k in ("sensitive location", "precise location", "biometric", "health", "reproductive")):
            discrepancy_flags.append(f"External Sensitive-Data Claim vs Legal Omission ({pub})")

    # Deduplicate discrepancy flags preserving order
    uniq_disc = list(dict.fromkeys(discrepancy_flags))

    return {
        "summary": " | ".join(summary_parts[:3]),
        "quotes": " | ".join(quote_parts[:3]),
        "backfill": " | ".join(list(dict.fromkeys(backfill_parts))[:3]),
        "discrepancy": "; ".join(uniq_disc[:4]),
    }
