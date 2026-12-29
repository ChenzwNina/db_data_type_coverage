"""Scan all archived official HTML files for unarchived privacy/data-catalog PDF links
(including CDN/HubSpot/S3 hosted PDFs) and archive them verbatim via the live companion API
(127.0.0.1:8765) so concurrent Chrome Extension work is never overwritten.

Usage:
  .venv/bin/python -m backend.backfill_embedded_pdfs --dry-run
  .venv/bin/python -m backend.backfill_embedded_pdfs
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from .archiver import archive_url, extract_pdf_pages
from .extractor import analyze_document
from .precollect import _merge_extraction_into_record, _summarize_coverage
from .storage import EVIDENCE_DIR, REPO_ROOT, AuditStore

API_BASE = "http://127.0.0.1:8765"

# Exclude third-party government/regulatory/big-tech/industry-org reference PDFs that are not the broker's own docs
EXCLUDED_THIRD_PARTY_HOSTS = (
    ".gov",
    ".edu",
    "google.com",
    "services.google.com",
    "apple.com",
    "microsoft.com",
    "adobe.com",
    "facebook.com",
    "meta.com",
    "aboutads.info",
    "networkadvertising.org",
    "iab.com",
    "iabtechlab.com",
    "ftc.gov",
    "cppa.ca.gov",
    "oag.ca.gov",
    "edpb.europa.eu",
    "europa.eu",
    "ico.org.uk",
    "doj.state.or.us",
)

RELEVANT_PDF_RE = re.compile(
    r"(?:privacy|ccpa|cpra|california|state-?specific|notice|data-?dictionary|data-?catalog|data-?partners|data-?providers|data-?processing|dpa|metrics|consumer|broker|platform-?privacy|website-?privacy|addendum|service-?provider-?list)",
    re.IGNORECASE,
)

SKIP_PDF_RE = re.compile(
    r"(?:soc\s*2|hitrust|authorized-?agent|designation-?form|creative-?policy|unsubscribe-?landing|terms-?of-?service|termsofservice|careers|press-?release|case-?study|brochure)",
    re.IGNORECASE,
)


def _is_excluded_host(host: str) -> bool:
    h = host.lower().split(":")[0]
    for bad in EXCLUDED_THIRD_PARTY_HOSTS:
        if bad.startswith("."):
            if h.endswith(bad):
                return True
        elif h == bad or h.endswith("." + bad):
            return True
    return False


def _classify_pdf_role(url: str, anchor: str) -> tuple[str, str]:
    combined = f"{url} {anchor}".lower()
    if re.search(r"dictionary|catalog|partners|providers|coverage|dataset|schema|metrics", combined):
        return "official_coverage", "embedded_data_pdf"
    return "official_privacy", "embedded_privacy_pdf"


def discover_unarchived_pdfs() -> list[dict[str, Any]]:
    """Scan all archived official HTML files across evidence/*/manifest.json for relevant unarchived PDFs."""
    tasks: list[dict[str, Any]] = []
    for mf in sorted(EVIDENCE_DIR.glob("*/manifest.json")):
        m = json.loads(mf.read_text(encoding="utf-8"))
        bid = str(m["broker_id"])
        bname = m["broker_name"]
        existing_urls = {(e.get("source_url") or "").rstrip("/").lower() for e in m.get("evidence_files", [])}
        existing_urls |= {(e.get("final_url") or "").rstrip("/").lower() for e in m.get("evidence_files", [])}

        seen_for_broker: set[str] = set()
        for ev in m.get("evidence_files", []):
            if ev.get("format") != "html" or (ev.get("role") or "").startswith("external_"):
                continue
            fp = REPO_ROOT / ev["rel_path"]
            if not fp.exists():
                continue
            soup = BeautifulSoup(fp.read_bytes(), "lxml")
            base = ev.get("final_url") or ev.get("source_url") or ""
            for a in soup.find_all("a", href=True):
                href = (a.get("href") or "").strip()
                if ".pdf" not in href.lower():
                    continue
                full = urljoin(base, href).split("#")[0]
                p = urlparse(full)
                if p.scheme not in ("http", "https") or not p.path.lower().endswith(".pdf"):
                    continue
                norm = full.rstrip("/").lower()
                if norm in existing_urls or norm in seen_for_broker:
                    continue
                if _is_excluded_host(p.netloc):
                    continue
                anchor = " ".join(a.get_text(" ", strip=True).split())
                combined = f"{full} {anchor}"
                if not RELEVANT_PDF_RE.search(combined):
                    continue
                if SKIP_PDF_RE.search(combined):
                    continue
                seen_for_broker.add(norm)
                role, label = _classify_pdf_role(full, anchor)
                tasks.append(
                    {
                        "broker_id": bid,
                        "broker_name": bname,
                        "url": full,
                        "role": role,
                        "label": label,
                        "anchor": anchor[:100],
                        "found_in_html": ev["file_name"],
                    }
                )
    return tasks


