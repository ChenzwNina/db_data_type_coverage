"""Build the 80-broker 4-Tier DSAR Audit Plan (Exclude all 26 L1a + L1b ToS-prohibited entities)
by combining:
  1. Official 2026 California Data Broker Registry (2024 Right-to-Know / Delete metrics)
  2. Dual-Track Data Coverage & Data Types Audit (`output/brokers_detailed.jsonl`)
  3. AI Agent Feasibility Audit (`L1a / L1b / L2 / L3 / L4` & DSAR Portal Vendors)
  4. Objective E2 Same-Portal Deduplication & Template-Cluster Diversity Caps

Outputs:
  - `output/audit_tiers_80.xlsx` (3 sheets: Selected 80 (Tier 1-4), Reserve & Excluded (36), Tier Balance Summary)
  - `output/spreadsheet/05_audit_tiers_80.csv`
"""

from __future__ import annotations

import csv
import json
import os
import re
from collections import Counter, defaultdict
from io import StringIO
from pathlib import Path
from typing import Any

from .audit_taxonomy import (
    classify_commercial_domains,
    classify_coverage_ladder,
    summarize_external_sources,
)
from .export_spreadsheet import (
    format_ccpa_label,
    format_cppa_flag,
    format_geography,
    format_unit,
    humanize_slug,
)
from .storage import DATA_CSV, DETAILED_JSONL_PATH, OUTPUT_DIR, atomic_write_text, spreadsheet_safe_cell

SPREADSHEET_DIR = OUTPUT_DIR / "spreadsheet"
OUT_XLSX = OUTPUT_DIR / "audit_tiers_80.xlsx"
OUT_CSV = SPREADSHEET_DIR / "05_audit_tiers_80.csv"

# ---------------------------------------------------------------------------
# 1. AI Agent Feasibility Tiers & DSAR Portal Metadata (Re-verified: 6 L1a)
# ---------------------------------------------------------------------------
FEASIBILITY_L1A = {
    "Buxton Company, LLC",
    "INFORMATION.COM, LLC",
    "Labels & Lists, Inc",
    "PublicRecordCom, LLC",
    "Rainbarrel USA LLC",
    "USPeopleSearch.com, LLC",
}

FEASIBILITY_L1B = {
    "01Advertising Inc.",
    "Azira, LLC",
    "Bachmanity, Inc.",
    "BECAUSAL, INC.",
    "Buyerlink Inc.",
    "Cadent LLC",
    "Catalina Marketing Corporation",
    "CHECKPEOPLE, LLC",
    "Cybba Inc.",
    "Disqus",
    "InMarket Media, LLC",
    "iSpot.tv, Inc.",
    "Lead Me Media LLC",
    "Onfocus SAS",
    "Revenue Roll Inc.",
    "Semcasting, Inc.",
    "Sharethrough",
    "Valassis Communications, Inc.",
    "Veraset, LLC",
    "Vi Technologies, Inc.",
}

FEASIBILITY_L4 = {
    "Acxiom LLC",
    "DataDelivers, LLC",
    "Decide Technologies Inc.",
    "LiveIntent",
    "Madhive, Inc.",
    "Marriott International, Inc.",
    "ModFx Labs Pvt Ltd",
    "Mogean, Inc.",
    "Quadrant Global Pte. Ltd.",
    "Reveal Mobile, Inc.",
    "VRTCAL Markets Inc.",
}

FEASIBILITY_L2 = {
    "5x5 US, LLC",
    "adsquare GmbH",
    "Adttribution Inc",
    "AutoWeb, Inc.",
    "Beeswax",
    "Civil Data Research, LLC",
    "Collective Data Solutions, LLC",
    "Cox Automotive, Inc.",
    "Cuebiq Group, LLC",
    "Datafy, LLC",
    "Digital Safety Products, LLC",
    "DTN, LLC",
    "eContext.ai LLC",
    "El Toro.com, LLC",
    "Enformion, LLC",
    "EverView HoldCo, Inc",
    "Fog Data Science LLC",
    "FREEPEOPLESEARCH.COM, LLC",
    "FreeWheel Media Inc",
    "Healthcare Inc",
    "Information Data Resources, LLC",
    "Intent IQ LLC",
    "LexisNexis Risk Solutions FL Inc.",
    "M1 Data & Analytics, LLC",
    "Mobile Technology Corporation",
    "Mobilewalla, Inc.",
    "Nachal Inc.",
    "National Data Analytics, LLC",
    "Neustar Information Services, Inc.",
    "NFocus Consulting, Inc.",
    "PaeDae, Inc.",
    "Place Exchange, Inc.",
    "PlaceIQ, Inc.",
    "Precisely Software Incorporated",
    "S&P Global Inc",
    "Scalable Commerce LLC",
    "T-Mobile USA, Inc.",
    "Unacast, Inc.",
    "UNMASK, LLC",
    "Venntel, Inc.",
    "Viant US LLC",
    "VideoAmp, Inc.",
    "ZeroToOne.AI Inc.",
    "Zeta Global",
}

DSAR_PORTAL_VENDOR: dict[str, str] = {
    "Azira, LLC": "TrustArc",
    "Buyerlink Inc.": "OneTrust",
    "Catalina Marketing Corporation": "OneTrust",
    "Cybba Inc.": "OneTrust",
    "Disqus": "Osano",
    "InMarket Media, LLC": "DataGrail",
    "Semcasting, Inc.": "TrustArc",
    "Valassis Communications, Inc.": "Ketch",
    "AutoWeb, Inc.": "OneTrust",
    "Cox Automotive, Inc.": "OneTrust",
    "Cuebiq Group, LLC": "TrustArc",
    "Datafy, LLC": "Osano",
    "El Toro.com, LLC": "OneTrust",
    "Healthcare Inc": "Osano",
    "Neustar Information Services, Inc.": "TrustArc",
    "PaeDae, Inc.": "OneTrust",
    "PlaceIQ, Inc.": "OneTrust",
    "Precisely Software Incorporated": "OneTrust",
    "S&P Global Inc": "OneTrust",
    "Viant US LLC": "OneTrust",
    "VideoAmp, Inc.": "Ketch",
    "Zeta Global": "OneTrust",
    "Babel Street, Inc.": "OneTrust",
    "Blis Global Ltd": "OneTrust",
    "Fetch Rewards, LLC": "DataGrail",
    "PropertyRadar, Inc.": "OneTrust",
    "PubMatic Inc.": "Ketch",
    "SpyCloud Inc.": "Osano",
    "StackAdapt Inc.": "Ketch",
    "VisitIQ LLC": "Ketch",
    "Marriott International, Inc.": "OneTrust",
    "Reveal Mobile, Inc.": "Osano",
}

