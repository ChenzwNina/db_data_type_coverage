"""Build un-truncated sectioned Track A (Legal) and Track B (Commercial) corpora
for Dual-Track data type extraction across all non-pilot brokers.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from backend.llm_extract import build_sectioned_corpus
from backend.storage import AuditStore

PILOT_IDS = {"1056", "1175", "1268", "1457", "1754"}


def _build_track_corpus(rec: dict[str, Any], track_subdir: str) -> tuple[str, list[str]]:
    """Build an un-truncated sectioned text corpus restricted to one track folder."""
    filtered_evs = [
        ev for ev in (rec.get("evidence_files") or [])
        if f"/{track_subdir}/" in (ev.get("rel_path") or "")
    ]
    if not filtered_evs:
        return "", []
    sub_rec = dict(rec)
    sub_rec["evidence_files"] = filtered_evs
    corpus, _ = build_sectioned_corpus(
        sub_rec,
        max_chars_per_file=300_000,
        max_total_chars=800_000,
    )
    rel_paths = [ev["rel_path"] for ev in filtered_evs]
    return corpus, rel_paths


def main() -> None:
    parser = argparse.ArgumentParser(description="Export Dual-Track corpora and balanced extraction batches.")
    parser.add_argument(
        "--out-dir",
        default="scratch/dt_corpora",
    )
    parser.add_argument("--batches", type=int, default=10)
    parser.add_argument("--include-pilot", action="store_true")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    store = AuditStore()
    brokers = store.list_brokers()
    targets = [b for b in brokers if args.include_pilot or str(b["broker_id"]) not in PILOT_IDS]

    manifest: list[dict[str, Any]] = []
    total_ta_chars = 0
    total_tb_chars = 0

    for rec in targets:
        bid = str(rec["broker_id"])
        ta_text, ta_files = _build_track_corpus(rec, "track_a_legal")
        tb_text, tb_files = _build_track_corpus(rec, "track_b_commercial")

        ta_path = out_dir / f"{bid}_track_a_legal.txt"
        tb_path = out_dir / f"{bid}_track_b_commercial.txt"
        ta_path.write_text(ta_text, encoding="utf-8")
        tb_path.write_text(tb_text, encoding="utf-8")

        total_ta_chars += len(ta_text)
        total_tb_chars += len(tb_text)

        cov = rec.get("coverage") or {}
        manifest.append({
            "broker_id": bid,
            "broker_name": rec.get("broker_name", ""),
            "coverage_status": cov.get("status", "not_disclosed"),
            "track_a_files": ta_files,
            "track_b_files": tb_files,
            "track_a_chars": len(ta_text),
            "track_b_chars": len(tb_text),
            "track_a_corpus_path": str(ta_path),
            "track_b_corpus_path": str(tb_path),
            "total_chars": len(ta_text) + len(tb_text),
        })

    # Greedy LPT bin-packing across N batches by total_chars so every subagent gets an equal workload
    sorted_items = sorted(manifest, key=lambda x: x["total_chars"], reverse=True)
    bins: list[list[dict[str, Any]]] = [[] for _ in range(args.batches)]
    bin_sizes = [0] * args.batches
    for item in sorted_items:
        idx = min(range(args.batches), key=lambda i: bin_sizes[i])
        bins[idx].append(item)
        bin_sizes[idx] += item["total_chars"]

    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    for i, b_items in enumerate(bins, start=1):
        b_items_sorted = sorted(b_items, key=lambda x: int(x["broker_id"]))
        (out_dir / f"batch_{i:02d}.json").write_text(
            json.dumps(b_items_sorted, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        print(
            f"batch_{i:02d}.json: {len(b_items_sorted)} brokers, {bin_sizes[i-1]:,} chars",
            flush=True,
        )

    print(
        f"\nBuilt corpora for {len(manifest)} brokers | Track A={total_ta_chars:,} chars | "
        f"Track B={total_tb_chars:,} chars | Zero TA={sum(1 for m in manifest if not m['track_a_files'])} | "
        f"Zero TB={sum(1 for m in manifest if not m['track_b_files'])}",
        flush=True,
    )


if __name__ == "__main__":
    main()
