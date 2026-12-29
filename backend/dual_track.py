"""Dual-Track Data Type Discovery, LLM Routing & Separated Archiving.

Track A (Legal Disclosure -> evidence/<slug>/track_a_legal/):
  - Migrates 2-Round BFS Role Scoring, external reference blacklist, non-English filter,
    and policy PDF discovery from `db_privacypolicy/src/content/linkDiscovery.ts`.
  - Adds dedicated `services_platform_privacy` rule:
    "services privacy policy", "platform privacy policy", "product privacy notice",
    "consumer data privacy notice", "adtech privacy", etc.
  - Supports site-wide legal search supplements.

Track B (Commercial / Product Data Types -> evidence/<slug>/track_b_commercial/):
  1. Top navigation menu harvesting (`header a, nav a, [role="navigation"] a`)
  2. Homepage product/feature card harvesting (link text + card heading + card description)
  3. `/sitemap.xml` (and `robots.txt` Sitemap directives) harvesting with mega-site depth/signal cap
  4. Lightweight deterministic negative pre-filter (removes contact, social, careers, login, legal, non-English)
  5. Lightweight LLM Router (picks 0..10 URLs most likely describing consumer data types/dimensions;
     supports OpenAI / Gemini / Anthropic API keys via .env OR offline routing)
  6. Search supplement: `site:<domain> ("data dictionary" OR "data catalog" OR "audience taxonomy" OR "coverage" OR "attributes")`

Separate storage guarantees zero clutter between Coverage proofs, Track A Legal proofs, and Track B Commercial proofs.
"""

from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from .archiver import BROWSER_UA, archive_url
from .llm_extract import _load_dotenv
from .storage import REPO_ROOT, AuditStore

# ---------------------------------------------------------------------------
# Shared domain / URL helpers (aligned with db_privacypolicy/linkDiscovery.ts)
# ---------------------------------------------------------------------------

KNOWN_DSAR_PORTAL_HOSTS = (
    "onetrust.com",
    "trustarc.com",
    "truste.com",
    "transcend.io",
    "ketch.com",
    "datagrail.io",
    "osano.com",
    "wirewheel.io",
    "securiti.ai",
)

EXCLUDED_EXTERNAL_HOSTS = {
    "gov", "ca.gov", "ftc.gov", "oag.ca.gov", "cppa.ca.gov", "europa.eu", "ico.org.uk",
    "globalprivacycontrol.org", "allaboutcookies.org", "aboutcookies.org",
    "networkadvertising.org", "aboutads.info", "youradchoices.com",
    "youronlinechoices.eu", "youronlinechoices.com", "edaa.eu",
    "privacyshield.gov", "dataprivacyframework.gov", "bbbprograms.org", "bbb.org",
    "trustpilot.com", "wikipedia.org", "google.com", "apple.com", "microsoft.com",
    "mozilla.org", "adobe.com", "facebook.com", "meta.com", "instagram.com",
    "twitter.com", "x.com", "linkedin.com", "youtube.com", "tiktok.com",
    "amazon.com", "cloudflare.com", "recaptcha.net", "hcaptcha.com",
    "cookiebot.com", "cookielaw.org", "iab.com", "iabeurope.eu",
    "vimeo.com", "github.com", "medium.com", "pinterest.com", "reddit.com",
}

NON_ENGLISH_LOCALE_RE = re.compile(
    r"^/(fr|de|es|it|pt|nl|ja|ko|zh|zh-cn|zh-tw|ru|pl|sv|da|fi|no|tr|ar|cs|hu|ro|uk|vi|th|id|he|el|fr-fr|fr-ca|de-de|es-es|es-mx|pt-br|it-it)(/|$)",
    re.IGNORECASE,
)

STATIC_ASSET_EXT_RE = re.compile(
    r"\.(jpg|jpeg|png|gif|svg|webp|ico|mp4|mp3|wav|zip|gz|tar|dmg|exe|css|js|woff|woff2|ttf|eot|xml)$",
    re.IGNORECASE,
)