# ---------------------------------------------------------------------------
# 2. Exact 6 Business Archetypes for all 116 brokers
# ---------------------------------------------------------------------------
ARCHETYPE_BY_ID: dict[str, str] = {
    # 1. Mobile Location / SDK / Mobility & Foot-Traffic
    "1037": "Location & Mobility SDK",      # adsquare
    "1041": "Location & Mobility SDK",      # Precisely
    "1046": "Location & Mobility SDK",      # Azira
    "1095": "Location & Mobility SDK",      # Outlogic
    "1103": "Location & Mobility SDK",      # Mobile Technology Corp (OnSpot)
    "1129": "Location & Mobility SDK",      # Foursquare
    "1132": "Location & Mobility SDK",      # ModFx Labs
    "1138": "Location & Mobility SDK",      # xAd (GroundTruth)
    "1168": "Location & Mobility SDK",      # PlaceIQ
    "1248": "Location & Mobility SDK",      # InMarket Media
    "1267": "Location & Mobility SDK",      # Buxton
    "1268": "Location & Mobility SDK",      # Quadrant
    "1308": "Location & Mobility SDK",      # Reveal Mobile
    "1364": "Location & Mobility SDK",      # Unacast
    "1365": "Location & Mobility SDK",      # Datafy
    "1375": "Location & Mobility SDK",      # Blis Global
    "1468": "Location & Mobility SDK",      # eContext.ai (Complementics)
    "1512": "Location & Mobility SDK",      # Mobilewalla
    "1557": "Location & Mobility SDK",      # Veraset
    "1574": "Location & Mobility SDK",      # Cuebiq
    "1582": "Location & Mobility SDK",      # Mogean
    "1589": "Location & Mobility SDK",      # CITYDATA
    "1659": "Location & Mobility SDK",      # ZeroToOne.AI
    "1752": "Location & Mobility SDK",      # Quorum Data

    # 2. Identity Graph & Offline-to-Online Consumer Aggregators
    "1004": "Identity Graph & Consumer Aggregator",  # Bachmanity (Aviato)
    "1006": "Identity Graph & Consumer Aggregator",  # Global Source Data Solutions
    "1031": "Identity Graph & Consumer Aggregator",  # Valassis (RRD)
    "1056": "Identity Graph & Consumer Aggregator",  # M1 Data & Analytics
    "1069": "Identity Graph & Consumer Aggregator",  # Collective Data Solutions
    "1092": "Identity Graph & Consumer Aggregator",  # Revenue Roll (Tie)
    "1097": "Identity Graph & Consumer Aggregator",  # Matchbook Data
    "1147": "Identity Graph & Consumer Aggregator",  # Intent IQ
    "1175": "Identity Graph & Consumer Aggregator",  # Acxiom
    "1179": "Identity Graph & Consumer Aggregator",  # Digital Viking Media
    "1209": "Identity Graph & Consumer Aggregator",  # Choreograph (WPP)
    "1211": "Identity Graph & Consumer Aggregator",  # Labels & Lists (L2)
    "1274": "Identity Graph & Consumer Aggregator",  # NFocus Consulting
    "1277": "Identity Graph & Consumer Aggregator",  # LiveIntent
    "1281": "Identity Graph & Consumer Aggregator",  # Semcasting
    "1315": "Identity Graph & Consumer Aggregator",  # El Toro
    "1355": "Identity Graph & Consumer Aggregator",  # Virtual Marketing (Fusion92)
    "1407": "Identity Graph & Consumer Aggregator",  # IDMAP
    "1427": "Identity Graph & Consumer Aggregator",  # LexisNexis Risk Solutions
    "1442": "Identity Graph & Consumer Aggregator",  # Zeta Global
    "1443": "Identity Graph & Consumer Aggregator",  # VisitIQ
    "1448": "Identity Graph & Consumer Aggregator",  # Audience Mix
    "1475": "Identity Graph & Consumer Aggregator",  # 5x5 US
    "1494": "Identity Graph & Consumer Aggregator",  # Neustar (TransUnion)
    "1514": "Identity Graph & Consumer Aggregator",  # Vi Technologies (Healthcare)
    "1519": "Identity Graph & Consumer Aggregator",  # Viant US
    "1565": "Identity Graph & Consumer Aggregator",  # Coast Technology
    "1586": "Identity Graph & Consumer Aggregator",  # Lead Me Media
    "1594": "Identity Graph & Consumer Aggregator",  # S&P Global

    # 3. Programmatic AdTech, CTV, DOOH, SSP & DSP
    "1000": "Programmatic AdTech & CTV",    # 01Advertising
    "1002": "Programmatic AdTech & CTV",    # Acronymix
    "1013": "Programmatic AdTech & CTV",    # Vistar Media
    "1054": "Programmatic AdTech & CTV",    # TripleLift
    "1066": "Programmatic AdTech & CTV",    # Magnite
    "1108": "Programmatic AdTech & CTV",    # FourthWall Media
    "1117": "Programmatic AdTech & CTV",    # StackAdapt
    "1122": "Programmatic AdTech & CTV",    # Madhive
    "1125": "Programmatic AdTech & CTV",    # VRTCAL Markets
    "1174": "Programmatic AdTech & CTV",    # Hivestack (Perion)
    "1239": "Programmatic AdTech & CTV",    # Adttribution
    "1297": "Programmatic AdTech & CTV",    # FreeWheel Media
    "1298": "Programmatic AdTech & CTV",    # Beeswax
    "1310": "Programmatic AdTech & CTV",    # Index Exchange
    "1325": "Programmatic AdTech & CTV",    # Rainbarrel USA
    "1338": "Programmatic AdTech & CTV",    # Azerion US
    "1350": "Programmatic AdTech & CTV",    # PubMatic
    "1402": "Programmatic AdTech & CTV",    # Place Exchange
    "1422": "Programmatic AdTech & CTV",    # Cybba
    "1429": "Programmatic AdTech & CTV",    # Decide Technologies
    "1431": "Programmatic AdTech & CTV",    # PaeDae (Infillion)
    "1432": "Programmatic AdTech & CTV",    # VideoAmp
    "1436": "Programmatic AdTech & CTV",    # LoopMe
    "1438": "Programmatic AdTech & CTV",    # Sharethrough (Equativ)
    "1457": "Programmatic AdTech & CTV",    # Cadent
    "1502": "Programmatic AdTech & CTV",    # Disqus
    "1549": "Programmatic AdTech & CTV",    # iSpot.tv
    "1710": "Programmatic AdTech & CTV",    # Onfocus (Adagio)

    # 4. People-Search & Public Records
    "1245": "People-Search & Public Records",  # Enformion / Tracers
    "1311": "People-Search & Public Records",  # PropertyRadar
    "1486": "People-Search & Public Records",  # EverView (EverTrue / DonorSearch)
    "1522": "People-Search & Public Records",  # Scalable Commerce (KidsLiveSafe)
    "1532": "People-Search & Public Records",  # CHECKPEOPLE
    "1533": "People-Search & Public Records",  # INFORMATION.COM
    "1534": "People-Search & Public Records",  # UNMASK
    "1535": "People-Search & Public Records",  # FREEPEOPLESEARCH
    "1536": "People-Search & Public Records",  # USPeopleSearch
    "1537": "People-Search & Public Records",  # LearnMore
    "1543": "People-Search & Public Records",  # Digital Safety Products (SpyFly)
    "1545": "People-Search & Public Records",  # PublicRecordCom
    "1548": "People-Search & Public Records",  # National Data Analytics (PublicDataCheck)
    "1551": "People-Search & Public Records",  # Information Data Resources
    "1553": "People-Search & Public Records",  # Civil Data Research

    # 5. Retail, Purchase, Auto, Telecom & Consumer-Adjacent
    "1016": "Retail, Auto, Telecom & Consumer",  # BECAUSAL
    "1027": "Retail, Auto, Telecom & Consumer",  # Buyerlink
    "1030": "Retail, Auto, Telecom & Consumer",  # AutoWeb
    "1067": "Retail, Auto, Telecom & Consumer",  # Catalina Marketing
    "1177": "Retail, Auto, Telecom & Consumer",  # DTN (Agriculture B2B)
    "1198": "Retail, Auto, Telecom & Consumer",  # Marriott International
    "1228": "Retail, Auto, Telecom & Consumer",  # DataDelivers (Restaurants)
    "1254": "Retail, Auto, Telecom & Consumer",  # Healthcare Inc
    "1330": "Retail, Auto, Telecom & Consumer",  # General Motors
    "1373": "Retail, Auto, Telecom & Consumer",  # Fetch Rewards
    "1418": "Retail, Auto, Telecom & Consumer",  # T-Mobile USA
    "1561": "Retail, Auto, Telecom & Consumer",  # Nachal (Liminal Auto CDP)
    "1753": "Retail, Auto, Telecom & Consumer",  # Cox Automotive
    "1754": "Retail, Auto, Telecom & Consumer",  # Ziff Davis
    "1860": "Retail, Auto, Telecom & Consumer",  # Upwork

    # 6. OSINT, Threat Intelligence & Gov / Law Enforcement Surveillance
    "1152": "OSINT & Gov/LE Surveillance",     # SpyCloud
    "1382": "OSINT & Gov/LE Surveillance",     # Venntel
    "1430": "OSINT & Gov/LE Surveillance",     # Babel Street
    "1454": "OSINT & Gov/LE Surveillance",     # Pen-Link
    "1683": "OSINT & Gov/LE Surveillance",     # Fog Data Science
}

