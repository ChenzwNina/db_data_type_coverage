"""Archive newly discovered official coverage subpages using scroll-and-wait SingleFile CLI.

Reads a queue JSON (broker_id, url, claim_snippet, prev_status) and archives each
non-redundant official subpage into evidence/<id>_<slug>/ with role='official_coverage'.
Writes detailed per-URL outcomes to an output JSON for strict on-page claim verification.
"""

from __future__ import annotations

import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .archiver import archive_url
from .storage import AuditStore


def _norm_hp(url: str) -> tuple[str, str]:
    p = urlparse((url or "").strip())
    return p.netloc.lower().removeprefix("www."), (p.path or "").rstrip("/").lower()


def _label_from_url(url: str) -> str:
    p = urlparse(url)
    slug = re.sub(r"[^a-z0-9]+", "_", (p.path or "home").strip("/").lower()).strip("_")
    slug = slug[:28] if slug else "home"
    return f"cov_{slug}"


def _already_has_snippet_numbers(rec: dict[str, Any], snippet: str) -> bool:
    """Return True if broker already has disclosed claims covering the exact main numbers in snippet."""
    if rec.get("coverage", {}).get("status") != "disclosed":
        return False
    existing_text = " ".join(
        f"{c.get('value', '')} {c.get('unit', '')} {c.get('verbatim_quote', '')}"
        for c in rec.get("coverage", {}).get("claims", [])
    ).lower()
    nums = re.findall(r"\b\d+(?:\.\d+)?\s*(?:million|billion|trillion|m\+?|mm\+?|b\+?|t\+?|k\+?)\b", snippet.lower())
    if not nums:
        return True
    # If ANY major number in snippet is missing from existing claims, we want this page!
    for n in nums:
        core = re.sub(r"[^0-9.]", "", n)
        if core and core not in existing_text:
            return False
    return True


def build_filtered_queue(store: AuditStore, raw_queue: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep all candidates for not_disclosed/noisy brokers + any disclosed broker with new numbers."""
    # Brokers whose existing claims had Rule 2.1 noise or broken counters — always re-fetch!
    always_include = {
        "1031", "1041", "1054", "1067", "1168", "1297", "1308", "1350",
        "1355", "1402", "1422", "1710", "1860", "1432", "1325", "1138",
    }
    filtered: list[dict[str, Any]] = []
    seen_broker_url: set[tuple[str, tuple[str, str]]] = set()

    for item in raw_queue:
        bid = item["broker_id"]
        url = item["url"]
        rec = store.get_broker(bid)
        if not rec:
            continue
        hp = _norm_hp(url)
        if (bid, hp) in seen_broker_url:
            continue

        # Check if exact URL was already saved as official_coverage (resumable!)
        already_cov = any(
            e.get("role") == "official_coverage"
            and (_norm_hp(e.get("source_url", "")) == hp or _norm_hp(e.get("final_url", "")) == hp)
            for e in rec.get("evidence_files", [])
        )
        if already_cov:
            continue

        if bid not in always_include and _already_has_snippet_numbers(rec, item.get("claim_snippet", "")):
            continue

        seen_broker_url.add((bid, hp))
        filtered.append(item)

    return filtered


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", required=True, help="Path to coverage_archive_queue.json")
    ap.add_argument("--out", required=True, help="Path to write archive results JSON")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    store = AuditStore()
    raw_queue = json.loads(Path(args.queue).read_text(encoding="utf-8"))
    queue = build_filtered_queue(store, raw_queue)
    print(f"Filtered queue: {len(queue)} URLs across {len({x['broker_id'] for x in queue})} brokers (from {len(raw_queue)} raw)")

    if args.dry_run:
        for idx, x in enumerate(queue, 1):
            print(f"  {idx:3d}. [{x['broker_id']}] {x['broker_name']} | {x['url']} | {x['claim_snippet'][:75]}")
        return

    results: list[dict[str, Any]] = []

    def _worker(item: dict[str, Any]) -> dict[str, Any]:
        bid = item["broker_id"]
        url = item["url"]
        cap = archive_url(url)
        out = {
            "broker_id": bid,
            "broker_name": item["broker_name"],
            "url": url,
            "claim_snippet": item.get("claim_snippet", ""),
            "is_vague": item.get("is_vague", False),
            "ok": cap.ok,
            "http_status": cap.http_status,
            "final_url": cap.final_url,
            "title": cap.title,
            "blocked_reason": cap.blocked_reason,
            "error": cap.error,
            "rel_path": "",
            "size_bytes": 0,
        }
        if cap.ok and cap.content_bytes:
            ev = store.save_evidence(
                broker_id=bid,
                role="official_coverage",
                content_bytes=cap.content_bytes,
                ext=cap.ext,
                source_url=url,
                final_url=cap.final_url or url,
                http_status=cap.http_status,
                title=cap.title,
                capture_method=cap.capture_method,
                label=_label_from_url(url),
            )
            out["rel_path"] = ev["rel_path"]
            out["size_bytes"] = ev["size_bytes"]
        return out

    done = 0
    ok_cnt = 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = [ex.submit(_worker, item) for item in queue]
        for fut in as_completed(futs):
            res = fut.result()
            results.append(res)
            done += 1
            if res["ok"]:
                ok_cnt += 1
                print(f"[{done}/{len(queue)}] OK   [{res['broker_id']}] {res['url']} -> {res['rel_path']} ({res['size_bytes']//1024} KB)", flush=True)
            else:
                print(f"[{done}/{len(queue)}] FAIL [{res['broker_id']}] {res['url']} -> {res['blocked_reason'] or res['error']}", flush=True)

    Path(args.out).write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nDONE: {ok_cnt}/{len(queue)} archived successfully. Results saved to {args.out}")


if __name__ == "__main__":
    main()