def base_registrable_domain(hostname: str) -> str:
    h = (hostname or "").lower().removeprefix("www.")
    parts = [p for p in h.split(".") if p]
    if len(parts) <= 2:
        return ".".join(parts)
    if parts[-2] in ("co", "com", "org", "net", "gov", "ac") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def normalize_url(url: str) -> str:
    p = urlparse((url or "").strip())
    if p.scheme not in ("http", "https") or not p.netloc:
        return ""
    host = p.netloc.lower()
    path = re.sub(r"/+", "/", p.path or "/")
    if path != "/" and path.endswith("/"):
        path = path[:-1]
    q = f"?{p.query}" if p.query and len(p.query) <= 80 and not re.search(r"utm_|fbclid|gclid", p.query, re.I) else ""
    return f"{p.scheme}://{host}{path}{q}"


def _is_excluded_external(host: str) -> bool:
    h = host.lower().removeprefix("www.")
    return any(h == ex or h.endswith(f".{ex}") for ex in EXCLUDED_EXTERNAL_HOSTS)


# ---------------------------------------------------------------------------
# TRACK A: Legal Disclosure Discovery (db_privacypolicy + Services/Platform/AdTech)
# ---------------------------------------------------------------------------

TRACK_A_ROLE_RULES: list[dict[str, Any]] = [
    {
        "role": "legal_services_platform_privacy",
        "text_patterns": [
            (re.compile(r"\bservices?\s+privacy\s+(policy|notice|statement)\b", re.I), 62),
            (re.compile(r"\bplatform\s+privacy\s+(policy|notice|statement)\b", re.I), 62),
            (re.compile(r"\bproducts?\s+(?:and\s+services?\s+)?privacy\s+(notice|policy|statement)\b", re.I), 62),
            (re.compile(r"\bconsumer\s+(?:data\s+)?privacy\s+(notice|policy|statement)\b", re.I), 60),
            (re.compile(r"\badtech\s+privacy\b|\badvertising\s+(?:platform\s+|services?\s+)?privacy\b", re.I), 62),
            (re.compile(r"\bmarketing\s+(?:services?\s+)?privacy\b|\bdata\s+(?:services?|broker)\s+privacy\b|\btechnology\s+privacy\s+(policy|notice)\b", re.I), 58),
            (re.compile(r"\bsolutions?\s+privacy\s+(policy|notice)\b|\bclient\s+services?\s+privacy\b", re.I), 55),
        ],
        "url_patterns": [
            (re.compile(r"services?[-_]?privacy|platform[-_]?privacy|product[-_]?privacy|consumer[-_]?(?:data[-_]?)?privacy|adtech[-_]?privacy|advertising[-_]?privacy|marketing[-_]?privacy|technology[-_]?privacy|data[-_]?(?:services|broker)[-_]?privacy", re.I), 56),
        ],
        "negative_patterns": [re.compile(r"cookie[-_]?settings|opt[-_]?out[-_]?form", re.I)],
    },
    {
        "role": "legal_california_notice",
        "text_patterns": [
            (re.compile(r"\bcalifornia\s+(privacy|consumer|notice|rights)\b", re.I), 52),
            (re.compile(r"\bnotice\s+at\s+collection\b", re.I), 54),
            (re.compile(r"\bccpa\b|\bcpra\b", re.I), 45),
            (re.compile(r"\bstate\s+privacy\s+(notice|rights|addendum|supplement)\b|\bu\.?s\.?\s+state\s+privacy\b", re.I), 46),
            (re.compile(r"\bconsumer\s+health\s+data\s+privacy\b|\bwashington\s+my\s+health\b", re.I), 48),
        ],
        "url_patterns": [
            (re.compile(r"california[-_]?privacy|ccpa|cpra|notice[-_]?at[-_]?collection|state[-_]?privacy|consumer[-_]?health[-_]?(?:data[-_]?)?privacy|us[-_]?privacy", re.I), 48),
        ],
        "negative_patterns": [re.compile(r"cookie[-_]?settings", re.I)],
    },
    {
        "role": "legal_privacy_policy",
        "text_patterns": [
            (re.compile(r"^\s*privacy\s+policy\s*$", re.I), 56),
            (re.compile(r"^\s*privacy\s+notice\s*$", re.I), 54),
            (re.compile(r"\bglobal\s+privacy\s+(policy|notice|statement)\b|\bcorporate\s+privacy\s+(policy|notice)\b", re.I), 54),
            (re.compile(r"\bprivacy\s+(policy|notice|statement)\b", re.I), 44),
            (re.compile(r"^\s*privacy\s*$", re.I), 32),
        ],
        "url_patterns": [
            (re.compile(r"/privacy[-_]?policy(\b|/|$)", re.I), 50),
            (re.compile(r"/privacy[-_]?notice(\b|/|$)", re.I), 48),
            (re.compile(r"/privacy(\b|/|$)", re.I), 38),
        ],
        "negative_patterns": [re.compile(r"cookie[-_]?policy|cookie[-_]?settings|applicant|candidate|employee|recruitment|careers", re.I)],
    },
    {
        "role": "legal_privacy_hub",
        "text_patterns": [
            (re.compile(r"^\s*(legal|legal\s+(center|hub|notices?)|trust\s+center|privacy\s+(center|hub))\s*$", re.I), 44),
            (re.compile(r"\bsupplemental\s+privacy\b|\bprivacy\s+addendum\b|\bdata\s+processing\s+(addendum|agreement)\b", re.I), 42),
        ],
        "url_patterns": [
            (re.compile(r"/(legal|legal-center|trust-center|privacy-center|privacy-hub|supplemental-privacy|privacy-addendum)(\b|/|$)", re.I), 40),
        ],
        "negative_patterns": [re.compile(r"cookie[-_]?settings", re.I)],
    },
]

