"""Local Companion HTTP Server for the Data Broker Audit Chrome Extension.

Run with:
  .venv/bin/python -m backend.server --port 8765
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from .archiver import archive_url, extract_pdf_pages
from .batch_runner import DEFAULT_GEMINI_MODEL, BatchRunner, test_gemini_key
from .export_spreadsheet import XLSX_PATH, SPREADSHEET_DIR, export_spreadsheet_csvs
from .extractor import analyze_document
from .precollect import _merge_extraction_into_record, _summarize_coverage, precollect_broker
from .schema import (
    BROKER_STATUSES,
    CCPA_CATEGORIES,
    COVERAGE_STATUSES,
    CPPA_FILTER_META,
    EVIDENCE_ROLES,
    filter_registry_seeds,
    load_registry_csv,
    load_registry_csv_text,
)
from .storage import DATA_CSV, EVIDENCE_DIR, FULL_DATA_CSV, AuditStore

STORE = AuditStore()
BATCH_RUNNER = BatchRunner(STORE)
PRECOLLECT_LOCKS: dict[str, bool] = {}
PRECOLLECT_LOCK_GUARD = threading.Lock()

_BUNDLED_SEEDS_CACHE: list[dict[str, Any]] | None = None
_BUNDLED_CSV_LOCK = threading.Lock()
ALLOWED_SUBDIRS = {"", "track_a_legal", "track_b_commercial"}


def _get_bundled_seeds() -> tuple[list[dict[str, Any]], str]:
    global _BUNDLED_SEEDS_CACHE
    csv_path = FULL_DATA_CSV if FULL_DATA_CSV.exists() else DATA_CSV
    with _BUNDLED_CSV_LOCK:
        if _BUNDLED_SEEDS_CACHE is None:
            _BUNDLED_SEEDS_CACHE = load_registry_csv(csv_path)
        return _BUNDLED_SEEDS_CACHE, csv_path.name


def _parse_dataset_request(body: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
    source = (body.get("source") or "bundled").strip().lower()
    if source == "custom" and (body.get("csv_text") or "").strip():
        seeds = load_registry_csv_text(body["csv_text"])
        label = (body.get("file_name") or "custom.csv").strip()
    else:
        seeds, label = _get_bundled_seeds()

    raw_flags = body.get("flags")
    if raw_flags is None:
        raw_flags = ["precise_geolocation"]
    match_mode = "any" if (body.get("match_mode") or "all").lower() == "any" else "all"
    search = str(body.get("search") or "").strip()
    raw_ids = body.get("broker_ids") or ""
    if isinstance(raw_ids, list):
        broker_ids = [str(x).strip() for x in raw_ids if str(x).strip()]
    else:
        broker_ids = [x.strip() for x in re.split(r"[\s,;]+", str(raw_ids)) if x.strip()]
    try:
        limit = max(0, int(body.get("limit") or 0))
    except (TypeError, ValueError):
        limit = 0

    filtered = filter_registry_seeds(
        seeds,
        required_flags=list(raw_flags),
        match_mode=match_mode,
        search=search,
        broker_ids=broker_ids,
        limit=limit,
    )
    return seeds, filtered, label


def _json_response(handler: BaseHTTPRequestHandler, status: int, payload: Any) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
    handler.send_header("Access-Control-Allow-Headers", "Content-Type")
    handler.end_headers()
    handler.wfile.write(body)


def _read_json_body(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    length = int(handler.headers.get("Content-Length", "0") or 0)
    if length <= 0:
        return {}
    raw = handler.rfile.read(length)
    return json.loads(raw.decode("utf-8"))


class AuditRequestHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        # Compact console logging
        print(f"[API] {self.address_string()} {format % args}")

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/health":
            brokers = STORE.list_brokers()
            counts: dict[str, int] = {}
            capture_counts: dict[str, int] = {}
            llm_counts: dict[str, int] = {}
            html_failed_brokers = 0
            manual_saved_brokers = 0
            for b in brokers:
                st = b.get("status", "pending")
                counts[st] = counts.get(st, 0) + 1
                fl = STORE.compute_tracking_flags(b)
                capture_counts[fl["capture_status"]] = capture_counts.get(fl["capture_status"], 0) + 1
                llm_counts[fl["llm_status"]] = llm_counts.get(fl["llm_status"], 0) + 1
                if fl["has_html_failure"]:
                    html_failed_brokers += 1
                if fl["manually_saved"]:
                    manual_saved_brokers += 1
            return _json_response(
                self,
                200,
                {
                    "ok": True,
                    "total_brokers": len(brokers),
                    "status_counts": counts,
                    "capture_counts": capture_counts,
                    "llm_counts": llm_counts,
                    "html_failed_brokers_count": html_failed_brokers,
                    "manual_saved_brokers_count": manual_saved_brokers,
                },
            )

        if path == "/api/taxonomy":
            return _json_response(
                self,
                200,
                {
                    "ccpa_categories": CCPA_CATEGORIES,
                    "evidence_roles": EVIDENCE_ROLES,
                    "broker_statuses": BROKER_STATUSES,
                    "coverage_statuses": COVERAGE_STATUSES,
                },
            )

        if path == "/api/brokers":
            items = []
            for b in STORE.list_brokers():
                fl = STORE.compute_tracking_flags(b)
                seed_hosts = sorted(
                    {
                        urlparse(s["url"]).netloc.lower().removeprefix("www.")
                        for s in b.get("seed_urls", [])
                        if s.get("url")
                    }
                )
                items.append(
                    {
                        "row_index": b.get("row_index"),
                        "broker_id": b["broker_id"],
                        "broker_name": b["broker_name"],
                        "dba": b.get("dba", ""),
                        "slug": b["slug"],
                        "status": b.get("status", "pending"),
                        "capture_status": fl["capture_status"],
                        "has_html_failure": fl["has_html_failure"],
                        "unresolved_failure_count": fl["unresolved_failure_count"],
                        "manually_saved": fl["manually_saved"],
                        "manual_saved_count": fl["manual_saved_count"],
                        "llm_status": fl["llm_status"],
                        "llm_analyzed": fl["llm_analyzed"],
                        "llm_model": fl["llm_model"],
                        "coverage_status": b.get("coverage", {}).get("status", "unknown"),
                        "coverage_claims_count": len(b.get("coverage", {}).get("claims", [])),
                        "brokered_ccpa_count": len(b.get("data_types", {}).get("brokered", {}).get("ccpa_categories", [])),
                        "evidence_count": len(b.get("evidence_files", [])),
                        "external_count": len(b.get("external_sources", [])),
                        "manual_needed_count": len(b.get("manual_needed", [])),
                        "manual_needed_urls": [m.get("url", "") for m in b.get("manual_needed", []) if m.get("url")],
                        "seed_hosts": seed_hosts,
                        "updated_at_utc": b.get("updated_at_utc", ""),
                    }
                )
            return _json_response(self, 200, {"brokers": items})

        if path == "/api/dataset/info":
            seeds, csv_name = _get_bundled_seeds()
            filtered = filter_registry_seeds(seeds, required_flags=["precise_geolocation"])
            return _json_response(
                self,
                200,
                {
                    "ok": True,
                    "bundled_file": csv_name,
                    "total_rows": filtered["total_rows"],
                    "default_flags": ["precise_geolocation"],
                    "default_matched_count": filtered["matched_count"],
                    "flag_meta": CPPA_FILTER_META,
                    "flag_counts": filtered["flag_counts"],
                    "default_model": DEFAULT_GEMINI_MODEL,
                },
            )

        if path == "/api/batch/status":
            return _json_response(self, 200, BATCH_RUNNER.get_status())

        if path == "/api/manual-batch":
            queue = []
            for b in STORE.list_brokers():
                for m in b.get("manual_needed", []):
                    queue.append(
                        {
                            "broker_id": b["broker_id"],
                            "broker_name": b["broker_name"],
                            "slug": b["slug"],
                            "url": m.get("url", ""),
                            "role": m.get("role", "official_other"),
                            "subdir": m.get("subdir", ""),
                            "reason": m.get("reason", ""),
                            "detected_at_utc": m.get("detected_at_utc", ""),
                        }
                    )
            return _json_response(self, 200, {"total": len(queue), "items": queue})

        m_broker = re.match(r"^/api/brokers/([^/]+)$", path)
        if m_broker:
            bid = unquote(m_broker.group(1))
            rec = STORE.get_broker(bid)
            if not rec:
                return _json_response(self, 404, {"error": "broker_not_found"})
            return _json_response(self, 200, rec)

        # Serve archived evidence files (root, track_a_legal/, or track_b_commercial/) for browser preview
        m_ev = re.match(r"^/evidence/([^/]+)/((?:(?:track_a_legal|track_b_commercial)/)?[^/]+)$", path)
        if m_ev:
            slug = unquote(m_ev.group(1))
            subpath = unquote(m_ev.group(2))
            if ".." in slug or ".." in subpath or subpath.startswith("/"):
                return _json_response(self, 400, {"error": "invalid_path"})
            fpath = (EVIDENCE_DIR / slug / subpath).resolve()
            if not str(fpath).startswith(str(EVIDENCE_DIR.resolve())) or not fpath.exists():
                return _json_response(self, 404, {"error": "file_not_found"})
            data = fpath.read_bytes()
            ctype, _ = mimetypes.guess_type(str(fpath))
            if fpath.suffix.lower() == ".html":
                ctype = "text/html; charset=utf-8"
            elif fpath.suffix.lower() == ".pdf":
                ctype = "application/pdf"
            elif fpath.suffix.lower() == ".json":
                ctype = "application/json; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype or "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)
            return

        return _json_response(self, 404, {"error": "not_found"})

    def do_PUT(self) -> None:
        parsed = urlparse(self.path)
        m_broker = re.match(r"^/api/brokers/([^/]+)$", parsed.path)
        if m_broker:
            bid = unquote(m_broker.group(1))
            if not STORE.get_broker(bid):
                return _json_response(self, 404, {"error": "broker_not_found"})
            try:
                patch = _read_json_body(self)
                updated = STORE.update_broker(bid, patch)
                return _json_response(self, 200, updated)
            except Exception as exc:
                return _json_response(self, 400, {"error": str(exc)})
        return _json_response(self, 404, {"error": "not_found"})

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        m_del = re.match(r"^/api/brokers/([^/]+)/evidence/([^/]+)$", parsed.path)
        if m_del:
            bid = unquote(m_del.group(1))
            fname = unquote(m_del.group(2))
            ok = STORE.delete_evidence(bid, fname)
            if not ok:
                return _json_response(self, 404, {"error": "evidence_not_found"})
            return _json_response(self, 200, {"ok": True, "broker": STORE.get_broker(bid)})
        return _json_response(self, 404, {"error": "not_found"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/reload":
            STORE.reload()
            return _json_response(self, 200, {"ok": True})

        if path == "/api/gemini/test":
            try:
                body = _read_json_body(self)
                res = test_gemini_key(body.get("api_key", ""), body.get("model") or DEFAULT_GEMINI_MODEL)
                return _json_response(self, 200 if res.get("ok") else 400, res)
            except Exception as exc:
                return _json_response(self, 400, {"ok": False, "error": str(exc)})

        if path == "/api/dataset/preview":
            try:
                body = _read_json_body(self)
                _, filtered, label = _parse_dataset_request(body)
                matched = filtered["matched_seeds"]
                already_audited = 0
                sample = []
                for s in matched:
                    existing = STORE.get_broker(s["broker_id"])
                    is_audited = bool(existing and (existing.get("llm_extraction") or {}).get("completed"))
                    if is_audited:
                        already_audited += 1
                    if len(sample) < 8:
                        sample.append(
                            {
                                "broker_id": s["broker_id"],
                                "broker_name": s["broker_name"],
                                "primary_website_raw": s.get("primary_website_raw", ""),
                                "already_audited": is_audited,
                            }
                        )
                return _json_response(
                    self,
                    200,
                    {
                        "ok": True,
                        "dataset_label": label,
                        "total_rows": filtered["total_rows"],
                        "matched_before_limit": filtered["matched_before_limit"],
                        "matched_count": filtered["matched_count"],
                        "already_audited_count": already_audited,
                        "flag_counts": filtered["flag_counts"],
                        "flag_meta": CPPA_FILTER_META,
                        "sample": sample,
                    },
                )
            except Exception as exc:
                return _json_response(self, 400, {"ok": False, "error": str(exc)})

        if path == "/api/batch/start":
            try:
                body = _read_json_body(self)
                dataset_cfg = body.get("dataset") or {}
                _, filtered, _ = _parse_dataset_request(dataset_cfg)
                matched = filtered["matched_seeds"]
                if not matched:
                    return _json_response(self, 400, {"ok": False, "error": "No brokers matched the current filter."})
                # Safely merge any newly selected brokers into STORE without touching existing audited records
                merge_info = STORE.merge_seeds(matched)
                broker_ids = [str(s["broker_id"]) for s in matched]
                status = BATCH_RUNNER.start_batch(
                    broker_ids=broker_ids,
                    api_key=str(body.get("api_key") or ""),
                    model=str(body.get("model") or DEFAULT_GEMINI_MODEL),
                    functions=body.get("functions") or {"coverage": True, "data_types": True, "external": True},
                    skip_completed=bool(body.get("skip_completed", True)),
                    workers=int(body.get("workers") or 3),
                )
                return _json_response(self, 200, {"ok": True, "merge_info": merge_info, "status": status})
            except ValueError as exc:
                return _json_response(self, 400, {"ok": False, "error": str(exc)})
            except RuntimeError as exc:
                return _json_response(self, 409, {"ok": False, "error": str(exc)})
            except Exception as exc:
                return _json_response(self, 500, {"ok": False, "error": str(exc)})

        if path == "/api/batch/pause":
            return _json_response(self, 200, {"ok": True, "status": BATCH_RUNNER.pause()})

        if path == "/api/batch/resume":
            return _json_response(self, 200, {"ok": True, "status": BATCH_RUNNER.resume()})

        if path == "/api/batch/stop":
            return _json_response(self, 200, {"ok": True, "status": BATCH_RUNNER.stop()})

        if path == "/api/batch/reanalyze-manual":
            try:
                body = _read_json_body(self)
                status = BATCH_RUNNER.start_reanalyze_manual(
                    api_key=str(body.get("api_key") or ""),
                    model=str(body.get("model") or DEFAULT_GEMINI_MODEL),
                    broker_ids=body.get("broker_ids"),
                )
                return _json_response(self, 200, {"ok": True, "status": status})
            except ValueError as exc:
                return _json_response(self, 400, {"ok": False, "error": str(exc)})
            except RuntimeError as exc:
                return _json_response(self, 409, {"ok": False, "error": str(exc)})
            except Exception as exc:
                return _json_response(self, 500, {"ok": False, "error": str(exc)})

        if path == "/api/manual/dismiss":
            try:
                body = _read_json_body(self)
                bid = str(body.get("broker_id") or "").strip()
                url = str(body.get("url") or "").strip()
                if not bid or not url or not STORE.get_broker(bid):
                    return _json_response(self, 400, {"ok": False, "error": "invalid_broker_or_url"})
                STORE.resolve_manual_needed(bid, url, resolved_by_manual=False)
                BATCH_RUNNER.mark_manual_item_resolved(bid, url)
                return _json_response(self, 200, {"ok": True})
            except Exception as exc:
                return _json_response(self, 400, {"ok": False, "error": str(exc)})

        if path == "/api/export":
            try:
                counts = export_spreadsheet_csvs()
                return _json_response(
                    self,
                    200,
                    {
                        "ok": True,
                        "counts": counts,
                        "xlsx_path": str(XLSX_PATH),
                        "csv_dir": str(SPREADSHEET_DIR),
                    },
                )
            except Exception as exc:
                return _json_response(self, 500, {"ok": False, "error": str(exc)})

        if path == "/api/analyze-text":
            try:
                body = _read_json_body(self)
                text = body.get("text", "")
                html = body.get("html", "")
                role = body.get("role", "official_other")
                source_url = body.get("source_url", "")
                analysis = analyze_document(
                    content_bytes=html.encode("utf-8") if html else None,
                    raw_text=text,
                    is_html=bool(html),
                    page_role=role,
                    evidence_file="(live_tab_preview)",
                    source_url=source_url,
                )
                return _json_response(self, 200, {"ok": True, "analysis": analysis})
            except Exception as exc:
                return _json_response(self, 400, {"error": str(exc)})

        m_html = re.match(r"^/api/brokers/([^/]+)/evidence/html$", path)
        if m_html:
            bid = unquote(m_html.group(1))
            rec = STORE.get_broker(bid)
            if not rec:
                return _json_response(self, 404, {"error": "broker_not_found"})
            try:
                body = _read_json_body(self)
                html_str = body.get("html", "")
                if not html_str or len(html_str) < 100:
                    return _json_response(self, 400, {"error": "empty_html"})
                role = body.get("role", "official_other")
                subdir = (body.get("subdir") or "").strip()
                if subdir not in ALLOWED_SUBDIRS:
                    subdir = ""
                source_url = body.get("source_url", "")
                final_url = body.get("final_url", source_url)
                target_url = body.get("target_url", "")
                title = body.get("title", "")
                label = body.get("label", "")
                notes = body.get("notes", "")
                auto_merge = bool(body.get("auto_merge", True))

                html_bytes = html_str.encode("utf-8")
                ev = STORE.save_evidence(
                    broker_id=bid,
                    content_bytes=html_bytes,
                    ext="html",
                    role=role,
                    source_url=source_url,
                    final_url=final_url,
                    http_status=200,
                    title=title,
                    capture_method="chrome_extension_singlefile",
                    label=label,
                    notes=notes,
                    subdir=subdir,
                )
                # Resolve matching URL(s) in manual queue and active batch runner
                for u_res in {source_url, final_url, target_url}:
                    if u_res:
                        STORE.resolve_manual_needed(bid, u_res, resolved_by_manual=True, role=role)
                        BATCH_RUNNER.mark_manual_item_resolved(bid, u_res)

                analysis = analyze_document(
                    content_bytes=html_bytes,
                    is_html=True,
                    page_role=role,
                    evidence_file=ev["rel_path"],
                    evidence_sha256=ev["sha256"],
                    source_url=final_url or source_url,
                )
                added = {}
                if auto_merge:
                    rec = STORE.get_broker(bid)
                    added = _merge_extraction_into_record(rec, analysis)
                    if rec["coverage"]["status"] in ("unknown", "inaccessible", "not_disclosed") and rec["coverage"]["claims"]:
                        _summarize_coverage(rec)
                    # If external role, also add entry to external_sources if not already listed
                    if role.startswith("external_"):
                        existing_urls = {x.get("url", "").rstrip("/").lower() for x in rec.get("external_sources", [])}
                        if (final_url or source_url).rstrip("/").lower() not in existing_urls:
                            rec["external_sources"].append(
                                {
                                    "source_type": role,
                                    "title": title or final_url or source_url,
                                    "url": final_url or source_url,
                                    "publisher": urlparse(final_url or source_url).netloc,
                                    "archive_status": "archived",
                                    "evidence_file": ev["rel_path"],
                                    "findings_coverage": "; ".join(f"{c['value']} {c['unit']}" for c in analysis["coverage_claims"][:3]),
                                    "findings_data_types": ", ".join(analysis["data_types"]["brokered"]["granular_types"][:8]),
                                    "notes": notes,
                                }
                            )
                    if rec["status"] == "pending":
                        rec["status"] = "in_review"
                    STORE.update_broker(
                        bid,
                        {
                            "status": rec["status"],
                            "coverage": rec["coverage"],
                            "data_types": rec["data_types"],
                            "external_sources": rec["external_sources"],
                        },
                    )

                return _json_response(
                    self,
                    200,
                    {
                        "ok": True,
                        "evidence": ev,
                        "added": added,
                        "analysis": analysis,
                        "broker": STORE.get_broker(bid),
                    },
                )
            except Exception as exc:
                return _json_response(self, 500, {"error": str(exc)})

        m_url = re.match(r"^/api/brokers/([^/]+)/evidence/url$", path)
        if m_url:
            bid = unquote(m_url.group(1))
            rec = STORE.get_broker(bid)
            if not rec:
                return _json_response(self, 404, {"error": "broker_not_found"})
            try:
                body = _read_json_body(self)
                url = body.get("url", "").strip()
                role = body.get("role", "official_other")
                subdir = (body.get("subdir") or "").strip()
                if subdir not in ALLOWED_SUBDIRS:
                    subdir = ""
                target_url = body.get("target_url", "")
                label = body.get("label", "")
                notes = body.get("notes", "")
                auto_merge = bool(body.get("auto_merge", True))
                if not url:
                    return _json_response(self, 400, {"error": "missing_url"})

                cap = archive_url(url)
                if not cap.ok:
                    return _json_response(
                        self,
                        422,
                        {
                            "ok": False,
                            "blocked_reason": cap.blocked_reason,
                            "error": cap.error or cap.blocked_reason,
                        },
                    )
                ev = STORE.save_evidence(
                    broker_id=bid,
                    content_bytes=cap.content_bytes,
                    ext=cap.ext,
                    role=role,
                    source_url=url,
                    final_url=cap.final_url,
                    http_status=cap.http_status,
                    title=cap.title,
                    capture_method="chrome_extension_pdf" if cap.ext == "pdf" and body.get("from_extension") else cap.capture_method,
                    label=label,
                    notes=notes,
                    subdir=subdir,
                )
                for u_res in {url, cap.final_url or "", target_url}:
                    if u_res:
                        STORE.resolve_manual_needed(bid, u_res, resolved_by_manual=True, role=role)
                        BATCH_RUNNER.mark_manual_item_resolved(bid, u_res)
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
                added = {}
                if auto_merge:
                    rec = STORE.get_broker(bid)
                    added = _merge_extraction_into_record(rec, analysis)
                    if rec["coverage"]["claims"]:
                        _summarize_coverage(rec)
                    if role.startswith("external_"):
                        existing_urls = {x.get("url", "").rstrip("/").lower() for x in rec.get("external_sources", [])}
                        if (cap.final_url or url).rstrip("/").lower() not in existing_urls:
                            rec["external_sources"].append(
                                {
                                    "source_type": role,
                                    "title": cap.title or url,
                                    "url": cap.final_url or url,
                                    "publisher": urlparse(cap.final_url or url).netloc,
                                    "archive_status": "archived",
                                    "evidence_file": ev["rel_path"],
                                    "findings_coverage": "; ".join(f"{c['value']} {c['unit']}" for c in analysis["coverage_claims"][:3]),
                                    "findings_data_types": ", ".join(analysis["data_types"]["brokered"]["granular_types"][:8]),
                                    "notes": notes,
                                }
                            )
                    STORE.update_broker(
                        bid,
                        {
                            "coverage": rec["coverage"],
                            "data_types": rec["data_types"],
                            "external_sources": rec["external_sources"],
                        },
                    )
                return _json_response(
                    self,
                    200,
                    {
                        "ok": True,
                        "evidence": ev,
                        "added": added,
                        "broker": STORE.get_broker(bid),
                    },
                )
            except Exception as exc:
                return _json_response(self, 500, {"error": str(exc)})

        m_llm = re.match(r"^/api/brokers/([^/]+)/llm-extract$", path)
        if m_llm:
            bid = unquote(m_llm.group(1))
            rec = STORE.get_broker(bid)
            if not rec:
                return _json_response(self, 404, {"error": "broker_not_found"})
            if not rec.get("evidence_files"):
                return _json_response(self, 400, {"error": "no_evidence_files"})
            try:
                from .llm_extract import apply_llm_result_to_broker, build_sectioned_corpus, call_llm_api

                body = _read_json_body(self)
                provider = body.get("provider") or "gemini"
                model = body.get("model") or ""
                corpus, sec_index = build_sectioned_corpus(rec)
                llm_json = call_llm_api(provider, model, corpus)
                updated = apply_llm_result_to_broker(
                    STORE, bid, llm_json, sec_index, provider=provider, model=model or "default", use_api=False
                )
                return _json_response(self, 200, {"ok": True, "broker": updated})
            except Exception as exc:
                return _json_response(self, 500, {"error": str(exc)})

        m_pre = re.match(r"^/api/brokers/([^/]+)/precollect$", path)
        if m_pre:
            bid = unquote(m_pre.group(1))
            if not STORE.get_broker(bid):
                return _json_response(self, 404, {"error": "broker_not_found"})
            with PRECOLLECT_LOCK_GUARD:
                if PRECOLLECT_LOCKS.get(bid):
                    return _json_response(self, 409, {"error": "already_running"})
                PRECOLLECT_LOCKS[bid] = True
            try:
                body = _read_json_body(self)
                force = bool(body.get("force", True))
                rec = precollect_broker(STORE, bid, force=force)
                return _json_response(self, 200, {"ok": True, "broker": rec})
            except Exception as exc:
                return _json_response(self, 500, {"error": str(exc)})
            finally:
                with PRECOLLECT_LOCK_GUARD:
                    PRECOLLECT_LOCKS.pop(bid, None)

        return _json_response(self, 404, {"error": "not_found"})


def main() -> int:
    parser = argparse.ArgumentParser(description="Local Companion Server for Data Broker Audit Extension")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), AuditRequestHandler)
    print(f"Data Broker Audit Companion Server listening on http://{args.host}:{args.port}")
    print(f"Loaded {len(STORE.list_brokers())} brokers from {STORE.csv_path}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down companion server.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
