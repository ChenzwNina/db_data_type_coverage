"""Resolve canonical external URLs, extract 100% verbatim exact quotes (NO HTML freezing),
and safely push ONLY `external_sources` through the live companion server API (127.0.0.1:8765)
so concurrent Chrome Extension manual work is never overwritten.

Usage:
  .venv/bin/python -m backend.ingest_external_quotes --input scratch/external_candidates.json
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from .archiver import BROWSER_UA, detect_anti_bot_or_error
from .extractor import COVERAGE_NUM_UNIT_RE, GRANULAR_RULES, clean_sentence
from .storage import OUTPUT_DIR, AuditStore

API_BASE = "http://127.0.0.1:8765"

# Curated high-priority external source domains (regulators, investigative media/NGOs, data marketplaces, academic)
HIGH_PRIORITY_DOMAINS = {
    # Regulators & Government
    "ftc.gov": "external_regulator",
    "cppa.ca.gov": "external_regulator",
    "oag.ca.gov": "external_regulator",
    "consumerfinance.gov": "external_regulator",
    "senate.gov": "external_regulator",
    "congress.gov": "external_regulator",
    "house.gov": "external_regulator",
    "gao.gov": "external_regulator",
    "justice.gov": "external_regulator",
    "fcc.gov": "external_regulator",
    "sec.gov": "external_regulator",
    "texasattorneygeneral.gov": "external_regulator",
    "ag.ny.gov": "external_regulator",
    "ago.vermont.gov": "external_regulator",
    "ico.org.uk": "external_regulator",
    "cnil.fr": "external_regulator",
    # Investigative Media, Privacy NGOs & Industry Reporting
    "eff.org": "external_media",
    "themarkup.org": "external_media",
    "404media.co": "external_media",
    "wired.com": "external_media",
    "vice.com": "external_media",
    "consumerreports.org": "external_media",
    "privacyrights.org": "external_media",
    "propublica.org": "external_media",
    "epic.org": "external_media",
    "aclu.org": "external_media",
    "cdt.org": "external_media",
    "nytimes.com": "external_media",
    "wsj.com": "external_media",
    "washingtonpost.com": "external_media",
    "reuters.com": "external_media",
    "apnews.com": "external_media",
    "bloomberg.com": "external_media",
    "forbes.com": "external_media",
    "techcrunch.com": "external_media",
    "arstechnica.com": "external_media",
    "theverge.com": "external_media",
    "adexchanger.com": "external_media",
    "digiday.com": "external_media",
    "adweek.com": "external_media",
    "therecord.media": "external_media",
    "krebsonsecurity.com": "external_media",
    "bleepingcomputer.com": "external_media",
    "cybernews.com": "external_media",
    "iapp.org": "external_media",
    # Third-party Data Marketplaces
    "datarade.ai": "external_marketplace",
    "aws.amazon.com": "external_marketplace",
    "snowflake.com": "external_marketplace",
    "databricks.com": "external_marketplace",
    "liveramp.com": "external_marketplace",
    "narrative.io": "external_marketplace",
    "neudata.co": "external_marketplace",
    "eaglealpha.com": "external_marketplace",
    "battlefin.com": "external_marketplace",
    # Academic / Research
    "arxiv.org": "external_academic",
    "usenix.org": "external_academic",
    "ieee.org": "external_academic",
    "acm.org": "external_academic",
    "ssrn.com": "external_academic",
    "duke.edu": "external_academic",
    "stanford.edu": "external_academic",
    "berkeley.edu": "external_academic",
    "mit.edu": "external_academic",
    "harvard.edu": "external_academic",
    "cmu.edu": "external_academic",
    "iccl.ie": "external_academic",
}

LOW_PRIORITY_BLACKLIST = (
    "incogni.com",
    "joindeleteme.com",
    "optery.com",
    "kanary.com",
    "easyoptouts.com",
    "privacybee.com",
    "aura.com",
    "crunchbase.com",
    "zoominfo.com",
    "pitchbook.com",
    "linkedin.com",
    "facebook.com",
    "twitter.com",
    "x.com",
    "wikipedia.org",
)


def _match_high_priority(host: str) -> str | None:
    h = host.lower().split(":")[0].removeprefix("www.")
    for bad in LOW_PRIORITY_BLACKLIST:
        if h == bad or h.endswith("." + bad):
            return None
    for dom, stype in HIGH_PRIORITY_DOMAINS.items():
        if h == dom or h.endswith("." + dom):
            return stype
    if h.endswith(".gov") or h.endswith(".edu"):
        return "external_regulator" if h.endswith(".gov") else "external_academic"
    return None


def _broker_name_tokens(broker_name: str, dba: str = "") -> list[str]:
    clean = re.sub(
        r",?\s*\b(Inc\.?|LLC|Ltd\.?|Corp\.?|Corporation|L\.?L\.?C\.?|Pvt\.?\s*Ltd\.?|GmbH|SAS|Pte\.?\s*Ltd\.?|FL\s+Inc\.?|Group|HoldCo|Media|Technologies|Solutions|Data|Analytics|Global|US|USA)\b",
        "",
        broker_name,
        flags=re.IGNORECASE,
    ).strip(" ,.")
    tokens = []
    if len(clean) >= 3:
        tokens.append(clean.lower())
    for part in re.split(r"[;,/]+", dba or ""):
        p = part.strip().lower()
        p = re.sub(r"\.(com|net|io|co|ai|tv)$", "", p)
        if len(p) >= 3 and p not in tokens:
            tokens.append(p)
    # Also add first significant word if >= 5 chars
    first = (clean.split()[0].lower() if clean.split() else "")
    if len(first) >= 5 and first not in tokens:
        tokens.append(first)
    return tokens


def extract_verbatim_external_quotes(
    html_text: str,
    broker_name: str,
    dba: str = "",
) -> dict[str, Any]:
    """Extract 100% verbatim sentences from an external article/marketplace page mentioning
    the broker's coverage scale or data types collected."""
    soup = BeautifulSoup(html_text, "lxml")
    title = clean_sentence(soup.title.string) if soup.title and soup.title.string else ""
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header"]):
        tag.decompose()

    # Collect clean paragraph/list/table sentences
    blocks: list[str] = []
    for el in soup.find_all(["p", "li", "td", "dd", "blockquote", "h2", "h3"]):
        if el.find_parent(["p", "li", "td", "dd"]):
            continue
        t = clean_sentence(el.get_text(" ", strip=True))
        if 25 <= len(t) <= 800:
            blocks.append(t)

    full_text = "\n".join(blocks)
    if len(full_text) < 200:
        full_text = clean_sentence(soup.get_text(" ", strip=True))

    sentences = [clean_sentence(s) for s in re.split(r"(?<=[.!?])\s+|\n+", full_text) if 25 <= len(s.strip()) <= 520]
    tokens = _broker_name_tokens(broker_name, dba)

    cov_quotes: list[str] = []
    dt_quotes: list[str] = []
    cov_findings: list[str] = []
    dt_fields: set[str] = set()

    # Score every sentence for relevance: mentions broker + coverage or data types
    scored_cov: list[tuple[int, str, str]] = []
    scored_dt: list[tuple[int, str, list[str]]] = []

    for sent in sentences:
        s_low = sent.lower()
        mentions_broker = any(tok in s_low for tok in tokens)

        # Coverage check
        cov_matches = list(COVERAGE_NUM_UNIT_RE.finditer(sent))
        if cov_matches:
            # Skip tiny numbers or noise
            valid = []
            for m in cov_matches:
                val = clean_sentence(m.group("value"))
                unit = clean_sentence(m.group("unit"))
                if re.search(r"(?:million|billion|trillion|thousand|[MBK]\b|%|\+)", val, re.IGNORECASE):
                    valid.append(f"{val} {unit}")
            if valid:
                score = (10 if mentions_broker else 2) + len(valid)
                scored_cov.append((score, sent, "; ".join(valid[:3])))

        # Data type check
        matched_fields = []
        for gran_tag, _, pat in GRANULAR_RULES:
            if re.search(pat, sent, re.IGNORECASE):
                matched_fields.append(gran_tag)
        if matched_fields:
            score = (10 if mentions_broker else 1) + min(len(matched_fields), 5)
            if score >= 3:
                scored_dt.append((score, sent, matched_fields))

    scored_cov.sort(key=lambda x: -x[0])
    scored_dt.sort(key=lambda x: -x[0])

    seen = set()
    for score, sent, brief in scored_cov[:3]:
        if sent[:80].lower() not in seen:
            seen.add(sent[:80].lower())
            cov_quotes.append(sent)
            cov_findings.append(brief)

    for score, sent, fields in scored_dt[:3]:
        if sent[:80].lower() not in seen:
            seen.add(sent[:80].lower())
            dt_quotes.append(sent)
            dt_fields.update(fields)

    # Also grab 1 general broker-mentioning sentence if neither coverage nor dt matched specifically
    if not cov_quotes and not dt_quotes:
        for sent in sentences:
            if any(tok in sent.lower() for tok in tokens) and re.search(
                r"(?:data|location|consumer|broker|privacy|collect|sell|track|record|profile|advertis|device|dataset)",
                sent,
                re.IGNORECASE,
            ):
                dt_quotes.append(sent)
                break

    all_quotes = cov_quotes + [q for q in dt_quotes if q not in cov_quotes]
    return {
        "title": title,
        "exact_quote": "\n".join(all_quotes[:4]),
        "coverage_quotes": cov_quotes,
        "data_type_quotes": dt_quotes,
        "findings_coverage": "; ".join(cov_findings[:3]),
        "findings_data_types": ", ".join(sorted(dt_fields)[:12]),
        "broker_mentioned": any(tok in full_text.lower() for tok in tokens),
    }