TRACK_A_PDF_INCLUDE = re.compile(
    r"\b(privacy|ccpa|cpra|notice[\s_-]*at[\s_-]*collection|consumer[\s_-]*rights|california|health[\s_-]*data|data[\s_-]*processing|services[\s_-]*privacy|platform[\s_-]*privacy)\b",
    re.I,
)
TRACK_A_PDF_EXCLUDE = re.compile(
    r"\b(supplier|purchase[\s_-]*order|brochure|whitepaper|case[\s_-]*study|press[\s_-]*release|annual[\s_-]*report|media[\s_-]*kit|modern[\s_-]*slavery|esg)\b",
    re.I,
)


def discover_track_a_links_from_html(
    html_bytes: bytes, page_url: str, max_candidates: int = 12
) -> list[dict[str, Any]]:
    """Scan a frozen HTML page for Track A legal privacy/CA/services/platform/adtech/PDF links."""
    soup = BeautifulSoup(html_bytes, "lxml")
    page_host = urlparse(page_url).netloc.lower()
    page_base = base_registrable_domain(page_host)

    best_by_url: dict[str, dict[str, Any]] = {}
    for a in soup.find_all("a", href=True):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        resolved = normalize_url(urljoin(page_url, href))
        if not resolved:
            continue
        p = urlparse(resolved)
        if NON_ENGLISH_LOCALE_RE.search(p.path or ""):
            continue
        if STATIC_ASSET_EXT_RE.search(p.path or ""):
            continue

        link_host = p.netloc.lower()
        if _is_excluded_external(link_host):
            continue
        is_same_site = base_registrable_domain(link_host) == page_base
        is_known_portal = any(link_host == h or link_host.endswith(f".{h}") for h in KNOWN_DSAR_PORTAL_HOSTS)
        if not is_same_site and not is_known_portal:
            continue

        text = re.sub(r"\s+", " ", a.get_text(" ", strip=True) or a.get("aria-label") or a.get("title") or "").strip()

        # Check policy PDF first
        if p.path.lower().endswith(".pdf"):
            combined = f"{text} {p.path}"
            if TRACK_A_PDF_INCLUDE.search(combined) and not TRACK_A_PDF_EXCLUDE.search(combined):
                best_by_url[resolved] = {
                    "url": resolved,
                    "text": text or Path(p.path).name,
                    "role": "legal_policy_pdf",
                    "score": 85,
                    "is_pdf": True,
                    "discovered_from": page_url,
                }
            continue

        in_footer = bool(a.find_parent(["footer"]) or a.find_parent(attrs={"role": "contentinfo"}))
        loc_boost = 16 if in_footer else 4

        best_role = None
        best_score = 0
        for rule in TRACK_A_ROLE_RULES:
            score = 0
            for pat, w in rule["text_patterns"]:
                if pat.search(text):
                    score = max(score, w)
            for pat, w in rule["url_patterns"]:
                if pat.search(resolved):
                    score += w
                    break
            if score == 0:
                continue
            if any(neg.search(text) or neg.search(resolved) for neg in rule.get("negative_patterns", [])):
                score -= 30
            if is_same_site:
                score += 10
            score += loc_boost
            if len(text) > 90:
                score -= 12
            if score > best_score:
                best_score = score
                best_role = rule["role"]

        if best_role and best_score >= 42:
            prev = best_by_url.get(resolved)
            if not prev or best_score > prev["score"]:
                best_by_url[resolved] = {
                    "url": resolved,
                    "text": text or resolved,
                    "role": best_role,
                    "score": best_score,
                    "is_pdf": False,
                    "discovered_from": page_url,
                }

    return sorted(best_by_url.values(), key=lambda x: -x["score"])[:max_candidates]


