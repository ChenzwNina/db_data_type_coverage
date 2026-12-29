"""Stage 2 Offline LLM Extractor with Strict Section-Level Provenance & Quote Verification.

Reads ONLY local frozen HTML/PDF evidence files from `evidence/<broker_slug>/`, chunks them by
numbered HTML sections (`sec_XX` + heading + `#anchor`) or PDF pages (`page_XX`), calls the user's
configured LLM API (OpenAI / Gemini / Anthropic), verifies every quoted snippet against the frozen
evidence on disk, and writes grounded provenance back to `output/brokers_detailed.jsonl` & CSV.

Usage:
  # Preview sectioned prompt & token estimate without calling any API:
  .venv/bin/python -m backend.llm_extract --ids 1211 --dry-run

  # Run with OpenAI (reads OPENAI_API_KEY from environment or .env):
  .venv/bin/python -m backend.llm_extract --provider openai --model gpt-4o-mini --ids 1427 1211 1683 1382 1532

  # Run with Gemini (reads GEMINI_API_KEY):
  .venv/bin/python -m backend.llm_extract --provider gemini --model gemini-2.5-flash --all --resume

  # Run with Anthropic (reads ANTHROPIC_API_KEY):
  .venv/bin/python -m backend.llm_extract --provider anthropic --model claude-sonnet-4-20250514 --ids 1211
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import requests

from .archiver import extract_pdf_pages
from .extractor import html_to_sections, pdf_pages_to_sections
from .schema import CCPA_CATEGORIES, CCPA_CODE_SET
from .storage import REPO_ROOT, AuditStore, utc_now_iso

ENV_FILE = REPO_ROOT / ".env"
API_BASE = "http://127.0.0.1:8765"


def _companion_server_live() -> bool:
    try:
        return requests.get(f"{API_BASE}/api/health", timeout=2).status_code == 200
    except Exception:
        return False


def _save_patch_safely(store: AuditStore | None, broker_id: str, patch: dict[str, Any], use_api: bool) -> dict[str, Any]:
    if use_api:
        r = requests.put(f"{API_BASE}/api/brokers/{broker_id}", json=patch, timeout=15)
        r.raise_for_status()
        return r.json()
    assert store is not None
    return store.update_broker(broker_id, patch)

SYSTEM_PROMPT = """You are a rigorous privacy & data-broker research auditor.
You will be given ONLY local frozen official and external evidence documents for one California registered data broker.
Each document is split into numbered sections (`sec_01`, `sec_02`, ... for HTML; `page_01`, `page_02`, ... for PDF) with exact headings.

Your task is to answer two audit questions with 100% evidence-grounded provenance:
1. DATA COVERAGE: What scale/scope of consumer/device/location/identity data does the broker collect or hold (e.g., US consumers, US households, mobile devices/MAIDs, location signals/pings, voter records, B2B contacts, attributes per profile, profiles, emails, cookies/IDs, geographic scope)?
   - Distinguish official claims (`official_claim`) vs. external reporting (`external_claim`).
   - HARD EXCLUSIONS (NEVER record any of these as data coverage claims):
     * Revenue, sales, ARR, ad spend, valuation, or market size (e.g., "$500M revenue", "$1B market")
     * Funding or investment raised (e.g., "$50M Series B")
     * Employee headcount or office counts (e.g., "985 global employees", "3 offices")
     * Years in business, founding year, or historical retention period alone (e.g., "25 years", "since 1998")
     * Number of clients, customers, brands, partners, advertisers, agencies, or merchants (e.g., "12,000 enterprise customers", "800,000 clients", "400k advertisers", "3,349 active brands")
     * Real estate listings / properties for sale / hotel rooms / restaurants / retail stores / product SKU catalogs (e.g., "1.1M+ listings", "600K products")
     * Legal fines, settlements, or penalties (e.g., "$5M FTC fine", "half a million dollars paid")
   - HARD INCLUSION OF VAGUE SCALE CLAIMS:
     * DO record vague/unquantified data-scale statements about consumer/device/record coverage (e.g., "millions of consumers", "hundreds of millions of profiles", "billions of daily signals", "tens of millions of U.S. households", "millions of Americans' mobile phones").
   - STRICT ON-PAGE VERIFICATION:
     * Every coverage claim MUST appear literally on the frozen archived page (`verbatim_quote` verified on disk). If a claim cannot be found on the archived page, omit it completely.
   - If official pages disclose no valid data-coverage scale (numeric OR vague), set `coverage.status` to `"not_disclosed"` (or `"gated"` if behind login/sales, `"inaccessible"` if no official pages were archived), even if external sources report numbers (still record valid external data-coverage claims with `entity_scope: "external_claim"`!).
