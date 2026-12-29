"""Verify and persist Dual-Track data type extractions for all brokers.

Enforces:
1. Strict track isolation: `legal_brokered` and `website_visitor` evidence must
   come from `track_a_legal/`; `commercial_brokered` evidence must come from
   `track_b_commercial/`.
2. 100% verbatim quote verification against frozen HTML/PDF files on disk
   (with automatic same-track section-id lookup if a quote appears in a nearby
   section of the same file or another file in the same track).
3. Canonical 12-category CCPA mapping (`A_identifiers` .. `SPI_sensitive_personal_info`).
4. Automatic Legal vs. Commercial discrepancy calculation (`only_in_commercial_ccpa`,
   `only_in_legal_ccpa`, `aligned_ccpa`) and union `brokered` bucket.
"""

from __future__ import annotations

import argparse
import glob
import json
import re
from pathlib import Path
from typing import Any

from backend.export_spreadsheet import export_spreadsheet_csvs
from backend.llm_extract import _verify_and_enrich_ref, build_sectioned_corpus
from backend.schema import CCPA_CATEGORIES
from backend.storage import AuditStore, utc_now_iso

VALID_CCPA = {c["code"] for c in CCPA_CATEGORIES}


def _norm_text(s: str) -> str:
    s = (s or "").replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    s = s.replace("\u2013", "-").replace("\u2014", "-").replace("\xa0", " ")
    return re.sub(r"\s+", " ", s).strip().lower()


def _verify_in_track(
    file_path: str,
    sec_id: str,
    quote: str,
    sec_idx: dict[tuple[str, str], dict[str, Any]],
    required_subdir: str,
) -> dict[str, Any] | None:
    """Verify quote verbatim in the required track subdir; repair section_id if needed."""
    if not quote or len(quote.strip()) < 8:
        return None

    # First try exact (file, sec_id) if it belongs to the required track
    if f"/{required_subdir}/" in (file_path or ""):
        ref = _verify_and_enrich_ref(
            {"evidence_file": file_path, "section_id": sec_id, "verbatim_quote": quote},
            sec_idx,
        )
        if ref.get("quote_verified"):
            return ref

    # Fallback 1: search other sections of the same file in the required track
    nq = _norm_text(quote)
    if f"/{required_subdir}/" in (file_path or ""):
        for (fp, sid), meta in sec_idx.items():
            if fp == file_path and nq in _norm_text(meta.get("text", "")):
                ref = _verify_and_enrich_ref(
                    {"evidence_file": fp, "section_id": sid, "verbatim_quote": quote},
                    sec_idx,
                )
                if ref.get("quote_verified"):
                    return ref

    # Fallback 2: search any file inside the required track subdir
    for (fp, sid), meta in sec_idx.items():
        if f"/{required_subdir}/" in fp and nq in _norm_text(meta.get("text", "")):
            ref = _verify_and_enrich_ref(
                {"evidence_file": fp, "section_id": sid, "verbatim_quote": quote},
                sec_idx,
            )
            if ref.get("quote_verified"):
                return ref

    return None


