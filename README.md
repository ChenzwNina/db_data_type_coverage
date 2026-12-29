# Data Broker Coverage, Data Types & DSAR Audit Workbench (CA Registry 2026)

Audit dataset and **Chrome Side Panel Extension + Local Companion Server** for the **116** California-registered data brokers that collect precise geolocation (out of **625** in the 2026 California Data Broker Registry), plus a stratified **80-broker, 4-Tier DSAR Audit Plan**.

---

## Core Deliverables

| Deliverable | File Path | Contents |
| :--- | :--- | :--- |
| **116-Broker Audit Workbook** | `output/data_broker_audit_2026.xlsx` | 4 tabs: **`Brokers Overview`** (116 brokers × 70 cols, Dual-Track CCPA matrix, 10 commercial domains, External Backfill & discrepancies), **`Coverage Claims`** (301 verified claims), **`Data Types Provenance`** (6,225 verbatim-verified quotes), **`External Sources`** (119 live verified records). |
| **80-Broker 4-Tier Plan** | `output/audit_tiers_80.xlsx` | 3 tabs: **`Selected 80 (Tier 1-4)`** (20 per tier; all `L2/L3/L4`, 0 ToS automation bans), **`Reserve & Excluded (36)`** (26 `E0` ToS bans + 1 `E2` + 3 `E3` + 6 reserve), **`Tier Balance Summary`**. |
| **Spreadsheet CSVs** | `output/spreadsheet/01..05_*.csv` | UTF-8 BOM + CRLF CSV exports matching every workbook tab (`01_brokers_overview.csv`–`05_audit_tiers_80.csv`) + `output/brokers_summary.csv`. |
| **Structured Store & Metadata** | `output/brokers_detailed.jsonl` | Complete JSONL records with 100% verbatim-verified quotes, source/final URLs, UTC timestamps, section IDs, and SHA-256 hashes. *(Raw frozen HTML/PDF snapshots under `evidence/` are excluded from Git via `.gitignore` and generated locally when running the workbench.)* |
| **Registry Source CSVs** | `data/california_data_broker_registry_2026_full.csv`<br>`data/california_data_broker_registry_2026.csv` | Full 2026 CPPA Registry (**625 brokers**, Extension default) and the **116 precise-geolocation** subset. |

---

## Why These 80 Brokers? — 4-Tier DSAR Audit Plan

To evaluate California's Right to Know across four research questions — **(RQ1)** collection drivers, **(RQ2)** denial factors, **(RQ3)** compliance, barriers & marketed-vs-returned data accuracy, and **(RQ4)** AI-agent DSAR assistance — `backend/build_audit_tiers.py` selects **80 brokers split into 4 nested tiers of 20** (completing Tier 1 alone yields a representative 20-broker sample; Tiers 1–2 = 40; Tiers 1–3 = 60; all 4 = 80).

### 1. Eligibility Exclusions & Deduplication (`116 → 86 Eligible`)

**`E0` — Contractual ToS Prohibitions on AI Agents / Automated Access (26 Excluded: 6 `L1a` + 20 `L1b`):** For strict legal, ToS, and IRB compliance, we exclude **all 26 entities (22.4% of the 116 geolocation data brokers)** whose Terms of Service or DSAR pages prohibit AI agents, live-user automation, automated DSAR submissions (`L1a`, 6 entities), or automated access / scraping / bots (`L1b`, 20 entities). Documenting these 26 contractual barriers is itself a core empirical finding on friction facing consumer privacy assistants; all 80 selected brokers for live agent-assisted testing are drawn strictly from the remaining `L2 / L3 / L4` pool with zero ToS automation bans. *(Note: `#1095 Outlogic` and `#1097 Matchbook Data` were re-verified as non-`L1` and retained.)*

**`E0 (L1a)` — Explicitly Bans AI Agents, Live-User Software, or Automated DSAR (6 Excluded):**

