"""CLI Audit Status Dashboard: inspect HTML capture failures, manual saves, and LLM analysis coverage.

Usage:
  .venv/bin/python -m backend.status
  .venv/bin/python -m backend.status --list html_failed
  .venv/bin/python -m backend.status --list manual_saved
  .venv/bin/python -m backend.status --list llm_not_analyzed
  .venv/bin/python -m backend.status --list llm_analyzed
  .venv/bin/python -m backend.status --list llm_failed
"""

from __future__ import annotations

import argparse

from .storage import AuditStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect Data Broker Audit progress across capture, manual save, and LLM stages")
    parser.add_argument(
        "--list",
        choices=["html_failed", "manual_saved", "llm_analyzed", "llm_not_analyzed", "llm_failed", "needs_manual"],
        help="List all brokers matching a specific tracking bucket",
    )
    args = parser.parse_args(argv)

    store = AuditStore()
    brokers = store.list_brokers()

    review_counts: dict[str, int] = {}
    capture_counts: dict[str, int] = {}
    llm_counts: dict[str, int] = {}
    buckets: dict[str, list[dict]] = {
        "html_failed": [],
        "manual_saved": [],
        "llm_analyzed": [],
        "llm_not_analyzed": [],
        "llm_failed": [],
        "needs_manual": [],
    }

    for b in brokers:
        fl = store.compute_tracking_flags(b)
        st = b.get("status", "pending")
        review_counts[st] = review_counts.get(st, 0) + 1
        capture_counts[fl["capture_status"]] = capture_counts.get(fl["capture_status"], 0) + 1
        llm_counts[fl["llm_status"]] = llm_counts.get(fl["llm_status"], 0) + 1

        if fl["has_html_failure"]:
            buckets["html_failed"].append((b, fl))
        if fl["manually_saved"]:
            buckets["manual_saved"].append((b, fl))
        if fl["llm_status"] == "analyzed":
            buckets["llm_analyzed"].append((b, fl))
        elif fl["llm_status"] == "failed":
            buckets["llm_failed"].append((b, fl))
        else:
            buckets["llm_not_analyzed"].append((b, fl))
        if st == "needs_manual" or fl["has_html_failure"]:
            buckets["needs_manual"].append((b, fl))

    print(f"=== Data Broker Audit Status ({len(brokers)} total) ===")
    print("  1. HTML/PDF Capture :", capture_counts)
    print(f"     - Brokers with unresolved HTML proof failures : {len(buckets['html_failed'])}")
    print(f"     - Brokers with manually saved evidence        : {len(buckets['manual_saved'])}")
    print("  2. Stage 2 LLM      :", llm_counts)
    print(f"     - LLM analyzed                                : {len(buckets['llm_analyzed'])}")
    print(f"     - LLM not analyzed                            : {len(buckets['llm_not_analyzed'])}")
    print(f"     - LLM failed                                  : {len(buckets['llm_failed'])}")
    print("  3. Review Status    :", review_counts)

    if args.list:
        items = buckets[args.list]
        print(f"\n--- Matching '{args.list}' ({len(items)} brokers) ---")
        for b, fl in items:
            extra = ""
            if args.list in ("html_failed", "needs_manual"):
                urls = [f"{m.get('url')} ({m.get('reason')})" for m in b.get("manual_needed", [])]
                extra = " | Failed: " + "; ".join(urls)
            elif args.list == "manual_saved":
                extra = f" | Manual files ({fl['manual_saved_count']}): " + ", ".join(fl["manual_saved_files"])
            elif args.list == "llm_analyzed":
                extra = f" | Model: {fl['llm_model']} @ {fl['llm_extracted_at_utc']}"
            elif args.list == "llm_failed":
                extra = f" | Error: {(b.get('llm_extraction') or {}).get('error', '')}"
            print(f"  [{b['broker_id']}] {b['broker_name']} (ev={len(b.get('evidence_files', []))}, status={b['status']}){extra}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