def _build_verified_bucket(
    items: list[dict[str, Any]],
    sec_idx: dict[tuple[str, str], dict[str, Any]],
    required_subdir: str,
    broker_id: str,
    bucket_name: str,
    dropped: list[dict[str, Any]],
) -> dict[str, Any]:
    ccpa_set: set[str] = set()
    gran_set: set[str] = set()
    ev_map: dict[str, list[dict[str, Any]]] = {}
    seen_ref_keys: set[tuple[str, str, str, str]] = set()

    for item in items or []:
        kind = (item.get("kind") or "").strip().lower()
        name = (item.get("name") or "").strip()
        fp = (item.get("file") or item.get("evidence_file") or "").strip()
        sid = (item.get("sec") or item.get("section_id") or "").strip()
        quote = (item.get("quote") or item.get("verbatim_quote") or "").strip()

        if kind == "ccpa":
            if name not in VALID_CCPA:
                dropped.append({
                    "broker_id": broker_id,
                    "bucket": bucket_name,
                    "reason": f"invalid_ccpa_key:{name}",
                    "item": item,
                })
                continue
        elif kind in ("gran", "granular"):
            kind = "gran"
            name = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_")
            if not name:
                continue
        else:
            continue

        ref = _verify_in_track(fp, sid, quote, sec_idx, required_subdir)
        if not ref:
            dropped.append({
                "broker_id": broker_id,
                "bucket": bucket_name,
                "reason": "unverified_quote",
                "name": name,
                "file": fp,
                "sec": sid,
                "quote": quote[:160],
            })
            continue

        rk = (name, ref["evidence_file"], ref["section_id"], _norm_text(ref["verbatim_quote"])[:80])
        if rk in seen_ref_keys:
            continue
        seen_ref_keys.add(rk)

        if kind == "ccpa":
            ccpa_set.add(name)
        else:
            gran_set.add(name)
        ev_map.setdefault(name, []).append(ref)

    return {
        "ccpa_categories": sorted(ccpa_set),
        "granular_types": sorted(gran_set),
        "evidence_map": ev_map,
    }


