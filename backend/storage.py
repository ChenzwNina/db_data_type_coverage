"""Persistent, resumable, audit-grade storage manager for broker records and frozen evidence."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .schema import CCPA_CATEGORIES, create_empty_broker_record, load_registry_csv, slugify

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_CSV = REPO_ROOT / "data" / "california_data_broker_registry_2026.csv"
FULL_DATA_CSV = REPO_ROOT / "data" / "california_data_broker_registry_2026_full.csv"
EVIDENCE_DIR = REPO_ROOT / "evidence"
OUTPUT_DIR = REPO_ROOT / "output"
STATE_PATH = OUTPUT_DIR / "state.json"
DETAILED_JSONL_PATH = OUTPUT_DIR / "brokers_detailed.jsonl"
SUMMARY_CSV_PATH = OUTPUT_DIR / "brokers_summary.csv"
MANUAL_QUEUE_CSV_PATH = OUTPUT_DIR / "manual_queue.csv"

_LOCK = threading.RLock()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding=encoding)
    os.replace(tmp, path)


def spreadsheet_safe_cell(val: Any, max_len: int = 30000) -> str:
    """Sanitize a cell for Excel / Google Sheets / Numbers compatibility:
    - flattens embedded CR/LF newlines to spaces
    - neutralizes leading formula trigger chars (=, +, -, @) to prevent #NAME? / formula injection
    - respects Excel's 32,767 char per-cell limit
    """
    if val is None:
        return ""
    s = re.sub(r"[\r\n]+", " ", str(val)).strip()
    if len(s) > max_len:
        s = s[: max_len - 3] + "..."
    if s and s[0] in ("=", "+", "-", "@") and not re.fullmatch(r"-\d+(?:\.\d+)?", s):
        s = "'" + s
    return s


def _norm_host_path(url: str) -> tuple[str, str]:
    if not url:
        return "", ""
    p = urlparse(url.strip())
    host = p.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = (p.path or "").rstrip("/").lower()
    return host, path


def _is_404_evidence(ev: dict[str, Any]) -> bool:
    if ev.get("format") == "pdf":
        return False
    title = (ev.get("title") or "").strip().lower()
    return bool(re.search(r"\bpage not found\b|^404\b|\b404\s*[—–\-|]", title))


def compute_url_audit_status(rec: dict[str, Any]) -> dict[str, Any]:
    """Compute clear, spreadsheet-facing audit status and URL lists for a broker:
    - status:
        * 'complete':         >=1 official URL has proof & is analyzed, and 0 failed URLs
        * 'partial complete': >=1 official URL has proof & is analyzed, and >=1 failed URL
        * 'failed':           0 official URLs have proof & are analyzed
    - proof_analyzed_urls: list of deduplicated official URLs with valid proof AND completed LLM analysis
    - failed_urls: list of 'url (reason)' entries covering:
        * proof saved but not yet analyzed (proof_saved_not_analyzed)
        * saved page is a 404 Page Not Found (404_page_not_found)
        * wanted seed URLs from CSV that failed (dns_unresolved, connection_failed, antibot/403, 404, not_captured, etc.)
    """
    llm = rec.get("llm_extraction") or {}
    llm_ok = llm.get("status") == "analyzed"
    ext_at = llm.get("extracted_at_utc") or ""

    fc_map: dict[tuple[str, str], str] = {}
    for fc in rec.get("failed_captures") or []:
        u = fc.get("url") or ""
        if u:
            fc_map[_norm_host_path(u)] = fc.get("reason") or "capture_failed"
    for m in rec.get("manual_needed") or []:
        u = m.get("url") or ""
        if u:
            fc_map[_norm_host_path(u)] = m.get("reason") or "manual_needed"

    analyzed_urls: list[str] = []
    analyzed_seen: set[tuple[str, str]] = set()
    analyzed_hp: set[tuple[str, str]] = set()
    analyzed_hosts: set[str] = set()

    failed_urls: list[str] = []
    failed_seen: set[tuple[str, str]] = set()

    def _add_failed(url: str, reason: str) -> None:
        hp = _norm_host_path(url)
        key = hp if hp[0] else (url, "")
        if key not in failed_seen:
            failed_seen.add(key)
            failed_urls.append(f"{url} ({reason})")

    for ev in rec.get("evidence_files") or []:
        if (ev.get("role") or "").startswith("external_"):
            continue
        url = ev.get("source_url") or ev.get("final_url") or ev.get("rel_path", "")
        hp_src = _norm_host_path(ev.get("source_url") or "")
        hp_fin = _norm_host_path(ev.get("final_url") or "")

        if _is_404_evidence(ev):
            _add_failed(url, "404_page_not_found")
            continue

        cap_at = ev.get("captured_at_utc") or ""
        was_analyzed = llm_ok and (not ext_at or not cap_at or cap_at <= ext_at)
        if was_analyzed:
            key = hp_src if hp_src[0] else (url, "")
            if key not in analyzed_seen:
                analyzed_seen.add(key)
                analyzed_urls.append(url)
            if hp_src[0]:
                analyzed_hp.add(hp_src)
                analyzed_hosts.add(hp_src[0])
            if hp_fin[0]:
                analyzed_hp.add(hp_fin)
                analyzed_hosts.add(hp_fin[0])
        else:
            _add_failed(url, "proof_saved_not_analyzed")

    for seed in rec.get("seed_urls") or []:
        su = seed.get("url") or ""
        if not su:
            continue
        hp = _norm_host_path(su)
        if hp in analyzed_hp:
            continue
        # Root homepage redirected to localized/default landing page on the same host (e.g. /en, /default.mi)
        if hp[1] == "" and hp[0] in analyzed_hosts:
            continue
        reason = fc_map.get(hp, "not_captured")
        _add_failed(su, reason)

    if len(analyzed_urls) == 0:
        audit_status = "failed"
    elif len(failed_urls) == 0:
        audit_status = "complete"
    else:
        audit_status = "partial complete"

    return {
        "status": audit_status,
        "proof_analyzed_urls": analyzed_urls,
        "failed_urls": failed_urls,
    }


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class AuditStore:
    """Thread-safe, resumable store backed by per-broker JSON/manifests + aggregated CSV/JSONL."""

    def __init__(self, csv_path: Path = DATA_CSV):
        self.csv_path = Path(csv_path)
        EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        self._seeds: dict[str, dict[str, Any]] = {}
        self._order: list[str] = []
        self._records: dict[str, dict[str, Any]] = {}
        self._load_or_init()

    def _load_or_init(self) -> None:
        with _LOCK:
            seeds = load_registry_csv(self.csv_path)
            self._seeds = {s["broker_id"]: s for s in seeds}
            self._order = [s["broker_id"] for s in seeds]

            # Load existing detailed records if present (preserving any previously merged custom/full-registry brokers)
            extra_order: list[str] = []
            if DETAILED_JSONL_PATH.exists():
                for line in DETAILED_JSONL_PATH.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                        bid = str(rec.get("broker_id", "")).strip()
                        if bid:
                            self._records[bid] = rec
                            if bid not in self._seeds:
                                extra_order.append(bid)
                    except json.JSONDecodeError:
                        continue

            for bid in extra_order:
                if bid not in self._order:
                    self._order.append(bid)

            # Ensure all CSV rows exist and carry fresh seed metadata
            changed = False
            for bid in self._order:
                seed = self._seeds.get(bid)
                if not seed:
                    continue
                if bid not in self._records:
                    self._records[bid] = create_empty_broker_record(seed)
                    changed = True
                else:
                    # Keep seed-derived reference info up to date without wiping audited data
                    rec = self._records[bid]
                    rec.setdefault("external_search_links", seed["external_search_links"])
                    rec.setdefault("cppa_self_disclosed", seed["cppa_self_disclosed"])
                    rec.setdefault("seed_urls", seed["seed_urls"])
                    rec.setdefault("slug", seed["slug"])
                    rec.setdefault("row_index", seed["row_index"])
                    rec.setdefault("failed_captures", [])
                    rec.setdefault(
                        "llm_extraction",
                        {
                            "status": "analyzed" if (rec.get("llm_extraction") or {}).get("completed") else "not_analyzed",
                            "completed": False,
                            "provider": "",
                            "model": "",
                            "verified_quotes": 0,
                            "unverified_quotes": 0,
                            "error": "",
                            "extracted_at_utc": "",
                        },
                    )

            if changed or not STATE_PATH.exists():
                self.export_all()

    def merge_seeds(self, seeds: list[dict[str, Any]]) -> dict[str, int]:
        """Safely merge broker seeds from a filtered/uploaded CSV without overwriting existing audited records."""
        with _LOCK:
            added = 0
            existing = 0
            next_row_idx = max((int(r.get("row_index") or 0) for r in self._records.values()), default=0)
            for seed in seeds:
                bid = str(seed["broker_id"]).strip()
                if not bid:
                    continue
                self._seeds[bid] = seed
                if bid in self._records:
                    existing += 1
                    rec = self._records[bid]
                    rec.setdefault("external_search_links", seed["external_search_links"])
                    rec.setdefault("cppa_self_disclosed", seed["cppa_self_disclosed"])
                    if not rec.get("seed_urls") and seed.get("seed_urls"):
                        rec["seed_urls"] = seed["seed_urls"]
                else:
                    next_row_idx += 1
                    seed_copy = dict(seed)
                    seed_copy["row_index"] = next_row_idx
                    self._records[bid] = create_empty_broker_record(seed_copy)
                    if bid not in self._order:
                        self._order.append(bid)
                    added += 1
            if added > 0:
                self.export_all()
            return {"added": added, "existing": existing, "total": len(self._order)}

    def reload(self) -> None:
        with _LOCK:
            self._records.clear()
            self._load_or_init()

    def list_brokers(self) -> list[dict[str, Any]]:
        with _LOCK:
            return [self._records[bid] for bid in self._order]

    def get_broker(self, broker_id: str) -> dict[str, Any] | None:
        with _LOCK:
            rec = self._records.get(str(broker_id))
            return json.loads(json.dumps(rec)) if rec is not None else None

    def clear_manual_needed(self, broker_id: str) -> None:
        with _LOCK:
            rec = self._records.get(str(broker_id))
            if rec is not None:
                rec["manual_needed"] = []
                rec["updated_at_utc"] = utc_now_iso()
                self.export_all()

    def broker_evidence_dir(self, broker_id: str) -> Path:
        rec = self._records[str(broker_id)]
        d = EVIDENCE_DIR / rec["slug"]
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _manifest_path(self, broker_id: str) -> Path:
        return self.broker_evidence_dir(broker_id) / "manifest.json"

    def _next_evidence_filename(
        self, target_dir: Path, role: str, ext: str, label: str = "", subdir: str = ""
    ) -> str:
        if subdir == "track_a_legal" or role.startswith("legal_"):
            prefix = "legal"
        elif subdir == "track_b_commercial" or role.startswith("commercial_"):
            prefix = "commercial"
        elif role.startswith("external_"):
            prefix = "external"
        else:
            prefix = "official"
        role_short = (
            role.replace("official_", "")
            .replace("external_", "")
            .replace("legal_", "")
            .replace("commercial_", "")
        )
        safe_label = slugify(label, max_len=28) if label else role_short
        existing = list(target_dir.glob(f"{prefix}_*")) if target_dir.exists() else []
        max_num = 0
        for p in existing:
            m = re.match(rf"^{prefix}_(\d+)_", p.name)
            if m:
                max_num = max(max_num, int(m.group(1)))
        next_num = max_num + 1
        ext_clean = ext.lstrip(".").lower()
        return f"{prefix}_{next_num:02d}_{safe_label}.{ext_clean}"

    def save_evidence(
        self,
        broker_id: str,
        content_bytes: bytes,
        ext: str,
        role: str,
        source_url: str,
        final_url: str = "",
        http_status: int | None = None,
        title: str = "",
        capture_method: str = "singlefile_cli",
        label: str = "",
        notes: str = "",
        subdir: str = "",
    ) -> dict[str, Any]:
        """Persist a frozen single-file HTML or raw PDF plus manifest metadata & SHA-256."""
        with _LOCK:
            rec = self._records[str(broker_id)]
            broker_dir = self.broker_evidence_dir(broker_id)
            target_dir = (broker_dir / subdir) if subdir else broker_dir
            target_dir.mkdir(parents=True, exist_ok=True)
            digest = sha256_bytes(content_bytes)

            # Deduplicate if exact same sha256 + role + subdir already archived
            for ev in rec["evidence_files"]:
                if (
                    ev.get("sha256") == digest
                    and ev.get("role") == role
                    and (ev.get("track") or "") == subdir
                ):
                    return ev

            filename = self._next_evidence_filename(
                target_dir, role=role, ext=ext, label=label, subdir=subdir
            )
            abs_path = target_dir / filename
            atomic_write_bytes(abs_path, content_bytes)

            rel_path = str(abs_path.relative_to(REPO_ROOT))
            entry = {
                "file_name": filename,
                "rel_path": rel_path,
                "role": role,
                "track": subdir,
                "format": ext.lstrip(".").lower(),
                "source_url": source_url,
                "final_url": final_url or source_url,
                "http_status": http_status,
                "title": title,
                "capture_method": capture_method,
                "size_bytes": len(content_bytes),
                "sha256": digest,
                "captured_at_utc": utc_now_iso(),
                "notes": notes,
            }

            rec["evidence_files"].append(entry)
            rec["updated_at_utc"] = utc_now_iso()
            self._write_manifest(broker_id)
            self.export_all()
            return entry

    def delete_evidence(self, broker_id: str, file_name: str) -> bool:
        with _LOCK:
            rec = self._records.get(str(broker_id))
            if not rec:
                return False
            kept = []
            removed = False
            for ev in rec["evidence_files"]:
                if ev.get("file_name") == file_name or ev.get("rel_path") == file_name:
                    removed = True
                    fp = (REPO_ROOT / ev["rel_path"]) if ev.get("rel_path") else (self.broker_evidence_dir(broker_id) / file_name)
                    if fp.exists():
                        fp.unlink()
                else:
                    kept.append(ev)
            if removed:
                rec["evidence_files"] = kept
                rec["updated_at_utc"] = utc_now_iso()
                self._write_manifest(broker_id)
                self.export_all()
            return removed

    def _write_manifest(self, broker_id: str) -> None:
        rec = self._records[str(broker_id)]
        manifest = {
            "broker_id": rec["broker_id"],
            "broker_name": rec["broker_name"],
            "dba": rec["dba"],
            "slug": rec["slug"],
            "updated_at_utc": rec["updated_at_utc"] or utc_now_iso(),
            "evidence_files": rec["evidence_files"],
        }
        atomic_write_text(self._manifest_path(broker_id), json.dumps(manifest, indent=2, ensure_ascii=False))

    def update_broker(self, broker_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        """Apply partial or full updates to a broker's structured audit fields."""
        with _LOCK:
            rec = self._records[str(broker_id)]
            for key in (
                "status",
                "coverage",
                "data_types",
                "external_sources",
                "external_checked_at_utc",
                "manual_needed",
                "failed_captures",
                "notes",
                "llm_extraction",
            ):
                if key in patch:
                    rec[key] = patch[key]
            rec["updated_at_utc"] = utc_now_iso()
            if rec["evidence_files"] or self._manifest_path(broker_id).exists():
                self._write_manifest(broker_id)
            self.export_all()
            return rec

    def add_manual_needed(
        self,
        broker_id: str,
        url: str,
        reason: str,
        role: str = "official_other",
        subdir: str = "",
    ) -> None:
        with _LOCK:
            rec = self._records[str(broker_id)]
            now = utc_now_iso()
            # 1. Track active manual_needed queue
            found_m = False
            for item in rec["manual_needed"]:
                if item.get("url") == url:
                    item["reason"] = reason
                    item["detected_at_utc"] = now
                    if subdir:
                        item["subdir"] = subdir
                    found_m = True
                    break
            if not found_m:
                rec["manual_needed"].append(
                    {
                        "url": url,
                        "reason": reason,
                        "role": role,
                        "subdir": subdir,
                        "detected_at_utc": now,
                    }
                )

            # 2. Record persistently in failed_captures so audit history keeps track of HTML proof failures
            fc = rec.setdefault("failed_captures", [])
            found_f = False
            for item in fc:
                if item.get("url") == url:
                    item["reason"] = reason
                    item["failed_at_utc"] = now
                    item["resolved_by_manual"] = False
                    if subdir:
                        item["subdir"] = subdir
                    found_f = True
                    break
            if not found_f:
                fc.append(
                    {
                        "url": url,
                        "role": role,
                        "subdir": subdir,
                        "reason": reason,
                        "failed_at_utc": now,
                        "resolved_by_manual": False,
                    }
                )

            rec["updated_at_utc"] = now
            self.export_all()

    def resolve_manual_needed(self, broker_id: str, url: str, resolved_by_manual: bool = True, role: str = "") -> None:
        with _LOCK:
            rec = self._records[str(broker_id)]
            from urllib.parse import urlparse

            def _base(u: str) -> str:
                p = urlparse(u or "")
                return f"{p.netloc.lower().removeprefix('www.')}{p.path.rstrip('/').lower()}"

            norm = (url or "").rstrip("/").lower()
            base_in = _base(url)
            host_in = urlparse(url or "").netloc.lower().removeprefix("www.")

            def _matches(m: dict[str, Any]) -> bool:
                mu = (m.get("url") or "").rstrip("/").lower()
                if mu == norm or _base(mu) == base_in:
                    return True
                # Also match redirected privacy URLs on the same host when role matches
                if role and m.get("role") == role and host_in:
                    m_host = urlparse(mu).netloc.lower().removeprefix("www.")
                    if m_host == host_in and len(rec.get("manual_needed", [])) == 1:
                        return True
                return False

            rec["manual_needed"] = [m for m in rec["manual_needed"] if not _matches(m)]
            if resolved_by_manual:
                for item in rec.setdefault("failed_captures", []):
                    if _matches(item):
                        item["resolved_by_manual"] = True
            rec["updated_at_utc"] = utc_now_iso()
            self.export_all()

    @staticmethod
    def compute_tracking_flags(r: dict[str, Any]) -> dict[str, Any]:
        """Compute clean orthogonal status flags for dashboard, CSV, and Chrome Side Panel filtering."""
        evs = r.get("evidence_files", [])
        mans = r.get("manual_needed", [])
        failed_log = r.get("failed_captures", [])
        manual_saved_files = [
            e["rel_path"]
            for e in evs
            if e.get("capture_method") in ("chrome_extension_singlefile", "chrome_extension_pdf", "manual_save")
        ]
        auto_saved_files = [e["rel_path"] for e in evs if e["rel_path"] not in manual_saved_files]
        unresolved_failures = [m for m in mans]

        if not evs and not unresolved_failures:
            capture_status = "pending"
        elif not evs and unresolved_failures:
            capture_status = "html_failed"
        elif unresolved_failures and evs:
            capture_status = "partial_failed"
        elif manual_saved_files:
            capture_status = "manual_saved"
        else:
            capture_status = "captured_auto"

        llm = r.get("llm_extraction") or {}
        llm_status = llm.get("status") or ("analyzed" if llm.get("completed") else "not_analyzed")

        return {
            "capture_status": capture_status,
            "has_html_failure": len(unresolved_failures) > 0,
            "ever_had_html_failure": len(failed_log) > 0 or len(unresolved_failures) > 0,
            "unresolved_failure_count": len(unresolved_failures),
            "manually_saved": len(manual_saved_files) > 0,
            "manual_saved_count": len(manual_saved_files),
            "manual_saved_files": manual_saved_files,
            "auto_saved_count": len(auto_saved_files),
            "llm_status": llm_status,
            "llm_analyzed": llm_status == "analyzed",
            "llm_model": f"{llm.get('provider', '')}:{llm.get('model', '')}".strip(":"),
            "llm_extracted_at_utc": llm.get("extracted_at_utc", ""),
        }

    def export_all(self) -> None:
        """Write state.json, brokers_detailed.jsonl, brokers_summary.csv, and manual_queue.csv atomically."""
        with _LOCK:
            records = [self._records[bid] for bid in self._order]

            # 1. brokers_detailed.jsonl
            jsonl_lines = [json.dumps(r, ensure_ascii=False) for r in records]
            atomic_write_text(DETAILED_JSONL_PATH, "\n".join(jsonl_lines) + "\n")

            # 2. state.json with orthogonal capture / manual-save / LLM / review counts
            counts: dict[str, int] = {}
            capture_counts: dict[str, int] = {}
            llm_counts: dict[str, int] = {}
            manual_saved_brokers = 0
            html_failed_brokers = 0
            brokers_state: dict[str, dict[str, Any]] = {}
            for r in records:
                st = r.get("status", "pending")
                counts[st] = counts.get(st, 0) + 1
                flags = self.compute_tracking_flags(r)
                cs = flags["capture_status"]
                ls = flags["llm_status"]
                capture_counts[cs] = capture_counts.get(cs, 0) + 1
                llm_counts[ls] = llm_counts.get(ls, 0) + 1
                if flags["manually_saved"]:
                    manual_saved_brokers += 1
                if flags["has_html_failure"]:
                    html_failed_brokers += 1

                brokers_state[r["broker_id"]] = {
                    "broker_name": r["broker_name"],
                    "slug": r["slug"],
                    "status": st,
                    "capture_status": cs,
                    "has_html_failure": flags["has_html_failure"],
                    "unresolved_failure_count": flags["unresolved_failure_count"],
                    "manually_saved": flags["manually_saved"],
                    "manual_saved_count": flags["manual_saved_count"],
                    "llm_status": ls,
                    "llm_model": flags["llm_model"],
                    "coverage_status": r.get("coverage", {}).get("status", "unknown"),
                    "evidence_count": len(r.get("evidence_files", [])),
                    "manual_needed_count": len(r.get("manual_needed", [])),
                    "updated_at_utc": r.get("updated_at_utc", ""),
                }
            state_doc = {
                "total_brokers": len(records),
                "status_counts": counts,
                "capture_counts": capture_counts,
                "llm_counts": llm_counts,
                "html_failed_brokers_count": html_failed_brokers,
                "manual_saved_brokers_count": manual_saved_brokers,
                "updated_at_utc": utc_now_iso(),
                "brokers": brokers_state,
            }
            atomic_write_text(STATE_PATH, json.dumps(state_doc, indent=2, ensure_ascii=False))

            # 3. brokers_summary.csv
            summary_fields = [
                "broker_id",
                "broker_name",
                "dba",
                "slug",
                "status",
                "proof_analyzed_urls",
                "failed_urls",
                "capture_status",
                "has_html_failure",
                "manually_saved",
                "manual_saved_count",
                "manual_saved_files",
                "llm_status",
                "llm_model",
                "llm_extracted_at_utc",
                "primary_website_raw",
                "privacy_website_raw",
                "coverage_status",
                "coverage_summary",
                "coverage_claims_count",
                "coverage_claims_brief",
                "brokered_ccpa_categories",
                "brokered_granular_types",
                "visitor_ccpa_categories",
                "visitor_granular_types",
                "cppa_disclosed_sensitive_yes",
                "cppa_regulated_laws",
                "official_evidence_files",
                "external_evidence_files",
                "external_sources_count",
                "external_sources_urls",
                "external_sources_quotes",
                "manual_needed_count",
                "manual_needed_urls",
                "manual_needed_reasons",
                "notes",
                "updated_at_utc",
            ]
            from io import StringIO

            buf = StringIO()
            writer = csv.DictWriter(buf, fieldnames=summary_fields, lineterminator="\r\n")
            writer.writeheader()
            for r in records:
                flags = self.compute_tracking_flags(r)
                url_audit = compute_url_audit_status(r)
                cov = r.get("coverage", {})
                claims = cov.get("claims", [])
                claims_brief = " | ".join(
                    f"{c.get('value', '')} {c.get('unit', '')} ({c.get('geography', '')})".strip()
                    for c in claims[:5]
                )
                dt = r.get("data_types", {})
                brok = dt.get("brokered", {})
                vis = dt.get("website_visitor", {})
                cppa_flags = r.get("cppa_self_disclosed", {}).get("flags", {})
                cppa_yes = [k for k, v in cppa_flags.items() if str(v).lower() == "yes"]
                cppa_regs = list(r.get("cppa_self_disclosed", {}).get("regulations", {}).keys())
                evs = r.get("evidence_files", [])
                off_files = [e["rel_path"] for e in evs if not e.get("role", "").startswith("external_")]
                ext_files = [e["rel_path"] for e in evs if e.get("role", "").startswith("external_")]
                exts = r.get("external_sources", [])
                mans = r.get("manual_needed", [])

                row_raw = {
                    "broker_id": r["broker_id"],
                    "broker_name": r["broker_name"],
                    "dba": r["dba"],
                    "slug": r["slug"],
                    "status": url_audit["status"],
                    "proof_analyzed_urls": "; ".join(url_audit["proof_analyzed_urls"]),
                    "failed_urls": "; ".join(url_audit["failed_urls"]),
                    "capture_status": flags["capture_status"],
                    "has_html_failure": "Yes" if flags["has_html_failure"] else "No",
                    "manually_saved": "Yes" if flags["manually_saved"] else "No",
                    "manual_saved_count": flags["manual_saved_count"],
                    "manual_saved_files": "; ".join(flags["manual_saved_files"]),
                    "llm_status": flags["llm_status"],
                    "llm_model": flags["llm_model"],
                    "llm_extracted_at_utc": flags["llm_extracted_at_utc"],
                    "primary_website_raw": r["primary_website_raw"],
                    "privacy_website_raw": r["privacy_website_raw"],
                    "coverage_status": cov.get("status", "unknown"),
                    "coverage_summary": cov.get("summary", ""),
                    "coverage_claims_count": len(claims),
                    "coverage_claims_brief": claims_brief,
                    "brokered_ccpa_categories": "; ".join(brok.get("ccpa_categories", [])),
                    "brokered_granular_types": "; ".join(brok.get("granular_types", [])),
                    "visitor_ccpa_categories": "; ".join(vis.get("ccpa_categories", [])),
                    "visitor_granular_types": "; ".join(vis.get("granular_types", [])),
                    "cppa_disclosed_sensitive_yes": "; ".join(cppa_yes),
                    "cppa_regulated_laws": "; ".join(cppa_regs),
                    "official_evidence_files": "; ".join(off_files),
                    "external_evidence_files": "; ".join(ext_files),
                    "external_sources_count": len(exts),
                    "external_sources_urls": "; ".join(x.get("url", "") for x in exts if x.get("url")),
                    "external_sources_quotes": " | ".join(
                        (x.get("exact_quote") or " / ".join(x.get("exact_quotes") or [])).replace("\n", " ")[:240]
                        for x in exts
                        if x.get("exact_quote") or x.get("exact_quotes")
                    ),
                    "manual_needed_count": len(mans),
                    "manual_needed_urls": "; ".join(m.get("url", "") for m in mans if m.get("url")),
                    "manual_needed_reasons": "; ".join(m.get("reason", "") for m in mans if m.get("reason")),
                    "notes": r.get("notes", ""),
                    "updated_at_utc": r.get("updated_at_utc", ""),
                }
                writer.writerow({k: spreadsheet_safe_cell(v) for k, v in row_raw.items()})
            atomic_write_text(SUMMARY_CSV_PATH, buf.getvalue(), encoding="utf-8-sig")

            # 4. manual_queue.csv
            mbuf = StringIO()
            mfields = ["broker_id", "broker_name", "slug", "role", "url", "reason", "detected_at_utc"]
            mwriter = csv.DictWriter(mbuf, fieldnames=mfields, lineterminator="\r\n")
            mwriter.writeheader()
            for r in records:
                for m in r.get("manual_needed", []):
                    mwriter.writerow(
                        {
                            "broker_id": spreadsheet_safe_cell(r["broker_id"]),
                            "broker_name": spreadsheet_safe_cell(r["broker_name"]),
                            "slug": spreadsheet_safe_cell(r["slug"]),
                            "role": spreadsheet_safe_cell(m.get("role", "")),
                            "url": spreadsheet_safe_cell(m.get("url", "")),
                            "reason": spreadsheet_safe_cell(m.get("reason", "")),
                            "detected_at_utc": spreadsheet_safe_cell(m.get("detected_at_utc", "")),
                        }
                    )
            atomic_write_text(MANUAL_QUEUE_CSV_PATH, mbuf.getvalue(), encoding="utf-8-sig")

    def get_taxonomy(self) -> list[dict[str, str]]:
        return CCPA_CATEGORIES