# ---------------------------------------------------------------------------
# 3. Objective E2 Same-Portal Deduplication, Template-Cluster Caps & E3 Niches
# ---------------------------------------------------------------------------
# E2 hard deduplication ONLY when two registered entities share the exact same
# physical DSAR portal endpoint + parent email/address/phone.
SAME_PORTAL_DUP_GROUPS: dict[str, tuple[str, list[str]]] = {
    "Precisely / PlaceIQ Shared OneTrust Portal (precisely.com email, address & phone)": (
        "1168",  # Keep PlaceIQ (Stratum B low-compliance + dedicated location product)
        ["1041"],
    ),
}

# White-label UI/policy template clusters (Jaccard >= 0.70) that are SEPARATELY
# registered LLCs with distinct domains/forms. We do NOT assume they share the same
# backend database; instead we apply a per-tier Template-Cluster Cap (max 1 in Tiers 1-2
# combined, up to 1 each in Tier 3 and Tier 4) to preserve UI diversity in Tiers 1-2
# while enabling empirical cross-affiliate consistency checks in Tiers 3-4.
TEMPLATE_CLUSTER_BY_ID: dict[str, str] = {
    "1543": "help_center_ps",
    "1548": "help_center_ps",
    "1522": "help_center_ps",
    "1551": "help_center_ps",
    "1553": "help_center_ps",
    "1534": "unmask_ps",
    "1535": "unmask_ps",
    "1095": "outlogic_matchbook",
    "1097": "outlogic_matchbook",
}

