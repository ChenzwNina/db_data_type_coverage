"""Gemini-Powered Resumable Batch Audit Engine for the 4-Step Chrome Extension Wizard.

Runs any user-selected combination of the three audit modules using a single Gemini API key:
  1. Data Coverage:
       - Gemini Google Search Grounding site-wide search (`site:<domain> ...`)
       - SingleFile scroll-to-bottom archiving + soft-404 / bot-wall detection
       - Strict Rule 2.1 (exclusions), Rule 2.2 (vague scale inclusion), Rule 3 (verbatim on-page verification)
  2. Data Types (Dual-Track: Track A Legal vs. Track B Commercial):
       - Track A Legal -> `evidence/<slug>/track_a_legal/` (Services/Platform/Product/AdTech + CA Privacy + PDFs)
       - Track B Commercial -> `evidence/<slug>/track_b_commercial/` (Top Nav + Cards + Sitemap + Gemini Search + Gemini Router)
       - Separated un-truncated Gemini extraction + 100% verbatim on-disk verification + discrepancy calculation
  3. External Sources:
       - Gemini Google Search Grounding targeting regulators (FTC/CPPA/AG), investigative media, & data marketplaces
       - Live fetch (with Chrome fallback for JS/FTC pages; never bypasses CAPTCHAs or paywalls) + verbatim exact quote

Anti-bot / CAPTCHA / 403 / timeout URLs are NEVER bypassed; they are queued cleanly into
Step 4 (Manual Review) with exact broker ID, URL, role, and target track folder (`subdir`)
so the researcher can open and freeze them directly in Chrome and run post-manual Gemini re-analysis.
"""

from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from .apply_dual_track_extraction import _build_verified_bucket, _union_buckets
from .archiver import BROWSER_UA, archive_url, extract_pdf_pages
from .build_dual_track_corpora import _build_track_corpus
from .clean_enrich_external import GENERIC_NON_BROKER_SUBSTRINGS, _extract_best_quote
from .dual_track import (
    LLM_ROUTER_SYSTEM_PROMPT,
    base_registrable_domain,
    discover_track_a_links_from_html,
    fetch_sitemap_urls,
    harvest_nav_and_cards_from_html,
    merge_track_b_candidates,
    normalize_url,
)
from .export_spreadsheet import export_spreadsheet_csvs
from .extractor import html_to_sections
from .llm_extract import _verify_and_enrich_ref, build_sectioned_corpus
from .run_dual_track_archive import _inspect_content_quality, _inspect_disk_file, _slug_label, _url_key
from .schema import CCPA_CATEGORIES
from .storage import OUTPUT_DIR, REPO_ROOT, AuditStore, atomic_write_text, utc_now_iso

BATCH_STATE_PATH = OUTPUT_DIR / "batch_state.json"
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"

MANUAL_REVIEW_REASON_HINTS = (
    "401",
    "403",
    "429",
    "451",
    "cloudflare",
    "turnstile",
    "captcha",
    "antibot",
    "bot",
    "access_denied",
    "access denied",
    "just a moment",
    "just_a_moment",
    "attention required",
    "verify you are human",
    "verify_you_are_human",
    "perimeterx",
    "datadome",
    "incapsula",
    "blocked",
    "timeout",
    "timed out",
    "timed_out",
    "too_short_text",
)

HARD_FAIL_REASON_HINTS = (
    "404",
    "not_found",
    "not found",
    "dns",
    "name_not_resolved",
    "err_name_not_resolved",
    "connection_refused",
    "invalid_url",
    "nxdomain",
    "nodename nor servname",
)

COVERAGE_EXTRACTION_PROMPT = """You are a strict California Data Broker auditor extracting DATA COVERAGE claims from local frozen webpages.
Each document is divided into numbered sections (`sec_XX` for HTML, `page_XX` for PDF).

RULES:
1. Extract consumer / household / device / MAID / location signal / POI / profile / voter / B2B contact / identity graph / attribute data coverage claims from OFFICIAL pages.
2. HARD EXCLUSIONS (NEVER record any of these):
   - Revenue, ARR, sales, ad spend, valuation, or market size
   - Funding or investment raised
   - Employee headcount or office counts
   - Years in business, founding year, or data retention duration alone
   - Number of enterprise clients, customers, brands, partners, advertisers, agencies, or retail locations/stores
   - Real estate listings, hotel rooms, restaurants, or product SKUs
   - Legal fines, penalties, or settlement amounts
3. HARD INCLUSION OF VAGUE CLAIMS:
   - DO record vague consumer/device/data scale statements (e.g., "millions of consumers", "hundreds of millions of profiles", "billions of daily location signals", "tens of millions of U.S. households").
4. STRICT VERBATIM ON-PAGE RULE:
   - Every claim MUST include `evidence_file`, `section_id`, `section_heading`, and `verbatim_quote` copied LITERALLY from the document text below. If a scale claim does not appear verbatim on the provided pages, omit it completely.
5. If official pages disclose NO valid coverage claims (numeric or vague), set `status` to `"not_disclosed"` (or `"gated"` if behind login/sales).

Return ONLY valid JSON:
{
  "status": "disclosed | not_disclosed | gated | unknown",
  "summary": "concise 1-2 sentence official coverage summary",
  "claims": [
    {
      "metric_type": "consumers_profiles | households | devices_maids | location_signals_pois | attributes_segments | identifiers_reach | businesses_b2b | records_other",
      "value": "e.g. 260 million or millions",
      "unit": "e.g. US consumers",
      "geography": "US | Global | California | Unspecified",
      "entity_scope": "official_claim",
      "evidence_file": "exact rel_path from FILE header",
      "section_id": "exact sec_XX or page_XX",
      "section_heading": "exact section heading",
      "verbatim_quote": "exact substring from that section (<=300 chars)"
    }
  ]
}
"""

DUAL_TRACK_EXTRACTION_PROMPT = (
    """You are a rigorous California Data Broker Dual-Track privacy & product data auditor.
You are given TWO strictly separated local frozen evidence corpora for one data broker:
  - TRACK A LEGAL (`track_a_legal/`): Privacy policies, California/CCPA notices, Services/Platform/AdTech privacy notices, legal PDFs.
  - TRACK B COMMERCIAL (`track_b_commercial/`): Product pages, data catalogs, audience/attribute/solution marketing pages.

STRICT ISOLATION RULES:
1. `legal_brokered`: Consumer personal information the broker legally discloses collecting, compiling, licensing, or selling as a data broker / in its data products. EVERY item MUST cite a file path containing `/track_a_legal/`.
2. `website_visitor`: Information legally disclosed ONLY for visitors to the corporate website / job applicants / B2B contact forms. EVERY item MUST cite a file path containing `/track_a_legal/`.
3. `commercial_brokered`: Consumer data types, attributes, dimensions, or categories marketed on commercial product pages. EVERY item MUST cite a file path containing `/track_b_commercial/`.
4. NEVER include a category or data type that the text explicitly says the company does NOT collect.
5. For `kind: "ccpa"`, `name` MUST be one of these exact 12 canonical codes:
   """
    + ", ".join(c["code"] for c in CCPA_CATEGORIES)
    + """
6. For `kind: "gran"`, `name` MUST be a clean lowercase snake_case data type (e.g., `full_name`, `postal_address`, `email_address`, `hashed_email`, `phone_number`, `ip_address`, `mobile_advertising_id`, `ctv_device_id`, `precise_geolocation_gps`, `poi_visits`, `purchase_history`, `income`, `date_of_birth`, `vehicle_vin`, `property_records`, `voter_records`, `health_medical_info`, `browsing_history`, `app_usage`, `inferences_segments`, `employment_history`, `ssn`, `biometric_data`).
7. EVERY SINGLE item MUST include `file` (exact rel_path), `sec` (exact `sec_XX` or `page_XX`), and `quote` (exact verbatim substring >= 12 chars copied literally from that section).

Return ONLY valid JSON:
{
  "legal_brokered": [
    {"kind": "ccpa", "name": "A_identifiers", "file": "evidence/.../track_a_legal/...", "sec": "sec_04", "quote": "exact verbatim text"},
    {"kind": "gran", "name": "precise_geolocation_gps", "file": "evidence/.../track_a_legal/...", "sec": "sec_04", "quote": "exact verbatim text"}
  ],
  "website_visitor": [],
  "commercial_brokered": [
    {"kind": "ccpa", "name": "G_geolocation", "file": "evidence/.../track_b_commercial/...", "sec": "sec_02", "quote": "exact verbatim text"},
    {"kind": "gran", "name": "poi_visits", "file": "evidence/.../track_b_commercial/...", "sec": "sec_02", "quote": "exact verbatim text"}
  ],
  "dual_track_note": "1 concise sentence summarizing legal vs commercial alignment or gaps"
}
"""
)