2. DATA TYPES COLLECTED:
   - STRICTLY SEPARATE `brokered` (consumer personal information collected, compiled, licensed, sold, or shared as a data broker / in its data products, ad platform, or people-search reports) from `website_visitor` (information collected ONLY when someone visits the corporate marketing website, submits a contact form, or applies for a job).
   - Map BOTH to:
     (a) Canonical CCPA/CPRA categories (ONLY use these exact codes: """ + ", ".join(c["code"] for c in CCPA_CATEGORIES) + """)
     (b) Granular lowercase snake_case data types (e.g. full_name, postal_address, email_address, hashed_email, phone_number, ip_address, mobile_advertising_id, ctv_device_id, ssn, drivers_license, date_of_birth, gender, race_ethnicity, income, credit_score, purchase_history, property_records, vehicle_vin, precise_geolocation_gps, poi_visits, browsing_history, app_usage, employment_history, education, voter_records, political_affiliation, health_medical_info, criminal_records, biometric_data, inferences_segments).
   - NEVER include a data type that the text explicitly says the broker does NOT collect.

CRITICAL PROVENANCE RULE:
Every single coverage claim, every CCPA category, and every granular data type MUST cite the exact `evidence_file`, `section_id`, `section_heading`, and a short `verbatim_quote` copied EXACTLY from the provided document text so every rule can be traced back to the exact HTML section or PDF page.