| # | ID | Entity Name | Domain | Source | Exact Quote |
| :---: | :---: | :--- | :--- | :--- | :--- |
| 1 | `1267` | **Buxton Company, LLC** | `buxtonco.com` → `audiense.com` | `audiense.com/legal/audiense-discover-terms/` (§Use Restrictions) | *"(o) access, query, retrieve, monitor, copy, harvest, scrape, index, download, capture, extract, or otherwise collect any Product, Service, Documentation, Results, APIs, or other Audiense content through any automated means, including bots, spiders, crawlers, scraping tools, scripts, browser automation, robotic process automation (RPA), headless browsers, artificial intelligence systems, autonomous agents, machine learning systems, large language models ("LLMs"), retrieval-augmented generation ("RAG") systems, model context protocol ("MCP") clients or servers..."* |
| 2 | `1325` | **Rainbarrel USA LLC** | `knowertech.com` / `rbarrel.com` | `knowertech.com/terms-conditions/` (§Schedule A Definitions) | *"“Prohibited Activities” means... using any automated device or software that downloads data for you or takes your place as a live user; or exploiting errors in the software used in connection with the operation of knowcompany.com."* |
| 3 | `1533` | **INFORMATION.COM, LLC** | `information.com` | `information.com/terms-conditions/` (§Prohibited Conduct) | *"using any engine, software, tool, agent, or other device or mechanism (such as browsers, spiders, robots, avatars, AI, or intelligent agents) to harvest or collect information from the Website for any use, including any use on another website, app, or media;"* |
| 4 | `1545` | **PublicRecordCom, LLC** | `publicrecord.com` | `publicrecord.com/terms-conditions/` (§Prohibited Conduct) | *"using any engine, software, tool, agent, or other device or mechanism (such as browsers, spiders, robots, avatars, AI, or intelligent agents) to harvest or collect information from the Website for any use, including any use on another website, app, or media;"* |
| 5 | `1536` | **USPeopleSearch.com, LLC** | `uspeoplesearch.com` | `uspeoplesearch.com/terms-conditions/` (§Prohibited Conduct) | *"using any engine, software, tool, agent, or other device or mechanism (such as browsers, spiders, robots, avatars, AI, or intelligent agents) to harvest or collect information from the Website for any use, including any use on another website, app, or media;"* |
| 6 | `1211` | **Labels & Lists, Inc** | `l2-data.com` | `l2-data.com/optout1-667457/` (§Opt Out Form Disclaimers) | *"This web form is for use only by individuals. Privacy companies wishing to supply bulk opt-out requests to L2 should contact us at: privacyrequests@l2political.com."* |

**`E0 (L1b)` — Prohibits Automated Access, Bots, or Scraping in ToS (20 Excluded):**

<details>
<summary><strong>View all 20 excluded L1b entities &amp; exact verbatim ToS quotes</strong></summary>