def fetch_and_quote_external(
    broker_id: str,
    broker_name: str,
    dba: str,
    own_hosts: set[str],
    candidate: dict[str, Any],
) -> dict[str, Any] | None:
    """Resolve URL -> filter high-priority -> fetch text lightly (NO HTML saved) -> extract exact quotes."""
    raw_url = (candidate.get("url") or "").strip()
    if not raw_url:
        return None

    final_url = raw_url
    html_text = ""
    status_code = None
    blocked_reason = ""

    try:
        resp = requests.get(
            raw_url,
            headers={
                "User-Agent": BROWSER_UA,
                "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
            timeout=20,
            allow_redirects=True,
        )
        final_url = resp.url
        status_code = resp.status_code
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if status_code >= 400:
            blocked_reason = f"http_{status_code}"
        elif "pdf" in ctype or resp.content[:4] == b"%PDF":
            from .archiver import extract_pdf_text

            pdf_txt, pdf_title = extract_pdf_text(resp.content)
            html_text = f"<html><head><title>{pdf_title}</title></head><body><p>" + "</p><p>".join(
                pdf_txt.splitlines()
            ) + "</p></body></html>"
        else:
            html_text = resp.text
    except Exception as exc:
        blocked_reason = f"fetch_error:{str(exc)[:80]}"

    host = urlparse(final_url).netloc.lower().removeprefix("www.")
    # Never classify the broker's own website as an external source!
    if any(host == oh or host.endswith("." + oh) for oh in own_hosts if oh):
        return None

    inferred_type = _match_high_priority(host)
    if not inferred_type:
        return None

    source_type = candidate.get("source_type") or inferred_type
    if source_type not in ("external_regulator", "external_media", "external_marketplace", "external_academic"):
        source_type = inferred_type

    if not blocked_reason and html_text:
        blocked_reason = detect_anti_bot_or_error(html_text, http_status=status_code)

    if blocked_reason:
        arch_status = "paywalled" if any(k in host for k in ("wsj.com", "nytimes.com", "bloomberg.com", "washingtonpost.com", "adexchanger.com", "digiday.com", "adweek.com")) else "blocked"
        return {
            "source_type": source_type,
            "title": candidate.get("title") or final_url,
            "url": final_url,
            "publisher": host,
            "archive_status": arch_status,
            "evidence_file": "",
            "exact_quote": "",
            "findings_coverage": candidate.get("coverage_hint", ""),
            "findings_data_types": candidate.get("data_types_hint", ""),
            "notes": f"URL verified ({arch_status}: {blocked_reason}); open in browser if exact quote needed.",
        }

    ext = extract_verbatim_external_quotes(html_text, broker_name, dba)
    # Require that the article actually mentions the broker OR is a dedicated marketplace listing
    if not ext["broker_mentioned"] and source_type != "external_marketplace":
        return None

    return {
        "source_type": source_type,
        "title": ext["title"] or candidate.get("title") or final_url,
        "url": final_url,
        "publisher": host,
        "archive_status": "url_quote_only",
        "evidence_file": "",
        "exact_quote": ext["exact_quote"],
        "coverage_quotes": ext["coverage_quotes"],
        "data_type_quotes": ext["data_type_quotes"],
        "findings_coverage": ext["findings_coverage"] or candidate.get("coverage_hint", ""),
        "findings_data_types": ext["findings_data_types"] or candidate.get("data_types_hint", ""),
        "notes": candidate.get("notes", ""),
    }


def _server_is_up() -> bool:
    try:
        r = requests.get(f"{API_BASE}/api/health", timeout=2)
        return r.status_code == 200
    except Exception:
        return False


def push_external_sources_safely(broker_id: str, new_entries: list[dict[str, Any]], use_api: bool, store: AuditStore | None) -> int:
    """Merge new external_sources entries without touching any other fields (safe while Chrome Extension is active!)."""
    if not new_entries:
        return 0
    if use_api:
        r = requests.get(f"{API_BASE}/api/brokers/{broker_id}", timeout=10)
        r.raise_for_status()
        rec = r.json()
    else:
        assert store is not None
        rec = store.get_broker(broker_id)
        if not rec:
            return 0

    existing = list(rec.get("external_sources") or [])
    by_url = {(x.get("url") or "").rstrip("/").lower(): idx for idx, x in enumerate(existing)}
    added = 0
    for entry in new_entries:
        key = (entry.get("url") or "").rstrip("/").lower()
        if not key:
            continue
        if key in by_url:
            # Enrich existing entry with exact_quote if it didn't have one yet
            idx = by_url[key]
            if not existing[idx].get("exact_quote") and entry.get("exact_quote"):
                existing[idx]["exact_quote"] = entry["exact_quote"]
                existing[idx]["coverage_quotes"] = entry.get("coverage_quotes", [])
                existing[idx]["data_type_quotes"] = entry.get("data_type_quotes", [])
                added += 1
        else:
            existing.append(entry)
            by_url[key] = len(existing) - 1
            added += 1

    if added > 0:
        if use_api:
            put_r = requests.put(
                f"{API_BASE}/api/brokers/{broker_id}",
                json={"external_sources": existing},
                timeout=10,
            )
            put_r.raise_for_status()
        else:
            assert store is not None
            store.update_broker(broker_id, {"external_sources": existing})
    return added


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify external URLs, extract verbatim quotes (no HTML freeze), and push via companion API")
    parser.add_argument("--input", required=True, help="JSON file mapping broker_id -> list of candidate external sources")
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args(argv)

    data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    use_api = _server_is_up()
    store = None if use_api else AuditStore()
    print(f"Companion API live={use_api} | Processing {len(data)} brokers with {args.workers} workers...", flush=True)

    # Load seed hosts from CSV so we never misclassify own websites as external
    from .schema import load_registry_csv

    seeds_by_id = {b["broker_id"]: b for b in load_registry_csv("data/california_data_broker_registry_2026.csv")}

    def _proc_broker(bid: str, cands: list[dict[str, Any]]) -> tuple[str, int, int]:
        seed = seeds_by_id.get(str(bid))
        if not seed:
            return bid, 0, 0
        own_hosts = {urlparse(s["url"]).netloc.lower().removeprefix("www.") for s in seed["seed_urls"]}
        results = []
        seen_canon = set()
        for c in cands[:6]:
            res = fetch_and_quote_external(bid, seed["broker_name"], seed.get("dba", ""), own_hosts, c)
            if not res:
                continue
            k = res["url"].rstrip("/").lower()
            if k in seen_canon:
                continue
            seen_canon.add(k)
            results.append(res)
            if len(results) >= 3:
                break
        saved = push_external_sources_safely(bid, results, use_api=use_api, store=store)
        quoted = sum(1 for r in results if r.get("exact_quote"))
        return bid, saved, quoted

    total_saved = 0
    total_quoted = 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = [pool.submit(_proc_broker, str(bid), cands) for bid, cands in data.items()]
        for fut in as_completed(futs):
            bid, saved, quoted = fut.result()
            total_saved += saved
            total_quoted += quoted
            if saved:
                print(f"  [{bid}] +{saved} external sources ({quoted} with verbatim quotes)", flush=True)

    print(f"\nDONE: Added/updated {total_saved} external source entries ({total_quoted} with verbatim exact quotes).", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
