"""Resumable automated pre-collection pipeline for California Data Broker Registry (2026).

Usage:
  .venv/bin/python -m backend.precollect --ids 1427 1211 1683 1382 1532
  .venv/bin/python -m backend.precollect --limit 10 --resume
  .venv/bin/python -m backend.precollect --all --resume
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import re
import sys
from typing import Any
from urllib.parse import urlparse

from .archiver import archive_url, detect_anti_bot_or_error, extract_pdf_pages, quick_probe
from .extractor import analyze_document, discover_internal_candidates
from .storage import AuditStore


def _merge_extraction_into_record(rec: dict[str, Any], analysis: dict[str, Any]) -> dict[str, int]:
    """Merge extracted coverage claims & data types into broker record without duplicates.
    Returns counts of newly added items (used for Save-on-Evidence checks).
    """
    added = {"claims": 0, "brokered_ccpa": 0, "brokered_gran": 0}

    # Merge coverage claims
    existing_claims = rec["coverage"].setdefault("claims", [])
    seen_c = {(c.get("value", "").lower(), c.get("unit", "").lower(), c.get("verbatim_quote", "")[:60].lower()) for c in existing_claims}
    for c in analysis.get("coverage_claims", []):
        k = (c.get("value", "").lower(), c.get("unit", "").lower(), c.get("verbatim_quote", "")[:60].lower())
        if k not in seen_c:
            seen_c.add(k)
            existing_claims.append(c)
            added["claims"] += 1

    # Merge data types (brokered vs website_visitor) including per-rule evidence_map
    for scope in ("brokered", "website_visitor"):
        target = rec["data_types"].setdefault(
            scope, {"ccpa_categories": [], "granular_types": [], "quotes": [], "evidence_map": {}}
        )
        src = analysis.get("data_types", {}).get(scope, {})

        before_ccpa = set(target.get("ccpa_categories", []))
        after_ccpa = sorted(before_ccpa | set(src.get("ccpa_categories", [])))
        target["ccpa_categories"] = after_ccpa
        if scope == "brokered":
            added["brokered_ccpa"] = len(after_ccpa) - len(before_ccpa)

        before_gran = set(target.get("granular_types", []))
        after_gran = sorted(before_gran | set(src.get("granular_types", [])))
        target["granular_types"] = after_gran
        if scope == "brokered":
            added["brokered_gran"] = len(after_gran) - len(before_gran)

        existing_quotes = target.setdefault("quotes", [])
        seen_q = {q.get("quote", "")[:80].lower() for q in existing_quotes}
        for q in src.get("quotes", []):
            qk = q.get("quote", "")[:80].lower()
            if qk not in seen_q:
                seen_q.add(qk)
                existing_quotes.append(q)

        ev_map = target.setdefault("evidence_map", {})
        for key, refs in (src.get("evidence_map") or {}).items():
            cur_refs = ev_map.setdefault(key, [])
            for r in refs:
                if len(cur_refs) >= 4:
                    break
                if not any(
                    x.get("evidence_file") == r.get("evidence_file")
                    and x.get("section_id") == r.get("section_id")
                    for x in cur_refs
                ):
                    cur_refs.append(r)

    return added


def _classify_seed_role(url: str, source_tag: str) -> str:
    p = urlparse(url).path.lower()
    if source_tag == "privacy_rights" or re.search(r"privacy|ccpa|cpra|legal|notice", p):
        return "official_privacy"
    if re.search(r"data|product|solution|audience|identity|coverage|about", p):
        return "official_coverage"
    return "official_homepage"


def _summarize_coverage(rec: dict[str, Any]) -> None:
    claims = rec["coverage"].get("claims", [])
    if claims:
        rec["coverage"]["status"] = "disclosed"
        top = []
        seen = set()
        for c in claims:
            s = f"{c['value']} {c['unit']}" + (f" ({c['geography']})" if c.get("geography") and c["geography"] != "unspecified" else "")
            if s.lower() not in seen:
                seen.add(s.lower())
                top.append(s)
            if len(top) >= 5:
                break
        rec["coverage"]["summary"] = "; ".join(top)
    else:
        has_official = any(not e.get("role", "").startswith("external_") for e in rec.get("evidence_files", []))
        if has_official:
            rec["coverage"]["status"] = "not_disclosed"
            rec["coverage"]["summary"] = "No explicit numeric coverage claims detected on archived official pages (verify in Side Panel)."
        elif rec.get("manual_needed"):
            rec["coverage"]["status"] = "inaccessible"
            rec["coverage"]["summary"] = "Official pages blocked or inaccessible during automated pre-collection (see manual queue)."


def _seed_label(url: str, role: str) -> str:
    p = urlparse(url)
    host = p.netloc.lower().removeprefix("www.").split(".")[0]
    role_short = role.replace("official_", "")
    return f"{host}_{role_short}"


def precollect_broker(store: AuditStore, broker_id: str, max_extra_pages: int = 3, force: bool = False) -> dict[str, Any]:
    """Run automated pre-collection for one broker:
    1) Mandatory: visit & archive EVERY seed URL from the CSV (primary, privacy_rights, comments — no truncation!).
    2) Bonus Slot A/B: archive up to `max_extra_pages` additional high-signal discovered pages (full Privacy Policy or Data/Coverage pages with new evidence).
    """
    rec = store.get_broker(broker_id)
    if not rec:
        raise ValueError(f"Unknown broker_id: {broker_id}")

    if not force and rec.get("status") in ("draft_auto", "in_review", "done"):
        print(f"[SKIP] {broker_id} ({rec['broker_name']}) already status={rec['status']}")
        return rec

    if force:
        store.clear_manual_needed(broker_id)
        rec = store.get_broker(broker_id)

    print(f"\n=== [{broker_id}] {rec['broker_name']} (DBA: {rec['dba'] or '-'}) ===")
    archived_urls: set[str] = {e.get("source_url", "").rstrip("/").lower() for e in rec.get("evidence_files", [])}
    archived_urls |= {e.get("final_url", "").rstrip("/").lower() for e in rec.get("evidence_files", [])}

    discovered_privacy: list[dict[str, Any]] = []
    discovered_coverage: list[dict[str, Any]] = []

    # Step 1 (MANDATORY): Visit EVERY deduplicated seed URL from CSV (no slicing, no skipping multi-URL cells!)
    seeds = rec.get("seed_urls", [])
    ordered_seeds: list[tuple[str, str]] = []
    # Put privacy/comment URLs first, then primary URLs, preserving ALL of them
    for s in seeds:
        if s["source"] in ("privacy_rights", "comments"):
            ordered_seeds.append((s["url"], _classify_seed_role(s["url"], s["source"])))
    for s in seeds:
        if s["source"] not in ("privacy_rights", "comments"):
            ordered_seeds.append((s["url"], _classify_seed_role(s["url"], s["source"])))

    dedup_seeds: list[tuple[str, str]] = []
    seen_s: set[str] = set()
    for u, r in ordered_seeds:
        k = u.rstrip("/").lower()
        if k not in seen_s:
            seen_s.add(k)
            dedup_seeds.append((u, r))

    print(f"  Seed URLs to visit ({len(dedup_seeds)} total): {[u for u, _ in dedup_seeds]}")

    for url, role in dedup_seeds:
        if url.rstrip("/").lower() in archived_urls:
            print(f"  -> [ALREADY ARCHIVED] {url}")
            continue
        print(f"  -> Archiving seed [{role}]: {url}")
        cap = archive_url(url)
        if not cap.ok:
            reason = cap.blocked_reason or cap.error or "capture_failed"
            print(f"     [MANUAL_NEEDED] {reason}")
            store.add_manual_needed(broker_id, url, reason=reason, role=role)
            continue

        # Discover same-domain links from HTML pages
        if cap.ext == "html" and cap.content_bytes:
            cands = discover_internal_candidates(cap.content_bytes, cap.final_url or url)
            discovered_privacy.extend(cands["privacy"])
            discovered_coverage.extend(cands["coverage"])

        ev = store.save_evidence(
            broker_id=broker_id,
            content_bytes=cap.content_bytes,
            ext=cap.ext,
            role=role,
            source_url=url,
            final_url=cap.final_url,
            http_status=cap.http_status,
            title=cap.title,
            capture_method=cap.capture_method,
            label=_seed_label(url, role),
        )
        archived_urls.add(url.rstrip("/").lower())
        archived_urls.add((cap.final_url or url).rstrip("/").lower())

        pdf_pages = extract_pdf_pages(cap.content_bytes)[0] if cap.ext == "pdf" else None
        analysis = analyze_document(
            content_bytes=cap.content_bytes if cap.ext == "html" else None,
            raw_text=cap.extracted_text if cap.ext == "pdf" else "",
            pdf_pages=pdf_pages,
            is_html=(cap.ext == "html"),
            page_role=role,
            evidence_file=ev["rel_path"],
            evidence_sha256=ev["sha256"],
            source_url=cap.final_url or url,
        )
        added = _merge_extraction_into_record(rec, analysis)
        print(
            f"     [SAVED] {ev['file_name']} ({ev['size_bytes']//1024} KB) | "
            f"+{added['claims']} coverage claims, +{added['brokered_ccpa']} CCPA, +{added['brokered_gran']} granular"
        )

    extra_count = 0

    # Step 2: Slot A fallback — if no privacy policy was archived yet, OR the archived privacy page
    # had thin CCPA coverage (<5 categories, e.g. an opt-out portal), also archive the top discovered Privacy Policy!
    has_privacy = any(
        e.get("role") == "official_privacy" for e in (store.get_broker(broker_id) or {}).get("evidence_files", [])
    )
    thin_privacy = len(rec["data_types"]["brokered"]["ccpa_categories"]) < 5
    if (not has_privacy or thin_privacy) and extra_count < max_extra_pages:
        for cand in sorted(discovered_privacy, key=lambda x: -x["score"]):
            u = cand["url"]
            if u.rstrip("/").lower() in archived_urls:
                continue
            print(f"  -> Slot A discovered privacy page: {u} (anchor={cand['anchor']!r})")
            cap = archive_url(u)
            if not cap.ok:
                store.add_manual_needed(broker_id, u, reason=cap.blocked_reason or cap.error, role="official_privacy")
                continue
            ev = store.save_evidence(
                broker_id=broker_id,
                content_bytes=cap.content_bytes,
                ext=cap.ext,
                role="official_privacy",
                source_url=u,
                final_url=cap.final_url,
                http_status=cap.http_status,
                title=cap.title,
                capture_method=cap.capture_method,
                label=_seed_label(u, "official_privacy"),
            )
            extra_count += 1
            archived_urls.add(u.rstrip("/").lower())
            archived_urls.add((cap.final_url or u).rstrip("/").lower())
            pdf_pages = extract_pdf_pages(cap.content_bytes)[0] if cap.ext == "pdf" else None
            analysis = analyze_document(
                content_bytes=cap.content_bytes if cap.ext == "html" else None,
                raw_text=cap.extracted_text if cap.ext == "pdf" else "",
                pdf_pages=pdf_pages,
                is_html=(cap.ext == "html"),
                page_role="official_privacy",
                evidence_file=ev["rel_path"],
                evidence_sha256=ev["sha256"],
                source_url=cap.final_url or u,
            )
            added = _merge_extraction_into_record(rec, analysis)
            print(
                f"     [SAVED] {ev['file_name']} ({ev['size_bytes']//1024} KB) | "
                f"+{added['claims']} coverage, +{added['brokered_ccpa']} CCPA, +{added['brokered_gran']} granular"
            )
            break

    # Step 3: Slot B (Save-on-Evidence) — probe top data/product/coverage candidates,
    # freeze ONLY if the page adds new coverage claims or >= 3 new brokered granular data types!
    seen_cov_urls: set[str] = set()
    unique_cov_cands = []
    for cand in sorted(discovered_coverage, key=lambda x: -x["score"]):
        k = cand["url"].rstrip("/").lower()
        if k not in archived_urls and k not in seen_cov_urls:
            seen_cov_urls.add(k)
            unique_cov_cands.append(cand)

    existing_gran = set(rec["data_types"]["brokered"]["granular_types"])
    for cand in unique_cov_cands[:5]:
        if extra_count >= max_extra_pages:
            break
        u = cand["url"]
        probe = quick_probe(u, timeout=15)
        if not probe.get("ok"):
            continue
        if probe.get("is_pdf"):
            print(f"  -> Slot B PDF datasheet found: {u}")
            cap = archive_url(u)
        else:
            html_str = probe["content"].decode("utf-8", errors="ignore")
            if detect_anti_bot_or_error(html_str, http_status=probe.get("status_code")):
                continue
            pre_analysis = analyze_document(
                content_bytes=probe["content"],
                is_html=True,
                page_role="official_coverage",
                evidence_file="",
                source_url=u,
            )
            new_claims = len(pre_analysis["coverage_claims"])
            new_gran = len(set(pre_analysis["data_types"]["brokered"]["granular_types"]) - existing_gran)
            if new_claims == 0 and new_gran < 3:
                print(f"  -> [SKIP no new evidence] {u}")
                continue
            print(f"  -> Slot B high-signal page (+{new_claims} claims, +{new_gran} new fields): {u}")
            cap = archive_url(u)

        if not cap.ok:
            continue
        ev = store.save_evidence(
            broker_id=broker_id,
            content_bytes=cap.content_bytes,
            ext=cap.ext,
            role="official_coverage",
            source_url=u,
            final_url=cap.final_url,
            http_status=cap.http_status,
            title=cap.title,
            capture_method=cap.capture_method,
            label=_seed_label(u, "official_coverage"),
        )
        extra_count += 1
        archived_urls.add(u.rstrip("/").lower())
        pdf_pages = extract_pdf_pages(cap.content_bytes)[0] if cap.ext == "pdf" else None
        analysis = analyze_document(
            content_bytes=cap.content_bytes if cap.ext == "html" else None,
            raw_text=cap.extracted_text if cap.ext == "pdf" else "",
            pdf_pages=pdf_pages,
            is_html=(cap.ext == "html"),
            page_role="official_coverage",
            evidence_file=ev["rel_path"],
            evidence_sha256=ev["sha256"],
            source_url=cap.final_url or u,
        )
        added = _merge_extraction_into_record(rec, analysis)
        existing_gran = set(rec["data_types"]["brokered"]["granular_types"])
        print(
            f"     [SAVED] {ev['file_name']} ({ev['size_bytes']//1024} KB) | "
            f"+{added['claims']} coverage, +{added['brokered_ccpa']} CCPA, +{added['brokered_gran']} granular"
        )

    # Refresh latest evidence_files & manual_needed saved during this run
    latest = store.get_broker(broker_id)
    rec["evidence_files"] = latest["evidence_files"]
    rec["manual_needed"] = latest["manual_needed"]

    # Finalize broker status
    _summarize_coverage(rec)
    if rec.get("manual_needed"):
        rec["status"] = "needs_manual"
    else:
        rec["status"] = "draft_auto"

    store.update_broker(
        broker_id,
        {
            "status": rec["status"],
            "coverage": rec["coverage"],
            "data_types": rec["data_types"],
        },
    )
    print(
        f"=== DONE [{broker_id}] status={rec['status']} | coverage={rec['coverage']['status']} ({len(rec['coverage']['claims'])} claims) | "
        f"brokered_ccpa={len(rec['data_types']['brokered']['ccpa_categories'])} | evidence={len(rec['evidence_files'])} | manual={len(rec['manual_needed'])} ==="
    )
    return rec


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Resumable pre-collection pipeline for 2026 CA Data Broker Registry")
    parser.add_argument("--ids", nargs="*", help="Specific Broker IDs to process")
    parser.add_argument("--limit", type=int, default=0, help="Process up to N brokers")
    parser.add_argument("--all", action="store_true", help="Process all 116 brokers")
    parser.add_argument("--resume", action="store_true", help="Skip brokers already processed (draft_auto/in_review/done)")
    parser.add_argument("--force", action="store_true", help="Re-process even if already processed")
    parser.add_argument("--max-extra-pages", type=int, default=3, help="Max extra discovered pages beyond all CSV seed URLs (default 3)")
    parser.add_argument("--workers", type=int, default=1, help="Number of concurrent broker workers (default 1, recommended 3)")
    args = parser.parse_args(argv)

    store = AuditStore()
    if args.ids:
        target_ids = [str(i) for i in args.ids]
    elif args.all:
        brokers = store.list_brokers()
        if args.resume and not args.force:
            brokers = [b for b in brokers if b.get("status") in ("pending",)]
        target_ids = [b["broker_id"] for b in brokers]
    elif args.limit > 0:
        brokers = store.list_brokers()
        if args.resume and not args.force:
            brokers = [b for b in brokers if b.get("status") in ("pending",)]
        target_ids = [b["broker_id"] for b in brokers[: args.limit]]
    else:
        parser.print_help()
        return 1

    print(f"Starting Stage 1 pre-collection for {len(target_ids)} brokers (workers={args.workers}, max_extra_pages={args.max_extra_pages})", flush=True)

    def _run_one(bid: str) -> str:
        try:
            precollect_broker(store, bid, max_extra_pages=args.max_extra_pages, force=args.force)
            return f"ok:{bid}"
        except Exception as exc:
            print(f"[ERROR] Broker {bid}: {exc}", file=sys.stderr, flush=True)
            return f"err:{bid}"

    if args.workers <= 1:
        for bid in target_ids:
            _run_one(bid)
    else:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = [pool.submit(_run_one, bid) for bid in target_ids]
            done_cnt = 0
            for fut in as_completed(futs):
                done_cnt += 1
                res = fut.result()
                if done_cnt % 10 == 0 or done_cnt == len(target_ids):
                    print(f"\n>>> PROGRESS: {done_cnt} / {len(target_ids)} brokers finished ({res}) <<<\n", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