Return ONLY valid JSON matching this exact schema (no markdown fences):
{
  "coverage": {
    "status": "disclosed | not_disclosed | gated | inaccessible | unknown",
    "summary": "concise 1-2 sentence summary",
    "claims": [
      {
        "metric_type": "consumers_profiles | households | devices_maids | location_signals_pois | attributes_segments | identifiers_reach | businesses_b2b | records_other",
        "value": "e.g. 260 million",
        "unit": "e.g. US consumer records",
        "geography": "e.g. US / global / unspecified",
        "entity_scope": "official_claim | external_claim",
        "evidence_file": "exact rel_path from header",
        "section_id": "exact sec_XX or page_XX",
        "section_heading": "exact heading from header",
        "verbatim_quote": "exact substring from that section (<=300 chars)"
      }
    ]
  },
  "data_types": {
    "brokered": {
      "ccpa_items": [
        {
          "code": "one of the 12 canonical CCPA codes",
          "evidence_file": "exact rel_path",
          "section_id": "exact sec_XX or page_XX",
          "section_heading": "exact heading",
          "verbatim_quote": "exact substring from that section"
        }
      ],
      "granular_items": [
        {
          "field": "snake_case_field_name",
          "ccpa_code": "one of the 12 canonical CCPA codes",
          "evidence_file": "exact rel_path",
          "section_id": "exact sec_XX or page_XX",
          "section_heading": "exact heading",
          "verbatim_quote": "exact substring from that section"
        }
      ]
    },
    "website_visitor": {
      "ccpa_items": [],
      "granular_items": []
    }
  },
  "external_findings": [
    {
      "evidence_file": "exact rel_path of external file",
      "findings_coverage": "short summary or empty",
      "findings_data_types": "short summary or empty"
    }
  ],
  "audit_notes": "short note on any ambiguity, subsidiary scope, or conflict between official policy and external reporting"
}
"""


def _load_dotenv() -> None:
    if not ENV_FILE.exists():
        return
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip("\"'")
        if k and k not in os.environ:
            os.environ[k] = v


def build_sectioned_corpus(
    rec: dict[str, Any], max_chars_per_file: int = 24000, max_total_chars: int = 95000
) -> tuple[str, dict[tuple[str, str], dict[str, Any]]]:
    """Read archived local HTML/PDF files for a broker and build:
      1) A structured prompt corpus with explicit FILE + SECTION headers
      2) A lookup index `(rel_path, section_id) -> section_metadata` for automated quote verification
    """
    section_index: dict[tuple[str, str], dict[str, Any]] = {}
    parts: list[str] = []

    parts.append(
        f"BROKER: #{rec['broker_id']} {rec['broker_name']} (DBA: {rec.get('dba') or 'None'})\n"
        f"CPPA Self-Disclosed Sensitive Flags (Yes): "
        + ", ".join(k for k, v in rec.get("cppa_self_disclosed", {}).get("flags", {}).items() if str(v).lower() == "yes")
    )
    if rec.get("additional_context"):
        parts.append(f"CPPA Registry Comments:\n{rec['additional_context'][:1500]}")

    total_chars = sum(len(p) for p in parts)
    for ev in rec.get("evidence_files", []):
        rel_path = ev["rel_path"]
        fp = REPO_ROOT / rel_path
        if not fp.exists():
            continue
        raw = fp.read_bytes()
        if ev.get("format") == "pdf":
            pages, _ = extract_pdf_pages(raw)
            _, sections = pdf_pages_to_sections(pages)
        else:
            _, sections = html_to_sections(raw)

        file_header = (
            f"\n=== FILE: {rel_path} | ROLE: {ev.get('role')} | FORMAT: {ev.get('format')} | "
            f"SHA256: {ev.get('sha256', '')[:16]} | URL: {ev.get('final_url') or ev.get('source_url')} ==="
        )
        file_buf = [file_header]
        file_chars = len(file_header)

        for sec in sections:
            sid = sec["section_id"]
            heading = sec["heading"]
            anchor = sec.get("anchor_id", "")
            pno = sec.get("page_number")
            txt = sec.get("text", "").strip()
            if not txt:
                continue

            section_index[(rel_path, sid)] = {
                "evidence_file": rel_path,
                "evidence_sha256": ev.get("sha256", ""),
                "source_url": ev.get("final_url") or ev.get("source_url", ""),
                "section_id": sid,
                "section_heading": heading,
                "anchor_id": anchor,
                "page_number": pno,
                "text": txt,
            }

            if file_chars >= max_chars_per_file or total_chars + file_chars >= max_total_chars:
                continue

            budget = min(max_chars_per_file - file_chars, max_total_chars - total_chars - file_chars)
            snippet = txt[:budget]
            anchor_str = f" | anchor: #{anchor}" if anchor else ""
            block = f"\n[{sid} | Heading: \"{heading}\"{anchor_str}]\n{snippet}"
            file_buf.append(block)
            file_chars += len(block)

        parts.append("".join(file_buf))
        total_chars += file_chars

    # Also include URL+exact_quote external sources (which do not require frozen HTML files)
    ext_quotes = [x for x in rec.get("external_sources", []) if not x.get("evidence_file") and (x.get("exact_quote") or x.get("exact_quotes"))]
    if ext_quotes:
        ext_buf = ["\n=== EXTERNAL SOURCES (URL + EXACT QUOTES ONLY) ==="]
        for idx, x in enumerate(ext_quotes, start=1):
            sid = f"ext_{idx:02d}"
            q_text = x.get("exact_quote") or "\n".join(x.get("exact_quotes") or [])
            url = x.get("url", "")
            title = x.get("title", "") or url
            section_index[(url, sid)] = {
                "evidence_file": url,
                "evidence_sha256": "",
                "source_url": url,
                "section_id": sid,
                "section_heading": title[:140],
                "anchor_id": "",
                "page_number": None,
                "text": q_text,
            }
            ext_buf.append(f'\n[{sid} | Type: {x.get("source_type")} | URL: {url} | Title: "{title}"]\n{q_text}')
        parts.append("".join(ext_buf))

    return "\n".join(parts), section_index


def _norm_ws(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip().lower()


def _verify_and_enrich_ref(
    item: dict[str, Any],
    section_index: dict[tuple[str, str], dict[str, Any]],
) -> dict[str, Any]:
    """Verify an LLM-cited (evidence_file, section_id, verbatim_quote) against frozen files on disk."""
    ev_file = (item.get("evidence_file") or "").strip()
    sec_id = (item.get("section_id") or "").strip()
    quote = (item.get("verbatim_quote") or "").strip()
    q_norm = _norm_ws(quote)

    sec_meta = section_index.get((ev_file, sec_id))
    verified = False

    # Check exact section first
    if sec_meta and q_norm:
        sec_text_norm = _norm_ws(sec_meta["text"])
        if q_norm[:80] in sec_text_norm or (len(q_norm) > 30 and q_norm[:40] in sec_text_norm):
            verified = True

    # If LLM mis-numbered the section_id, locate the true section inside the same archived file!
    if not verified and q_norm and ev_file:
        for (f_key, s_key), meta in section_index.items():
            if f_key != ev_file:
                continue
            if q_norm[:60] in _norm_ws(meta["text"]):
                sec_meta = meta
                sec_id = s_key
                verified = True
                break

    return {
        "evidence_file": ev_file,
        "evidence_sha256": sec_meta["evidence_sha256"] if sec_meta else "",
        "source_url": sec_meta["source_url"] if sec_meta else "",
        "section_id": sec_id,
        "section_heading": (sec_meta["section_heading"] if sec_meta else item.get("section_heading", ""))[:140],
        "anchor_id": sec_meta["anchor_id"] if sec_meta else "",
        "page_number": sec_meta["page_number"] if sec_meta else None,
        "verbatim_quote": quote[:450],
        "quote_verified": verified,
    }


def call_llm_api(provider: str, model: str, user_prompt: str, timeout: int = 120) -> dict[str, Any]:
    """Call OpenAI, Gemini, or Anthropic REST API using the user's own API key."""
    _load_dotenv()
    provider = provider.lower()

    if provider == "openai":
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError("Missing OPENAI_API_KEY in environment or .env")
        base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        resp = requests.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model or "gpt-4o-mini",
                "temperature": 0.0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"]
        return json.loads(content)

    if provider == "gemini":
        api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not api_key:
            raise RuntimeError("Missing GEMINI_API_KEY in environment or .env")
        mdl = model or "gemini-2.5-flash"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent?key={api_key}"
        resp = requests.post(
            url,
            headers={"Content-Type": "application/json"},
            json={
                "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                "generationConfig": {
                    "temperature": 0.0,
                    "responseMimeType": "application/json",
                },
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(text)

    if provider == "anthropic":
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            raise RuntimeError("Missing ANTHROPIC_API_KEY in environment or .env")
        resp = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
            },
            json={
                "model": model or "claude-sonnet-4-20250514",
                "max_tokens": 4096,
                "temperature": 0.0,
                "system": SYSTEM_PROMPT,
                "messages": [{"role": "user", "content": user_prompt}],
            },
            timeout=timeout,
        )
        resp.raise_for_status()
        text = resp.json()["content"][0]["text"].strip()
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.DOTALL)
        return json.loads(text)

    raise ValueError(f"Unsupported provider: {provider} (use openai, gemini, or anthropic)")