def _server_is_up() -> bool:
    try:
        return requests.get(f"{API_BASE}/api/health", timeout=2).status_code == 200
    except Exception:
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backfill unarchived embedded privacy/data PDFs discovered inside archived HTMLs")
    parser.add_argument("--dry-run", action="store_true", help="Only list PDFs to download without fetching")
    args = parser.parse_args(argv)

    tasks = discover_unarchived_pdfs()
    print(f"Found {len(tasks)} relevant unarchived embedded PDFs across archived official HTMLs:")
    for t in tasks:
        print(f"  [{t['broker_id']}] {t['broker_name']} | {t['role']} | \"{t['anchor']}\" <- {t['found_in_html']}\n      {t['url']}")

    if args.dry_run or not tasks:
        return 0

    use_api = _server_is_up()
    store = None if use_api else AuditStore()
    print(f"\nDownloading via Companion API (live={use_api})...", flush=True)

    ok_cnt = 0
    fail_cnt = 0
    for t in tasks:
        bid = t["broker_id"]
        url = t["url"]
        note = f"Embedded PDF discovered in {t['found_in_html']} (anchor: {t['anchor']})"
        if use_api:
            try:
                r = requests.post(
                    f"{API_BASE}/api/brokers/{bid}/evidence/url",
                    json={
                        "url": url,
                        "role": t["role"],
                        "label": t["label"],
                        "notes": note,
                        "auto_merge": True,
                    },
                    timeout=60,
                )
                data = r.json() if r.content else {}
                if r.status_code == 200 and data.get("ok"):
                    ev = data["evidence"]
                    print(f"  [SAVED] [{bid}] {ev['file_name']} ({ev['size_bytes']//1024} KB) <- {url}", flush=True)
                    ok_cnt += 1
                else:
                    print(f"  [FAIL]  [{bid}] {url} -> {data.get('blocked_reason') or data.get('error') or r.status_code}", flush=True)
                    fail_cnt += 1
            except Exception as exc:
                print(f"  [ERROR] [{bid}] {url} -> {exc}", flush=True)
                fail_cnt += 1
        else:
            assert store is not None
            cap = archive_url(url)
            if not cap.ok:
                print(f"  [FAIL]  [{bid}] {url} -> {cap.blocked_reason or cap.error}", flush=True)
                fail_cnt += 1
                continue
            ev = store.save_evidence(
                broker_id=bid,
                content_bytes=cap.content_bytes,
                ext=cap.ext,
                role=t["role"],
                source_url=url,
                final_url=cap.final_url,
                http_status=cap.http_status,
                title=cap.title,
                capture_method=cap.capture_method,
                label=t["label"],
                notes=note,
            )
            rec = store.get_broker(bid)
            pages = extract_pdf_pages(cap.content_bytes)[0] if cap.ext == "pdf" else None
            analysis = analyze_document(
                pdf_pages=pages,
                raw_text=cap.extracted_text,
                is_html=False,
                page_role=t["role"],
                evidence_file=ev["rel_path"],
                evidence_sha256=ev["sha256"],
                source_url=cap.final_url or url,
            )
            _merge_extraction_into_record(rec, analysis)
            if rec["coverage"]["claims"]:
                _summarize_coverage(rec)
            store.update_broker(bid, {"coverage": rec["coverage"], "data_types": rec["data_types"]})
            print(f"  [SAVED] [{bid}] {ev['file_name']} ({ev['size_bytes']//1024} KB) <- {url}", flush=True)
            ok_cnt += 1

    print(f"\nDONE: {ok_cnt} embedded PDFs archived verbatim, {fail_cnt} failed.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
