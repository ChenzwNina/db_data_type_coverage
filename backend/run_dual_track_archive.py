"""Resumable Dual-Track Archiver for all brokers.

Reads routed Track A (Legal Disclosure) and Track B (Commercial / Product) URLs,
reuses valid already-frozen root evidence when the normalized URL matches,
archives new URLs into separated `track_a_legal/` and `track_b_commercial/`
folders, automatically prunes soft-404 and bot-challenge interstitial pages,
and applies a fallback copy from existing valid root evidence if a broker ends up
with zero files in Track A or Track B.
"""

from __future__ import annotations

import argparse
import glob
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from backend.archiver import archive_url, extract_pdf_pages
from backend.dual_track import normalize_url
from backend.extractor import html_to_sections
from backend.storage import AuditStore, REPO_ROOT


SOFT_404_TITLE_PATTERNS = [
    re.compile(r"\b404\b", re.I),
    re.compile(r"page\s+not\s+found", re.I),
    re.compile(r"not\s+found", re.I),
    re.compile(r"access\s+denied", re.I),
    re.compile(r"just\s+a\s+moment", re.I),
    re.compile(r"attention\s+required", re.I),
    re.compile(r"verify\s+you\s+are\s+human", re.I),
    re.compile(r"are\s+you\s+a\s+robot", re.I),
    re.compile(r"403\s+forbidden", re.I),
    re.compile(r"401\s+unauthorized", re.I),
    re.compile(r"502\s+bad\s+gateway", re.I),
    re.compile(r"503\s+service\s+unavailable", re.I),
    re.compile(r"oops.*doesn['’]t\s+exist", re.I),
]

SOFT_404_BODY_PATTERNS = [
    re.compile(r"error\s*404\b", re.I),
    re.compile(r"page\s+(?:you\s+(?:are\s+)?looking\s+for\s+)?(?:cannot|could\s+not|can't)\s+be\s+found", re.I),
    re.compile(r"this\s+page\s+doesn['’]t\s+exist", re.I),
    re.compile(r"we\s+crunched\s+the\s+numbers.*couldn['’]t\s+find", re.I),
    re.compile(r"checking\s+if\s+the\s+site\s+connection\s+is\s+secure", re.I),
    re.compile(r"enable\s+javascript\s+and\s+cookies\s+to\s+continue", re.I),
    re.compile(r"please\s+verify\s+you\s+are\s+a\s+human", re.I),
    re.compile(r"cloudflare\s+ray\s+id", re.I),
    re.compile(r"sorry,\s+you\s+have\s+been\s+blocked", re.I),
]