# ---------------------------------------------------------------------------
# TRACK B: Commercial / Product Data Type Harvesting (Nav + Cards + Sitemap)
# ---------------------------------------------------------------------------

TRACK_B_NEGATIVE_URL_RE = re.compile(
    r"/(contact|contact-us|support|help-center|careers|jobs|login|signin|sign-in|signup|sign-up|"
    r"register|cart|checkout|privacy|privacy-policy|privacy-notice|california-privacy|ccpa|cpra|"
    r"opt-out|optout|do-not-sell|donotsell|unsubscribe|cookie|cookies|terms|terms-of-use|terms-of-service|"
    r"legal|accessibility|dmca|security-report|status|investor|investors|press-contacts|media-inquiries|"
    r"events|webinars|podcast|podcasts|tag|tags|author|authors|page/\d+|wp-json|feed|search)(\b|/|$)",
    re.I,
)

TRACK_B_NEGATIVE_TEXT_RE = re.compile(
    r"^\s*(contact(\s+us)?|support|careers|jobs|join\s+us|log\s*in|sign\s*in|sign\s*up|register|"
    r"get\s+(a\s+)?demo|request\s+(a\s+)?demo|book\s+(a\s+)?demo|schedule\s+(a\s+)?demo|talk\s+to\s+sales|"
    r"privacy(\s+policy|\s+notice|\s+choices)?|terms(\s+of\s+(use|service))?|cookie\s+(policy|settings)|"
    r"do\s+not\s+sell|opt[\s-]*out|unsubscribe|accessibility|sitemap|investors?|newsroom|press|"
    r"facebook|twitter|linkedin|instagram|youtube|tiktok|skip\s+to\s+(main\s+)?content)\s*$",
    re.I,
)