| # | ID | Entity Name | Domain | Source | Exact Quote |
| :---: | :---: | :--- | :--- | :--- | :--- |
| 1 | `1000` | **01Advertising Inc.** | `01advertising.com` | `01advertising.com/legal/terms/` (§3 User Representations) | *"you will not access the Services through automated or non-human means, whether through a bot, script or otherwise"* |
| 2 | `1046` | **Azira, LLC** | `azira.com` | `azira.com/terms` (§Grant Of License) | *"engage in web scraping or data scraping, including collection of information through any software that simulates human activity or any bot or web crawler;"* |
| 3 | `1004` | **Bachmanity, Inc.** | `aviato.co` | `aviato.co/legal/terms` (§6 Prohibited Uses) | *"Use any robot, spider, or other automatic device, process, or means to access the Website for any purpose, including monitoring or copying any of the material on the Website."* |
| 4 | `1016` | **BECAUSAL, INC.** | `becausal.com` | `becausal.com/terms-and-conditions` (§5 Permitted Use) | *"Harvest or scrape data from our platforms without explicit permission. Use automated methods (bots, crawlers) to access or disrupt the Services."* |
| 5 | `1027` | **Buyerlink Inc.** | `buyerlink.co` | `buyerlink.com/terms` (§8 Prohibited Use) | *"You agree not to copy/collect content from any of the Sites via robots, spiders, scripts, scrapers, crawlers, or any automated or manual equivalent (e.g., by hand)."* |
| 6 | `1457` | **Cadent LLC** | `cadent.tv` | `cadent.com/terms-of-use` (§3.3 Prohibited Use) | *"Monitor, copy, scan, review, index, mirror, ping or validate our Website or the Content without Cadent’s prior written permission, via robot, spider, other automatic software or device..."* |
| 7 | `1067` | **Catalina Marketing Corp.** | `catalina.com` | `catalina.com/legal` (§3 Use of the Site) | *"You may not use any “deep-link”, “page-scrape”, “robot”, “spider” or other automatic device, program, algorithm or methodology... to access, acquire, copy or monitor any portion of the Site or any Content..."* |
| 8 | `1532` | **CHECKPEOPLE, LLC** | `checkpeople.com` | `checkpeople.com/company/terms-of-service` (§Prohibited Uses) | *"You will not access, retrieve any data from, or otherwise perform any other activities on or through CheckPeople’s Websites or Mobile Apps using any type of software or other automated process (e.g., scripts, robots, scrapers, crawlers, or spiders)."* |
| 9 | `1422` | **Cybba Inc.** | `cybba.com` | `cybba.com/terms-and-conditions/` (§IP Rights) | *"You may not use any data mining, robots, web-crawlers or similar data gathering or extraction tools with respect to the Site or Services."* |
| 10 | `1502` | **Disqus** | `disqus.com` | `help.disqus.com/.../1717102-terms-of-service` (§Service Rules) | *"accessing any content on the Service through any technology or means other than those provided or authorized by the Service; or (xiii) bypassing the measures we may use to prevent or restrict access to the Service..."* |
| 11 | `1248` | **InMarket Media, LLC** | `inmarket.com` | `inmarket.com/terms-of-service/` (§Prohibited Activities) | *"You agree that you will not: (a) use any robot, spider, rover, scraper, or any other data mining or information extraction technology or automatic or manual process to monitor, cache, frame, mask, extract data from, copy or distribute the Content"* |
| 12 | `1549` | **iSpot.tv, Inc.** | `ispot.tv` | `ispot.tv/hub/agreements/terms/` (§Prohibited Conduct) | *"4. User may not use the iSpot Site to aid in developing, training, re-training, fine-tuning, testing, improving, or enhancing products or services that use or incorporate generative artificial intelligence."* |
| 13 | `1586` | **Lead Me Media LLC** | `leadmemedia.com` | `policy.leadmemedia.com/.../termsconditions.html` (§Prohibited Conduct) | *"Use automated means, including spiders, robots, bots, scripts, crawlers, or the like, in connection with any activity on the Website."* |
| 14 | `1710` | **Onfocus SAS** | `adagio.io` | `adagio.io/legal/master-terms` (§3 Publisher Obligations) | *"Publisher shall not: ... (v) use any automated means to access the Adagio Platform other than through authorized integrations, APIs, Service Modules, or other automated access expressly permitted..."* |
| 15 | `1092` | **Revenue Roll Inc.** | `meettie.com` | `meettie.com/terms` (§6.3 Acceptable Use) | *"crawl, scrape, or spider any page, data, or portion of the Platform or Services by manual or automated means;"* |
| 16 | `1281` | **Semcasting, Inc.** | `semcasting.com` | `privacychoice.com/termsofservice.pdf` (§1.4 Limitations) | *"You agree not to (or to assist or permit any third party to) use or launch any automated system, including without limitation, "robots," "spiders," "offline readers," etc."* |
| 17 | `1438` | **Sharethrough** | `sharethrough.com` | `sharethrough.com/robots.txt` (`User-agent: *`) | *"`User-agent: *` / `Disallow: /`"* |
| 18 | `1031` | **Valassis Communications** | `rrd.com` | `rrd.com/terms-of-use` (§Access and Use) | *"Access to this Site is limited to viewing the linked web pages solely for legitimate business purposes to access the information provided by RR Donnelley at this Site."* |
| 19 | `1557` | **Veraset, LLC** | `veraset.com` | `veraset.com/legal/terms-of-use` (§4 Prohibited Activities) | *"Except as may be the result of standard search engine or Internet browser usage, use, launch, develop, or distribute any automated system, including without limitation, any spider, robot, cheat utility, scraper, or offline reader that accesses the Services..."* |
| 20 | `1514` | **Vi Technologies, Inc.** | `vi.co` | `vi.co/terms-of-use/` (§3 Restrictions) | *"(ii) use any automated tool (e.g., robots, spiders) to access or use our Site or to store, copy, modify, distribute, or resell any Site Content;"* |

</details>

- **Same-Portal Deduplication (`E2` — 1 Excluded):** Applied only when two entities share identical official registration details and the exact same DSAR portal endpoint (`#1041 Precisely Software` deduplicated in favor of `#1168 PlaceIQ`, sharing one `precisely.com` OneTrust portal). White-label template clusters (e.g., the 5 `/help-center/privacy` people-search LLCs) are **not** assumed to share one database; instead, a **Template-Cluster Cap** (max 1 across Tiers 1–2, max 1 each in Tiers 3–4; max 3 total) preserves diversity while enabling cross-affiliate checks.
- **Narrow Non-Consumer Niches (`E3` — 3 Remaining Excluded):** `#1177 DTN` (agriculture B2B), `#1860 Upwork`, and `#1002 Acronymix` (0 RTK requests, minimal/no consumer broker catalog; `#1000 01Advertising` and `#1710 Onfocus` are already excluded under `E0 / L1b`).