def apply_llm_result_to_broker(
    store: AuditStore | None,
    broker_id: str,
    llm_json: dict[str, Any],
    section_index: dict[tuple[str, str], dict[str, Any]],
    provider: str,
    model: str,
    use_api: bool = False,
) -> dict[str, Any]:
    """Validate provenance against frozen files and persist Stage 2 LLM output to store or live companion API."""
    if use_api:
        r = requests.get(f"{API_BASE}/api/brokers/{broker_id}", timeout=10)
        r.raise_for_status()
        rec = r.json()
    else:
        assert store is not None
        rec = store.get_broker(broker_id)
    verified_total = 0
    unverified_total = 0

    # 1. Coverage
    cov_in = llm_json.get("coverage") or {}
    claims_out = []
    for c in cov_in.get("claims") or []:
        ref = _verify_and_enrich_ref(c, section_index)
        if ref["quote_verified"]:
            verified_total += 1
        else:
            unverified_total += 1
        claims_out.append(
            {
                "metric_type": c.get("metric_type", "records_other"),
                "value": str(c.get("value", "")).strip(),
                "unit": str(c.get("unit", "")).strip(),
                "geography": str(c.get("geography", "unspecified")).strip(),
                "entity_scope": c.get("entity_scope", "official_claim"),
                **ref,
                "extraction_method": f"llm:{provider}:{model}",
            }
        )

    rec["coverage"] = {
        "status": cov_in.get("status", "unknown"),
        "summary": cov_in.get("summary", ""),
        "claims": claims_out,
    }

    # 2. Data types (brokered vs website_visitor) with per-rule evidence_map
    dt_in = llm_json.get("data_types") or {}
    dt_out: dict[str, Any] = {}
    for scope in ("brokered", "website_visitor"):
        s_in = dt_in.get(scope) or {}
        ccpa_set: set[str] = set()
        gran_set: set[str] = set()
        evidence_map: dict[str, list[dict[str, Any]]] = {}
        quotes_out: list[dict[str, Any]] = []
        seen_q: set[str] = set()

        for item in s_in.get("ccpa_items") or []:
            code = (item.get("code") or "").strip()
            if code not in CCPA_CODE_SET:
                continue
            ref = _verify_and_enrich_ref(item, section_index)
            if ref["quote_verified"]:
                verified_total += 1
            else:
                unverified_total += 1
            ccpa_set.add(code)
            evidence_map.setdefault(code, []).append(ref)
            qk = _norm_ws(ref["verbatim_quote"])[:80]
            if qk and qk not in seen_q:
                seen_q.add(qk)
                quotes_out.append(
                    {
                        "section": ref["section_heading"],
                        "section_id": ref["section_id"],
                        "anchor_id": ref["anchor_id"],
                        "page_number": ref["page_number"],
                        "quote": ref["verbatim_quote"],
                        "ccpa_categories": [code],
                        "granular_types": [],
                        "evidence_file": ref["evidence_file"],
                        "evidence_sha256": ref["evidence_sha256"],
                        "source_url": ref["source_url"],
                        "quote_verified": ref["quote_verified"],
                    }
                )

        for item in s_in.get("granular_items") or []:
            field = re.sub(r"\s+", "_", (item.get("field") or "").strip().lower())
            if not field:
                continue
            ccpa_code = (item.get("ccpa_code") or "").strip()
            ref = _verify_and_enrich_ref(item, section_index)
            if ref["quote_verified"]:
                verified_total += 1
            else:
                unverified_total += 1
            gran_set.add(field)
            evidence_map.setdefault(field, []).append(ref)
            if ccpa_code in CCPA_CODE_SET:
                ccpa_set.add(ccpa_code)
                evidence_map.setdefault(ccpa_code, []).append(ref)

        dt_out[scope] = {
            "ccpa_categories": sorted(ccpa_set),
            "granular_types": sorted(gran_set),
            "quotes": quotes_out,
            "evidence_map": evidence_map,
        }

    rec["data_types"] = dt_out

    # 3. External source findings enrichment
    ext_findings = {x.get("evidence_file"): x for x in (llm_json.get("external_findings") or []) if x.get("evidence_file")}
    for ext in rec.get("external_sources", []):
        ef = ext.get("evidence_file")
        if ef and ef in ext_findings:
            if ext_findings[ef].get("findings_coverage"):
                ext["findings_coverage"] = ext_findings[ef]["findings_coverage"]
            if ext_findings[ef].get("findings_data_types"):
                ext["findings_data_types"] = ext_findings[ef]["findings_data_types"]

    # 4. Notes & audit metadata
    llm_note = (llm_json.get("audit_notes") or "").strip()
    if llm_note:
        rec["notes"] = llm_note
    rec["llm_extraction"] = {
        "status": "analyzed",
        "completed": True,
        "provider": provider,
        "model": model,
        "verified_quotes": verified_total,
        "unverified_quotes": unverified_total,
        "error": "",
        "extracted_at_utc": utc_now_iso(),
    }

    return _save_patch_safely(
        store,
        broker_id,
        {
            "coverage": rec["coverage"],
            "data_types": rec["data_types"],
            "external_sources": rec["external_sources"],
            "notes": rec["notes"],
            "llm_extraction": rec["llm_extraction"],
        },
        use_api=use_api,
    )