class GeminiAuthError(RuntimeError):
    """Raised when the Gemini API key or model is invalid / unauthorized."""


def _redact_key(msg: str, api_key: str) -> str:
    if not api_key:
        return msg
    return msg.replace(api_key, "[REDACTED_KEY]")


def _extract_json_from_text(raw: str) -> dict[str, Any]:
    """Robustly parse JSON from a Gemini response (handles markdown code fences or prose wrapping)."""
    txt = (raw or "").strip()
    if not txt:
        return {}
    # Strip markdown ```json ... ``` fences
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", txt, re.DOTALL)
    if m:
        txt = m.group(1).strip()
    try:
        parsed = json.loads(txt)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        pass
    # Fallback: locate outermost {...}
    start = txt.find("{")
    end = txt.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(txt[start : end + 1])
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            pass
    return {}


def _extract_grounding_urls(resp_json: dict[str, Any]) -> list[dict[str, str]]:
    """Extract real web URLs + titles from Gemini Google Search Grounding metadata."""
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for cand in resp_json.get("candidates") or []:
        gm = cand.get("groundingMetadata") or {}
        for ch in gm.get("groundingChunks") or []:
            web = ch.get("web") or {}
            uri = (web.get("uri") or "").strip()
            title = (web.get("title") or "").strip()
            if uri and uri not in seen:
                seen.add(uri)
                out.append({"url": uri, "title": title})
    return out