### 2. CPPA 2024 Stratification & 100-Point Ranking Rubric

From the **86 eligible `L2 / L3 / L4` brokers** (`24A + 22B + 40C`), each tier mixes all three 2024 CPPA Right-to-Know strata (**Tiers 1–2**: `7A + 6B + 7C`; **Tier 3**: `5A + 4B + 11C`; **Tier 4**: `3A + 6B + 11C` after Template-Cluster Cap → **Total 80: `22A + 22B + 36C`**, comprising `11 L4 + 33 L3 + 36 L2`):
- **Stratum A** (`RTK ≥ 10`, `Complied ≥ 80%`): maximizes valid data returns for RQ1 & RQ3 marketing-vs-reality checks.
- **Stratum B** (`RTK ≥ 1`, `Complied < 80%`): surfaces denial causes & procedural friction for RQ2 & RQ3.
- **Stratum C** (`RTK = 0` or `1–9` with `≥ 80%`): probes low-visibility "shadow brokers" for RQ3 & RQ4.

Within each stratum, brokers are ranked on a clean **3-Dimension 100-Point Rubric** (no easy-site preference points, no discrepancy cherry-picking, no article-count scoring):

| Dimension | Max | Scoring Summary |
| :--- | :---: | :--- |
| **D1. Coverage Scale** | **45** | US Census-normalized reach (`260M` US adults / `131M` households / `310M` devices; official & `[External Backfill]` on equal scale): **45** (`≥50%` US), **33** (`10–49%` US or discounted Global-only `≥300M` / Unspecified `≥100M`), **20** (`1–25M` US, vague *"millions"*, or non-deduplicated event/signal traffic capped at 20), **10** (`<1M` / qualitative), **0** (undisclosed). |
| **D2. Data Type Breadth** | **35** | Symmetric Legal + Commercial breadth: **Track A Legal** CCPA categories (`0–12 × 1.5 = 0–18`) + **Track B Commercial** 10 Functional Data Domains (`0–10 × 1.7 = 0–17`). |
| **D3. Volume & Risk** | **20** | **2024 RTK Volume** (`0–10` in Pools A/B only; `0` in Pool C) + **Objective Risk** (`0–10`: `+5` Gov/LE/Foreign/GenAI sales or verified FTC/FCC enforcement; `+5` for `≥2` extra sensitive CPPA flags, `+3` for 1). |

**Unbiased Diversity Guardrails:** Business archetype caps (`≤6`/archetype in Tiers 1–2), portal vendor spread, and Template-Cluster Cap balance each tier without biasing scores toward easier websites.

---

## Quick Start

1. **Start the local companion server** (`http://127.0.0.1:8765`):
   ```bash
   .venv/bin/python -m backend.server --port 8765
   ```
2. **Load the Chrome Extension**: open `chrome://extensions/` → enable **Developer mode** → **Load unpacked** → select `extension/` → click the extension icon to open the Side Panel.

---

## Chrome Extension: What Each Part Does

<table>
  <tr>
    <td align="center" width="50%">
      <img src="docs/screenshots/01_step1_setup.png" alt="Step 1: Setup" width="320" /><br/>
      <sub><b>Step 1 — Setup:</b> Gemini API key test, built-in 625-broker CA CSV (or custom upload) &amp; CPPA filters (default: Precise Geolocation = 116).</sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/screenshots/02_step2_functions.png" alt="Step 2: Functions" width="320" /><br/>
      <sub><b>Step 2 — Functions:</b> Pick Data Coverage, Dual-Track Data Types, and/or External Sources with Resume protection.</sub>
    </td>
  </tr>
  <tr>
    <td align="center" width="50%">
      <img src="docs/screenshots/03_step3_batch.png" alt="Step 3: Batch Progress" width="320" /><br/>
      <sub><b>Step 3 — Live Batch:</b> Real-time Succeeded / Manual Review / Failed / Remaining counters, Pause/Stop, per-broker results &amp; logs.</sub>
    </td>
    <td align="center" width="50%">
      <img src="docs/screenshots/04_step4_manual.png" alt="Step 4: Manual Review" width="320" /><br/>
      <sub><b>Step 4 — Manual Review (At End):</b> Blocked pages grouped by broker &amp; track; open in Chrome, freeze into target folder, then re-analyze &amp; export.</sub>
    </td>
  </tr>
</table>