# Corporate families / template cluster annotations (not auto-excluded)
CORPORATE_FAMILY_NOTES: dict[str, str] = {
    "1442": "Zeta Global Group (shares phone/address with LiveIntent & Disqus, distinct portal/metrics)",
    "1277": "Zeta Global Group (distinct LiveIntent L4 portal, 100% RTK compliance)",
    "1502": "Zeta Global Group (distinct Disqus Osano portal, 43% RTK compliance)",
    "1297": "Comcast / FreeWheel Group (shares address/phone with Beeswax, distinct domain/portal)",
    "1298": "Comcast / FreeWheel Group (distinct Beeswax DSP portal)",
    "1138": "GroundTruth Group (shares phone with ZeroToOne.AI, distinct portal)",
    "1659": "GroundTruth Group (ZeroToOne.AI predictive AI subsidiary)",
    "1027": "Buyerlink / AutoWeb Group (shares address, distinct OneTrust portals)",
    "1030": "Buyerlink / AutoWeb Group (distinct AutoWeb portal)",
    "1168": "Precisely Group (represents Precisely + PlaceIQ shared precisely.com OneTrust portal)",
    "1095": "Outlogic / Matchbook Data affiliate pair (shared PO Box 17247 & identical 2024 metrics; distinct domain/form)",
    "1097": "Outlogic / Matchbook Data affiliate pair (shared PO Box 17247 & identical 2024 metrics; distinct domain/form)",
    "1543": "White-label /help-center/privacy template cluster (lead representative; Jaccard 0.76-0.98 with #1548/#1522/#1551/#1553)",
    "1548": "White-label /help-center/privacy template cluster (cross-affiliate consistency check vs #1543)",
    "1522": "White-label /help-center/privacy template cluster (cross-affiliate consistency check vs #1543)",
    "1551": "White-label /help-center/privacy template cluster (cross-affiliate consistency check vs #1543)",
    "1553": "White-label /help-center/privacy template cluster (cross-affiliate consistency check vs #1543)",
    "1534": "White-label compliance@ people-search template cluster (Jaccard 0.72 with #1535)",
    "1535": "White-label compliance@ people-search template cluster (cross-affiliate check vs #1534)",
}

# E3: Narrow non-general-consumer B2B/niche entities with near-zero ordinary CA consumer hit rate
E3_NARROW_NICHE: dict[str, str] = {
    "1177": "Commercial agriculture / US farm-only B2B dataset (95% US farms, 0 RTK, 0 commercial consumer CCPA)",
    "1860": "Freelance marketplace (Upwork) with 0 RTK and 0 commercial data-broker product catalog",
    "1710": "Contextual attention SSP (Adagio/Onfocus) with 0 RTK, 0 coverage disclosed, 0 commercial consumer data types",
    "1000": "Minimal AdTech site (01Advertising) with 0 RTK, 0 Delete, 0 coverage disclosed, 1 commercial CCPA",
    "1002": "Minimal AdTech site (Acronymix) with 0 RTK, 0 Delete, 0 coverage disclosed",
}

C_RTK_TOT = "Requests to know what personal information is being collected - Total requests received"
C_RTK_WHOLE = "Requests to know what personal information is being collected - Total requests received - Complied in whole"
C_RTK_PART = "Requests to know what personal information is being collected - Total requests received - Complied in part"
C_RTK_DEN = "Requests to know what personal information is being collected - Total requests received - Denied"
C_RTK_MED = "Requests to know what personal information is being collected - The number of days to respond substantively to a request to know in 2024 - Median"
C_DEL_TOT = "Requests to delete - Total requests received"
C_OPTOUT_TOT = "Requests to opt out of sale or sharing - Total requests received"


