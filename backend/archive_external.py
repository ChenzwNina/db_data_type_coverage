"""Helper CLI to archive high-priority external sources for a broker (resolving redirects, freezing via SingleFile or downloading PDF).

Usage:
  .venv/bin/python -m backend.archive_external --broker-id 1683 --role external_media --url "https://..." --label eff_fog_reveal
"""

from __future__ import annotations

import argparse
from urllib.parse import urlparse

from .archiver import archive_url, quick_probe
from .extractor import analyze_document
from .precollect import _merge_extraction_into_record, _summarize_coverage
from .storage import AuditStore


def archive_external_source(
    store: AuditStore,
    broker_id: str,
    url: str,
    role: str = "external_media",
    label: str = "",
    notes: str = "",
    merge_findings: bool = False,
) -> dict:
    rec = store.get_broker(broker_id)
    if not rec:
        raise ValueError(f"Unknown broker_id: {broker_id}")

    # Resolve grounding/shortener redirects first so we store the true canonical URL
    resolved_url = url
    probe = quick_probe(url, timeout=20)
    if probe.get("final_url"):
        resolved_url = probe["final_url"]

    print(f"  -> External [{role}] {broker_id}: {resolved_url}")
    cap = archive_url(resolved_url)
    publisher = urlparse(cap.final_url or resolved_url).netloc

    if not cap.ok:
        reason = cap.blocked_reason or cap.error or "inaccessible"
        arch_status = "paywalled" if "402" in reason or "paywall" in reason else "blocked"
        print(f"     [{arch_status.upper()}] {reason}")
        entry = {
            "source_type": role,
            "title": cap.title or resolved_url,
            "url": cap.final_url or resolved_url,
            "publisher": publisher,
            "archive_status": arch_status,
            "evidence_file": "",
            "findings_coverage": "",
            "findings_data_types": "",
            "notes": f"{notes} (auto-capture: {reason})".strip(),
        }
        existing_urls = {x.get("url", "").rstrip("/").lower() for x in rec.get("external_sources", [])}
        if entry["url"].rstrip("/").lower() not in existing_urls:
            rec["external_sources"].append(entry)
            store.update_broker(broker_id, {"external_sources": rec["external_sources"]})
        return entry

    ev = store.save_evidence(
        broker_id=broker_id,
        content_bytes=cap.content_bytes,
        ext=cap.ext,
        role=role,
        source_url=resolved_url,
        final_url=cap.final_url,
        http_status=cap.http_status,
        title=cap.title,
        capture_method=cap.capture_method,
        label=label or publisher.split(".")[0],
        notes=notes,
    )
    analysis = analyze_document(
        content_bytes=cap.content_bytes if cap.ext == "html" else None,
        raw_text=cap.extracted_text if cap.ext == "pdf" else "",
        is_html=(cap.ext == "html"),
        page_role=role,
        evidence_file=ev["rel_path"],
        source_url=cap.final_url or resolved_url,
    )
    cov_brief = "; ".join(f"{c['value']} {c['unit']}" for c in analysis["coverage_claims"][:4])
    dt_brief = ", ".join(analysis["data_types"]["brokered"]["granular_types"][:12])

    entry = {
        "source_type": role,
        "title": cap.title or resolved_url,
        "url": cap.final_url or resolved_url,
        "publisher": publisher,
        "archive_status": "archived",
        "evidence_file": ev["rel_path"],
        "findings_coverage": cov_brief,
        "findings_data_types": dt_brief,
        "notes": notes,
    }
    rec = store.get_broker(broker_id)
    existing_urls = {x.get("url", "").rstrip("/").lower() for x in rec.get("external_sources", [])}
    if entry["url"].rstrip("/").lower() not in existing_urls:
        rec["external_sources"].append(entry)

    if merge_findings:
        _merge_extraction_into_record(rec, analysis)
        if rec["coverage"]["claims"] and rec["coverage"]["status"] in ("unknown", "not_disclosed"):
            _summarize_coverage(rec)

    store.update_broker(
        broker_id,
        {
            "external_sources": rec["external_sources"],
            "coverage": rec["coverage"],
            "data_types": rec["data_types"],
        },
    )
    print(f"     [SAVED] {ev['file_name']} ({ev['size_bytes']//1024} KB) | cov={cov_brief or '-'} | dt={len(analysis['data_types']['brokered']['granular_types'])} fields")
    return entry


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--broker-id", required=True)
    parser.add_argument("--url", required=True)
    parser.add_argument("--role", default="external_media")
    parser.add_argument("--label", default="")
    parser.add_argument("--notes", default="")
    parser.add_argument("--merge", action="store_true")
    args = parser.parse_args()
    store = AuditStore()
    archive_external_source(store, args.broker_id, args.url, role=args.role, label=args.label, notes=args.notes, merge_findings=args.merge)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