def main(argv: list[str] | None = None) -> int:
    _load_dotenv()
    parser = argparse.ArgumentParser(description="Stage 2 Offline LLM Extractor with Section-Level Provenance")
    parser.add_argument(
        "--provider",
        default=os.environ.get("LLM_PROVIDER", "gemini"),
        choices=["openai", "gemini", "anthropic"],
        help="LLM provider (default from LLM_PROVIDER env or 'gemini')",
    )
    parser.add_argument(
        "--model",
        default=os.environ.get("LLM_MODEL", ""),
        help="Model name (defaults: gpt-4o-mini / gemini-2.5-flash / claude-sonnet-4-20250514)",
    )
    parser.add_argument("--ids", nargs="*", help="Specific Broker IDs to process")
    parser.add_argument("--all", action="store_true", help="Process all brokers with archived evidence")
    parser.add_argument("--resume", action="store_true", help="Skip brokers already extracted by LLM")
    parser.add_argument("--force", action="store_true", help="Re-run even if already extracted")
    parser.add_argument("--dry-run", action="store_true", help="Inspect sectioned corpus & token estimate without calling API")
    args = parser.parse_args(argv)

    use_api = _companion_server_live()
    store = None if use_api else AuditStore()

    if use_api:
        all_brokers_meta = requests.get(f"{API_BASE}/api/brokers", timeout=10).json().get("brokers", [])
        all_ids = [str(b["broker_id"]) for b in all_brokers_meta]
    else:
        assert store is not None
        all_ids = [b["broker_id"] for b in store.list_brokers()]

    if args.ids:
        targets = [str(i) for i in args.ids]
    elif args.all:
        targets = all_ids
    else:
        parser.print_help()
        return 1

    print(f"Stage 2 LLM Extractor | provider={args.provider} | model={args.model or 'default'} | live_api={use_api}")

    for bid in targets:
        if use_api:
            r = requests.get(f"{API_BASE}/api/brokers/{bid}", timeout=10)
            rec = r.json() if r.status_code == 200 else None
        else:
            assert store is not None
            rec = store.get_broker(bid)
        if not rec or not rec.get("evidence_files"):
            print(f"[SKIP] {bid}: no archived evidence files yet (run Stage 1 precollect first)")
            continue
        if args.resume and not args.force and (rec.get("llm_extraction") or {}).get("completed"):
            print(f"[SKIP] {bid} ({rec['broker_name']}): already LLM-extracted")
            continue

        corpus, sec_index = build_sectioned_corpus(rec)
        est_tokens = len(corpus) // 4
        print(
            f"\n=== Stage 2 LLM [{bid}] {rec['broker_name']} | files={len(rec['evidence_files'])} | "
            f"indexed_sections={len(sec_index)} | ~{est_tokens} input tokens ==="
        )
        if args.dry_run:
            sample_keys = list(sec_index.keys())[:8]
            for f_path, sid in sample_keys:
                meta = sec_index[(f_path, sid)]
                print(
                    f"  - {Path(f_path).name} :: [{sid}] \"{meta['section_heading']}\" "
                    f"(anchor={meta['anchor_id'] or '-'}, page={meta['page_number'] or '-'}, len={len(meta['text'])})"
                )
            continue

        try:
            llm_json = call_llm_api(args.provider, args.model, corpus)
            updated = apply_llm_result_to_broker(
                store,
                bid,
                llm_json,
                sec_index,
                provider=args.provider,
                model=args.model or "default",
                use_api=use_api,
            )
            meta = updated.get("llm_extraction") or {}
            print(
                f"  [OK] coverage={updated['coverage']['status']} ({len(updated['coverage']['claims'])} claims) | "
                f"brokered_ccpa={len(updated['data_types']['brokered']['ccpa_categories'])} | "
                f"brokered_gran={len(updated['data_types']['brokered']['granular_types'])} | "
                f"verified_quotes={meta.get('verified_quotes', 0)} / unverified={meta.get('unverified_quotes', 0)}"
            )
        except Exception as exc:
            print(f"  [ERROR] {bid}: {exc}", file=sys.stderr)
            _save_patch_safely(
                store,
                bid,
                {
                    "llm_extraction": {
                        "status": "failed",
                        "completed": False,
                        "provider": args.provider,
                        "model": args.model or "default",
                        "verified_quotes": 0,
                        "unverified_quotes": 0,
                        "error": str(exc)[:300],
                        "extracted_at_utc": utc_now_iso(),
                    }
                },
                use_api=use_api,
            )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