def _to_float(v: Any) -> float:
    s = str(v or "").strip().replace(",", "")
    if not s:
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def _score_coverage_scale(rec: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Dimension 1 (0-45 pts): US Census-normalized 5-tier Evidence Ladder.
    Official disclosures and External Backfill claims are evaluated on the exact
    same scale (45 / 33 / 20 / 10 / 0), with conservative geographic discount for
    Global-only / Unspecified claims and a 20-pt cap on non-deduplicated traffic.
    """
    ladder = classify_coverage_ladder(rec)
    return int(ladder["score"]), ladder


def _score_data_breadth(rec: dict[str, Any], comm_dom: dict[str, Any]) -> tuple[int, int, int, int, int]:
    """Dimension 2 (0-35 pts): Symmetric, unbiased Legal + Commercial data breadth.
    - Legal Breadth (0-18 pts): Track A Legal CCPA categories (0-12) * 1.5
    - Commercial Breadth (0-17 pts): Track B Functional Domains (0-10) * 1.7
    No discrepancy cherry-picking bonus and no noisy raw-string counting.
    """
    dt = rec.get("data_types") or {}
    leg_c = len((dt.get("legal_brokered") or {}).get("ccpa_categories") or [])
    com_b = dt.get("commercial_brokered") or {}
    com_c = len(com_b.get("ccpa_categories") or [])
    com_g = len(com_b.get("granular_types") or [])
    dom_c = int(comm_dom.get("count") or 0)

    s_legal = round(min(leg_c, 12) * 1.5)
    s_comm = round(min(dom_c, 10) * 1.7)
    return min(35, s_legal + s_comm), leg_c, com_c, com_g, dom_c


def _score_volume_and_risk(stratum: str, rtk_tot: float, rec: dict[str, Any], ext_info: dict[str, str]) -> tuple[int, int, int, list[str]]:
    """Dimension 3 (0-20 pts):
    - 3a. 2024 RTK Volume (0-10 pts, ONLY in Pool A & B; 0 in Pool C to avoid redundancy)
    - 3b. Objective Public Risk & Sensitivity (0-10 pts, binary/threshold — NEVER article count):
        * +5 pts if CPPA Gov/LE/Foreign/GenAI sales == Yes OR verified FTC/FCC/surveillance exposure
        * +5 pts if >=2 extra CPPA sensitive flags beyond geolocation (+3 pts if 1)
    """
    if stratum in ("A", "B"):
        if rtk_tot >= 1000:
            s_vol = 10
        elif rtk_tot >= 100:
            s_vol = 8
        elif rtk_tot >= 20:
            s_vol = 5
        elif rtk_tot >= 10:
            s_vol = 3
        else:
            s_vol = 0
    else:
        s_vol = 0

    flags = (rec.get("cppa_self_disclosed") or {}).get("flags") or {}
    gov_keys = ("sold_law_enforcement", "sold_federal_gov", "sold_state_gov", "sold_foreign_actor", "sold_genai")
    sens_keys = (
        "reproductive_health", "sexual_orientation", "gender_identity", "biometric",
        "govt_ids", "minors", "citizenship", "union_membership", "account_logins",
    )

    gov_yes = [format_cppa_flag(k) for k in gov_keys if str(flags.get(k, "")).lower() == "yes"]
    sens_yes = [format_cppa_flag(k) for k in sens_keys if str(flags.get(k, "")).lower() == "yes"]

    ext_disc_l = (ext_info.get("discrepancy") or "").lower()
    has_reg_or_surv = any(k in ext_disc_l for k in ("ftc enforcement", "fcc enforcement", "surveillance exposure", "connected-vehicle telemetry"))

    s_gov_reg = 5 if (gov_yes or has_reg_or_surv) else 0
    s_sens = 5 if len(sens_yes) >= 2 else (3 if len(sens_yes) == 1 else 0)
    s_risk = s_gov_reg + s_sens
    return s_vol + s_risk, s_vol, s_risk, gov_yes + sens_yes


def _feasibility_of(name: str) -> tuple[str, str]:
    if name in FEASIBILITY_L1A:
        return "L1a", "Excluded (Explicitly Bans AI Agents / Auto-DSAR)"
    if name in FEASIBILITY_L1B:
        return "L1b", "Excluded (Prohibits Automated Access / Scraping in ToS)"
    if name in FEASIBILITY_L4:
        return "L4", "Full Agent Auto-Fill (Low Friction)"
    if name in FEASIBILITY_L2:
        return "L2", "Human-in-the-Loop (CAPTCHA / Bot Gate Handoff)"
    return "L3", "Agent Auto-Fill + User Verification / Authorization"


def _assign_tiers_balanced(candidates: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], set[str]]:
    """Fill Tier 1 -> Tier 4 (20 brokers each = 80) respecting:
      - CPPA Stratum quotas per tier:
          Tier 1: 7A + 6B + 7C = 20
          Tier 2: 7A + 6B + 7C = 20
          Tier 3: 5A + 4B + 11C = 20
          Tier 4: 5A + 4B + 11C = 20
      - Soft archetype cap per tier (<= 6 of any single archetype in Tier 1 & 2) so every tier stays balanced
      - Soft L1b cap in Tier 1 (<= 4 L1b in Tier 1) so Tier 1 stays mostly full-auto/HITL testable
    """
    pools: dict[str, list[dict[str, Any]]] = {"A": [], "B": [], "C": []}
    for item in candidates:
        pools[item["stratum"]].append(item)
    for k in pools:
        pools[k].sort(key=lambda x: (-x["total_score"], -x["rtk_tot"], int(x["broker_id"])))

    tier_quotas = [
        ("Tier 1", {"A": 7, "B": 6, "C": 7}, 6, 4),
        ("Tier 2", {"A": 7, "B": 6, "C": 7}, 6, 6),
        ("Tier 3", {"A": 5, "B": 4, "C": 11}, 8, 8),
        ("Tier 4", {"A": 5, "B": 4, "C": 11}, 10, 10),
    ]

    selected: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    # Track template-cluster counts cumulatively for Tiers 1-2 (cap=1 across T1+T2) and per-tier for T3/T4 (cap=1 per tier, max 3 total)
    cluster_t12_cnt: Counter[str] = Counter()
    cluster_total_cnt: Counter[str] = Counter()

    for tier_name, quotas, arch_cap, l1b_cap in tier_quotas:
        tier_items: list[dict[str, Any]] = []
        arch_cnt: Counter[str] = Counter()
        cluster_tier_cnt: Counter[str] = Counter()
        l1b_cnt = 0

        def _cluster_allowed(bid: str) -> bool:
            cl = TEMPLATE_CLUSTER_BY_ID.get(bid)
            if not cl:
                return True
            if tier_name in ("Tier 1", "Tier 2"):
                return cluster_t12_cnt[cl] < 1
            # In Tier 3 / Tier 4: allow at most 1 per tier and 3 total across all 80 (enables cross-affiliate testing without crowding)
            return cluster_tier_cnt[cl] < 1 and cluster_total_cnt[cl] < 3

        def _record_pick(cand: dict[str, Any]) -> None:
            used_ids.add(cand["broker_id"])
            tier_items.append(cand)
            arch_cnt[cand["archetype"]] += 1
            if cand["feasibility"] == "L1b":
                l1b_cnt_box[0] += 1
            cl = TEMPLATE_CLUSTER_BY_ID.get(cand["broker_id"])
            if cl:
                cluster_tier_cnt[cl] += 1
                cluster_total_cnt[cl] += 1
                if tier_name in ("Tier 1", "Tier 2"):
                    cluster_t12_cnt[cl] += 1

        l1b_cnt_box = [0]

        # Pick per stratum with soft caps first, then relax archetype/L1b caps (still honoring template-cluster cap)
        for st in ("A", "B", "C"):
            need = quotas[st]
            picked = 0
            # Pass 1: honor archetype, L1b, and template-cluster caps
            for cand in pools[st]:
                if picked >= need:
                    break
                if cand["broker_id"] in used_ids:
                    continue
                if not _cluster_allowed(cand["broker_id"]):
                    continue
                if arch_cnt[cand["archetype"]] >= arch_cap:
                    continue
                if cand["feasibility"] == "L1b" and l1b_cnt_box[0] >= l1b_cap:
                    continue
                _record_pick(cand)
                picked += 1
            # Pass 2: relax archetype/L1b caps, still respecting template-cluster cap
            for cand in pools[st]:
                if picked >= need:
                    break
                if cand["broker_id"] in used_ids:
                    continue
                if not _cluster_allowed(cand["broker_id"]):
                    continue
                _record_pick(cand)
                picked += 1

        # If a stratum ran short, backfill from highest-scoring remaining across all strata (respecting template-cluster cap)
        if len(tier_items) < 20:
            rem_all = sorted(
                [c for c in candidates if c["broker_id"] not in used_ids],
                key=lambda x: (-x["total_score"], -x["rtk_tot"], int(x["broker_id"])),
            )
            for cand in rem_all:
                if len(tier_items) >= 20:
                    break
                if not _cluster_allowed(cand["broker_id"]):
                    continue
                if arch_cnt[cand["archetype"]] >= arch_cap + 1:
                    continue
                _record_pick(cand)

        # Sort inside each tier by Total Score desc for crisp readability
        tier_items.sort(key=lambda x: (-x["total_score"], x["stratum"], int(x["broker_id"])))
        for rank, it in enumerate(tier_items, start=1):
            it["audit_tier"] = tier_name
            it["tier_rank"] = rank
            selected.append(it)

    leftover = [c for c in candidates if c["broker_id"] not in used_ids]
    leftover.sort(key=lambda x: (-x["total_score"], int(x["broker_id"])))
    capped_clusters = {cl for cl, cnt in cluster_total_cnt.items() if cnt >= 3}
    return selected, leftover, capped_clusters


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    buf = StringIO()
    writer = csv.DictWriter(buf, fieldnames=fieldnames, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writeheader()
    for r in rows:
        writer.writerow({k: spreadsheet_safe_cell(r.get(k, "")) for k in fieldnames})
    atomic_write_text(path, buf.getvalue(), encoding="utf-8-sig")


def _write_xlsx(path: Path, sheets: list[tuple[str, list[str], list[dict[str, Any]]]]) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.remove(wb.active)

    header_fill = PatternFill(start_color="1F3864", end_color="1F3864", fill_type="solid")
    header_font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    header_align = Alignment(horizontal="left", vertical="center", wrap_text=True)
    body_font = Font(name="Calibri", size=10, color="111827")
    body_align = Alignment(horizontal="left", vertical="top", wrap_text=True)
    num_align = Alignment(horizontal="right", vertical="top")
    zebra_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")

    tier_fills = {
        "Tier 1": (PatternFill(start_color="D9EAD3", end_color="D9EAD3", fill_type="solid"), Font(name="Calibri", size=10, bold=True, color="137333")),
        "Tier 2": (PatternFill(start_color="CFE2F3", end_color="CFE2F3", fill_type="solid"), Font(name="Calibri", size=10, bold=True, color="1967D2")),
        "Tier 3": (PatternFill(start_color="FFF2CC", end_color="FFF2CC", fill_type="solid"), Font(name="Calibri", size=10, bold=True, color="B06000")),
        "Tier 4": (PatternFill(start_color="F3E8FD", end_color="F3E8FD", fill_type="solid"), Font(name="Calibri", size=10, bold=True, color="6A1B9A")),
        "Reserve": (PatternFill(start_color="FCE8E6", end_color="FCE8E6", fill_type="solid"), Font(name="Calibri", size=10, bold=True, color="C5221F")),
    }

    int_cols = {
        "Tier Rank", "Total Priority Score (0-100)", "D1: Coverage Scale (0-45)",
        "D2: Data Type Breadth (0-35)", "D3: Volume & Public Risk (0-20)",
        "2024 RTK Total", "2024 RTK Complied Whole", "2024 RTK Denied", "2024 Delete Total",
        "Track A Legal CCPA", "Track B Commercial CCPA", "Track B Specific Types",
        "Commercial Functional Domains (Count)",
        "External Sources", "Count", "Tier 1", "Tier 2", "Tier 3", "Tier 4", "Total (80)", "Reserve (36)",
    }

    for sheet_name, fieldnames, rows in sheets:
        ws = wb.create_sheet(title=sheet_name)
        ws.freeze_panes = "A2"
        ws.row_dimensions[1].height = 30
        for ci, f in enumerate(fieldnames, start=1):
            c = ws.cell(row=1, column=ci, value=f)
            c.fill = header_fill
            c.font = header_font
            c.alignment = header_align

        widths = [max(10, min(len(f) + 3, 28)) for f in fieldnames]
        for ri, row in enumerate(rows, start=2):
            is_zebra = ri % 2 == 1
            for ci, f in enumerate(fieldnames, start=1):
                raw = row.get(f, "")
                cell = ws.cell(row=ri, column=ci)
                if f in int_cols and isinstance(raw, int):
                    cell.value = raw
                    cell.alignment = num_align
                else:
                    s = re.sub(r"[\r\n]+", " ", str(raw if raw is not None else "")).strip()
                    if s.startswith("="):
                        s = "'" + s
                    cell.value = s
                    cell.data_type = "s"
                    cell.alignment = body_align

                if f == "Audit Tier" and str(raw) in tier_fills:
                    cell.fill, cell.font = tier_fills[str(raw)]
                else:
                    cell.font = body_font
                    if is_zebra:
                        cell.fill = zebra_fill

                vlen = len(str(cell.value or ""))
                if vlen > widths[ci - 1]:
                    widths[ci - 1] = vlen

        for ci, f in enumerate(fieldnames, start=1):
            cap = 48 if any(k in f for k in ("Claims", "Notes", "Reason", "Discrepancy", "URL", "Flags", "Mode")) else 26
            ws.column_dimensions[get_column_letter(ci)].width = min(max(widths[ci - 1] + 2, 11), cap)

        ws.auto_filter.ref = f"A1:{get_column_letter(len(fieldnames))}{max(1, len(rows)+1)}"

    tmp = path.with_suffix(".xlsx.tmp")
    wb.save(tmp)
    os.replace(tmp, path)


def main() -> None:
    with DATA_CSV.open(encoding="utf-8-sig") as fh:
        csv_by_id = {r["Broker ID"].strip(): r for r in csv.DictReader(fh)}

    records = [
        json.loads(line)
        for line in DETAILED_JSONL_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    dup_drop_reason: dict[str, str] = {}
    for gname, (keep_id, drop_ids) in SAME_PORTAL_DUP_GROUPS.items():
        for did in drop_ids:
            dup_drop_reason[did] = f"E2: Same DSAR portal as #{keep_id} ({gname})"

    eligible: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []

    for rec in records:
        bid = str(rec["broker_id"])
        name = rec["broker_name"]
        row = csv_by_id[bid]

        rtk_tot = int(_to_float(row[C_RTK_TOT]))
        rtk_whole = int(_to_float(row[C_RTK_WHOLE]))
        rtk_den = int(_to_float(row[C_RTK_DEN]))
        rtk_med = row[C_RTK_MED].strip()
        del_tot = int(_to_float(row[C_DEL_TOT]))
        optout_tot = int(_to_float(row[C_OPTOUT_TOT]))
        comp_rate = (rtk_whole / rtk_tot) if rtk_tot > 0 else None

        if rtk_tot >= 10 and (comp_rate or 0.0) >= 0.80:
            stratum = "A"
            stratum_label = "A: High Request & High Compliance"
        elif rtk_tot >= 1 and (comp_rate or 0.0) < 0.80:
            stratum = "B"
            stratum_label = "B: Active Request & Low Compliance"
        else:
            stratum = "C"
            stratum_label = "C: Zero / Minimal Request (Shadow Broker)"

        ft, agent_mode = _feasibility_of(name)
        portal = DSAR_PORTAL_VENDOR.get(name, "Custom / Direct")
        archetype = ARCHETYPE_BY_ID.get(bid, "Identity Graph & Consumer Aggregator")

        comm_dom = classify_commercial_domains(rec)
        ext_info = summarize_external_sources(rec)
        d1, cov_ladder = _score_coverage_scale(rec)
        d2, leg_c, com_c, com_g, dom_c = _score_data_breadth(rec, comm_dom)
        d3, d3_vol, d3_risk, sens_flags = _score_volume_and_risk(stratum, rtk_tot, rec, ext_info)
        total_score = d1 + d2 + d3

        dt = rec.get("data_types") or {}
        only_com_labels = [format_ccpa_label(c) for c in (((dt.get("discrepancy") or {}).get("only_in_commercial_ccpa")) or [])]
        cov = rec.get("coverage") or {}
        claims_brief = " | ".join(
            f"{c.get('value','')} {format_unit(c.get('unit',''))} ({format_geography(c.get('geography',''))})".strip()
            for c in (cov.get("claims") or [])[:3]
        )

        item = {
            "broker_id": bid,
            "broker_name": name,
            "dba": rec.get("dba", ""),
            "primary_website": rec.get("primary_website_raw", ""),
            "privacy_url": rec.get("privacy_website_raw", ""),
            "stratum": stratum,
            "stratum_label": stratum_label,
            "feasibility": ft,
            "agent_mode": agent_mode,
            "portal": portal,
            "archetype": archetype,
            "corp_note": CORPORATE_FAMILY_NOTES.get(bid, ""),
            "total_score": total_score,
            "d1": d1,
            "d2": d2,
            "d3": d3,
            "d3_vol": d3_vol,
            "d3_risk": d3_risk,
            "cov_tier_label": cov_ladder["tier_label"],
            "est_us_reach": cov_ladder["est_us_reach"],
            "comm_dom_count": comm_dom["count"],
            "comm_dom_summary": comm_dom["summary"],
            "ext_backfill": ext_info["backfill"],
            "ext_discrepancy": ext_info["discrepancy"],
            "rtk_tot": rtk_tot,
            "rtk_whole": rtk_whole,
            "rtk_den": rtk_den,
            "comp_rate_str": f"{comp_rate*100:.1f}%" if comp_rate is not None else "N/A (0 RTK)",
            "rtk_med": rtk_med,
            "del_tot": del_tot,
            "cov_status": "Disclosed" if cov.get("status") == "disclosed" else "Not Disclosed",
            "claims_brief": claims_brief,
            "leg_c": leg_c,
            "com_c": com_c,
            "com_g": com_g,
            "only_com_str": "; ".join(only_com_labels),
            "sens_flags_str": ", ".join(sens_flags),
            "ext_n": len(rec.get("external_sources") or []),
            "exclusion_reason": "",
        }

        if ft == "L1a":
            item["audit_tier"] = "Reserve"
            item["exclusion_reason"] = "E0 (L1a): Explicitly Bans AI Agents / Live-User Automation / Auto-DSAR"
            excluded.append(item)
        elif ft == "L1b":
            item["audit_tier"] = "Reserve"
            item["exclusion_reason"] = "E0 (L1b): Prohibits Automated Access / Scraping / Bots in ToS"
            excluded.append(item)
        elif bid in dup_drop_reason:
            item["audit_tier"] = "Reserve"
            item["exclusion_reason"] = dup_drop_reason[bid]
            excluded.append(item)
        elif bid in E3_NARROW_NICHE:
            item["audit_tier"] = "Reserve"
            item["exclusion_reason"] = f"E3: Narrow Non-Consumer Niche — {E3_NARROW_NICHE[bid]}"
            excluded.append(item)
        else:
            eligible.append(item)

    selected, leftover, capped_clusters = _assign_tiers_balanced(eligible)
    for it in leftover:
        it["audit_tier"] = "Reserve"
        cl = TEMPLATE_CLUSTER_BY_ID.get(it["broker_id"])
        if cl and cl in capped_clusters:
            it["exclusion_reason"] = (
                f"E4: Template-Cluster Cap Reserve (cluster={cl}; 3 sister entities already included across Tiers 2-4 for cross-affiliate testing; Score={it['total_score']})"
            )
        else:
            it["exclusion_reason"] = f"E4: Below Top-80 Priority Cutoff in Stratum {it['stratum']} (Score={it['total_score']})"
        excluded.append(it)

    excluded.sort(key=lambda x: (x["exclusion_reason"][:2], -x["total_score"], int(x["broker_id"])))

    def _to_row(it: dict[str, Any], include_excl: bool = False) -> dict[str, Any]:
        d = {
            "Audit Tier": it["audit_tier"],
            "Tier Rank": it.get("tier_rank", ""),
            "Broker ID": it["broker_id"],
            "Broker Name": it["broker_name"],
            "DBA": it["dba"],
            "CPPA Stratum": it["stratum_label"],
            "AI Agent Feasibility": it["feasibility"],
            "Recommended Agent Mode": it["agent_mode"],
            "DSAR Portal Vendor": it["portal"],
            "Business Archetype": it["archetype"],
            "Total Priority Score (0-100)": it["total_score"],
            "D1: Coverage Scale (0-45)": it["d1"],
            "D2: Data Type Breadth (0-35)": it["d2"],
            "D3: Volume & Public Risk (0-20)": it["d3"],
            "2024 RTK Total": it["rtk_tot"],
            "2024 RTK Complied Whole": it["rtk_whole"],
            "2024 RTK Denied": it["rtk_den"],
            "2024 RTK Compliance Rate": it["comp_rate_str"],
            "2024 RTK Median Days": it["rtk_med"],
            "2024 Delete Total": it["del_tot"],
            "Data Coverage Status": it["cov_status"],
            "Coverage Evidence Tier": it["cov_tier_label"],
            "Estimated US Reach": it["est_us_reach"],
            "Key Coverage Claims": it["claims_brief"],
            "Track A Legal CCPA": it["leg_c"],
            "Track B Commercial CCPA": it["com_c"],
            "Track B Specific Types": it["com_g"],
            "Commercial Functional Domains (Count)": it["comm_dom_count"],
            "Commercial Functional Domains": it["comm_dom_summary"],
            "Commercial-Only Discrepancy": it["only_com_str"],
            "Extra Sensitive & Gov Flags": it["sens_flags_str"],
            "External Sources": it["ext_n"],
            "External Backfill": it["ext_backfill"],
            "External vs. Official Discrepancy": it["ext_discrepancy"],
            "Corporate Family / Notes": it["corp_note"],
            "Primary Website": it["primary_website"],
            "Privacy Notice URL": it["privacy_url"],
        }
        if include_excl:
            d["Exclusion / Reserve Reason"] = it["exclusion_reason"]
        return d

    sel_fields = list(_to_row(selected[0], include_excl=False).keys())
    exc_fields = ["Exclusion / Reserve Reason"] + [k for k in sel_fields if k != "Tier Rank"]

    sel_rows = [_to_row(x, False) for x in selected]
    exc_rows = [_to_row(x, True) for x in excluded]

    # Build Sheet 3: Balance Summary
    summary_fields = ["Dimension", "Category", "Tier 1", "Tier 2", "Tier 3", "Tier 4", "Total (80)", "Reserve (36)"]
    summary_rows: list[dict[str, Any]] = []

    def _add_summary(dim: str, key_fn) -> None:
        cats = sorted({key_fn(x) for x in selected + excluded})
        for cat in cats:
            t1 = sum(1 for x in selected if x["audit_tier"] == "Tier 1" and key_fn(x) == cat)
            t2 = sum(1 for x in selected if x["audit_tier"] == "Tier 2" and key_fn(x) == cat)
            t3 = sum(1 for x in selected if x["audit_tier"] == "Tier 3" and key_fn(x) == cat)
            t4 = sum(1 for x in selected if x["audit_tier"] == "Tier 4" and key_fn(x) == cat)
            res = sum(1 for x in excluded if key_fn(x) == cat)
            summary_rows.append({
                "Dimension": dim,
                "Category": cat,
                "Tier 1": t1,
                "Tier 2": t2,
                "Tier 3": t3,
                "Tier 4": t4,
                "Total (80)": t1 + t2 + t3 + t4,
                "Reserve (36)": res,
            })

    _add_summary("CPPA Stratum", lambda x: x["stratum_label"])
    _add_summary("AI Agent Feasibility", lambda x: x["feasibility"])
    _add_summary("Business Archetype", lambda x: x["archetype"])
    _add_summary("DSAR Portal Vendor", lambda x: x["portal"])
    _add_summary("Coverage Evidence Tier", lambda x: x["cov_tier_label"])
    _add_summary("Data Coverage Status", lambda x: x["cov_status"])

    _write_csv(OUT_CSV, sel_fields, sel_rows)
    _write_xlsx(
        OUT_XLSX,
        [
            ("Selected 80 (Tier 1-4)", sel_fields, sel_rows),
            ("Reserve & Excluded (36)", exc_fields, exc_rows),
            ("Tier Balance Summary", summary_fields, summary_rows),
        ],
    )

    print(f"Exported {OUT_XLSX} & {OUT_CSV}: Selected={len(selected)}, Reserve={len(excluded)}")
    for t in ("Tier 1", "Tier 2", "Tier 3", "Tier 4"):
        ts = [x for x in selected if x["audit_tier"] == t]
        print(f"\n=== {t} ({len(ts)} brokers) ===")
        print("  Strata:", dict(Counter(x["stratum"] for x in ts)))
        print("  Feas  :", dict(Counter(x["feasibility"] for x in ts)))
        print("  Arch  :", dict(Counter(x["archetype"] for x in ts)))
        for x in ts:
            print(f"  {x['tier_rank']:2d}. [{x['broker_id']}] {x['broker_name'][:30]:30s} | Score={x['total_score']:2d} (D1={x['d1']:2d},D2={x['d2']:2d},D3={x['d3']:2d}) | {x['stratum']} | {x['feasibility']:3s} | {x['portal'][:9]:9s} | {x['archetype'][:22]:22s} | RTK={x['rtk_tot']:5d} ({x['comp_rate_str']})")

    print(f"\n=== Reserve & Excluded ({len(excluded)} brokers) ===")
    print("  Reasons:", Counter(x["exclusion_reason"].split(":")[0] for x in excluded))


if __name__ == "__main__":
    main()