def _url_key(url: str) -> str:
    """Canonical key for URL matching: strips scheme, leading www., trailing slash, and fragment."""
    if not url:
        return ""
    u = normalize_url(url)
    p = urlparse(u)
    host = (p.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = (p.path or "").rstrip("/").lower()
    query = (p.query or "").strip()
    return f"{host}{path}" + (f"?{query}" if query else "")


def _slug_label(url: str) -> str:
    p = urlparse(url)
    s = re.sub(r"[^a-z0-9]+", "_", (p.path or "home").strip("/").lower()).strip("_")
    return s[:26] if s else "home"


def _inspect_content_quality(content_bytes: bytes, ext: str, title: str = "") -> tuple[bool, str]:
    """Return (is_valid, reason). Detects soft-404s, bot walls, and empty shells."""
    if not content_bytes or len(content_bytes) < 400:
        return False, "empty_or_tiny_file"

    ext_l = (ext or "html").lower().lstrip(".")
    if ext_l == "pdf":
        if not content_bytes.lstrip()[:5].startswith(b"%PDF-"):
            return False, "invalid_pdf_header"
        return True, "ok_pdf"

    # HTML inspection
    if title:
        for pat in SOFT_404_TITLE_PATTERNS:
            if pat.search(title):
                return False, f"soft404_or_block_title:{title[:60]}"

    parsed_title_raw, sections = html_to_sections(content_bytes)
    parsed_title = (parsed_title_raw or title or "").strip()
    for pat in SOFT_404_TITLE_PATTERNS:
        if parsed_title and pat.search(parsed_title):
            return False, f"soft404_or_block_title:{parsed_title[:60]}"

    full_text = "\n".join(s.get("text", "") for s in sections).strip()
    if len(full_text) < 220:
        return False, f"too_short_text:{len(full_text)}"

    # Check body patterns only when text is short-to-medium (< 3500 chars) so real policies mentioning "404" aren't flagged.
    if len(full_text) < 3500:
        for pat in SOFT_404_BODY_PATTERNS:
            if pat.search(full_text):
                return False, f"soft404_or_block_body:{pat.pattern[:40]}"

    return True, "ok_html"


def _inspect_disk_file(rel_path: str) -> tuple[bool, str, bytes]:
    abs_path = REPO_ROOT / rel_path
    if not abs_path.exists():
        return False, "missing_on_disk", b""
    data = abs_path.read_bytes()
    ext = abs_path.suffix.lstrip(".").lower() or "html"
    if ext == "pdf":
        try:
            pages, _ = extract_pdf_pages(data)
            if not pages:
                return False, "empty_pdf", b""
            return True, "ok_pdf", data
        except Exception as e:
            return False, f"pdf_parse_err:{e}", b""
    ok, reason = _inspect_content_quality(data, ext)
    return ok, reason, data if ok else b""


def load_plan(plan_glob: str) -> list[dict[str, Any]]:
    files = sorted(glob.glob(plan_glob))
    if not files:
        raise FileNotFoundError(f"No plan files matched: {plan_glob}")
    combined: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for fp in files:
        arr = json.loads(Path(fp).read_text(encoding="utf-8"))
        for item in arr:
            bid = str(item["broker_id"])
            if bid not in seen_ids:
                seen_ids.add(bid)
                combined.append(item)
    return combined


def main() -> None:
    parser = argparse.ArgumentParser(description="Resumable Dual-Track separated archiver.")
    parser.add_argument(
        "--plan-glob",
        default="scratch/router_out_batch_*.json",
    )
    parser.add_argument(
        "--log-path",
        default="scratch/dual_track_archive_log.jsonl",
    )
    parser.add_argument(
        "--summary-path",
        default="scratch/full111_archive_summary.json",
    )
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--only-ids", default="", help="Optional comma-separated broker IDs to filter.")
    args = parser.parse_args()

    plan = load_plan(args.plan_glob)
    if args.only_ids:
        wanted = {x.strip() for x in args.only_ids.split(",") if x.strip()}
        plan = [p for p in plan if str(p["broker_id"]) in wanted]

    store = AuditStore()
    log_lock = threading.Lock()
    store_lock = threading.Lock()
    log_path = Path(args.log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    def _append_log(entry: dict[str, Any]) -> None:
        with log_lock:
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

    # Step 1: Index existing evidence & handle instant reuse / skip
    archive_tasks: list[dict[str, Any]] = []
    stats = {
        "brokers_in_plan": len(plan),
        "skipped_already_in_track": 0,
        "reused_from_root": 0,
        "fresh_queued": 0,
        "fresh_ok": 0,
        "fresh_pruned_soft404": 0,
        "fresh_failed": 0,
        "fallback_track_a_copied": 0,
        "fallback_track_b_copied": 0,
    }

    for bplan in plan:
        bid = str(bplan["broker_id"])
        rec = store.get_broker(bid)
        if not rec:
            print(f"WARNING: broker_id {bid} not found in store", flush=True)
            continue

        ev_list = rec.get("evidence_files", [])
        in_track_a: set[str] = set()
        in_track_b: set[str] = set()
        root_by_key: dict[str, dict[str, Any]] = {}

        for ev in ev_list:
            rp = ev.get("rel_path", "")
            k1 = _url_key(ev.get("source_url", ""))
            k2 = _url_key(ev.get("final_url", ""))
            if "/track_a_legal/" in rp:
                if k1:
                    in_track_a.add(k1)
                if k2:
                    in_track_a.add(k2)
            elif "/track_b_commercial/" in rp:
                if k1:
                    in_track_b.add(k1)
                if k2:
                    in_track_b.add(k2)
            else:
                # Root evidence candidate for reuse
                for k in (k1, k2):
                    if k and k not in root_by_key:
                        root_by_key[k] = ev

        for subdir, track_key, existing_set, default_role in [
            ("track_a_legal", "track_a", in_track_a, "legal_privacy_policy"),
            ("track_b_commercial", "track_b", in_track_b, "commercial_product"),
        ]:
            seen_target_keys: set[str] = set()
            for item in bplan.get(track_key, []):
                raw_url = (item.get("url") or "").strip()
                if not raw_url:
                    continue
                nu = normalize_url(raw_url)
                uk = _url_key(nu)
                if not uk or uk in seen_target_keys:
                    continue
                seen_target_keys.add(uk)

                role = item.get("role") or default_role

                if uk in existing_set:
                    stats["skipped_already_in_track"] += 1
                    continue

                if uk in root_by_key:
                    src_ev = root_by_key[uk]
                    ok_disk, reason_disk, raw_bytes = _inspect_disk_file(src_ev["rel_path"])
                    if ok_disk and raw_bytes:
                        ext = Path(src_ev["rel_path"]).suffix.lstrip(".").lower() or "html"
                        saved = store.save_evidence(
                            broker_id=bid,
                            content_bytes=raw_bytes,
                            ext=ext,
                            role=role,
                            source_url=nu,
                            final_url=src_ev.get("final_url") or nu,
                            http_status=int(src_ev.get("http_status") or 200),
                            title=src_ev.get("title") or "",
                            capture_method=f"{src_ev.get('capture_method', 'auto')}_reused",
                            label=_slug_label(nu),
                            subdir=subdir,
                        )
                        existing_set.add(uk)
                        stats["reused_from_root"] += 1
                        _append_log({
                            "broker_id": bid,
                            "track": subdir,
                            "url": nu,
                            "action": "reused_from_root",
                            "rel_path": saved["rel_path"],
                            "size_bytes": saved["size_bytes"],
                        })
                        continue

                archive_tasks.append({
                    "broker_id": bid,
                    "broker_name": bplan.get("broker_name", ""),
                    "subdir": subdir,
                    "role": role,
                    "url": nu,
                })

    stats["fresh_queued"] = len(archive_tasks)
    print(
        f"Plan loaded ({len(plan)} brokers): skipped={stats['skipped_already_in_track']}, "
        f"reused_from_root={stats['reused_from_root']}, fresh_to_archive={len(archive_tasks)}",
        flush=True,
    )

    # Step 2: Parallel fresh archiving with immediate soft-404 validation
    def _archive_one(task: dict[str, Any]) -> dict[str, Any]:
        bid = task["broker_id"]
        subdir = task["subdir"]
        role = task["role"]
        url = task["url"]

        cap = archive_url(url)
        res: dict[str, Any] = {
            "broker_id": bid,
            "track": subdir,
            "role": role,
            "url": url,
            "final_url": cap.final_url or url,
            "http_status": cap.http_status,
            "title": cap.title,
            "action": "failed",
            "reason": cap.blocked_reason or cap.error or "",
            "rel_path": "",
            "size_bytes": 0,
        }

        if not cap.ok or not cap.content_bytes:
            return res

        is_valid, quality_reason = _inspect_content_quality(cap.content_bytes, cap.ext, cap.title)
        if not is_valid:
            res["action"] = "pruned_soft404"
            res["reason"] = quality_reason
            return res

        with store_lock:
            saved = store.save_evidence(
                broker_id=bid,
                content_bytes=cap.content_bytes,
                ext=cap.ext,
                role=role,
                source_url=url,
                final_url=cap.final_url or url,
                http_status=cap.http_status,
                title=cap.title,
                capture_method=cap.capture_method,
                label=_slug_label(url),
                subdir=subdir,
            )
        res["action"] = "archived_ok"
        res["reason"] = quality_reason
        res["rel_path"] = saved["rel_path"]
        res["size_bytes"] = saved["size_bytes"]
        return res

    failed_items: list[dict[str, Any]] = []
    if archive_tasks:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = [pool.submit(_archive_one, t) for t in archive_tasks]
            done = 0
            total = len(archive_tasks)
            for fut in as_completed(futs):
                r = fut.result()
                done += 1
                _append_log(r)
                act = r["action"]
                if act == "archived_ok":
                    stats["fresh_ok"] += 1
                    if done % 10 == 0 or done == total:
                        print(
                            f"[{done}/{total}] OK={stats['fresh_ok']} PRUNED={stats['fresh_pruned_soft404']} "
                            f"FAIL={stats['fresh_failed']} | last=[{r['broker_id']}] {r['track']} {r['url'][:60]}",
                            flush=True,
                        )
                elif act == "pruned_soft404":
                    stats["fresh_pruned_soft404"] += 1
                    failed_items.append(r)
                else:
                    stats["fresh_failed"] += 1
                    failed_items.append(r)
                    if done % 10 == 0 or done == total:
                        print(
                            f"[{done}/{total}] OK={stats['fresh_ok']} PRUNED={stats['fresh_pruned_soft404']} "
                            f"FAIL={stats['fresh_failed']} | last_fail=[{r['broker_id']}] {r['url'][:55]} ({r['reason'][:35]})",
                            flush=True,
                        )

    # Step 3: Safety-net fallback copy from root evidence if a broker has 0 files in Track A or Track B
    for bplan in plan:
        bid = str(bplan["broker_id"])
        rec = store.get_broker(bid)
        if not rec:
            continue
        evs = rec.get("evidence_files", [])
        ta_files = [e for e in evs if "/track_a_legal/" in e.get("rel_path", "")]
        tb_files = [e for e in evs if "/track_b_commercial/" in e.get("rel_path", "")]
        root_evs = [
            e for e in evs
            if "/track_a_legal/" not in e.get("rel_path", "")
            and "/track_b_commercial/" not in e.get("rel_path", "")
        ]

        if not ta_files:
            legal_root = [
                e for e in root_evs
                if any(k in (e.get("role") or "").lower() for k in ("privacy", "california", "legal"))
            ]
            for src in legal_root[:4]:
                ok_disk, _, raw_bytes = _inspect_disk_file(src["rel_path"])
                if ok_disk and raw_bytes:
                    ext = Path(src["rel_path"]).suffix.lstrip(".").lower() or "html"
                    nu = normalize_url(src.get("source_url") or src.get("final_url") or "")
                    store.save_evidence(
                        broker_id=bid,
                        content_bytes=raw_bytes,
                        ext=ext,
                        role="legal_privacy_policy",
                        source_url=nu,
                        final_url=src.get("final_url") or nu,
                        http_status=int(src.get("http_status") or 200),
                        title=src.get("title") or "",
                        capture_method=f"{src.get('capture_method', 'auto')}_fallback_root",
                        label=_slug_label(nu),
                        subdir="track_a_legal",
                    )
                    stats["fallback_track_a_copied"] += 1

        if not tb_files:
            comm_root = [
                e for e in root_evs
                if any(k in (e.get("role") or "").lower() for k in ("home", "product", "marketplace", "commercial"))
            ]
            for src in comm_root[:3]:
                ok_disk, _, raw_bytes = _inspect_disk_file(src["rel_path"])
                if ok_disk and raw_bytes:
                    ext = Path(src["rel_path"]).suffix.lstrip(".").lower() or "html"
                    nu = normalize_url(src.get("source_url") or src.get("final_url") or "")
                    store.save_evidence(
                        broker_id=bid,
                        content_bytes=raw_bytes,
                        ext=ext,
                        role="commercial_product",
                        source_url=nu,
                        final_url=src.get("final_url") or nu,
                        http_status=int(src.get("http_status") or 200),
                        title=src.get("title") or "",
                        capture_method=f"{src.get('capture_method', 'auto')}_fallback_root",
                        label=_slug_label(nu),
                        subdir="track_b_commercial",
                    )
                    stats["fallback_track_b_copied"] += 1

    # Step 4: Final per-broker coverage report
    per_broker: list[dict[str, Any]] = []
    zero_ta: list[str] = []
    zero_tb: list[str] = []
    for bplan in plan:
        bid = str(bplan["broker_id"])
        rec = store.get_broker(bid)
        if not rec:
            continue
        evs = rec.get("evidence_files", [])
        ta = [e["rel_path"] for e in evs if "/track_a_legal/" in e.get("rel_path", "")]
        tb = [e["rel_path"] for e in evs if "/track_b_commercial/" in e.get("rel_path", "")]
        if not ta:
            zero_ta.append(f"{bid}:{rec['broker_name']}")
        if not tb:
            zero_tb.append(f"{bid}:{rec['broker_name']}")
        per_broker.append({
            "broker_id": bid,
            "broker_name": rec["broker_name"],
            "track_a_count": len(ta),
            "track_b_count": len(tb),
            "track_a_files": ta,
            "track_b_files": tb,
        })

    summary = {
        "stats": stats,
        "zero_track_a": zero_ta,
        "zero_track_b": zero_tb,
        "failed_count": len(failed_items),
        "failed_sample": failed_items[:60],
        "per_broker": per_broker,
    }
    Path(args.summary_path).write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    print("\n=== DUAL-TRACK ARCHIVING COMPLETE ===", flush=True)
    print(json.dumps(stats, indent=2), flush=True)
    print(f"Brokers with 0 Track A files ({len(zero_ta)}): {zero_ta}", flush=True)
    print(f"Brokers with 0 Track B files ({len(zero_tb)}): {zero_tb}", flush=True)


if __name__ == "__main__":
    main()