TRACK_B_SITEMAP_POSITIVE_HINT_RE = re.compile(
    r"/(product|products|solution|solutions|data|platform|audience|audiences|identity|graph|"
    r"location|places|poi|geo|insight|insights|intelligence|catalog|dictionary|taxonomy|attribute|"
    r"attributes|enrichment|append|targeting|measurement|automotive|health|consumer|b2b|people|"
    r"voter|property|mobile|ctv|ott|api|docs|documentation|capability|capabilities|how-it-works|"
    r"our-data|datasets?|features?|technology|services?)(\b|/|-|_)",
    re.I,
)


def harvest_nav_and_cards_from_html(html_bytes: bytes, page_url: str) -> list[dict[str, Any]]:
    """Harvest Track B candidates from:
    1) Top navigation menu (`header a`, `nav a`, `[role='navigation'] a`)
    2) Homepage product/feature cards (combining link text + card heading + card description)
    """
    soup = BeautifulSoup(html_bytes, "lxml")
    page_host = urlparse(page_url).netloc.lower()
    page_base = base_registrable_domain(page_host)

    by_url: dict[str, dict[str, Any]] = {}

    def _add(url: str, source: str, text: str, card_title: str = "", card_desc: str = "") -> None:
        resolved = normalize_url(urljoin(page_url, url))
        if not resolved:
            return
        p = urlparse(resolved)
        if NON_ENGLISH_LOCALE_RE.search(p.path or ""):
            return
        if STATIC_ASSET_EXT_RE.search(p.path or ""):
            return
        if _is_excluded_external(p.netloc.lower()):
            return
        if base_registrable_domain(p.netloc.lower()) != page_base:
            return
        # Skip exact homepage itself (homepage is already archived separately)
        if p.path in ("", "/") and not p.query:
            return
        if TRACK_B_NEGATIVE_URL_RE.search(p.path or ""):
            return
        clean_text = re.sub(r"\s+", " ", text or "").strip()
        if clean_text and TRACK_B_NEGATIVE_TEXT_RE.match(clean_text) and not card_title:
            return

        rec = by_url.setdefault(
            resolved,
            {
                "url": resolved,
                "sources": [],
                "nav_texts": [],
                "card_titles": [],
                "card_descriptions": [],
            },
        )
        if source not in rec["sources"]:
            rec["sources"].append(source)
        if clean_text and clean_text not in rec["nav_texts"]:
            rec["nav_texts"].append(clean_text[:120])
        if card_title:
            ct = re.sub(r"\s+", " ", card_title).strip()[:140]
            if ct and ct not in rec["card_titles"]:
                rec["card_titles"].append(ct)
        if card_desc:
            cd = re.sub(r"\s+", " ", card_desc).strip()[:280]
            if cd and cd not in rec["card_descriptions"]:
                rec["card_descriptions"].append(cd)

    # 1. Top Navigation Menu: header a, nav a, [role="navigation"] a
    nav_anchors = soup.select('header a[href], nav a[href], [role="navigation"] a[href]')
    for a in nav_anchors:
        if a.find_parent("footer"):
            continue
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        txt = a.get_text(" ", strip=True) or a.get("aria-label") or a.get("title") or ""
        _add(href, "top_nav", txt)

    # 2. Homepage Feature / Product Cards
    main_root = soup.find("main") or soup.find("body") or soup
    for a in main_root.find_all("a", href=True):
        if a.find_parent(["header", "nav", "footer"]):
            continue
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        link_txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True) or a.get("aria-label") or "").strip()

        # Walk up to find enclosing card/section container (small-to-medium block with heading + desc)
        card_title = ""
        card_desc = ""
        parent = a.parent
        for _ in range(4):
            if parent is None or parent.name in ("body", "html", "main"):
                break
            block_text = re.sub(r"\s+", " ", parent.get_text(" ", strip=True))
            if 25 <= len(block_text) <= 900:
                h = parent.find(["h1", "h2", "h3", "h4", "h5"])
                if h:
                    card_title = h.get_text(" ", strip=True)
                ps = [p_el.get_text(" ", strip=True) for p_el in parent.find_all("p") if len(p_el.get_text(strip=True)) >= 20]
                if ps:
                    card_desc = " ".join(ps[:2])
                else:
                    card_desc = block_text
                if card_title or len(card_desc) >= 40:
                    break
            parent = parent.parent

        _add(href, "homepage_card", link_txt, card_title=card_title, card_desc=card_desc)

    return list(by_url.values())