def gemini_generate_json(
    api_key: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    *,
    use_google_search: bool = False,
    timeout: int = 120,
    max_retries: int = 3,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Call Gemini REST API via x-goog-api-key header with retry/backoff and optional Google Search Grounding."""
    if not api_key or not api_key.strip():
        raise GeminiAuthError("Gemini API key is required")

    mdl = (model or DEFAULT_GEMINI_MODEL).strip()
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent"
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key.strip(),
    }
    payload: dict[str, Any] = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {"temperature": 0.0},
    }
    if use_google_search:
        payload["tools"] = [{"google_search": {}}]
    else:
        payload["generationConfig"]["responseMimeType"] = "application/json"

    last_err = ""
    for attempt in range(max_retries):
        try:
            resp = requests.post(endpoint, headers=headers, json=payload, timeout=timeout)
        except requests.RequestException as exc:
            last_err = _redact_key(str(exc), api_key)
            if attempt < max_retries - 1:
                time.sleep(2 * (attempt + 1))
                continue
            raise RuntimeError(f"Gemini network error: {last_err}") from exc

        if resp.status_code in (400, 401, 403):
            err_msg = ""
            try:
                err_msg = resp.json().get("error", {}).get("message", resp.text[:240])
            except Exception:
                err_msg = resp.text[:240]
            err_msg = _redact_key(err_msg, api_key)
            if resp.status_code in (401, 403) or "api key" in err_msg.lower() or "permission" in err_msg.lower():
                raise GeminiAuthError(f"Gemini API auth error ({resp.status_code}): {err_msg}")
            # If search grounding fails on a specific model/payload, fall back cleanly once without raising auth error
            if use_google_search and attempt == 0:
                payload.pop("tools", None)
                use_google_search = False
                continue
            raise RuntimeError(f"Gemini API error ({resp.status_code}): {err_msg}")

        if resp.status_code in (429, 500, 502, 503):
            wait_s = min(30, 3 * (2**attempt))
            last_err = f"HTTP {resp.status_code}"
            if attempt < max_retries - 1:
                time.sleep(wait_s)
                continue
            raise RuntimeError(f"Gemini rate/server error after retries: {last_err}")

        if not resp.ok:
            raise RuntimeError(f"Gemini HTTP {resp.status_code}: {_redact_key(resp.text[:240], api_key)}")

        data = resp.json()
        grounding_urls = _extract_grounding_urls(data)
        cands = data.get("candidates") or []
        if not cands:
            return {}, grounding_urls
        parts = (cands[0].get("content") or {}).get("parts") or []
        text = "\n".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text"))
        return _extract_json_from_text(text), grounding_urls

    raise RuntimeError(f"Gemini request failed: {last_err}")


def test_gemini_key(api_key: str, model: str = DEFAULT_GEMINI_MODEL) -> dict[str, Any]:
    """Verify that the supplied Gemini API key and model are valid and reachable."""
    if not api_key or not api_key.strip():
        return {"ok": False, "error": "Please enter a Gemini API key."}
    mdl = (model or DEFAULT_GEMINI_MODEL).strip()
    try:
        parsed, _ = gemini_generate_json(
            api_key=api_key,
            model=mdl,
            system_prompt='Reply ONLY with JSON: {"ok": true}',
            user_prompt="Ping",
            use_google_search=False,
            timeout=25,
            max_retries=1,
        )
        return {
            "ok": True,
            "model": mdl,
            "message": f"Connected to {mdl}" + (" (JSON OK)" if parsed.get("ok") else ""),
        }
    except Exception as exc:
        return {"ok": False, "model": mdl, "error": _redact_key(str(exc), api_key)}


def _classify_capture_failure(reason: str) -> str:
    """Return 'manual_review' if a human opening the page in Chrome may fix it, else 'hard_fail'."""
    r = (reason or "").lower()
    if any(h in r for h in HARD_FAIL_REASON_HINTS):
        return "hard_fail"
    if any(h in r for h in MANUAL_REVIEW_REASON_HINTS):
        return "manual_review"
    # Default unknown capture errors (e.g., SingleFile exit error / JS render stall) to manual_review
    return "manual_review"


def _resolve_redirect_url(url: str, timeout: int = 12) -> str:
    """Resolve Gemini grounding redirect URLs cleanly into canonical target URLs."""
    u = (url or "").strip()
    if not u:
        return ""
    if "vertexaisearch.cloud.google.com/grounding-api-redirect" not in u:
        return u
    try:
        r = requests.get(u, headers={"User-Agent": BROWSER_UA}, timeout=timeout, allow_redirects=True, stream=True)
        final_u = r.url or u
        r.close()
        return final_u
    except Exception:
        return u


def _get_broker_domains(rec: dict[str, Any]) -> list[str]:
    """Return deduplicated registrable domains for a broker from its seed URLs."""
    domains: list[str] = []
    seen: set[str] = set()
    for s in rec.get("seed_urls") or []:
        u = s.get("url") or ""
        host = urlparse(u).netloc.lower()
        if not host:
            continue
        reg = base_registrable_domain(host)
        if reg and reg not in seen:
            seen.add(reg)
            domains.append(reg)
    return domains


def _find_reusable_evidence(rec: dict[str, Any], url: str) -> tuple[dict[str, Any] | None, bytes]:
    """Return existing valid archived evidence matching `url` if already stored on disk."""
    uk = _url_key(url)
    if not uk:
        return None, b""
    for ev in rec.get("evidence_files") or []:
        k1 = _url_key(ev.get("source_url") or "")
        k2 = _url_key(ev.get("final_url") or "")
        if uk in (k1, k2):
            ok_disk, _, raw = _inspect_disk_file(ev.get("rel_path", ""))
            if ok_disk and raw:
                return ev, raw
    return None, b""


def _archive_or_reuse_url(
    store: AuditStore,
    broker_id: str,
    url: str,
    *,
    role: str,
    subdir: str = "",
) -> dict[str, Any]:
    """Archive one URL into `store` (reusing valid existing proof when possible).

    Returns `{ok, action, evidence, url, role, subdir, reason, failure_kind}`.
    """
    nu = normalize_url(url)
    if not nu:
        return {"ok": False, "action": "invalid", "url": url, "role": role, "subdir": subdir, "reason": "invalid_url", "failure_kind": "hard_fail"}

    rec = store.get_broker(broker_id)
    if not rec:
        return {"ok": False, "action": "missing_broker", "url": nu, "role": role, "subdir": subdir, "reason": "missing_broker", "failure_kind": "hard_fail"}

    uk = _url_key(nu)
    # 1. Already present in the exact target subdir?
    for ev in rec.get("evidence_files") or []:
        ev_track = ev.get("track") or ""
        if ev_track == subdir and uk in (_url_key(ev.get("source_url") or ""), _url_key(ev.get("final_url") or "")):
            ok_disk, _, _ = _inspect_disk_file(ev.get("rel_path", ""))
            if ok_disk:
                return {"ok": True, "action": "already_archived", "evidence": ev, "url": nu, "role": role, "subdir": subdir, "reason": "", "failure_kind": ""}

    # 2. Valid copy exists in another track / root folder? Reuse without re-downloading!
    reused_ev, reused_bytes = _find_reusable_evidence(rec, nu)
    if reused_ev and reused_bytes:
        ext = Path(reused_ev["rel_path"]).suffix.lstrip(".").lower() or "html"
        saved = store.save_evidence(
            broker_id=broker_id,
            content_bytes=reused_bytes,
            ext=ext,
            role=role,
            source_url=nu,
            final_url=reused_ev.get("final_url") or nu,
            http_status=int(reused_ev.get("http_status") or 200),
            title=reused_ev.get("title") or "",
            capture_method=f"{reused_ev.get('capture_method', 'auto')}_reused",
            label=_slug_label(nu),
            subdir=subdir,
        )
        return {"ok": True, "action": "reused", "evidence": saved, "url": nu, "role": role, "subdir": subdir, "reason": "", "failure_kind": ""}

    # 3. Fresh capture via SingleFile CLI / raw PDF downloader
    cap = archive_url(nu)
    if not cap.ok or not cap.content_bytes:
        reason = cap.blocked_reason or cap.error or "capture_failed"
        fkind = _classify_capture_failure(reason)
        if fkind == "manual_review":
            store.add_manual_needed(broker_id, nu, reason, role=role, subdir=subdir)
        return {"ok": False, "action": "failed", "url": nu, "role": role, "subdir": subdir, "reason": reason, "failure_kind": fkind}

    is_valid, quality_reason = _inspect_content_quality(cap.content_bytes, cap.ext, cap.title)
    if not is_valid:
        fkind = _classify_capture_failure(quality_reason)
        if fkind == "manual_review":
            store.add_manual_needed(broker_id, nu, quality_reason, role=role, subdir=subdir)
        return {"ok": False, "action": "pruned", "url": nu, "role": role, "subdir": subdir, "reason": quality_reason, "failure_kind": fkind}

    saved = store.save_evidence(
        broker_id=broker_id,
        content_bytes=cap.content_bytes,
        ext=cap.ext,
        role=role,
        source_url=nu,
        final_url=cap.final_url or nu,
        http_status=cap.http_status,
        title=cap.title,
        capture_method=cap.capture_method,
        label=_slug_label(nu),
        subdir=subdir,
    )
    store.resolve_manual_needed(broker_id, nu, resolved_by_manual=False, role=role)
    return {"ok": True, "action": "archived", "evidence": saved, "url": nu, "role": role, "subdir": subdir, "reason": "", "failure_kind": ""}


def _is_broker_completed_for_functions(rec: dict[str, Any], funcs: dict[str, bool]) -> bool:
    """Return True if all selected functions are already completed for this broker."""
    llm_ok = bool((rec.get("llm_extraction") or {}).get("completed"))
    if funcs.get("coverage"):
        cov_st = (rec.get("coverage") or {}).get("status", "unknown")
        if cov_st not in ("disclosed", "not_disclosed", "gated") or not llm_ok:
            return False
    if funcs.get("data_types"):
        dt = rec.get("data_types") or {}
        has_dual = bool(dt.get("legal_brokered") or dt.get("commercial_brokered"))
        if not has_dual or not llm_ok:
            return False
    if funcs.get("external"):
        has_ext = bool(rec.get("external_sources")) or bool(rec.get("external_checked_at_utc")) or llm_ok
        if not has_ext:
            return False
    return True


def _run_coverage_module(
    store: AuditStore,
    broker_id: str,
    api_key: str,
    model: str,
    log_fn: Any,
    stop_event: threading.Event,
) -> list[dict[str, Any]]:
    """Run Q1 Data Coverage discovery (Gemini Search Grounding), archiving, and verbatim extraction."""
    manual_items: list[dict[str, Any]] = []
    rec = store.get_broker(broker_id)
    if not rec:
        return manual_items

    # 1. Ensure primary seed URL(s) are archived
    primary_seeds = [s for s in (rec.get("seed_urls") or []) if s.get("source") == "primary"][:2]
    if not primary_seeds:
        primary_seeds = (rec.get("seed_urls") or [])[:1]

    for s in primary_seeds:
        if stop_event.is_set():
            return manual_items
        res = _archive_or_reuse_url(store, broker_id, s["url"], role="official_homepage", subdir="")
        if not res["ok"] and res["failure_kind"] == "manual_review":
            manual_items.append(res)

    if stop_event.is_set():
        return manual_items

    # 2. Site-wide Gemini Google Search Grounding for coverage subpages
    domains = _get_broker_domains(rec)
    candidate_urls: list[str] = []
    if domains:
        site_q = " OR ".join(f"site:{d}" for d in domains[:2])
        search_prompt = (
            f"Search the official website(s) of data broker '{rec['broker_name']}' "
            f"(DBA: {rec.get('dba') or 'None'}) using Google Search for consumer/device/location data coverage claims:\n"
            f'Query concept: ({site_q}) ("million" OR "billion" OR "consumers" OR "devices" OR "households" OR "profiles" OR "users" OR "records" OR "MAIDs" OR "locations")\n\n'
            f"Exclude revenue, funding, employee counts, years in business, enterprise client/brand counts, property listings, and legal fines.\n"
            f"Include vague scale claims like 'millions of consumers' or 'billions of daily signals'.\n"
            f"Return JSON ONLY with up to 5 official same-domain URLs that actually contain data coverage scale claims:\n"
            f'{{"urls": ["https://..."]}}'
        )
        try:
            parsed, grounded = gemini_generate_json(
                api_key=api_key,
                model=model,
                system_prompt="You are a web research assistant finding official data broker webpages that disclose consumer/device/household data scale. Return ONLY valid JSON.",
                user_prompt=search_prompt,
                use_google_search=True,
                timeout=90,
            )
            raw_candidates: list[str] = []
            for u in parsed.get("urls") or []:
                if isinstance(u, str) and u.startswith("http"):
                    raw_candidates.append(u)
            for g in grounded:
                if g.get("url"):
                    raw_candidates.append(_resolve_redirect_url(g["url"]))

            seen_k: set[str] = set()
            for u in raw_candidates:
                nu = normalize_url(u)
                if not nu:
                    continue
                if base_registrable_domain(urlparse(nu).netloc) not in domains:
                    continue
                uk = _url_key(nu)
                if uk not in seen_k:
                    seen_k.add(uk)
                    candidate_urls.append(nu)
        except GeminiAuthError:
            raise
        except Exception as exc:
            log_fn(f"[#{broker_id}] Coverage search warning: {_redact_key(str(exc), api_key)[:120]}")

    # 3. Archive up to 4 discovered official coverage pages
    for u in candidate_urls[:4]:
        if stop_event.is_set():
            return manual_items
        res = _archive_or_reuse_url(store, broker_id, u, role="official_coverage", subdir="")
        if not res["ok"] and res["failure_kind"] == "manual_review":
            manual_items.append(res)

    if stop_event.is_set():
        return manual_items

    # 4. Extract coverage claims from frozen official files with strict verbatim verification
    rec = store.get_broker(broker_id)
    if not rec:
        return manual_items
    official_evs = [
        ev for ev in (rec.get("evidence_files") or [])
        if not (ev.get("role") or "").startswith("external_")
    ]
    if not official_evs:
        return manual_items

    sub_rec = dict(rec)
    sub_rec["evidence_files"] = official_evs
    corpus, sec_idx = build_sectioned_corpus(sub_rec, max_chars_per_file=60_000, max_total_chars=240_000)
    parsed, _ = gemini_generate_json(
        api_key=api_key,
        model=model,
        system_prompt=COVERAGE_EXTRACTION_PROMPT,
        user_prompt=corpus,
        use_google_search=False,
        timeout=120,
    )

    verified_claims: list[dict[str, Any]] = []
    seen_ck: set[tuple[str, str]] = set()
    for c in parsed.get("claims") or []:
        ref = _verify_and_enrich_ref(c, sec_idx)
        if not ref.get("quote_verified"):
            continue
        val = str(c.get("value", "")).strip()
        unit = str(c.get("unit", "")).strip()
        if not val or not unit:
            continue
        ck = (val.lower(), unit.lower())
        if ck in seen_ck:
            continue
        seen_ck.add(ck)
        verified_claims.append(
            {
                "metric_type": c.get("metric_type") or "records_other",
                "value": val,
                "unit": unit,
                "geography": str(c.get("geography") or "Unspecified").strip(),
                "entity_scope": "official_claim",
                **ref,
                "extraction_method": f"llm:gemini:{model}",
            }
        )

    # Preserve any previously recorded external_claim entries
    existing_ext_claims = [
        c for c in ((rec.get("coverage") or {}).get("claims") or [])
        if c.get("entity_scope") == "external_claim"
    ]
    all_claims = verified_claims + existing_ext_claims
    if verified_claims:
        cov_status = "disclosed"
        briefs = [f"{c['value']} {c['unit']}" for c in verified_claims[:6]]
        cov_summary = parsed.get("summary") or ("Official disclosed scale: " + "; ".join(briefs) + ".")
    else:
        raw_st = (parsed.get("status") or "not_disclosed").strip()
        cov_status = raw_st if raw_st in ("not_disclosed", "gated", "inaccessible") else "not_disclosed"
        cov_summary = parsed.get("summary") or "No consumer/device data coverage scale disclosed on archived official pages."

    llm = dict(rec.get("llm_extraction") or {})
    llm.update(
        {
            "status": "analyzed",
            "completed": True,
            "provider": "gemini",
            "model": model,
            "verified_quotes": int(llm.get("verified_quotes") or 0) + len(verified_claims),
            "extracted_at_utc": utc_now_iso(),
            "error": "",
        }
    )
    store.update_broker(
        broker_id,
        {
            "coverage": {
                "status": cov_status,
                "summary": cov_summary,
                "claims": all_claims,
            },
            "llm_extraction": llm,
            "status": "draft_auto" if rec.get("status") == "pending" else rec.get("status"),
        },
    )
    return manual_items


def _run_data_types_module(
    store: AuditStore,
    broker_id: str,
    api_key: str,
    model: str,
    log_fn: Any,
    stop_event: threading.Event,
) -> list[dict[str, Any]]:
    """Run Q2 Dual-Track Data Types (Track A Legal + Track B Commercial) archiving & Gemini extraction."""
    manual_items: list[dict[str, Any]] = []
    rec = store.get_broker(broker_id)
    if not rec:
        return manual_items

    domains = _get_broker_domains(rec)
    primary_seeds = [s for s in (rec.get("seed_urls") or []) if s.get("source") == "primary"]
    privacy_seeds = [s for s in (rec.get("seed_urls") or []) if s.get("source") in ("privacy_rights", "comments")]

    # Ensure homepage is available for link harvesting
    homepage_html: bytes = b""
    homepage_url: str = ""
    for s in primary_seeds[:2]:
        if stop_event.is_set():
            return manual_items
        res = _archive_or_reuse_url(store, broker_id, s["url"], role="official_homepage", subdir="")
        if res["ok"] and res.get("evidence"):
            ok_d, _, raw = _inspect_disk_file(res["evidence"]["rel_path"])
            if ok_d and raw and res["evidence"].get("format") == "html" and not homepage_html:
                homepage_html = raw
                homepage_url = res["evidence"].get("final_url") or s["url"]
        elif not res["ok"] and res["failure_kind"] == "manual_review":
            manual_items.append(res)

    if stop_event.is_set():
        return manual_items

    # ---------------- TRACK A: LEGAL DISCLOSURE -> track_a_legal/ ----------------
    track_a_targets: list[dict[str, str]] = []
    seen_ta: set[str] = set()

    def _add_ta(u: str, role: str) -> None:
        nu = normalize_url(u)
        uk = _url_key(nu)
        if nu and uk and uk not in seen_ta:
            seen_ta.add(uk)
            track_a_targets.append({"url": nu, "role": role})

    for s in privacy_seeds:
        _add_ta(s["url"], "legal_policy_pdf" if s.get("is_pdf") else "legal_privacy_policy")

    if homepage_html and homepage_url:
        for cand in discover_track_a_links_from_html(homepage_html, homepage_url, max_candidates=6):
            _add_ta(cand["url"], cand["role"])

    archived_ta_html: list[tuple[bytes, str]] = []
    for item in track_a_targets[:5]:
        if stop_event.is_set():
            return manual_items
        res = _archive_or_reuse_url(store, broker_id, item["url"], role=item["role"], subdir="track_a_legal")
        if res["ok"] and res.get("evidence"):
            if res["evidence"].get("format") == "html":
                ok_d, _, raw = _inspect_disk_file(res["evidence"]["rel_path"])
                if ok_d and raw:
                    archived_ta_html.append((raw, res["evidence"].get("final_url") or item["url"]))
        elif not res["ok"] and res["failure_kind"] == "manual_review":
            manual_items.append(res)

    # Round-2 BFS from archived legal hubs/policies to catch Services/Platform/CA notices
    round2_ta: list[dict[str, str]] = []
    for raw, purl in archived_ta_html[:2]:
        for cand in discover_track_a_links_from_html(raw, purl, max_candidates=4):
            nu = normalize_url(cand["url"])
            uk = _url_key(nu)
            if nu and uk and uk not in seen_ta and cand["role"] in (
                "legal_services_platform_privacy",
                "legal_california_notice",
                "legal_policy_pdf",
            ):
                seen_ta.add(uk)
                round2_ta.append({"url": nu, "role": cand["role"]})

    for item in round2_ta[:2]:
        if stop_event.is_set():
            return manual_items
        res = _archive_or_reuse_url(store, broker_id, item["url"], role=item["role"], subdir="track_a_legal")
        if not res["ok"] and res["failure_kind"] == "manual_review":
            manual_items.append(res)

    if stop_event.is_set():
        return manual_items

    # ---------------- TRACK B: COMMERCIAL / PRODUCT -> track_b_commercial/ ----------------
    nav_cards = harvest_nav_and_cards_from_html(homepage_html, homepage_url) if homepage_html and homepage_url else []
    sitemap_items = fetch_sitemap_urls(homepage_url, max_urls=80, timeout=10) if homepage_url else []

    search_supp: list[dict[str, Any]] = []
    if domains:
        try:
            site_q = f"site:{domains[0]}"
            parsed, grounded = gemini_generate_json(
                api_key=api_key,
                model=model,
                system_prompt='Find official data product/catalog/taxonomy pages on this broker website. Return JSON ONLY: {"urls": ["https://..."]}',
                user_prompt=(
                    f'Search {site_q} ("data dictionary" OR "data catalog" OR "audience taxonomy" OR "data coverage" OR "attributes" OR "data products") '
                    f"for broker '{rec['broker_name']}'. Return up to 6 same-domain product/data URLs."
                ),
                use_google_search=True,
                timeout=75,
            )
            raw_u = [u for u in (parsed.get("urls") or []) if isinstance(u, str) and u.startswith("http")]
            for g in grounded:
                if g.get("url"):
                    raw_u.append(_resolve_redirect_url(g["url"]))
            for u in raw_u:
                nu = normalize_url(u)
                if nu and base_registrable_domain(urlparse(nu).netloc) in domains:
                    search_supp.append(
                        {
                            "url": nu,
                            "sources": ["search_supplement"],
                            "nav_texts": [],
                            "card_titles": [],
                            "card_descriptions": [],
                        }
                    )
        except GeminiAuthError:
            raise
        except Exception as exc:
            log_fn(f"[#{broker_id}] Track B search supplement warning: {_redact_key(str(exc), api_key)[:120]}")

    candidates = merge_track_b_candidates(nav_cards, sitemap_items, search_supp, max_total=100)
    selected_tb_urls: list[str] = []

    if candidates:
        compact = [
            {
                "url": c["url"],
                "sources": c["sources"],
                "nav": c["nav_texts"][:2],
                "card_title": c["card_titles"][:1],
                "card_desc": c["card_descriptions"][:1],
            }
            for c in candidates[:100]
        ]
        router_prompt = (
            f"Data Broker: {rec['broker_name']}\n"
            f"Pick AT MOST 8 URLs from the candidate list below.\n"
            f"Candidates:\n{json.dumps(compact, ensure_ascii=False)}"
        )
        try:
            r_parsed, _ = gemini_generate_json(
                api_key=api_key,
                model=model,
                system_prompt=LLM_ROUTER_SYSTEM_PROMPT,
                user_prompt=router_prompt,
                use_google_search=False,
                timeout=75,
            )
            valid_set = {c["url"] for c in candidates}
            for item in (r_parsed.get("selected") or [])[:8]:
                u = item.get("url") if isinstance(item, dict) else ""
                if u in valid_set and u not in selected_tb_urls:
                    selected_tb_urls.append(u)
        except GeminiAuthError:
            raise
        except Exception as exc:
            log_fn(f"[#{broker_id}] Track B router fallback: {_redact_key(str(exc), api_key)[:100]}")
            selected_tb_urls = [c["url"] for c in candidates[:5]]

    # Always include homepage in Track B if we have few commercial pages
    if homepage_url and len(selected_tb_urls) < 3:
        selected_tb_urls.insert(0, homepage_url)

    for u in selected_tb_urls[:8]:
        if stop_event.is_set():
            return manual_items
        res = _archive_or_reuse_url(store, broker_id, u, role="commercial_product", subdir="track_b_commercial")
        if not res["ok"] and res["failure_kind"] == "manual_review":
            manual_items.append(res)

    if stop_event.is_set():
        return manual_items

    # ---------------- SEPARATED DUAL-TRACK GEMINI EXTRACTION ----------------
    _extract_dual_track_for_broker(store, broker_id, api_key, model)
    return manual_items


def _extract_dual_track_for_broker(
    store: AuditStore,
    broker_id: str,
    api_key: str,
    model: str,
) -> dict[str, Any]:
    """Run un-truncated Gemini Dual-Track extraction on already-frozen Track A & Track B files."""
    rec = store.get_broker(broker_id)
    if not rec:
        return {}

    ta_corpus, ta_files = _build_track_corpus(rec, "track_a_legal")
    tb_corpus, tb_files = _build_track_corpus(rec, "track_b_commercial")
    if not ta_files and not tb_files:
        return {}

    # Cap gracefully for single API call while keeping full policy/product coverage
    ta_block = ta_corpus[:260_000] if ta_corpus else "(No Track A legal files archived)"
    tb_block = tb_corpus[:260_000] if tb_corpus else "(No Track B commercial files archived)"
    user_prompt = (
        f"BROKER: #{rec['broker_id']} {rec['broker_name']}\n\n"
        f"==================== TRACK A: LEGAL DISCLOSURE ({len(ta_files)} files) ====================\n"
        f"{ta_block}\n\n"
        f"==================== TRACK B: COMMERCIAL / PRODUCT ({len(tb_files)} files) ====================\n"
        f"{tb_block}\n"
    )

    spec, _ = gemini_generate_json(
        api_key=api_key,
        model=model,
        system_prompt=DUAL_TRACK_EXTRACTION_PROMPT,
        user_prompt=user_prompt,
        use_google_search=False,
        timeout=150,
    )

    _, sec_idx = build_sectioned_corpus(rec, max_chars_per_file=300_000, max_total_chars=800_000)
    dropped: list[dict[str, Any]] = []
    leg_bucket = _build_verified_bucket(
        spec.get("legal_brokered") or [], sec_idx, "track_a_legal", broker_id, "legal_brokered", dropped
    )
    vis_bucket = _build_verified_bucket(
        spec.get("website_visitor") or [], sec_idx, "track_a_legal", broker_id, "website_visitor", dropped
    )
    com_bucket = _build_verified_bucket(
        spec.get("commercial_brokered") or [], sec_idx, "track_b_commercial", broker_id, "commercial_brokered", dropped
    )
    union_bucket = _union_buckets(leg_bucket, com_bucket)

    leg_set = set(leg_bucket["ccpa_categories"])
    com_set = set(com_bucket["ccpa_categories"])
    discrepancy = {
        "only_in_commercial_ccpa": sorted(com_set - leg_set),
        "only_in_legal_ccpa": sorted(leg_set - com_set),
        "aligned_ccpa": sorted(leg_set & com_set),
    }

    dt = dict(rec.get("data_types") or {})
    dt["legal_brokered"] = leg_bucket
    dt["commercial_brokered"] = com_bucket
    if vis_bucket["ccpa_categories"] or vis_bucket["granular_types"]:
        dt["website_visitor"] = vis_bucket
    dt["brokered"] = union_bucket
    dt["discrepancy"] = discrepancy

    verified_cnt = (
        sum(len(v) for v in leg_bucket.get("evidence_map", {}).values())
        + sum(len(v) for v in com_bucket.get("evidence_map", {}).values())
        + sum(len(v) for v in vis_bucket.get("evidence_map", {}).values())
    )

    note_add = (spec.get("dual_track_note") or "").strip()
    old_notes = (rec.get("notes") or "").strip()
    old_clean = re.sub(r"^\[Dual-Track\][^|]*\|\s*", "", old_notes).strip()
    new_notes = f"[Dual-Track] {note_add}" + (f" | {old_clean}" if old_clean else "") if note_add else old_notes

    llm = dict(rec.get("llm_extraction") or {})
    llm.update(
        {
            "status": "analyzed",
            "completed": True,
            "provider": "gemini",
            "model": model,
            "verified_quotes": verified_cnt,
            "unverified_quotes": 0,
            "error": "",
            "extracted_at_utc": utc_now_iso(),
        }
    )

    return store.update_broker(
        broker_id,
        {
            "data_types": dt,
            "notes": new_notes,
            "llm_extraction": llm,
            "status": "draft_auto" if rec.get("status") == "pending" else rec.get("status"),
        },
    )


def _fetch_external_text(url: str) -> tuple[bool, int, str, str, str]:
    """Fetch live external URL text (Chrome fallback for ftc.gov/JS pages; never bypasses CAPTCHA/paywall).

    Returns `(ok, http_status, final_url, title, plain_text)`.
    """
    headers = {"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"}
    host_l = urlparse(url).netloc.lower()
    use_chrome_first = "ftc.gov" in host_l or "snowflake.com" in host_l

    if not use_chrome_first:
        try:
            r = requests.get(url, headers=headers, timeout=18, allow_redirects=True)
            final_u = r.url or url
            ctype = (r.headers.get("Content-Type") or "").lower()
            if r.status_code == 200:
                if "pdf" in ctype or final_u.lower().endswith(".pdf"):
                    pages, _ = extract_pdf_pages(r.content)
                    txt = "\n".join(p.get("text", "") for p in pages)
                    return True, 200, final_u, Path(urlparse(final_u).path).name, txt
                title, secs = html_to_sections(r.content)
                txt = "\n".join(s.get("text", "") for s in secs)
                if len(txt.strip()) >= 280:
                    return True, 200, final_u, title, txt
            elif r.status_code == 404:
                return False, 404, final_u, "", ""
            elif r.status_code in (401, 403):
                return False, r.status_code, final_u, "", ""
        except Exception:
            pass

    # Chrome SingleFile fallback for ftc.gov / JS-rendered marketplace pages
    cap = archive_url(url, timeout=45)
    if cap.ok and cap.content_bytes:
        if cap.ext == "pdf":
            pages, _ = extract_pdf_pages(cap.content_bytes)
            txt = "\n".join(p.get("text", "") for p in pages)
            return True, cap.http_status or 200, cap.final_url or url, cap.title, txt
        title, secs = html_to_sections(cap.content_bytes)
        txt = "\n".join(s.get("text", "") for s in secs)
        return True, cap.http_status or 200, cap.final_url or url, title or cap.title, txt

    return False, cap.http_status or 0, cap.final_url or url, "", ""


def _run_external_module(
    store: AuditStore,
    broker_id: str,
    api_key: str,
    model: str,
    log_fn: Any,
    stop_event: threading.Event,
) -> None:
    """Discover and verify high-priority External Sources (URL + exact verbatim quote, no HTML freezing)."""
    rec = store.get_broker(broker_id)
    if not rec or stop_event.is_set():
        return

    broker_name = rec["broker_name"]
    dba = rec.get("dba") or ""
    own_domains = set(_get_broker_domains(rec))

    prompt = (
        f"Search external third-party sources about data broker '{broker_name}' (DBA: {dba or 'None'}) "
        f"specifically reporting its consumer/device/location DATA COVERAGE scale or DATA TYPES collected/sold.\n\n"
        f"High-priority sources ONLY:\n"
        f"1. Regulators: FTC (ftc.gov), CPPA (cppa.ca.gov), FCC (fcc.gov), State AGs, US Congress/Senate\n"
        f"2. Investigative Media / NGOs: The Markup, EFF, 404 Media, Wired, Vice/Motherboard, Consumer Reports, WSJ, NYT, Reuters, Privacy Rights Clearinghouse\n"
        f"3. Data Marketplaces: Datarade provider/dataset profile, AWS Data Exchange, Snowflake Marketplace\n"
        f"4. Academic / policy research reports\n\n"
        f"EXCLUDE the company's own website, generic directory category pages, stock tickers, and job boards.\n"
        f"Return ONLY valid JSON with up to 5 verified relevant external sources:\n"
        f'{{"sources": [{{"source_type": "external_regulator | external_media | external_marketplace | external_academic", "title": "...", "url": "https://...", "findings_coverage": "short coverage note or empty", "findings_data_types": "short data types note or empty"}}]}}'
    )

    try:
        parsed, grounded = gemini_generate_json(
            api_key=api_key,
            model=model,
            system_prompt="You are a privacy researcher locating verified external regulatory, investigative media, and data marketplace reports about a California data broker. Return ONLY valid JSON.",
            user_prompt=prompt,
            use_google_search=True,
            timeout=90,
        )
    except GeminiAuthError:
        raise
    except Exception as exc:
        log_fn(f"[#{broker_id}] External search error: {_redact_key(str(exc), api_key)[:120]}")
        return

    candidates: list[dict[str, str]] = []
    seen_u: set[str] = set()
    for item in parsed.get("sources") or []:
        if not isinstance(item, dict) or not item.get("url"):
            continue
        u = _resolve_redirect_url(item["url"])
        nu = normalize_url(u)
        if nu and nu not in seen_u:
            seen_u.add(nu)
            candidates.append(
                {
                    "source_type": item.get("source_type") or "external_media",
                    "title": item.get("title") or "",
                    "url": nu,
                    "findings_coverage": item.get("findings_coverage") or "",
                    "findings_data_types": item.get("findings_data_types") or "",
                }
            )
    for g in grounded:
        if len(candidates) >= 6:
            break
        u = _resolve_redirect_url(g.get("url") or "")
        nu = normalize_url(u)
        if nu and nu not in seen_u:
            seen_u.add(nu)
            host_l = urlparse(nu).netloc.lower()
            stype = (
                "external_regulator"
                if any(k in host_l for k in ("ftc.gov", "cppa.ca.gov", "oag.ca.gov", "fcc.gov", "senate.gov", "congress.gov"))
                else "external_marketplace"
                if any(k in host_l for k in ("datarade.ai", "aws.amazon.com", "snowflake.com"))
                else "external_media"
            )
            candidates.append(
                {
                    "source_type": stype,
                    "title": g.get("title") or "",
                    "url": nu,
                    "findings_coverage": "",
                    "findings_data_types": "",
                }
            )

    existing_exts = list(rec.get("external_sources") or [])
    existing_keys = {_url_key(x.get("url") or "") for x in existing_exts}
    added = 0

    for cand in candidates[:5]:
        if stop_event.is_set():
            break
        u = cand["url"]
        if any(bad in u.lower() for bad in GENERIC_NON_BROKER_SUBSTRINGS):
            continue
        if base_registrable_domain(urlparse(u).netloc) in own_domains:
            continue
        if _url_key(u) in existing_keys:
            continue

        ok, status, final_u, title, text = _fetch_external_text(u)
        if status == 404:
            continue
        if _url_key(final_u) in existing_keys:
            continue

        if ok and text:
            quote = _extract_best_quote(text, broker_name)
            if not quote and dba:
                quote = _extract_best_quote(text, dba)
            if not quote:
                continue
            existing_exts.append(
                {
                    "source_type": cand["source_type"],
                    "title": title or cand["title"] or final_u,
                    "url": final_u,
                    "publisher": urlparse(final_u).netloc.removeprefix("www."),
                    "archive_status": "url_quote_only",
                    "evidence_file": "",
                    "exact_quote": quote,
                    "findings_coverage": cand["findings_coverage"],
                    "findings_data_types": cand["findings_data_types"],
                    "notes": "Verified live via Gemini Search Grounding",
                }
            )
            existing_keys.add(_url_key(final_u))
            added += 1
        elif status in (401, 403) and cand["source_type"] in ("external_regulator", "external_media"):
            existing_exts.append(
                {
                    "source_type": cand["source_type"],
                    "title": cand["title"] or final_u,
                    "url": final_u,
                    "publisher": urlparse(final_u).netloc.removeprefix("www."),
                    "archive_status": "paywalled",
                    "evidence_file": "",
                    "exact_quote": "",
                    "findings_coverage": cand["findings_coverage"],
                    "findings_data_types": cand["findings_data_types"],
                    "notes": f"Paywalled/restricted (HTTP {status}); URL recorded without bypassing access control.",
                }
            )
            existing_keys.add(_url_key(final_u))
            added += 1

    store.update_broker(
        broker_id,
        {
            "external_sources": existing_exts,
            "external_checked_at_utc": utc_now_iso(),
        },
    )
    if added:
        log_fn(f"[#{broker_id}] Added {added} verified external source(s)")


class BatchRunner:
    """Thread-safe controller for real-time batch execution with Pause / Resume / Stop / Manual Review."""

    def __init__(self, store: AuditStore):
        self.store = store
        self._lock = threading.RLock()
        self._pause_event = threading.Event()
        self._pause_event.set()  # set = running, clear = paused
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = self._default_state()
        self._load_persisted_state()

    @staticmethod
    def _default_state() -> dict[str, Any]:
        return {
            "state": "idle",  # idle | running | paused | completed | stopped | error
            "mode": "batch",  # batch | reanalyze_manual
            "model": DEFAULT_GEMINI_MODEL,
            "functions": {"coverage": True, "data_types": True, "external": True},
            "started_at_utc": "",
            "finished_at_utc": "",
            "total": 0,
            "done": 0,
            "succeeded": 0,
            "manual_review": 0,
            "failed": 0,
            "skipped": 0,
            "current_brokers": {},  # broker_id -> {broker_id, broker_name, step}
            "broker_results": [],  # [{broker_id, broker_name, outcome, note, manual_count, updated_at_utc}]
            "manual_queue": [],  # [{broker_id, broker_name, url, role, subdir, reason, resolved}]
            "recent_logs": [],  # last 150 lines
            "export_info": None,
            "fatal_error": "",
        }

    def _load_persisted_state(self) -> None:
        if not BATCH_STATE_PATH.exists():
            return
        try:
            saved = json.loads(BATCH_STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                # If server restarted mid-run, mark as stopped so UI doesn't spin forever
                if saved.get("state") in ("running", "paused"):
                    saved["state"] = "stopped"
                    saved["current_brokers"] = {}
                self._state.update(saved)
        except Exception:
            pass

    def _persist_state(self) -> None:
        try:
            snapshot = self.get_status()
            atomic_write_text(BATCH_STATE_PATH, json.dumps(snapshot, indent=2, ensure_ascii=False))
        except Exception:
            pass

    def _log(self, msg: str) -> None:
        ts = utc_now_iso()[11:19]
        line = f"[{ts}] {msg}"
        with self._lock:
            logs = self._state["recent_logs"]
            logs.append(line)
            if len(logs) > 150:
                del logs[:-150]

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            st = json.loads(json.dumps(self._state))
            total = st.get("total", 0)
            done = st.get("done", 0)
            st["remaining"] = max(0, total - done)
            st["pct"] = round((done / total) * 100, 1) if total > 0 else 0
            st["current_items"] = list((st.get("current_brokers") or {}).values())
            return st

    def is_running(self) -> bool:
        with self._lock:
            return self._state["state"] in ("running", "paused")

    def pause(self) -> dict[str, Any]:
        with self._lock:
            if self._state["state"] == "running":
                self._pause_event.clear()
                self._state["state"] = "paused"
                self._log("Batch paused by user.")
                self._persist_state()
        return self.get_status()

    def resume(self) -> dict[str, Any]:
        with self._lock:
            if self._state["state"] == "paused":
                self._pause_event.set()
                self._state["state"] = "running"
                self._log("Batch resumed by user.")
                self._persist_state()
        return self.get_status()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if self._state["state"] in ("running", "paused"):
                self._stop_event.set()
                self._pause_event.set()
                self._state["state"] = "stopped"
                self._log("Stop requested — finishing active step and saving checkpoint...")
                self._persist_state()
        return self.get_status()

    def mark_manual_item_resolved(self, broker_id: str, url: str) -> None:
        uk = _url_key(url)
        with self._lock:
            changed = False
            for item in self._state.get("manual_queue") or []:
                if str(item.get("broker_id")) == str(broker_id) and (
                    _url_key(item.get("url") or "") == uk or (item.get("url") or "").rstrip("/").lower() == (url or "").rstrip("/").lower()
                ):
                    item["resolved"] = True
                    changed = True
            if changed:
                self._persist_state()

    def start_batch(
        self,
        *,
        broker_ids: list[str],
        api_key: str,
        model: str,
        functions: dict[str, bool],
        skip_completed: bool = True,
        workers: int = 3,
    ) -> dict[str, Any]:
        with self._lock:
            if self._state["state"] in ("running", "paused"):
                raise RuntimeError("A batch job is already running. Pause or stop it first.")
            if not api_key or not api_key.strip():
                raise ValueError("Gemini API key is required.")
            if not any(functions.get(k) for k in ("coverage", "data_types", "external")):
                raise ValueError("Select at least one audit function.")
            if not broker_ids:
                raise ValueError("No brokers matched the selected filter.")

            self._stop_event.clear()
            self._pause_event.set()
            self._state = self._default_state()
            self._state.update(
                {
                    "state": "running",
                    "mode": "batch",
                    "model": (model or DEFAULT_GEMINI_MODEL).strip(),
                    "functions": {
                        "coverage": bool(functions.get("coverage")),
                        "data_types": bool(functions.get("data_types")),
                        "external": bool(functions.get("external")),
                    },
                    "started_at_utc": utc_now_iso(),
                    "total": len(broker_ids),
                }
            )
            self._log(
                f"Started batch for {len(broker_ids)} broker(s) | model={self._state['model']} | "
                f"functions={[k for k, v in self._state['functions'].items() if v]} | skip_completed={skip_completed}"
            )
            self._persist_state()

            max_w = max(1, min(int(workers or 3), 5))
            t = threading.Thread(
                target=self._run_worker_loop,
                args=(list(broker_ids), api_key.strip(), self._state["model"], dict(self._state["functions"]), bool(skip_completed), max_w),
                daemon=True,
            )
            self._thread = t
            t.start()
        return self.get_status()

    def start_reanalyze_manual(
        self,
        *,
        api_key: str,
        model: str,
        broker_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Re-run Gemini Stage 2 analysis on brokers that received manually frozen files, then re-export Excel/CSV."""
        with self._lock:
            if self._state["state"] in ("running", "paused"):
                raise RuntimeError("A batch job is already running.")
            if not api_key or not api_key.strip():
                raise ValueError("Gemini API key is required.")

            targets: list[str] = []
            if broker_ids:
                targets = [str(b) for b in broker_ids]
            else:
                # Auto-detect brokers with manually saved files captured after last LLM extraction (or never analyzed)
                for b in self.store.list_brokers():
                    evs = b.get("evidence_files") or []
                    if not evs:
                        continue
                    llm = b.get("llm_extraction") or {}
                    ext_at = llm.get("extracted_at_utc") or ""
                    has_fresh_manual = any(
                        e.get("capture_method") in ("chrome_extension_singlefile", "chrome_extension_pdf", "manual_save")
                        and (not ext_at or (e.get("captured_at_utc") or "") > ext_at)
                        for e in evs
                    )
                    if has_fresh_manual or not llm.get("completed"):
                        targets.append(str(b["broker_id"]))

            if not targets:
                raise ValueError("No newly manually frozen or unanalyzed brokers found.")

            self._stop_event.clear()
            self._pause_event.set()
            self._state = self._default_state()
            self._state.update(
                {
                    "state": "running",
                    "mode": "reanalyze_manual",
                    "model": (model or DEFAULT_GEMINI_MODEL).strip(),
                    "functions": {"coverage": True, "data_types": True, "external": False},
                    "started_at_utc": utc_now_iso(),
                    "total": len(targets),
                }
            )
            self._log(f"Re-analyzing {len(targets)} manually frozen broker(s) with {self._state['model']}...")
            self._persist_state()

            t = threading.Thread(
                target=self._run_reanalyze_loop,
                args=(targets, api_key.strip(), self._state["model"]),
                daemon=True,
            )
            self._thread = t
            t.start()
        return self.get_status()

    def _set_active_step(self, broker_id: str, broker_name: str, step: str) -> None:
        with self._lock:
            self._state["current_brokers"][broker_id] = {
                "broker_id": broker_id,
                "broker_name": broker_name,
                "step": step,
            }

    def _clear_active_step(self, broker_id: str) -> None:
        with self._lock:
            self._state["current_brokers"].pop(broker_id, None)

    def _record_broker_outcome(
        self,
        broker_id: str,
        broker_name: str,
        outcome: str,
        note: str,
        manual_items: list[dict[str, Any]],
    ) -> None:
        with self._lock:
            self._state["done"] += 1
            if outcome == "succeeded":
                self._state["succeeded"] += 1
            elif outcome == "manual_review":
                self._state["manual_review"] += 1
            elif outcome == "skipped":
                self._state["skipped"] += 1
            else:
                self._state["failed"] += 1

            self._state["broker_results"].append(
                {
                    "broker_id": broker_id,
                    "broker_name": broker_name,
                    "outcome": outcome,
                    "note": note,
                    "manual_count": len(manual_items),
                    "updated_at_utc": utc_now_iso(),
                }
            )
            existing_mq = {
                (str(x["broker_id"]), _url_key(x["url"])) for x in self._state["manual_queue"]
            }
            for m in manual_items:
                mk = (str(broker_id), _url_key(m["url"]))
                if mk not in existing_mq:
                    existing_mq.add(mk)
                    self._state["manual_queue"].append(
                        {
                            "broker_id": broker_id,
                            "broker_name": broker_name,
                            "url": m["url"],
                            "role": m.get("role", "official_other"),
                            "subdir": m.get("subdir", ""),
                            "reason": m.get("reason", "blocked"),
                            "resolved": False,
                        }
                    )
            self._persist_state()

    def _process_one_broker(
        self,
        broker_id: str,
        api_key: str,
        model: str,
        functions: dict[str, bool],
        skip_completed: bool,
    ) -> None:
        # Respect Pause / Stop before starting
        while not self._pause_event.is_set():
            if self._stop_event.is_set():
                return
            time.sleep(0.3)
        if self._stop_event.is_set():
            return

        rec = self.store.get_broker(broker_id)
        if not rec:
            self._record_broker_outcome(broker_id, f"Broker {broker_id}", "failed", "Broker record not found", [])
            return
        bname = rec["broker_name"]

        if skip_completed and _is_broker_completed_for_functions(rec, functions):
            self._record_broker_outcome(broker_id, bname, "skipped", "Already completed (Resume)", [])
            return

        manual_items: list[dict[str, Any]] = []
        notes: list[str] = []

        try:
            if functions.get("coverage") and not self._stop_event.is_set():
                self._set_active_step(broker_id, bname, "Data Coverage (search, freeze & verify)")
                self._log(f"[#{broker_id}] {bname}: Running Data Coverage...")
                m_cov = _run_coverage_module(self.store, broker_id, api_key, model, self._log, self._stop_event)
                manual_items.extend(m_cov)
                rec_after = self.store.get_broker(broker_id) or rec
                notes.append(f"Coverage: {(rec_after.get('coverage') or {}).get('status', 'unknown')}")

            if functions.get("data_types") and not self._stop_event.is_set():
                self._set_active_step(broker_id, bname, "Dual-Track Data Types (Track A + Track B)")
                self._log(f"[#{broker_id}] {bname}: Running Dual-Track Data Types...")
                m_dt = _run_data_types_module(self.store, broker_id, api_key, model, self._log, self._stop_event)
                manual_items.extend(m_dt)
                rec_after = self.store.get_broker(broker_id) or rec
                dt = rec_after.get("data_types") or {}
                la = len((dt.get("legal_brokered") or {}).get("ccpa_categories") or [])
                cb = len((dt.get("commercial_brokered") or {}).get("ccpa_categories") or [])
                notes.append(f"Dual-Track: Legal {la} / Commercial {cb} CCPA")

            if functions.get("external") and not self._stop_event.is_set():
                self._set_active_step(broker_id, bname, "External Sources (regulators, media, marketplaces)")
                self._log(f"[#{broker_id}] {bname}: Searching External Sources...")
                _run_external_module(self.store, broker_id, api_key, model, self._log, self._stop_event)
                rec_after = self.store.get_broker(broker_id) or rec
                notes.append(f"External: {len(rec_after.get('external_sources') or [])}")

            if self._stop_event.is_set():
                return

            final_rec = self.store.get_broker(broker_id) or rec
            official_proofs = [
                e for e in (final_rec.get("evidence_files") or [])
                if not (e.get("role") or "").startswith("external_")
            ]
            # Deduplicate manual_items by URL
            dedup_manual: list[dict[str, Any]] = []
            seen_m: set[str] = set()
            for m in manual_items:
                uk = _url_key(m["url"])
                if uk and uk not in seen_m:
                    seen_m.add(uk)
                    dedup_manual.append(m)

            if dedup_manual:
                outcome = "manual_review"
                summary_note = f"{len(dedup_manual)} blocked URL(s) queued for Manual Review | " + " · ".join(notes)
                self._log(f"[#{broker_id}] {bname}: ⚠ Manual Review ({len(dedup_manual)} blocked URLs)")
            elif (functions.get("coverage") or functions.get("data_types")) and not official_proofs:
                outcome = "failed"
                summary_note = "No official webpages could be archived (unreachable / 404)"
                self._log(f"[#{broker_id}] {bname}: ❌ Failed (no reachable official pages)")
            else:
                outcome = "succeeded"
                summary_note = " · ".join(notes) or "Completed"
                self._log(f"[#{broker_id}] {bname}: ✅ Succeeded ({summary_note})")

            self._record_broker_outcome(broker_id, bname, outcome, summary_note, dedup_manual)

        except GeminiAuthError as exc:
            err_clean = _redact_key(str(exc), api_key)
            self._log(f"FATAL Gemini Auth Error: {err_clean}")
            with self._lock:
                self._state["fatal_error"] = err_clean
            self._stop_event.set()
            self._record_broker_outcome(broker_id, bname, "failed", err_clean[:160], manual_items)
        except Exception as exc:
            err_clean = _redact_key(str(exc), api_key)
            self._log(f"[#{broker_id}] {bname}: ❌ Error: {err_clean[:160]}")
            self._record_broker_outcome(broker_id, bname, "failed", err_clean[:160], manual_items)
        finally:
            self._clear_active_step(broker_id)

    def _run_worker_loop(
        self,
        broker_ids: list[str],
        api_key: str,
        model: str,
        functions: dict[str, bool],
        skip_completed: bool,
        workers: int,
    ) -> None:
        try:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = [
                    pool.submit(self._process_one_broker, bid, api_key, model, functions, skip_completed)
                    for bid in broker_ids
                ]
                for fut in as_completed(futs):
                    try:
                        fut.result()
                    except Exception as exc:
                        self._log(f"Worker error: {_redact_key(str(exc), api_key)[:160]}")

            # Automatically refresh Excel & CSV spreadsheets at end of batch
            export_info = None
            try:
                counts = export_spreadsheet_csvs()
                export_info = {"ok": True, "counts": counts, "exported_at_utc": utc_now_iso()}
                self._log(f"Exported Excel & CSV spreadsheets: {counts}")
            except Exception as exc:
                self._log(f"Spreadsheet export warning: {exc}")

            with self._lock:
                self._state["current_brokers"] = {}
                self._state["finished_at_utc"] = utc_now_iso()
                self._state["export_info"] = export_info
                if self._state.get("fatal_error"):
                    self._state["state"] = "error"
                elif self._stop_event.is_set():
                    self._state["state"] = "stopped"
                else:
                    self._state["state"] = "completed"
                self._log(
                    f"Batch {self._state['state']}: {self._state['succeeded']} succeeded, "
                    f"{self._state['manual_review']} manual review, {self._state['failed']} failed, "
                    f"{self._state['skipped']} skipped."
                )
                self._persist_state()
        except Exception as exc:
            with self._lock:
                self._state["state"] = "error"
                self._state["fatal_error"] = _redact_key(str(exc), api_key)
                self._state["finished_at_utc"] = utc_now_iso()
                self._persist_state()

    def _run_reanalyze_loop(self, broker_ids: list[str], api_key: str, model: str) -> None:
        try:
            for bid in broker_ids:
                if self._stop_event.is_set():
                    break
                rec = self.store.get_broker(bid)
                if not rec:
                    continue
                bname = rec["broker_name"]
                self._set_active_step(bid, bname, "Gemini Stage 2 Re-Analysis")
                try:
                    # 1. Re-run coverage extraction on frozen official files
                    official_evs = [
                        e for e in (rec.get("evidence_files") or [])
                        if not (e.get("role") or "").startswith("external_")
                    ]
                    if official_evs:
                        sub_rec = dict(rec)
                        sub_rec["evidence_files"] = official_evs
                        corpus, sec_idx = build_sectioned_corpus(sub_rec, max_chars_per_file=60_000, max_total_chars=240_000)
                        parsed, _ = gemini_generate_json(
                            api_key=api_key,
                            model=model,
                            system_prompt=COVERAGE_EXTRACTION_PROMPT,
                            user_prompt=corpus,
                            use_google_search=False,
                            timeout=120,
                        )
                        verified_claims = []
                        seen_ck: set[tuple[str, str]] = set()
                        for c in parsed.get("claims") or []:
                            ref = _verify_and_enrich_ref(c, sec_idx)
                            if not ref.get("quote_verified"):
                                continue
                            val = str(c.get("value", "")).strip()
                            unit = str(c.get("unit", "")).strip()
                            if val and unit and (val.lower(), unit.lower()) not in seen_ck:
                                seen_ck.add((val.lower(), unit.lower()))
                                verified_claims.append(
                                    {
                                        "metric_type": c.get("metric_type") or "records_other",
                                        "value": val,
                                        "unit": unit,
                                        "geography": str(c.get("geography") or "Unspecified").strip(),
                                        "entity_scope": "official_claim",
                                        **ref,
                                        "extraction_method": f"llm:gemini:{model}",
                                    }
                                )
                        ext_claims = [
                            c for c in ((rec.get("coverage") or {}).get("claims") or [])
                            if c.get("entity_scope") == "external_claim"
                        ]
                        cov_st = "disclosed" if verified_claims else (parsed.get("status") or "not_disclosed")
                        cov_sum = parsed.get("summary") or (
                            "Official disclosed scale: " + "; ".join(f"{c['value']} {c['unit']}" for c in verified_claims[:6]) + "."
                            if verified_claims
                            else "No data coverage scale disclosed on archived pages."
                        )
                        self.store.update_broker(
                            bid,
                            {
                                "coverage": {
                                    "status": cov_st,
                                    "summary": cov_sum,
                                    "claims": verified_claims + ext_claims,
                                }
                            },
                        )

                    # 2. Re-run Dual-Track extraction if Track A or Track B files exist
                    _extract_dual_track_for_broker(self.store, bid, api_key, model)
                    self._record_broker_outcome(bid, bname, "succeeded", "Re-analyzed with Gemini", [])
                    self._log(f"[#{bid}] {bname}: ✅ Manual files re-analyzed")
                except GeminiAuthError as exc:
                    err_clean = _redact_key(str(exc), api_key)
                    with self._lock:
                        self._state["fatal_error"] = err_clean
                    self._stop_event.set()
                    self._record_broker_outcome(bid, bname, "failed", err_clean[:160], [])
                except Exception as exc:
                    err_clean = _redact_key(str(exc), api_key)
                    self._record_broker_outcome(bid, bname, "failed", err_clean[:160], [])
                    self._log(f"[#{bid}] {bname}: ❌ Re-analysis error: {err_clean[:140]}")
                finally:
                    self._clear_active_step(bid)

            export_info = None
            try:
                counts = export_spreadsheet_csvs()
                export_info = {"ok": True, "counts": counts, "exported_at_utc": utc_now_iso()}
                self._log(f"Re-exported Excel & CSV spreadsheets: {counts}")
            except Exception as exc:
                self._log(f"Export warning: {exc}")

            with self._lock:
                self._state["current_brokers"] = {}
                self._state["finished_at_utc"] = utc_now_iso()
                self._state["export_info"] = export_info
                self._state["state"] = "error" if self._state.get("fatal_error") else ("stopped" if self._stop_event.is_set() else "completed")
                self._persist_state()
        except Exception as exc:
            with self._lock:
                self._state["state"] = "error"
                self._state["fatal_error"] = _redact_key(str(exc), api_key)
                self._state["finished_at_utc"] = utc_now_iso()
                self._persist_state()