def _union_buckets(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    ev_map: dict[str, list[dict[str, Any]]] = {}
    for src in (a, b):
        for k, refs in (src.get("evidence_map") or {}).items():
            ev_map.setdefault(k, []).extend(refs)
    return {
        "ccpa_categories": sorted(set(a.get("ccpa_categories", [])) | set(b.get("ccpa_categories", []))),
        "granular_types": sorted(set(a.get("granular_types", [])) | set(b.get("granular_types", []))),
        "evidence_map": ev_map,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify and persist Dual-Track extraction results.")
    parser.add_argument(
        "--input-glob",
        default="scratch/dt_extracted/broker_*.json",
    )
    parser.add_argument(
        "--dropped-out",
        default="scratch/dt_dropped_unverified.json",
    )
    parser.add_argument("--no-export", action="store_true")
    parser.add_argument(
        "--add-extra-cov-only-not-disclosed",
        action="store_true",
        help="Only add extra_coverage claims for brokers currently marked not_disclosed.",
    )
    args = parser.parse_args()

    files = sorted(glob.glob(args.input_glob))
    if not files:
        raise FileNotFoundError(f"No extraction files matched: {args.input_glob}")

    records_in: dict[str, dict[str, Any]] = {}
    for fp in files:
        data = json.loads(Path(fp).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data = [data]
        for item in data:
            bid = str(item["broker_id"])
            records_in[bid] = item

    store = AuditStore()
    now = utc_now_iso()
    dropped: list[dict[str, Any]] = []
    updated_count = 0
    extra_cov_added = 0
    discrepancy_brokers: list[dict[str, Any]] = []

    for bid in sorted(records_in.keys(), key=int):
        spec = records_in[bid]
        rec = store.get_broker(bid)
        if not rec:
            print(f"WARNING: broker_id {bid} missing from store", flush=True)
            continue

        _, sec_idx = build_sectioned_corpus(rec, max_chars_per_file=300_000, max_total_chars=800_000)

        leg_bucket = _build_verified_bucket(
            spec.get("legal_brokered") or [],
            sec_idx,
            "track_a_legal",
            bid,
            "legal_brokered",
            dropped,
        )
        vis_bucket = _build_verified_bucket(
            spec.get("website_visitor") or [],
            sec_idx,
            "track_a_legal",
            bid,
            "website_visitor",
            dropped,
        )
        com_bucket = _build_verified_bucket(
            spec.get("commercial_brokered") or [],
            sec_idx,
            "track_b_commercial",
            bid,
            "commercial_brokered",
            dropped,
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

        # Optional verified extra coverage claims discovered on Track B pages
        cov = dict(rec.get("coverage") or {})
        allow_cov = (not args.add_extra_cov_only_not_disclosed) or (cov.get("status") != "disclosed")
        for ec in (spec.get("extra_coverage") or []) if allow_cov else []:
            # Skip known Rule-2.1 borderline units (pharmacy store counts, single-dealer case studies)
            unit_l = (ec.get("unit") or "").lower()
            val_l = (ec.get("value") or "").lower()
            if "pharmacy locations" in unit_l or ("10,000+" in val_l and "shopper profiles merged" in unit_l):
                continue
            fp = (ec.get("file") or ec.get("evidence_file") or "").strip()
            sid = (ec.get("sec") or ec.get("section_id") or "").strip()
            quote = (ec.get("quote") or ec.get("verbatim_quote") or "").strip()
            ref = _verify_in_track(fp, sid, quote, sec_idx, "track_b_commercial")
            if not ref:
                dropped.append({
                    "broker_id": bid,
                    "bucket": "extra_coverage",
                    "reason": "unverified_quote",
                    "item": ec,
                })
                continue
            claims = list(cov.get("claims") or [])
            exist_k = {((c.get("value") or "").lower(), (c.get("unit") or "").lower()) for c in claims}
            k = ((ec.get("value") or "").lower(), (ec.get("unit") or "").lower())
            if k not in exist_k and k[0] and k[1]:
                claims.append({
                    "metric_type": ec.get("metric_type") or "other",
                    "value": ec["value"],
                    "unit": ec["unit"],
                    "geography": ec.get("geography") or "Unspecified",
                    "entity_scope": "official_claim",
                    **ref,
                    "extraction_method": "llm:antigravity:dual-track",
                })
                cov["claims"] = claims
                cov["status"] = "disclosed"
                briefs = [f"{c['value']} {c['unit']}" for c in claims if c.get("entity_scope") != "external_claim"][:6]
                cov["summary"] = "Official disclosed scale: " + "; ".join(briefs) + "."
                extra_cov_added += 1

        note_add = (spec.get("dual_track_note") or "").strip()
        old_notes = (rec.get("notes") or "").strip()
        # Strip any previous [Dual-Track] prefix to keep idempotent
        old_clean = re.sub(r"^\[Dual-Track\][^|]*\|\s*", "", old_notes).strip()
        if note_add:
            new_notes = f"[Dual-Track] {note_add}" + (f" | {old_clean}" if old_clean else "")
        else:
            new_notes = old_notes

        llm = dict(rec.get("llm_extraction") or {})
        llm["status"] = "analyzed"
        llm["completed"] = True
        llm["extracted_at_utc"] = now

        store.update_broker(bid, {
            "data_types": dt,
            "coverage": cov,
            "notes": new_notes,
            "llm_extraction": llm,
        })
        updated_count += 1

        if discrepancy["only_in_commercial_ccpa"]:
            discrepancy_brokers.append({
                "broker_id": bid,
                "broker_name": rec.get("broker_name", ""),
                "legal_n": len(leg_set),
                "commercial_n": len(com_set),
                "only_in_commercial": discrepancy["only_in_commercial_ccpa"],
            })

    Path(args.dropped_out).write_text(json.dumps(dropped, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Updated {updated_count} brokers | Extra verified coverage claims added: {extra_cov_added}")
    print(f"Dropped unverified/invalid entries: {len(dropped)} (saved to {args.dropped_out})")
    print(f"Brokers with Commercial-Only CCPA discrepancies: {len(discrepancy_brokers)}")
    for d in sorted(discrepancy_brokers, key=lambda x: len(x["only_in_commercial"]), reverse=True)[:15]:
        print(f"  [{d['broker_id']}] {d['broker_name']}: Legal={d['legal_n']} vs Comm={d['commercial_n']} -> OnlyComm={d['only_in_commercial']}")

    if not args.no_export:
        counts = export_spreadsheet_csvs()
        print("\nRe-exported spreadsheets:", counts)


if __name__ == "__main__":
    main()