def fetch_sitemap_urls(domain_url: str, max_urls: int = 120, timeout: int = 12) -> list[dict[str, Any]]:
    """Fetch `/sitemap.xml` (and `robots.txt` Sitemap: entries), applying mega-site depth/signal cap
    and negative pre-filtering before handing candidates to the LLM Router.
    """
    p = urlparse(domain_url)
    origin = f"{p.scheme or 'https'}://{p.netloc}"
    page_base = base_registrable_domain(p.netloc)

    sitemap_locs: list[str] = []
    # Check robots.txt for Sitemap directives first
    try:
        r = requests.get(f"{origin}/robots.txt", headers={"User-Agent": BROWSER_UA}, timeout=timeout)
        if r.status_code == 200:
            for line in r.text.splitlines():
                m = re.match(r"^\s*Sitemap:\s*(https?://\S+)", line, re.I)
                if m:
                    u = m.group(1).strip()
                    if u not in sitemap_locs:
                        sitemap_locs.append(u)
    except Exception:
        pass

    for fallback in (f"{origin}/sitemap.xml", f"{origin}/sitemap_index.xml"):
        if fallback not in sitemap_locs:
            sitemap_locs.append(fallback)

    raw_urls: list[str] = []
    visited_sitemaps: set[str] = set()

    def _parse_sitemap(sm_url: str, depth: int = 0) -> None:
        if sm_url in visited_sitemaps or depth > 1 or len(raw_urls) >= 3000:
            return
        visited_sitemaps.add(sm_url)
        try:
            resp = requests.get(sm_url, headers={"User-Agent": BROWSER_UA}, timeout=timeout)
            if resp.status_code != 200 or b"<" not in resp.content[:200]:
                return
            root = ET.fromstring(resp.content)
        except Exception:
            return

        tag_low = root.tag.lower()
        if "sitemapindex" in tag_low:
            child_locs = []
            for el in root.iter():
                if el.tag.lower().endswith("loc") and el.text:
                    child_locs.append(el.text.strip())
            # Prioritize page/product/solution/service sitemaps over post/news/author/tag sitemaps!
            def _sm_prio(u: str) -> int:
                ul = u.lower()
                if any(k in ul for k in ("page-sitemap", "product", "solution", "data", "service", "main")):
                    return 0
                if any(k in ul for k in ("author", "tag", "category", "image", "video", "news", "post", "blog", "job", "event")):
                    return 2
                return 1
            for child in sorted(child_locs, key=_sm_prio)[:6]:
                _parse_sitemap(child, depth=depth + 1)
        else:
            for el in root.iter():
                if el.tag.lower().endswith("loc") and el.text:
                    raw_urls.append(el.text.strip())
                    if len(raw_urls) >= 3000:
                        break

    for sm in sitemap_locs[:4]:
        _parse_sitemap(sm, depth=0)
        if raw_urls:
            break

    # Negative pre-filter + mega-site scoring/capping
    kept: list[tuple[int, str]] = []
    seen: set[str] = set()
    for u in raw_urls:
        nu = normalize_url(u)
        if not nu or nu in seen:
            continue
        seen.add(nu)
        up = urlparse(nu)
        if base_registrable_domain(up.netloc) != page_base:
            continue
        path = up.path or "/"
        if path == "/" or NON_ENGLISH_LOCALE_RE.search(path) or STATIC_ASSET_EXT_RE.search(path):
            continue
        if TRACK_B_NEGATIVE_URL_RE.search(path):
            continue
        segments = [seg for seg in path.split("/") if seg]
        if len(segments) > 4:
            continue
        # Score shallow product/data URLs highest so mega-sites stay crisp
        score = 0
        if TRACK_B_SITEMAP_POSITIVE_HINT_RE.search(path):
            score += 20
        if path.lower().endswith(".pdf"):
            score += 15
        if len(segments) <= 2:
            score += 10
        elif len(segments) == 3:
            score += 4
        if re.search(r"/blog/|/news/|/press/|/20\d\d/", path, re.I):
            score -= 12
        kept.append((score, nu))

    kept.sort(key=lambda x: (-x[0], len(x[1])))
    return [
        {
            "url": nu,
            "sources": ["sitemap"],
            "nav_texts": [],
            "card_titles": [],
            "card_descriptions": [],
        }
        for _, nu in kept[:max_urls]
    ]


