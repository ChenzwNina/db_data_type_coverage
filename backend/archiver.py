"""SingleFile CLI HTML archiver, raw PDF downloader, and anti-bot/CAPTCHA detector."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader

REPO_ROOT = Path(__file__).resolve().parent.parent
SINGLEFILE_BIN = REPO_ROOT / "node_modules" / ".bin" / "single-file"
EXPAND_SCRIPT = REPO_ROOT / "backend" / "expand_accordions.js"

DEFAULT_CHROME_CANDIDATES = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
]

BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


def find_chrome_path() -> str:
    env_path = os.environ.get("CHROME_EXECUTABLE_PATH")
    if env_path and Path(env_path).exists():
        return env_path
    for p in DEFAULT_CHROME_CANDIDATES:
        if Path(p).exists():
            return p
    return DEFAULT_CHROME_CANDIDATES[0]


@dataclass
class CaptureResult:
    ok: bool
    source_url: str
    final_url: str = ""
    http_status: int | None = None
    title: str = ""
    ext: str = "html"
    content_bytes: bytes = b""
    extracted_text: str = ""
    blocked_reason: str = ""
    error: str = ""
    capture_method: str = ""


ANTI_BOT_TITLE_PATTERNS = [
    r"just a moment",
    r"attention required",
    r"access denied",
    r"are you a robot",
    r"verify you are human",
    r"security check",
    r"bot verification",
    r"pardon our interruption",
    r"blocked",
    r"403 forbidden",
    r"404 not found",
    r"page not found",
]

ANTI_BOT_BODY_PATTERNS = [
    r"verify you are human",
    r"checking your browser before accessing",
    r"enable javascript and cookies to continue",
    r"cf-browser-verification",
    r"challenges\.cloudflare\.com/turnstile",
    r"ray id:\s*[0-9a-f]+",
    r"perimeterx",
    r"px-captcha",
    r"datadome",
    r"incapsula incident id",
    r"g-recaptcha",
    r"h-captcha",
    r"access to this page has been denied",
    r"sorry, you have been blocked",
]


def detect_anti_bot_or_error(html_text: str, title: str = "", http_status: int | None = None) -> str:
    """Return a non-empty reason if the page is gated by anti-bot/CAPTCHA/WAF or a hard HTTP error.
    Never attempts to bypass any challenge; callers route flagged URLs to manual_queue.csv.
    """
    if http_status in (401, 403, 429, 451):
        return f"http_{http_status}_blocked"
    if http_status == 404:
        return "http_404_not_found"
    if http_status and http_status >= 500:
        return f"http_{http_status}_server_error"

    t_low = (title or "").strip().lower()
    # Extract body slice cleanly for SingleFile HTML (where <head> may hold MBs of inlined CSS/fonts)
    body_idx = html_text.lower().find("<body")
    parse_chunk = html_text[body_idx:] if body_idx != -1 else html_text
    soup = BeautifulSoup(parse_chunk, "lxml")
    if not t_low:
        tm = re.search(r"<title[^>]*>(.*?)</title>", html_text[:60_000], re.IGNORECASE | re.DOTALL)
        if tm:
            t_low = re.sub(r"\s+", " ", tm.group(1)).strip().lower()
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    visible = " ".join(soup.get_text(" ", strip=True).split())
    v_low = visible.lower()

    for pat in ANTI_BOT_TITLE_PATTERNS:
        if re.search(pat, t_low):
            if "404" in pat or "not found" in pat:
                return f"page_not_found:{title}"
            return f"antibot_or_blocked_title:{title}"

    # Check body patterns especially when visible text is short (typical challenge interstitial)
    if len(visible) < 2500:
        for pat in ANTI_BOT_BODY_PATTERNS:
            if re.search(pat, v_low) or re.search(pat, parse_chunk[:60_000].lower()):
                return f"antibot_challenge:{pat}"

    if len(visible) < 80:
        return "empty_or_thin_page"

    return ""


def parse_singlefile_metadata(html_bytes: bytes, fallback_url: str) -> tuple[str, str]:
    """Extract final URL and page title from SingleFile output."""
    head = html_bytes[:32_000].decode("utf-8", errors="ignore")
    final_url = fallback_url
    m = re.search(r"url:\s*(https?://[^\s\n]+)", head)
    if m:
        final_url = m.group(1).strip()
    title = ""
    # <title> may appear after large inlined <style> blocks in SingleFile HTML
    full_str = html_bytes.decode("utf-8", errors="ignore")
    tm = re.search(r"<title[^>]*>(.*?)</title>", full_str, re.IGNORECASE | re.DOTALL)
    if tm:
        title = re.sub(r"\s+", " ", tm.group(1)).strip()
    return final_url, title


def extract_pdf_pages(pdf_bytes: bytes) -> tuple[list[dict[str, Any]], str]:
    """Extract page-numbered text and document title from raw PDF bytes."""
    reader = PdfReader(BytesIO(pdf_bytes))
    title = ""
    if reader.metadata and reader.metadata.title:
        title = str(reader.metadata.title).strip()
    pages: list[dict[str, Any]] = []
    for idx, page in enumerate(reader.pages[:60], start=1):
        try:
            txt = (page.extract_text() or "").strip()
            if txt:
                pages.append({"page_number": idx, "text": txt})
        except Exception:
            continue
    return pages, title


def extract_pdf_text(pdf_bytes: bytes) -> tuple[str, str]:
    """Extract text and title from raw PDF bytes."""
    pages, title = extract_pdf_pages(pdf_bytes)
    return "\n\n".join(p["text"] for p in pages), title


def download_pdf(url: str, timeout: int = 45) -> CaptureResult:
    """Download a PDF verbatim without modification and extract text for auditing."""
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": BROWSER_UA, "Accept": "application/pdf,*/*;q=0.8"},
            timeout=timeout,
            allow_redirects=True,
        )
    except Exception as exc:
        return CaptureResult(ok=False, source_url=url, error=f"pdf_fetch_error:{exc}", capture_method="raw_pdf_http")

    if resp.status_code >= 400:
        return CaptureResult(
            ok=False,
            source_url=url,
            final_url=resp.url,
            http_status=resp.status_code,
            blocked_reason=f"http_{resp.status_code}",
            capture_method="raw_pdf_http",
        )

    data = resp.content
    ctype = (resp.headers.get("Content-Type") or "").lower()
    if not (data.startswith(b"%PDF") or "application/pdf" in ctype):
        return CaptureResult(
            ok=False,
            source_url=url,
            final_url=resp.url,
            http_status=resp.status_code,
            error=f"not_a_pdf:{ctype}",
            capture_method="raw_pdf_http",
        )

    text, title = "", ""
    try:
        text, title = extract_pdf_text(data)
    except Exception:
        pass
    if not title:
        title = Path(urlparse(resp.url).path).name or "document.pdf"

    return CaptureResult(
        ok=True,
        source_url=url,
        final_url=resp.url,
        http_status=resp.status_code,
        title=title,
        ext="pdf",
        content_bytes=data,
        extracted_text=text,
        capture_method="raw_pdf_http",
    )


def quick_probe(url: str, timeout: int = 20) -> dict[str, Any]:
    """Lightweight HTTP probe to inspect Content-Type, redirect target, and HTML for link discovery."""
    try:
        resp = requests.get(
            url,
            headers={
                "User-Agent": BROWSER_UA,
                "Accept": "text/html,application/xhtml+xml,application/pdf,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
            timeout=timeout,
            allow_redirects=True,
        )
        ctype = (resp.headers.get("Content-Type") or "").lower()
        is_pdf = "application/pdf" in ctype or resp.content[:4] == b"%PDF" or urlparse(resp.url).path.lower().endswith(".pdf")
        return {
            "ok": resp.status_code < 400,
            "status_code": resp.status_code,
            "final_url": resp.url,
            "content_type": ctype,
            "is_pdf": is_pdf,
            "content": resp.content if not is_pdf else b"",
            "error": "",
        }
    except Exception as exc:
        return {
            "ok": False,
            "status_code": None,
            "final_url": url,
            "content_type": "",
            "is_pdf": urlparse(url).path.lower().endswith(".pdf"),
            "content": b"",
            "error": str(exc),
        }


def freeze_url_singlefile(url: str, timeout: int = 80) -> CaptureResult:
    """Capture a live rendered page as an audit-grade SingleFile standalone HTML using local Chrome."""
    if not SINGLEFILE_BIN.exists():
        return CaptureResult(
            ok=False,
            source_url=url,
            error="single_file_cli_not_installed",
            capture_method="singlefile_cli",
        )

    chrome_path = find_chrome_path()
    with tempfile.TemporaryDirectory(prefix="sf_audit_") as tmpdir:
        out_file = Path(tmpdir) / "captured.html"
        cmd = [
            str(SINGLEFILE_BIN),
            url,
            str(out_file),
            f"--browser-executable-path={chrome_path}",
            "--browser-headless=true",
            "--browser-width=1440",
            "--browser-height=900",
            "--browser-load-max-time=40000",
            "--browser-capture-max-time=45000",
            "--browser-wait-until=networkAlmostIdle",
            "--browser-wait-until-delay=2000",
            "--browser-wait-delay=4500",
            "--browser-wait-until-fallback=true",
            "--browser-ignore-insecure-certs=true",
            "--load-deferred-content=true",
            "--load-deferred-content-max-idle-time=2500",
            "--remove-hidden-elements=false",
            "--remove-unused-fonts=true",
            "--max-resource-size-enabled=true",
            "--max-resource-size=2",
            "--block-videos=true",
            "--block-audios=true",
            "--network-timeout=10000",
            f"--user-agent={BROWSER_UA}",
        ]
        if EXPAND_SCRIPT.exists():
            cmd.append(f"--browser-script={EXPAND_SCRIPT}")

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=str(REPO_ROOT),
            )
        except subprocess.TimeoutExpired:
            return CaptureResult(
                ok=False,
                source_url=url,
                blocked_reason="singlefile_timeout",
                error="timeout",
                capture_method="singlefile_cli",
            )
        except Exception as exc:
            return CaptureResult(
                ok=False,
                source_url=url,
                error=f"singlefile_exec_error:{exc}",
                capture_method="singlefile_cli",
            )

        if not out_file.exists() or out_file.stat().st_size < 200:
            err_msg = (proc.stderr or proc.stdout or "").strip()[:300]
            reason = "singlefile_failed"
            if re.search(r"ERR_NAME_NOT_RESOLVED|ENOTFOUND", err_msg, re.IGNORECASE):
                reason = "dns_unresolved"
            elif re.search(r"ERR_CONNECTION|TIMEOUT|TIMED_OUT", err_msg, re.IGNORECASE):
                reason = "connection_failed"
            elif re.search(r"403|429|captcha|cloudflare", err_msg, re.IGNORECASE):
                reason = "antibot_blocked"
            return CaptureResult(
                ok=False,
                source_url=url,
                blocked_reason=reason,
                error=err_msg,
                capture_method="singlefile_cli",
            )

        html_bytes = out_file.read_bytes()
        final_url, title = parse_singlefile_metadata(html_bytes, url)
        html_str = html_bytes.decode("utf-8", errors="ignore")
        blocked = detect_anti_bot_or_error(html_str, title=title)
        if blocked:
            return CaptureResult(
                ok=False,
                source_url=url,
                final_url=final_url,
                title=title,
                blocked_reason=blocked,
                capture_method="singlefile_cli",
            )

        return CaptureResult(
            ok=True,
            source_url=url,
            final_url=final_url,
            http_status=200,
            title=title,
            ext="html",
            content_bytes=html_bytes,
            capture_method="singlefile_cli",
        )


def archive_url(url: str) -> CaptureResult:
    """Smart archiver: verbatim PDF download for PDFs, SingleFile Chrome freeze for HTML pages."""
    if urlparse(url).path.lower().endswith(".pdf"):
        res = download_pdf(url)
        if res.ok or res.blocked_reason:
            return res

    # Quick probe to catch redirects to PDFs
    probe = quick_probe(url, timeout=15)
    if probe.get("is_pdf"):
        return download_pdf(probe.get("final_url") or url)

    # Always use real Chrome via SingleFile for HTML (handles JS SPAs and embeds full assets)
    return freeze_url_singlefile(url)