<p align="center">
  <img src="docs/screenshots/05_inspect_broker.png" alt="Inspect Mode" width="320" /><br/>
  <sub><b>Inspect Mode:</b> Switch in the top header to review individual brokers, frozen proofs, verified quotes, jump links, and manual edits.</sub>
</p>

### 4-Step Wizard & Module Behavior
- **Step 1 (Setup)**: Stores your **Gemini API key** locally in Chrome (`x-goog-api-key` header only; never logged), tests connectivity, loads the bundled **625-broker CA Registry CSV** or an uploaded CSV, and previews matches live (defaults to **Collects Precise Geolocation = 116**; expandable for 14 other CPPA flags, search/IDs, and pilot `Limit N`).
- **Step 2 (Functions)**: Select any subset of the three Gemini-powered pipelines + **Skip already-completed (Resume)** (protects existing verified records):
  - **Data Coverage**: Gemini Google Search Grounding (`site:<domain>`) + SingleFile scroll-to-bottom freeze + strict Rules 2.1/2.2/3 (excludes revenue/employees/clients/listings/fines; includes vague *"millions"*; drops any claim not verified verbatim on disk).
  - **Data Types (Dual-Track)**: **Track A Legal** (`track_a_legal/`: privacy, CA notices, Services/Platform/AdTech notices, PDFs) vs. **Track B Commercial** (`track_b_commercial/`: top nav, homepage cards, `/sitemap.xml`, Gemini Search supplement, Gemini URL Router) → separated un-truncated extraction, 100% verbatim verification, and discrepancy analysis.
  - **External Sources**: Gemini Search Grounding targeting regulators (`ftc.gov`, `cppa.ca.gov`, `fcc.gov`, AGs), investigative media/NGOs, and data marketplaces → live URL + verified verbatim quote (no HTML freezing).
- **Step 3 (Live Batch)**: Streams live progress, 4 KPI counters, active workers, Pause/Resume/Stop checkpoints (`output/batch_state.json`), and one-click Excel/CSV export.
- **Step 4 (Manual Review)**: Anti-bot / Cloudflare / CAPTCHA / 403 / timeout URLs are **never bypassed**; they queue here at the end by broker & track (`Track A Legal`, `Track B Commercial`, `Coverage`) for 2-click **Open Tab → Freeze Active Tab**, followed by batch **Re-Analyze with Gemini & Export**.
- **Inspect Mode**: Toggle in the topbar to browse/edit any broker across **Proof**, **Coverage**, **Data Types**, and **External** tabs with accordion expansion, keyword highlighting, and scroll-to-text (`#:~:text=`) / PDF (`#page=N`) jump links.

### Component Map

| Layer | Key Files | Role |
| :--- | :--- | :--- |
| **Chrome Extension** | `extension/manifest.json`, `background.js`, `sidepanel.{html,css,js}`, `lib/single-file-core.js` | Side Panel UI, SingleFile tab freezing & CORS proxy, direct HTML upload to localhost (bypassing 64 MB IPC limit), accordion/highlight helpers. |
| **Companion Server** | `backend/server.py` | Local REST API (`/api/dataset/*`, `/api/gemini/test`, `/api/batch/*`, `/api/brokers/*`, `/api/export`) and frozen evidence file preview (`/evidence/<slug>/...`). |
| **Batch & Discovery** | `backend/batch_runner.py`, `archiver.py`, `dual_track.py`, `run_dual_track_archive.py` | Multi-threaded Gemini batch engine, headless SingleFile scroll-to-bottom archiver, soft-404/anti-bot validator, and Track A/B link discovery. |
| **Storage & Export** | `backend/storage.py`, `schema.py`, `audit_taxonomy.py`, `export_spreadsheet.py`, `build_audit_tiers.py` | Non-destructive CSV merging (`merge_seeds`), SHA-256 manifests, US Census coverage normalization, 10 commercial domains, Excel/CSV export, and 80-broker tier builder. |

---

## CLI Reproduction Commands

```bash
.venv/bin/python -m backend.run_dual_track_archive --workers 6       # 1. Separated Track A / B archiving
.venv/bin/python -m backend.build_dual_track_corpora --batches 10    # 2. Build un-truncated track corpora
.venv/bin/python -m backend.apply_dual_track_extraction              # 3. Verbatim quote check & discrepancies
.venv/bin/python -m backend.export_spreadsheet                       # 4. Export 116-broker Excel & CSVs
.venv/bin/python -m backend.build_audit_tiers                        # 5. Export 80-broker 4-Tier Plan
```