def merge_track_b_candidates(
    nav_cards: list[dict[str, Any]],
    sitemap_items: list[dict[str, Any]],
    search_items: list[dict[str, Any]] | None = None,
    max_total: int = 120,
) -> list[dict[str, Any]]:
    """Merge Nav + Homepage Cards + Sitemap + Search Supplement candidates cleanly."""
    merged: dict[str, dict[str, Any]] = {}
    for bucket in (nav_cards, search_items or [], sitemap_items):
        for item in bucket:
            u = normalize_url(item.get("url", ""))
            if not u:
                continue
            cur = merged.setdefault(
                u,
                {
                    "url": u,
                    "sources": [],
                    "nav_texts": [],
                    "card_titles": [],
                    "card_descriptions": [],
                },
            )
            for s in item.get("sources", []):
                if s not in cur["sources"]:
                    cur["sources"].append(s)
            for k in ("nav_texts", "card_titles", "card_descriptions"):
                for v in item.get(k, []):
                    if v and v not in cur[k]:
                        cur[k].append(v)

    def _prio(item: dict[str, Any]) -> tuple[int, int]:
        srcs = set(item["sources"])
        if "search_supplement" in srcs:
            p = 0
        elif "homepage_card" in srcs and item["card_descriptions"]:
            p = 1
        elif "top_nav" in srcs:
            p = 2
        else:
            p = 3
        return (p, len(item["url"]))

    ordered = sorted(merged.values(), key=_prio)
    return ordered[:max_total]


# ---------------------------------------------------------------------------
# Lightweight LLM Router (API key supported + offline-callable prompt)
# ---------------------------------------------------------------------------

LLM_ROUTER_SYSTEM_PROMPT = """You are a fast, strict URL router for a California Data Broker audit.
Given a data broker's name and a list of pre-filtered candidate URLs from its top navigation menu, homepage product/feature cards, sitemap.xml, and search supplement, pick AT MOST 10 URLs (0 to 10; do NOT pad with irrelevant pages!) that are MOST LIKELY to describe:
- What consumer / household / device / location / behavioral / B2B / identity / transaction / demographic / health / automotive / voter DATA TYPES, ATTRIBUTES, AUDIENCE SEGMENTS, or DATA COVERAGE the broker collects, compiles, licenses, or sells.

DO NOT select:
- Generic company "About / Leadership / Culture / ESG / Sustainability" pages unless they clearly describe the data product
- Pure blog thought-leadership / case studies / press releases unless they explicitly mention a data dictionary, catalog, taxonomy, or specific consumer data attributes
- Pure legal/privacy policy pages (those are handled separately by Track A)
- Pricing, demo forms, login, support, careers, or generic industry vertical landing pages with no data description

Return ONLY valid JSON:
{
  "selected": [
    {"url": "exact URL from candidate list", "reason": "short 5-12 word reason"}
  ]
}
"""


