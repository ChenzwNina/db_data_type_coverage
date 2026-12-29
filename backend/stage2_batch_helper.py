"""Prepare compact sectioned frozen-evidence batches for Stage 2 extraction,
and ingest verified JSON batch results safely through the live companion API (127.0.0.1:8765).

Usage:
  .venv/bin/python -m backend.stage2_batch_helper export --out-dir /path/to/scratch/batches --batch-size 10
  .venv/bin/python -m backend.stage2_batch_helper ingest --in-dir /path/to/scratch/results --provider antigravity --model gemini-neon
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import requests

from .llm_extract import (
    API_BASE,
    _companion_server_live,
    apply_llm_result_to_broker,
    build_sectioned_corpus,
)
from .storage import AuditStore, utc_now_iso


def _fetch_all_records(use_api: bool, store: AuditStore | None) -> list[dict[str, Any]]:
    if use_api:
        meta = requests.get(f"{API_BASE}/api/brokers", timeout=15).json().get("brokers", [])
        recs = []
        for b in meta:
            r = requests.get(f"{API_BASE}/api/brokers/{b['broker_id']}", timeout=15)
            if r.status_code == 200:
                recs.append(r.json())
        return recs
    assert store is not None
    return store.list_brokers()


def export_batches(out_dir: Path, batch_size: int = 10, max_chars_per_file: int = 16000, max_total_chars: int = 42000) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    use_api = _companion_server_live()
    store = None if use_api else AuditStore()
    recs = _fetch_all_records(use_api, store)

    # Filter to brokers with evidence_files (or export all so dead-domain #1056 is also marked cleanly)
    with_ev = [r for r in recs if r.get("evidence_files")]
    no_ev = [r for r in recs if not r.get("evidence_files")]
    print(f"Exporting {len(with_ev)} brokers with archived evidence into batches of {batch_size} (skipping {len(no_ev)} zero-evidence: {[r['broker_id'] for r in no_ev]})")

    manifest = []
    for b_idx in range(0, len(with_ev), batch_size):
        chunk = with_ev[b_idx : b_idx + batch_size]
        batch_num = (b_idx // batch_size) + 1
        batch_file = out_dir / f"batch_{batch_num:02d}.txt"
        ids = []
        texts = []
        for rec in chunk:
            corpus, sec_index = build_sectioned_corpus(
                rec,
                max_chars_per_file=max_chars_per_file,
                max_total_chars=max_total_chars,
            )
            ids.append(rec["broker_id"])
            texts.append(
                f"################################################################################\n"
                f"START_BROKER_ID: {rec['broker_id']} | NAME: {rec['broker_name']} | SECTIONS: {len(sec_index)}\n"
                f"################################################################################\n"
                f"{corpus}\n"
            )
        batch_file.write_text("\n\n".join(texts), encoding="utf-8")
        kb = batch_file.stat().st_size / 1024
        manifest.append({"batch": batch_num, "file": str(batch_file), "ids": ids, "kb": round(kb, 1)})
        print(f"  Wrote {batch_file.name}: {len(ids)} brokers ({kb:.1f} KB) -> IDs {ids}")

    (out_dir / "batches_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def ingest_results(in_dir: Path, provider: str = "antigravity", model: str = "gemini-neon") -> None:
    use_api = _companion_server_live()
    store = None if use_api else AuditStore()
    print(f"Ingesting Stage 2 results from {in_dir} (live_api={use_api})...")

    ok_brokers = 0
    ver_total = 0
    unver_total = 0
    errors = []

    for jf in sorted(in_dir.glob("batch_*.json")):
        raw = jf.read_text(encoding="utf-8").strip()
        # Strip optional markdown fences if any
        if raw.startswith("```"):
            raw = raw.split("\n", 1)[1]
            if raw.endswith("```"):
                raw = raw[:-3]
        data = json.loads(raw)
        for bid, llm_json in data.items():
            bid = str(bid)
            try:
                if use_api:
                    rec = requests.get(f"{API_BASE}/api/brokers/{bid}", timeout=15).json()
                else:
                    assert store is not None
                    rec = store.get_broker(bid)
                if not rec:
                    continue
                _, sec_index = build_sectioned_corpus(rec, max_chars_per_file=100000, max_total_chars=500000)
                updated = apply_llm_result_to_broker(
                    store,
                    bid,
                    llm_json,
                    sec_index,
                    provider=provider,
                    model=model,
                    use_api=use_api,
                )
                meta = updated.get("llm_extraction") or {}
                ver_total += meta.get("verified_quotes", 0)
                unver_total += meta.get("unverified_quotes", 0)
                ok_brokers += 1
            except Exception as exc:
                errors.append((bid, str(exc)))
                print(f"  [ERROR] {bid}: {exc}")

    # Also mark zero-evidence dead-domain broker(s) cleanly as analyzed (inaccessible)
    recs = _fetch_all_records(use_api, store)
    for rec in recs:
        if not rec.get("evidence_files") and (rec.get("llm_extraction") or {}).get("status") != "analyzed":
            patch = {
                "coverage": {
                    "status": "inaccessible",
                    "summary": "No official website pages could be archived (domain unreachable / connection failed).",
                    "claims": [],
                },
                "llm_extraction": {
                    "status": "analyzed",
                    "completed": True,
                    "provider": provider,
                    "model": model,
                    "verified_quotes": 0,
                    "unverified_quotes": 0,
                    "error": "",
                    "extracted_at_utc": utc_now_iso(),
                },
            }
            if use_api:
                requests.put(f"{API_BASE}/api/brokers/{rec['broker_id']}", json=patch, timeout=15).raise_for_status()
            else:
                assert store is not None
                store.update_broker(rec["broker_id"], patch)
            ok_brokers += 1

    print(
        f"\nINGEST COMPLETE: {ok_brokers} brokers updated | "
        f"verified_quotes={ver_total} | unverified_quotes={unver_total} | errors={len(errors)}"
    )
    if errors:
        print("Errors:", errors[:10])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_exp = sub.add_parser("export")
    p_exp.add_argument("--out-dir", required=True)
    p_exp.add_argument("--batch-size", type=int, default=10)
    p_ing = sub.add_parser("ingest")
    p_ing.add_argument("--in-dir", required=True)
    p_ing.add_argument("--provider", default="antigravity")
    p_ing.add_argument("--model", default="gemini-neon")
    args = parser.parse_args(argv)

    if args.cmd == "export":
        export_batches(Path(args.out_dir), batch_size=args.batch_size)
    else:
        ingest_results(Path(args.in_dir), provider=args.provider, model=args.model)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