def call_llm_router_api(
    broker_name: str,
    candidates: list[dict[str, Any]],
    provider: str = "openai",
    model: str = "",
    max_pick: int = 10,
) -> list[dict[str, Any]]:
    """Optional API-key LLM Router for external users (OpenAI / Gemini / Anthropic)."""
    _load_dotenv()
    compact = [
        {
            "url": c["url"],
            "sources": c["sources"],
            "nav": c["nav_texts"][:2],
            "card_title": c["card_titles"][:1],
            "card_desc": c["card_descriptions"][:1],
        }
        for c in candidates[:120]
    ]
    user_prompt = (
        f"Data Broker: {broker_name}\n"
        f"Pick AT MOST {max_pick} URLs from the candidate list below.\n"
        f"Candidates:\n{json.dumps(compact, ensure_ascii=False)}"
    )
    provider = provider.lower()
    if provider == "openai":
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError("Missing OPENAI_API_KEY")
        base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        resp = requests.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model or "gpt-4o-mini",
                "temperature": 0.0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": LLM_ROUTER_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
            },
            timeout=60,
        )
        resp.raise_for_status()
        raw = resp.json()["choices"][0]["message"]["content"]
    elif provider == "gemini":
        api_key = os.environ.get("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError("Missing GEMINI_API_KEY")
        m = model or "gemini-2.5-flash"
        resp = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={api_key}",
            headers={"Content-Type": "application/json"},
            json={
                "systemInstruction": {"parts": [{"text": LLM_ROUTER_SYSTEM_PROMPT}]},
                "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                "generationConfig": {"temperature": 0.0, "responseMimeType": "application/json"},
            },
            timeout=60,
        )
        resp.raise_for_status()
        raw = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
    else:
        raise ValueError(f"Unsupported router provider: {provider}")

    parsed = json.loads(raw)
    valid_urls = {c["url"] for c in candidates}
    return [x for x in (parsed.get("selected") or []) if x.get("url") in valid_urls][:max_pick]


def archive_dual_track_urls(
    store: AuditStore,
    broker_id: str,
    track_a_urls: list[dict[str, Any]],
    track_b_urls: list[dict[str, Any]],
) -> dict[str, Any]:
    """Archive Track A into `evidence/<slug>/track_a_legal/` and Track B into `evidence/<slug>/track_b_commercial/`."""
    summary: dict[str, Any] = {"broker_id": broker_id, "track_a": [], "track_b": []}

    def _slug_label(url: str) -> str:
        p = urlparse(url)
        s = re.sub(r"[^a-z0-9]+", "_", (p.path or "home").strip("/").lower()).strip("_")
        return s[:26] if s else "home"

    for track_key, subdir, default_role, items in [
        ("track_a", "track_a_legal", "legal_privacy_policy", track_a_urls),
        ("track_b", "track_b_commercial", "commercial_product", track_b_urls),
    ]:
        rec = store.get_broker(broker_id)
        existing_in_track = {
            normalize_url(e.get("source_url") or "")
            for e in (rec.get("evidence_files") or [])
            if e.get("track") == subdir
        }
        for item in items:
            u = normalize_url(item["url"])
            if not u or u in existing_in_track:
                continue
            existing_in_track.add(u)
            role = item.get("role") or default_role
            cap = archive_url(u)
            res_entry = {
                "url": u,
                "role": role,
                "ok": cap.ok,
                "title": cap.title,
                "blocked_reason": cap.blocked_reason,
                "error": cap.error,
                "rel_path": "",
                "size_bytes": 0,
            }
            if cap.ok and cap.content_bytes:
                ev = store.save_evidence(
                    broker_id=broker_id,
                    content_bytes=cap.content_bytes,
                    ext=cap.ext,
                    role=role,
                    source_url=u,
                    final_url=cap.final_url or u,
                    http_status=cap.http_status,
                    title=cap.title,
                    capture_method=cap.capture_method,
                    label=_slug_label(u),
                    subdir=subdir,
                )
                res_entry["rel_path"] = ev["rel_path"]
                res_entry["size_bytes"] = ev["size_bytes"]
            summary[track_key].append(res_entry)

    return summary
