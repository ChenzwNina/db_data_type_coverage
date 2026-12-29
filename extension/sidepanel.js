/* Chrome Side Panel Controller — 4-Step Audit Wizard + Single-Broker Inspector */

const API_BASE = "http://127.0.0.1:8765";

let appMode = "wizard"; // "wizard" | "inspect"
let currentStep = 1; // 1..4

// Wizard state
let datasetInfo = null;
let datasetPreview = null;
let customCsvText = "";
let customCsvName = "";
let extraFlagsSelected = new Set();
let batchStatus = null;
let batchPollTimer = null;
let resultFilter = "all";
let manualQueueItems = [];
let sessionManualFrozenBrokers = new Set();
let sessionManualFrozenUrls = new Set();

// Inspector state
let taxonomy = { ccpa_categories: [], evidence_roles: [], broker_statuses: [], coverage_statuses: [] };
let brokersList = [];
let currentBroker = null;
let currentDtScope = "brokered";
let activeTab = null;

const $ = (id) => document.getElementById(id);

function showToast(msg, ms = 2800) {
  const el = $("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.add("hidden"), ms);
}

async function apiFetch(path, options = {}) {
  const resp = await fetch(`${API_BASE}${path}`, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.error || data.blocked_reason || `HTTP ${resp.status}`);
  }
  return data;
}

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function evidenceSubpathFromRel(relPath, fallbackName = "") {
  const rp = String(relPath || "").replace(/\\/g, "/");
  const m = rp.match(/evidence\/[^/]+\/(.+)$/);
  if (m) return m[1];
  return fallbackName || rp.split("/").pop() || "";
}

function buildEvidenceUrl(slug, relPath, fallbackName = "") {
  const sub = evidenceSubpathFromRel(relPath, fallbackName);
  if (!sub) return "";
  const encodedSub = sub.split("/").map(encodeURIComponent).join("/");
  return `${API_BASE}/evidence/${encodeURIComponent(slug)}/${encodedSub}`;
}

function buildSourceJumpUrl(slug, ref) {
  if (!ref || !ref.evidence_file) return "";
  const base = buildEvidenceUrl(slug, ref.evidence_file);
  if (!base) return "";
  if (base.toLowerCase().endsWith(".pdf")) {
    return ref.page_number ? `${base}#page=${encodeURIComponent(ref.page_number)}` : base;
  }
  const quote = String(ref.verbatim_quote || ref.quote || "").replace(/\s+/g, " ").trim();
  if (quote.length >= 12) {
    const words = quote.split(" ").slice(0, 8).join(" ").replace(/[,.;:]+$/, "");
    return `${base}#:~:text=${encodeURIComponent(words)}`;
  }
  if (ref.anchor_id) {
    return `${base}#${encodeURIComponent(ref.anchor_id)}`;
  }
  return base;
}

function formatSourceBadgeHtml(slug, ref) {
  if (!ref || !ref.evidence_file) return `<span class="ev-meta">Source: manual</span>`;
  const fname = String(ref.evidence_file).split("/").pop();
  const secLabel = [ref.section_id, ref.section_heading || ref.section].filter(Boolean).join(" · ");
  const jumpUrl = buildSourceJumpUrl(slug, ref);
  const verIcon = ref.quote_verified === true ? " ✓" : ref.quote_verified === false ? " ?" : "";
  return `<a class="link-xs" href="${escapeHtml(jumpUrl)}" target="_blank" title="Open frozen evidence (SHA256: ${escapeHtml((ref.evidence_sha256 || "").slice(0, 12))})">📄 ${escapeHtml(fname)}${secLabel ? ` [${escapeHtml(secLabel.slice(0, 44))}]` : ""}${verIcon} ↗</a>`;
}

function trackBadgeHtml(subdir, role) {
  if (subdir === "track_a_legal" || String(role || "").startsWith("legal_")) {
    return `<span class="pill pill-green">Track A Legal</span>`;
  }
  if (subdir === "track_b_commercial" || String(role || "").startsWith("commercial_")) {
    return `<span class="pill pill-purple">Track B Commercial</span>`;
  }
  if (String(role || "").includes("coverage")) {
    return `<span class="pill pill-blue">Coverage</span>`;
  }
  return `<span class="pill pill-muted">${escapeHtml(role || "Official")}</span>`;
}

/* ---------- Mode & Wizard Navigation ---------- */

function setMode(mode) {
  appMode = mode;
  const isWiz = mode === "wizard";
  $("btnModeWizard").classList.toggle("active", isWiz);
  $("btnModeInspect").classList.toggle("active", !isWiz);
  $("wizardStepper").classList.toggle("hidden", !isWiz);
  $("wizardView").classList.toggle("hidden", !isWiz);
  $("inspectHeader").classList.toggle("hidden", isWiz);
  $("inspectView").classList.toggle("hidden", isWiz);
  $("inspectFooter").classList.toggle("hidden", isWiz);
  if (isWiz) {
    $("queueDrawer").classList.add("hidden");
  }
}

function setStep(step) {
  currentStep = Number(step);
  document.querySelectorAll("#wizardStepper .step-pill").forEach((el) => {
    el.classList.toggle("active", Number(el.dataset.step) === currentStep);
  });
  for (let i = 1; i <= 4; i++) {
    $(`wizardStep${i}`).classList.toggle("active", i === currentStep);
  }
  if (currentStep === 2) {
    renderStep2Summary();
  } else if (currentStep === 3) {
    pollBatchStatusOnce();
  } else if (currentStep === 4) {
    refreshManualQueue();
    syncActiveTab(false);
  }
}

/* ---------- Settings Persistence (Local Chrome Storage) ---------- */

async function loadSavedSettings() {
  try {
    const res = await chrome.storage.local.get(["geminiApiKey", "geminiModel"]);
    if (res.geminiApiKey) $("geminiKeyInput").value = res.geminiApiKey;
    if (res.geminiModel) $("geminiModelSelect").value = res.geminiModel;
  } catch (_) {}
}

async function saveGeminiSettings() {
  try {
    await chrome.storage.local.set({
      geminiApiKey: ($("geminiKeyInput").value || "").trim(),
      geminiModel: $("geminiModelSelect").value || "gemini-2.5-flash",
    });
  } catch (_) {}
}

/* ---------- Boot & Server Sync ---------- */

async function init() {
  await loadSavedSettings();
  bindStaticEvents();
  await syncActiveTab(false);
  await refreshAll();
}

async function refreshAll(keepBrokerId = null) {
  try {
    const [health, tax, listRes, dsInfo, bStatus] = await Promise.all([
      apiFetch("/api/health"),
      apiFetch("/api/taxonomy"),
      apiFetch("/api/brokers"),
      apiFetch("/api/dataset/info"),
      apiFetch("/api/batch/status"),
    ]);
    $("connDot").className = "conn-dot online";
    $("offlineBanner").classList.add("hidden");

    taxonomy = tax;
    brokersList = listRes.brokers || [];
    datasetInfo = dsInfo;
    batchStatus = bStatus;

    // Update inspector stats
    const doneCount = (health.status_counts && health.status_counts.done) || 0;
    const total = health.total_brokers || brokersList.length || 116;
    $("progressFill").style.width = `${Math.round((doneCount / Math.max(total, 1)) * 100)}%`;
    $("statFailed").textContent = health.html_failed_brokers_count || 0;
    $("statManual").textContent = health.manual_saved_brokers_count || 0;
    $("statLlmDone").textContent = (health.llm_counts && health.llm_counts.analyzed) || 0;
    $("statLlmTodo").textContent = (health.llm_counts && health.llm_counts.not_analyzed) || 0;

    // Setup Wizard Step 1 dataset metadata
    $("bundledCsvSub").textContent = `${dsInfo.bundled_file} (${dsInfo.total_rows} California data brokers)`;
    renderExtraFlags(dsInfo.flag_meta || [], dsInfo.flag_counts || {});
    await refreshDatasetPreview();

    // Sync batch dashboard + manual queue badge
    renderBatchDashboard(bStatus);
    await refreshManualQueue();

    if (bStatus && (bStatus.state === "running" || bStatus.state === "paused")) {
      startBatchPolling();
      if (appMode === "wizard" && currentStep === 1) {
        setStep(3);
      }
    }

    // Inspector broker list
    renderBrokerSelect();
    renderQueueList();
    const savedId = keepBrokerId || (currentBroker && currentBroker.broker_id) || (await getSavedBrokerId());
    const target = brokersList.find((b) => b.broker_id === savedId) || brokersList[0];
    if (target) {
      await loadBroker(target.broker_id);
    }
  } catch (err) {
    $("connDot").className = "conn-dot offline";
    $("offlineBanner").classList.remove("hidden");
    showToast(`Cannot connect to local server: ${err.message}`, 4000);
  }
}

/* ---------- Step 1: Dataset & Filter Controls ---------- */

function getSelectedDatasetSource() {
  const checked = document.querySelector('input[name="datasetSource"]:checked');
  return checked ? checked.value : "bundled";
}

function buildDatasetPayload() {
  const flags = [];
  if ($("chkPreciseGeo").checked) flags.push("precise_geolocation");
  for (const f of extraFlagsSelected) {
    if (!flags.includes(f)) flags.push(f);
  }

  const rawSearch = ($("filterSearchInput").value || "").trim();
  let search = rawSearch;
  let brokerIds = "";
  // If user typed comma/space-separated numeric IDs like "1056, 1175", treat as exact broker_ids!
  if (rawSearch && /^[\d,\s;]+$/.test(rawSearch)) {
    brokerIds = rawSearch;
    search = "";
  }
  const limitVal = Number($("filterLimitInput").value || 0);

  return {
    source: getSelectedDatasetSource(),
    csv_text: getSelectedDatasetSource() === "custom" ? customCsvText : "",
    file_name: customCsvName || "",
    flags,
    match_mode: $("filterMatchMode").value || "all",
    search,
    broker_ids: brokerIds,
    limit: Number.isFinite(limitVal) && limitVal > 0 ? limitVal : 0,
  };
}

function renderExtraFlags(flagMeta, flagCounts) {
  const container = $("extraFlagsGrid");
  const others = (flagMeta || []).filter((m) => m.key !== "precise_geolocation");
  container.innerHTML = others
    .map((m) => {
      const cnt = flagCounts[m.key] || 0;
      const checked = extraFlagsSelected.has(m.key) ? "checked" : "";
      return `
        <label class="flag-opt">
          <span class="flag-opt-left">
            <input type="checkbox" class="extra-flag-cb" value="${escapeHtml(m.key)}" ${checked} />
            <span>${escapeHtml(m.label)}</span>
          </span>
          <span class="pill pill-muted">${cnt}</span>
        </label>`;
    })
    .join("");

  container.querySelectorAll(".extra-flag-cb").forEach((cb) => {
    cb.addEventListener("change", () => {
      if (cb.checked) extraFlagsSelected.add(cb.value);
      else extraFlagsSelected.delete(cb.value);
      refreshDatasetPreview();
    });
  });
}

let previewDebounce = null;
function scheduleDatasetPreview() {
  clearTimeout(previewDebounce);
  previewDebounce = setTimeout(refreshDatasetPreview, 180);
}

async function refreshDatasetPreview() {
  try {
    const payload = buildDatasetPayload();
    if (payload.source === "custom" && !payload.csv_text) {
      $("matchedSummaryPill").textContent = "Upload CSV";
      $("datasetPreviewStats").textContent = "Please choose a CSV file above.";
      $("datasetPreviewSample").innerHTML = "";
      datasetPreview = null;
      return;
    }
    const res = await apiFetch("/api/dataset/preview", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    datasetPreview = res;

    $("csvRowsPill").textContent = `${res.total_rows} total`;
    $("cntPreciseGeo").textContent = (res.flag_counts && res.flag_counts.precise_geolocation) || 0;
    $("matchedSummaryPill").textContent = `${res.matched_count} matched`;
    $("matchedSummaryPill").className = res.matched_count > 0 ? "pill pill-green" : "pill pill-amber";

    // Refresh counts inside extra flags list
    if (res.flag_meta && res.flag_counts) {
      renderExtraFlags(res.flag_meta, res.flag_counts);
    }

    const limitNote =
      res.matched_before_limit > res.matched_count ? ` (capped from ${res.matched_before_limit})` : "";
    $("datasetPreviewStats").textContent = `${res.matched_count} / ${res.total_rows} brokers selected${limitNote} · ${res.already_audited_count} already audited`;

    const sample = res.sample || [];
    $("datasetPreviewSample").innerHTML = sample.length
      ? sample
          .map(
            (s) =>
              `<span class="sample-tag ${s.already_audited ? "audited" : ""}" title="${escapeHtml(s.primary_website_raw || "")}">#${escapeHtml(s.broker_id)} ${escapeHtml(s.broker_name.slice(0, 22))}${s.already_audited ? " ✓" : ""}</span>`
          )
          .join("") + (res.matched_count > sample.length ? `<span class="sample-tag">+${res.matched_count - sample.length} more</span>` : "")
      : `<span class="ev-meta">No brokers match these filters.</span>`;

    if (currentStep === 2) {
      renderStep2Summary();
    }
  } catch (err) {
    $("datasetPreviewStats").textContent = `Preview error: ${err.message}`;
  }
}

/* ---------- Step 2: Function Selection & Summary ---------- */

function getSelectedFunctions() {
  return {
    coverage: $("chkFnCoverage").checked,
    data_types: $("chkFnDataTypes").checked,
    external: $("chkFnExternal").checked,
  };
}

function renderStep2Summary() {
  const count = datasetPreview ? datasetPreview.matched_count : 0;
  const audited = datasetPreview ? datasetPreview.already_audited_count : 0;
  const skip = $("chkSkipCompleted").checked;
  const toRun = skip ? Math.max(0, count - audited) : count;

  $("step2CountPill").textContent = `${count} brokers`;
  $("skipCompletedHint").textContent =
    audited > 0
      ? `${audited} of ${count} matched broker(s) already have completed audits (${toRun} new to process if checked).`
      : "Protects previously verified records and saves Gemini API quota.";

  const fns = getSelectedFunctions();
  const fnNames = [
    fns.coverage ? "Data Coverage" : null,
    fns.data_types ? "Data Types (Dual-Track)" : null,
    fns.external ? "External Sources" : null,
  ].filter(Boolean);

  const dsLabel = datasetPreview ? datasetPreview.dataset_label : "Bundled CA Registry 2026";
  const model = $("geminiModelSelect").value || "gemini-2.5-flash";
  const workers = $("workersSelect").value || "3";

  $("runSummaryText").innerHTML = `
    <div><strong>Dataset:</strong> ${escapeHtml(dsLabel)} (${count} selected)</div>
    <div><strong>Functions:</strong> ${escapeHtml(fnNames.join(" + ") || "None selected")}</div>
    <div><strong>Model:</strong> ${escapeHtml(model)} · <strong>Workers:</strong> ${escapeHtml(workers)} · <strong>Resume:</strong> ${skip ? "Skip completed" : "Re-run all"}</div>
  `;

  const hasKey = Boolean(($("geminiKeyInput").value || "").trim());
  $("missingKeyWarn").classList.toggle("hidden", hasKey);
  $("btnStartBatch").disabled = !hasKey || count === 0 || fnNames.length === 0;
}

/* ---------- Step 3: Live Batch Runner & Polling ---------- */

function startBatchPolling() {
  if (batchPollTimer) return;
  batchPollTimer = setInterval(pollBatchStatusOnce, 1400);
}

function stopBatchPolling() {
  if (batchPollTimer) {
    clearInterval(batchPollTimer);
    batchPollTimer = null;
  }
}

async function pollBatchStatusOnce() {
  try {
    const st = await apiFetch("/api/batch/status");
    batchStatus = st;
    renderBatchDashboard(st);
    if (st.state === "running" || st.state === "paused") {
      startBatchPolling();
    } else {
      stopBatchPolling();
      await refreshManualQueue();
      // Sync inspector broker counts quietly once finished
      apiFetch("/api/brokers")
        .then((r) => {
          brokersList = r.brokers || brokersList;
          renderBrokerSelect();
        })
        .catch(() => {});
    }
  } catch (_) {}
}

function renderBatchDashboard(st) {
  if (!st) return;
  const state = st.state || "idle";
  $("batchStateBadge").textContent = state;
  $("batchStateBadge").className = `status-badge status-${state}`;

  const total = st.total || 0;
  const done = st.done || 0;
  const pct = st.pct || 0;
  $("batchProgressFill").style.width = `${pct}%`;
  $("batchProgressLabel").textContent = `${done} / ${total} (${pct}%)`;

  $("kpiSucceeded").textContent = st.succeeded || 0;
  $("kpiManual").textContent = st.manual_review || 0;
  $("kpiFailed").textContent = st.failed || 0;
  $("kpiRemaining").textContent = st.remaining || 0;
  $("kpiSkippedSub").textContent = st.skipped ? `(${st.skipped} skipped)` : "";

  // Fatal error box
  if (st.fatal_error) {
    $("batchFatalError").textContent = `Fatal Error: ${st.fatal_error}`;
    $("batchFatalError").classList.remove("hidden");
  } else {
    $("batchFatalError").classList.add("hidden");
  }

  // Active workers strip
  const actives = st.current_items || [];
  if (actives.length && state === "running") {
    $("batchActiveWorkers").classList.remove("hidden");
    $("batchActiveWorkers").innerHTML = actives
      .map((a) => `<div>⏳ <strong>#${escapeHtml(a.broker_id)} ${escapeHtml(a.broker_name)}</strong> — ${escapeHtml(a.step)}</div>`)
      .join("");
  } else {
    $("batchActiveWorkers").classList.add("hidden");
  }

  // Pause / Resume / Stop buttons
  const isRunning = state === "running";
  const isPaused = state === "paused";
  $("btnBatchPauseResume").classList.toggle("hidden", !isRunning && !isPaused);
  $("btnBatchPauseResume").textContent = isPaused ? "▶ Resume" : "⏸ Pause";
  $("btnBatchStop").classList.toggle("hidden", !isRunning && !isPaused);

  // Manual Review CTA banner
  const unresolvedManual = (st.manual_queue || []).filter((m) => !m.resolved).length;
  if (unresolvedManual > 0) {
    $("batchManualCta").classList.remove("hidden");
    $("batchManualCtaCount").textContent = `${unresolvedManual} URL(s)`;
  } else {
    $("batchManualCta").classList.add("hidden");
  }

  // Broker Results list
  const results = (st.broker_results || []).slice().reverse();
  const filtered = results.filter((r) => resultFilter === "all" || r.outcome === resultFilter);
  if (filtered.length) {
    $("batchResultsList").innerHTML = filtered
      .map(
        (r) => `
      <div class="result-row" data-bid="${escapeHtml(r.broker_id)}" title="Click to inspect broker details">
        <div style="min-width:0;flex:1;">
          <div class="result-name">#${escapeHtml(r.broker_id)} ${escapeHtml(r.broker_name)}</div>
          <div class="result-note">${escapeHtml(r.note || "")}</div>
        </div>
        <span class="status-badge status-${escapeHtml(r.outcome)}">${escapeHtml(r.outcome.replace("_", " "))}</span>
      </div>`
      )
      .join("");
    $("batchResultsList").querySelectorAll(".result-row").forEach((row) => {
      row.addEventListener("click", async () => {
        setMode("inspect");
        await loadBroker(row.dataset.bid);
      });
    });
  } else {
    $("batchResultsList").innerHTML = `<div class="ev-meta">${
      results.length ? "No brokers match this filter." : "No broker results yet."
    }</div>`;
  }

  // Live logs
  const logs = st.recent_logs || [];
  $("batchLogCount").textContent = `${logs.length} events`;
  const box = $("batchLogBox");
  box.textContent = logs.length ? logs.join("\n") : "Ready.";
  box.scrollTop = box.scrollHeight;
}

/* ---------- Step 4: Manual Review Queue (At the End) ---------- */

async function refreshManualQueue() {
  try {
    const res = await apiFetch("/api/manual-batch");
    const storeItems = res.items || [];
    // Merge with any unresolved batch manual_queue items cleanly
    const seen = new Set();
    const combined = [];
    for (const item of storeItems) {
      const k = `${item.broker_id}|${(item.url || "").replace(/\/+$/, "").toLowerCase()}`;
      if (!seen.has(k)) {
        seen.add(k);
        combined.push({ ...item, resolved: false });
      }
    }
    for (const item of (batchStatus && batchStatus.manual_queue) || []) {
      const k = `${item.broker_id}|${(item.url || "").replace(/\/+$/, "").toLowerCase()}`;
      if (!seen.has(k) && !item.resolved) {
        seen.add(k);
        combined.push({ ...item, resolved: false });
      }
    }
    manualQueueItems = combined;
    updateManualBadge();
    renderManualQueue();
  } catch (_) {}
}

function updateManualBadge() {
  const pendingCount = manualQueueItems.length;
  const badge = $("stepManualBadge");
  badge.textContent = pendingCount;
  badge.classList.toggle("hidden", pendingCount === 0);
  $("manualQueueSummaryPill").textContent = `${pendingCount} pending`;
  $("manualQueueSummaryPill").className = pendingCount > 0 ? "pill pill-amber" : "pill pill-green";
}

function renderManualQueue() {
  const container = $("manualQueueContainer");
  if (!manualQueueItems.length) {
    container.innerHTML = `
      <div class="card card-ok">
        <div class="card-title">✓ All Clear — No Manual Review Items Pending</div>
        <div class="hint-text" style="margin-top:4px;">
          ${
            sessionManualFrozenBrokers.size > 0
              ? `You froze manual evidence for ${sessionManualFrozenBrokers.size} broker(s) this session. Click Re-Analyze below to extract quotes with Gemini and update Excel.`
              : "Every reachable page was archived automatically without anti-bot blocks."
          }
        </div>
      </div>`;
    return;
  }

  // Group by broker_id
  const groups = new Map();
  for (const item of manualQueueItems) {
    if (!groups.has(item.broker_id)) {
      groups.set(item.broker_id, {
        broker_id: item.broker_id,
        broker_name: item.broker_name,
        items: [],
      });
    }
    groups.get(item.broker_id).items.push(item);
  }

  container.innerHTML = Array.from(groups.values())
    .map(
      (g) => `
    <div class="manual-broker-card">
      <div class="ev-head">
        <strong>#${escapeHtml(g.broker_id)} ${escapeHtml(g.broker_name)}</strong>
        <span class="pill pill-amber">${g.items.length} URL(s)</span>
      </div>
      ${g.items
        .map((m) => {
          const k = `${m.broker_id}|${m.url}`;
          const done = sessionManualFrozenUrls.has(k);
          return `
        <div class="manual-item-row ${done ? "resolved" : ""}">
          <div class="manual-item-top">
            ${trackBadgeHtml(m.subdir, m.role)}
            <span class="ev-meta" style="margin:0;">${escapeHtml(m.reason || "blocked")}</span>
          </div>
          <a href="${escapeHtml(m.url)}" target="_blank" class="seed-link" title="${escapeHtml(m.url)}">${escapeHtml(m.url)}</a>
          <div class="btn-row" style="margin:0;">
            <button class="btn btn-xs btn-secondary btn-man-open" data-url="${escapeHtml(m.url)}">Open Tab</button>
            <button class="btn btn-xs btn-primary flex-1 btn-man-freeze"
              data-bid="${escapeHtml(m.broker_id)}"
              data-url="${escapeHtml(m.url)}"
              data-role="${escapeHtml(m.role || "official_other")}"
              data-subdir="${escapeHtml(m.subdir || "")}">
              ${done ? "✓ Frozen Again" : "❄ Freeze Active Tab"}
            </button>
            <button class="btn btn-xs btn-ghost btn-man-skip" data-bid="${escapeHtml(m.broker_id)}" data-url="${escapeHtml(m.url)}" title="Dismiss dead/unfixable URL">×</button>
          </div>
        </div>`;
        })
        .join("")}
    </div>`
    )
    .join("");

  container.querySelectorAll(".btn-man-open").forEach((btn) => {
    btn.addEventListener("click", () => {
      chrome.runtime.sendMessage({ type: "OPEN_URLS", urls: [btn.dataset.url], activateFirst: true });
    });
  });

  container.querySelectorAll(".btn-man-freeze").forEach((btn) => {
    btn.addEventListener("click", () =>
      freezeForManualItem(btn, {
        brokerId: btn.dataset.bid,
        targetUrl: btn.dataset.url,
        role: btn.dataset.role,
        subdir: btn.dataset.subdir,
      })
    );
  });

  container.querySelectorAll(".btn-man-skip").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await apiFetch("/api/manual/dismiss", {
          method: "POST",
          body: JSON.stringify({ broker_id: btn.dataset.bid, url: btn.dataset.url }),
        });
        showToast("Dismissed manual queue item");
        await refreshManualQueue();
      } catch (err) {
        showToast(`Dismiss failed: ${err.message}`);
      }
    });
  });
}

async function freezeForManualItem(btn, item) {
  const orig = btn.textContent;
  btn.disabled = true;
  btn.textContent = "⏳ Freezing...";
  try {
    const cap = await Promise.race([
      chrome.runtime.sendMessage({
        type: "CAPTURE_TAB_SINGLEFILE",
        brokerId: item.brokerId,
        role: item.role || "official_other",
        subdir: item.subdir || "",
        targetUrl: item.targetUrl || "",
        notes: "Captured via Step 4 Manual Review",
        autoMerge: false,
      }),
      new Promise((_, reject) => setTimeout(() => reject(new Error("Freeze timed out (40s)")), 40000)),
    ]);
    if (!cap || !cap.ok) {
      throw new Error((cap && cap.error) || "Unable to freeze active tab");
    }

    let res;
    if (cap.uploaded) {
      res = cap;
    } else if (cap.isPdf) {
      res = await apiFetch(`/api/brokers/${encodeURIComponent(item.brokerId)}/evidence/url`, {
        method: "POST",
        body: JSON.stringify({
          url: cap.url,
          role: item.role || "official_other",
          subdir: item.subdir || "",
          target_url: item.targetUrl || "",
          notes: "Captured PDF via Step 4 Manual Review",
          auto_merge: false,
          from_extension: true,
        }),
      });
    } else {
      res = await apiFetch(`/api/brokers/${encodeURIComponent(item.brokerId)}/evidence/html`, {
        method: "POST",
        body: JSON.stringify({
          html: cap.html,
          source_url: cap.url,
          final_url: cap.url,
          target_url: item.targetUrl || "",
          title: cap.title,
          role: item.role || "official_other",
          subdir: item.subdir || "",
          notes: "Captured via Step 4 Manual Review",
          auto_merge: false,
        }),
      });
    }

    sessionManualFrozenBrokers.add(String(item.brokerId));
    sessionManualFrozenUrls.add(`${item.brokerId}|${item.targetUrl}`);
    const kb = Math.round(((res.evidence && res.evidence.size_bytes) || 0) / 1024);
    showToast(`✓ Frozen ${res.evidence.file_name} (${kb} KB)`, 3200);
    await refreshManualQueue();
  } catch (err) {
    showToast(`Freeze failed: ${err.message}`, 4200);
    btn.disabled = false;
    btn.textContent = orig;
  }
}

async function triggerExport(btn) {
  const orig = btn.textContent;
  btn.disabled = true;
  btn.textContent = "⏳ Exporting...";
  try {
    const res = await apiFetch("/api/export", { method: "POST" });
    const c = res.counts || {};
    showToast(`✓ Exported Excel & CSV (${c.overview || 0} brokers, ${c.claims || 0} claims, ${c.provenance || 0} quotes)`, 4200);
  } catch (err) {
    showToast(`Export failed: ${err.message}`, 4000);
  } finally {
    btn.disabled = false;
    btn.textContent = orig;
  }
}

/* ---------- Inspector Mode Functions ---------- */

async function getSavedBrokerId() {
  try {
    const res = await chrome.storage.local.get("lastBrokerId");
    return res.lastBrokerId || null;
  } catch (_) {
    return null;
  }
}

async function setSavedBrokerId(id) {
  try {
    await chrome.storage.local.set({ lastBrokerId: id });
  } catch (_) {}
}

function renderBrokerSelect() {
  const sel = $("brokerSelect");
  const curId = currentBroker ? currentBroker.broker_id : "";
  sel.innerHTML = brokersList
    .map((b) => {
      const icon = b.status === "done" ? "✓" : b.status === "needs_manual" ? "⚠" : b.status === "draft_auto" ? "●" : "○";
      return `<option value="${escapeHtml(b.broker_id)}" ${b.broker_id === curId ? "selected" : ""}>[${b.row_index}] ${icon} ${escapeHtml(b.broker_name)} (${b.evidence_count} ev)</option>`;
    })
    .join("");
}

function renderQueueList() {
  const q = ($("queueSearch").value || "").trim().toLowerCase();
  const filt = $("queueFilter").value;
  const filtered = brokersList.filter((b) => {
    if (filt === "html_failed") {
      if (!b.has_html_failure) return false;
    } else if (filt === "manual_saved") {
      if (!b.manually_saved) return false;
    } else if (filt === "llm_analyzed") {
      if (b.llm_status !== "analyzed") return false;
    } else if (filt === "llm_not_analyzed") {
      if (b.llm_status !== "not_analyzed") return false;
    } else if (filt === "llm_failed") {
      if (b.llm_status !== "failed") return false;
    } else if (filt !== "all" && b.status !== filt) {
      return false;
    }
    if (!q) return true;
    return (
      b.broker_name.toLowerCase().includes(q) ||
      (b.dba || "").toLowerCase().includes(q) ||
      String(b.broker_id).includes(q)
    );
  });

  $("queueList").innerHTML = filtered
    .map((b) => {
      const active = currentBroker && currentBroker.broker_id === b.broker_id ? "active" : "";
      const tags = [];
      if (b.has_html_failure) tags.push(`<span class="pill pill-amber">⚠Manual ${b.unresolved_failure_count}</span>`);
      if (b.manually_saved) tags.push(`<span class="pill pill-blue">✋Saved ${b.manual_saved_count}</span>`);
      if (b.llm_status === "analyzed") tags.push(`<span class="pill pill-green">🤖LLM</span>`);
      else if (b.llm_status === "failed") tags.push(`<span class="pill pill-red">❌LLM</span>`);
      return `
        <div class="queue-item ${active}" data-id="${escapeHtml(b.broker_id)}">
          <div style="min-width:0;flex:1;">
            <div class="queue-item-name">#${b.broker_id} ${escapeHtml(b.broker_name)}</div>
            <div class="queue-item-sub">Ev:${b.evidence_count} · Cov:${b.coverage_status} · ${tags.join(" ") || "Pending"}</div>
          </div>
          <span class="status-badge status-${escapeHtml(b.status)}">${escapeHtml(b.status)}</span>
        </div>`;
    })
    .join("");

  $("queueList").querySelectorAll(".queue-item").forEach((el) => {
    el.addEventListener("click", () => {
      loadBroker(el.dataset.id);
      $("queueDrawer").classList.add("hidden");
    });
  });
}

async function loadBroker(brokerId) {
  try {
    currentBroker = await apiFetch(`/api/brokers/${encodeURIComponent(brokerId)}`);
    await setSavedBrokerId(brokerId);
    renderBroker();
    renderBrokerSelect();
    renderQueueList();
  } catch (err) {
    showToast(`Failed to load broker: ${err.message}`);
  }
}

function renderBroker() {
  if (!currentBroker) return;
  const b = currentBroker;

  $("brokerName").textContent = `#${b.broker_id} ${b.broker_name}`;
  $("brokerMeta").textContent = [
    b.dba ? `DBA: ${b.dba}` : null,
    b.updated_at_utc ? `Updated: ${b.updated_at_utc}` : "Not yet audited",
  ]
    .filter(Boolean)
    .join(" · ");

  const st = b.status || "pending";
  $("brokerStatusBadge").textContent = st;
  $("brokerStatusBadge").className = `status-badge status-${st}`;
  $("brokerStatusSelect").value = st;
  $("brokerNotes").value = b.notes || "";

  const flags = (b.cppa_self_disclosed && b.cppa_self_disclosed.flags) || {};
  const regs = (b.cppa_self_disclosed && b.cppa_self_disclosed.regulations) || {};
  const badges = [];
  const llm = b.llm_extraction || {};
  const llmSt = llm.status || (llm.completed ? "analyzed" : "not_analyzed");
  if (llmSt === "analyzed") {
    badges.push(`<span class="pill pill-green" title="${escapeHtml(llm.provider || "")}:${escapeHtml(llm.model || "")}">🤖 LLM Analyzed</span>`);
  } else if (llmSt === "failed") {
    badges.push(`<span class="pill pill-red" title="${escapeHtml(llm.error || "")}">❌ LLM Failed</span>`);
  } else {
    badges.push(`<span class="pill pill-muted">⏳ Not Analyzed</span>`);
  }
  const manualSavedCnt = (b.evidence_files || []).filter((e) =>
    ["chrome_extension_singlefile", "chrome_extension_pdf", "manual_save"].includes(e.capture_method)
  ).length;
  if (manualSavedCnt > 0) badges.push(`<span class="pill pill-blue">✋ Manual Saved ${manualSavedCnt}</span>`);
  if ((b.manual_needed || []).length > 0) badges.push(`<span class="pill pill-amber">⚠ Manual Needed ${b.manual_needed.length}</span>`);
  for (const [k, v] of Object.entries(flags)) {
    if (String(v).toLowerCase() === "yes") {
      badges.push(`<span class="pill pill-purple">${escapeHtml(k)}</span>`);
    }
  }
  for (const law of Object.keys(regs)) {
    badges.push(`<span class="pill pill-blue">${escapeHtml(law)}</span>`);
  }
  $("cppaBadges").innerHTML = badges.join("");

  const ctxParts = [];
  if (b.additional_context) ctxParts.push(`[Comments]\n${b.additional_context}`);
  for (const [law, info] of Object.entries(regs)) {
    ctxParts.push(`[${law}] PI: ${info.personal_info_types || "-"} | Products: ${info.products_services || "-"} | %: ${info.percentage || "-"}`);
  }
  if (ctxParts.length) {
    $("contextDetails").classList.remove("hidden");
    $("contextBody").textContent = ctxParts.join("\n\n");
  } else {
    $("contextDetails").classList.add("hidden");
  }

  $("cntEvidence").textContent = (b.evidence_files || []).length;
  $("cntCoverage").textContent = ((b.coverage && b.coverage.claims) || []).length;
  const brokCnt = ((b.data_types && b.data_types.brokered && b.data_types.brokered.ccpa_categories) || []).length;
  const visCnt = ((b.data_types && b.data_types.website_visitor && b.data_types.website_visitor.ccpa_categories) || []).length;
  $("cntDataTypes").textContent = brokCnt;
  $("cntScopeBrokered").textContent = brokCnt;
  $("cntScopeVisitor").textContent = visCnt;
  $("cntExternal").textContent = (b.external_sources || []).length;

  renderCaptureTab();
  renderCoverageTab();
  renderDataTypesTab();
  renderExternalTab();
}

function renderCaptureTab() {
  const b = currentBroker;
  const manuals = b.manual_needed || [];
  if (manuals.length) {
    $("manualAlertBox").classList.remove("hidden");
    $("manualList").innerHTML = manuals
      .map(
        (m, idx) => `
      <div class="seed-row" style="background:#fff;">
        <div style="min-width:0;flex:1;">
          <a href="${escapeHtml(m.url)}" target="_blank" class="seed-link">${escapeHtml(m.url)}</a>
          <div class="ev-meta">Reason: <strong>${escapeHtml(m.reason)}</strong> (${escapeHtml(m.subdir || m.role)})</div>
        </div>
        <button class="btn btn-xs btn-secondary btn-open-one" data-url="${escapeHtml(m.url)}">Open</button>
        <button class="btn btn-xs btn-ghost btn-dismiss-manual" data-idx="${idx}" title="Dismiss alert">×</button>
      </div>`
      )
      .join("");
    $("manualList").querySelectorAll(".btn-open-one").forEach((btn) =>
      btn.addEventListener("click", () => chrome.runtime.sendMessage({ type: "OPEN_URLS", urls: [btn.dataset.url], activateFirst: true }))
    );
    $("manualList").querySelectorAll(".btn-dismiss-manual").forEach((btn) =>
      btn.addEventListener("click", () => {
        b.manual_needed.splice(Number(btn.dataset.idx), 1);
        renderCaptureTab();
        saveCurrentBroker("Dismissed manual queue item");
      })
    );
  } else {
    $("manualAlertBox").classList.add("hidden");
  }

  const seeds = b.seed_urls || [];
  const archivedSet = new Set();
  for (const ev of b.evidence_files || []) {
    if (ev.source_url) archivedSet.add(ev.source_url.replace(/\/+$/, "").toLowerCase());
    if (ev.final_url) archivedSet.add(ev.final_url.replace(/\/+$/, "").toLowerCase());
  }
  const failedSet = new Set((b.manual_needed || []).map((m) => (m.url || "").replace(/\/+$/, "").toLowerCase()));
  $("seedUrlList").innerHTML = seeds.length
    ? seeds
        .map((s) => {
          const norm = (s.url || "").replace(/\/+$/, "").toLowerCase();
          const stPill = archivedSet.has(norm)
            ? `<span class="pill pill-green" title="Frozen and archived">✓</span>`
            : failedSet.has(norm)
            ? `<span class="pill pill-amber" title="Needs manual capture">⚠</span>`
            : `<span class="pill pill-muted" title="Not visited">○</span>`;
          return `
      <div class="seed-row">
        ${stPill}
        <span class="pill ${s.source === "privacy_rights" ? "pill-green" : s.source === "comments" ? "pill-amber" : "pill-blue"}">${escapeHtml(s.source)}${s.is_pdf ? " PDF" : ""}</span>
        <a href="${escapeHtml(s.url)}" target="_blank" class="seed-link" title="${escapeHtml(s.url)}">${escapeHtml(s.url)}</a>
        <button class="btn btn-xs btn-secondary btn-open-seed" data-url="${escapeHtml(s.url)}">Open</button>
      </div>`;
        })
        .join("")
    : `<div class="ev-meta">No seed URLs</div>`;
  $("seedUrlList").querySelectorAll(".btn-open-seed").forEach((btn) =>
    btn.addEventListener("click", () => chrome.runtime.sendMessage({ type: "OPEN_URLS", urls: [btn.dataset.url], activateFirst: true }))
  );

  $("btnOpenManifest").href = `${API_BASE}/evidence/${encodeURIComponent(b.slug)}/manifest.json`;

  const evs = b.evidence_files || [];
  $("evidenceList").innerHTML = evs.length
    ? evs
        .map((ev) => {
          const previewUrl = buildEvidenceUrl(b.slug, ev.rel_path, ev.file_name);
          const kb = Math.max(1, Math.round((ev.size_bytes || 0) / 1024));
          return `
        <div class="ev-row">
          <div class="ev-head">
            <div>
              ${trackBadgeHtml(ev.track, ev.role)}
              <strong>${escapeHtml(ev.file_name)}</strong>
              <span class="ev-meta">(${kb} KB · ${escapeHtml((ev.format || "html").toUpperCase())})</span>
            </div>
            <div class="btn-group">
              <a class="btn btn-xs btn-secondary" href="${escapeHtml(previewUrl)}" target="_blank">View</a>
              <button class="btn btn-xs btn-danger btn-del-ev" data-file="${escapeHtml(ev.rel_path || ev.file_name)}">Del</button>
            </div>
          </div>
          <div class="ev-meta">${escapeHtml(ev.title || ev.final_url || ev.source_url)}</div>
          <div class="ev-meta">UTC: ${escapeHtml(ev.captured_at_utc)} · SHA256: <code>${escapeHtml((ev.sha256 || "").slice(0, 12))}…</code> · ${escapeHtml(ev.capture_method)}</div>
        </div>`;
        })
        .join("")
    : `<div class="ev-meta">No archived evidence files yet.</div>`;

  $("evidenceList").querySelectorAll(".btn-del-ev").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!confirm(`Delete evidence file ${btn.dataset.file}?`)) return;
      try {
        const res = await apiFetch(
          `/api/brokers/${encodeURIComponent(b.broker_id)}/evidence/${encodeURIComponent(btn.dataset.file)}`,
          { method: "DELETE" }
        );
        currentBroker = res.broker;
        renderBroker();
        showToast("Evidence file deleted");
      } catch (err) {
        showToast(`Delete failed: ${err.message}`);
      }
    });
  });
}

function renderCoverageTab() {
  const cov = currentBroker.coverage || { status: "unknown", summary: "", claims: [] };
  $("coverageStatus").value = cov.status || "unknown";
  $("coverageSummary").value = cov.summary || "";

  const claims = cov.claims || [];
  $("claimsList").innerHTML = claims.length
    ? claims
        .map(
          (c, i) => `
      <div class="claim-item" data-idx="${i}">
        <div class="grid-2">
          <input class="input c-value" value="${escapeHtml(c.value)}" placeholder="Value (e.g. 250 million)" />
          <input class="input c-unit" value="${escapeHtml(c.unit)}" placeholder="Unit (e.g. US consumers)" />
        </div>
        <div class="grid-2">
          <input class="input c-geo" value="${escapeHtml(c.geography)}" placeholder="Geography (US / Global)" />
          <input class="input c-type" value="${escapeHtml(c.metric_type)}" placeholder="Metric type" />
        </div>
        <textarea class="textarea c-quote" rows="2" placeholder="Verbatim quote">${escapeHtml(c.verbatim_quote)}</textarea>
        <div class="ev-head" style="margin-top:4px;">
          <div>${formatSourceBadgeHtml(currentBroker.slug, c)}</div>
          <button class="btn btn-xs btn-danger btn-del-claim" data-idx="${i}">Delete</button>
        </div>
      </div>`
        )
        .join("")
    : `<div class="ev-meta">No coverage claims yet.</div>`;

  $("claimsList").querySelectorAll(".claim-item").forEach((box) => {
    const idx = Number(box.dataset.idx);
    box.querySelector(".c-value").addEventListener("input", (e) => (cov.claims[idx].value = e.target.value));
    box.querySelector(".c-unit").addEventListener("input", (e) => (cov.claims[idx].unit = e.target.value));
    box.querySelector(".c-geo").addEventListener("input", (e) => (cov.claims[idx].geography = e.target.value));
    box.querySelector(".c-type").addEventListener("input", (e) => (cov.claims[idx].metric_type = e.target.value));
    box.querySelector(".c-quote").addEventListener("input", (e) => (cov.claims[idx].verbatim_quote = e.target.value));
    box.querySelector(".btn-del-claim").addEventListener("click", () => {
      cov.claims.splice(idx, 1);
      renderBroker();
    });
  });
}

function renderDataTypesTab() {
  const dt = currentBroker.data_types || {
    brokered: { ccpa_categories: [], granular_types: [], quotes: [] },
    website_visitor: { ccpa_categories: [], granular_types: [], quotes: [] },
  };
  const bucket = dt[currentDtScope] || { ccpa_categories: [], granular_types: [], quotes: [] };

  $("scopeBrokered").classList.toggle("active", currentDtScope === "brokered");
  $("scopeVisitor").classList.toggle("active", currentDtScope === "website_visitor");

  const checkedSet = new Set(bucket.ccpa_categories || []);
  const evMap = bucket.evidence_map || {};
  $("ccpaChecklist").innerHTML = (taxonomy.ccpa_categories || [])
    .map((cat) => {
      const checked = checkedSet.has(cat.code);
      const refs = evMap[cat.code] || [];
      const refHtml = refs.length ? `<div style="margin-top:2px;">${formatSourceBadgeHtml(currentBroker.slug, refs[0])}</div>` : "";
      return `
      <label class="ccpa-opt ${checked ? "checked" : ""}" title="${escapeHtml(cat.examples)}">
        <input type="checkbox" class="ccpa-cb" value="${escapeHtml(cat.code)}" ${checked ? "checked" : ""} />
        <div style="min-width:0;flex:1;">
          <div><strong>${escapeHtml(cat.label)}</strong></div>
          <div class="ccpa-sub">${escapeHtml(cat.short || "")}</div>
          ${refHtml}
        </div>
      </label>`;
    })
    .join("");

  $("ccpaChecklist").querySelectorAll(".ccpa-cb").forEach((cb) => {
    cb.addEventListener("change", () => {
      const set = new Set(bucket.ccpa_categories || []);
      if (cb.checked) set.add(cb.value);
      else set.delete(cb.value);
      bucket.ccpa_categories = Array.from(set).sort();
      renderBroker();
    });
  });

  const grans = bucket.granular_types || [];
  $("granularChips").innerHTML = grans.length
    ? grans
        .map((g) => {
          const refs = evMap[g] || [];
          const ref = refs[0];
          const tip = ref
            ? `${String(ref.evidence_file || "").split("/").pop()} [${ref.section_id || ""}] — "${(ref.verbatim_quote || "").slice(0, 120)}"`
            : "Manual / no source ref";
          const jump = ref ? buildSourceJumpUrl(currentBroker.slug, ref) : "";
          const labelHtml = jump
            ? `<a href="${escapeHtml(jump)}" target="_blank" style="color:inherit;text-decoration:none;" title="${escapeHtml(tip)}">${escapeHtml(g)} ↗</a>`
            : `<span title="${escapeHtml(tip)}">${escapeHtml(g)}</span>`;
          return `<span class="chip">${labelHtml}<button class="btn-rm-gran" data-val="${escapeHtml(g)}">×</button></span>`;
        })
        .join("")
    : `<div class="ev-meta">No granular fields</div>`;
  $("granularChips").querySelectorAll(".btn-rm-gran").forEach((btn) => {
    btn.addEventListener("click", () => {
      bucket.granular_types = bucket.granular_types.filter((x) => x !== btn.dataset.val);
      renderDataTypesTab();
    });
  });

  const quotes = bucket.quotes || [];
  $("dtQuotesList").innerHTML = quotes.length
    ? quotes
        .map(
          (q, i) => `
      <div class="quote-item">
        <div style="font-size:11.5px;line-height:1.35;">“${escapeHtml(q.quote)}”</div>
        <div class="ev-head" style="margin-top:4px;">
          <div>${formatSourceBadgeHtml(currentBroker.slug, q)}</div>
          <button class="btn btn-xs btn-danger btn-del-q" data-idx="${i}">Del</button>
        </div>
      </div>`
        )
        .join("")
    : `<div class="ev-meta">No verbatim quotes</div>`;
  $("dtQuotesList").querySelectorAll(".btn-del-q").forEach((btn) => {
    btn.addEventListener("click", () => {
      bucket.quotes.splice(Number(btn.dataset.idx), 1);
      renderDataTypesTab();
    });
  });
}

function renderExternalTab() {
  const b = currentBroker;
  const links = b.external_search_links || [];
  $("externalSearchBtns").innerHTML = links
    .map(
      (l) => `<button class="btn btn-xs btn-secondary btn-ext-search" data-url="${escapeHtml(l.url)}" title="${escapeHtml(l.label)}">🔎 ${escapeHtml(l.label.split("(")[0].trim())}</button>`
    )
    .join("");
  $("externalSearchBtns").querySelectorAll(".btn-ext-search").forEach((btn) => {
    btn.addEventListener("click", () => {
      chrome.runtime.sendMessage({ type: "OPEN_URLS", urls: [btn.dataset.url], activateFirst: true });
    });
  });

  const exts = b.external_sources || [];
  $("externalList").innerHTML = exts.length
    ? exts
        .map(
          (x, i) => `
      <div class="ext-item" data-idx="${i}">
        <div class="ev-head">
          <span class="pill pill-purple">${escapeHtml(x.source_type)}</span>
          <span class="pill ${x.archive_status === "url_quote_only" || x.archive_status === "archived" ? "pill-green" : "pill-amber"}">${escapeHtml(x.archive_status || "url_quote_only")}</span>
          <button class="btn btn-xs btn-danger btn-del-ext" data-idx="${i}">Del</button>
        </div>
        <div style="font-weight:600;margin:4px 0 2px;">${escapeHtml(x.title || x.url)}</div>
        <a href="${escapeHtml(x.url)}" target="_blank" class="seed-link" style="display:block;margin-bottom:5px;">${escapeHtml(x.url)}</a>
        <textarea class="textarea ext-quote" rows="2" style="margin-bottom:4px;" placeholder="Exact quote...">${escapeHtml(x.exact_quote || (Array.isArray(x.exact_quotes) ? x.exact_quotes.join("\n") : ""))}</textarea>
        <input class="input ext-cov" style="width:100%;margin-bottom:4px;" value="${escapeHtml(x.findings_coverage || "")}" placeholder="Coverage findings summary..." />
        <input class="input ext-dt" style="width:100%;" value="${escapeHtml(x.findings_data_types || "")}" placeholder="Data types findings summary..." />
      </div>`
        )
        .join("")
    : `<div class="ev-meta">No external sources recorded yet.</div>`;

  $("externalList").querySelectorAll(".ext-item").forEach((box) => {
    const idx = Number(box.dataset.idx);
    box.querySelector(".ext-quote").addEventListener("input", (e) => (exts[idx].exact_quote = e.target.value));
    box.querySelector(".ext-cov").addEventListener("input", (e) => (exts[idx].findings_coverage = e.target.value));
    box.querySelector(".ext-dt").addEventListener("input", (e) => (exts[idx].findings_data_types = e.target.value));
    box.querySelector(".btn-del-ext").addEventListener("click", () => {
      exts.splice(idx, 1);
      renderBroker();
    });
  });
}

async function syncActiveTab(autoMatch = false) {
  try {
    const res = await chrome.runtime.sendMessage({ type: "GET_ACTIVE_TAB" });
    if (res && res.ok && res.tab) {
      activeTab = res.tab;
      const html = `<strong>${escapeHtml(activeTab.title || "(No title)")}</strong><br/><span style="color:#64748b">${escapeHtml(activeTab.url || "")}</span>`;
      if ($("activeTabInfo")) $("activeTabInfo").innerHTML = html;
      if ($("manualActiveTabInfo")) $("manualActiveTabInfo").innerHTML = `Active tab: ${html}`;

      if (appMode === "inspect" && autoMatch && $("chkAutoMatchTab") && $("chkAutoMatchTab").checked && activeTab.url && activeTab.url.startsWith("http")) {
        await maybeAutoMatchTabToBroker(activeTab.url);
      }
    }
  } catch (_) {}
}

async function maybeAutoMatchTabToBroker(tabUrl) {
  if (!brokersList.length) return;
  let host = "";
  try {
    host = new URL(tabUrl).hostname.toLowerCase().replace(/^www\./, "");
  } catch (_) {
    return;
  }
  const normTab = tabUrl.replace(/\/+$/, "").toLowerCase();

  let match = brokersList.find((b) =>
    (b.manual_needed_urls || []).some((u) => u.replace(/\/+$/, "").toLowerCase() === normTab)
  );
  if (!match && host) {
    match = brokersList.find((b) =>
      (b.seed_hosts || []).some((h) => host === h || host.endsWith("." + h) || h.endsWith("." + host))
    );
  }
  if (match && (!currentBroker || currentBroker.broker_id !== match.broker_id)) {
    await loadBroker(match.broker_id);
    showToast(`Auto-matched active tab → #${match.broker_id} ${match.broker_name}`, 2000);
  }
}

async function freezeCurrentTab(role, subdir = "", notes = "") {
  if (!currentBroker) return;
  const btn = $("btnFreeze");
  btn.disabled = true;
  btn.textContent = "⏳ Freezing page with SingleFile engine...";
  try {
    const autoMerge = $("chkAutoMerge").checked;
    const cap = await Promise.race([
      chrome.runtime.sendMessage({
        type: "CAPTURE_TAB_SINGLEFILE",
        brokerId: currentBroker.broker_id,
        role,
        subdir,
        notes,
        autoMerge,
      }),
      new Promise((_, reject) => setTimeout(() => reject(new Error("Freeze timed out (40s)")), 40000)),
    ]);
    if (!cap || !cap.ok) throw new Error((cap && cap.error) || "Unable to capture active tab");

    let res;
    if (cap.uploaded) {
      res = cap;
    } else if (cap.isPdf) {
      res = await apiFetch(`/api/brokers/${encodeURIComponent(currentBroker.broker_id)}/evidence/url`, {
        method: "POST",
        body: JSON.stringify({ url: cap.url, role, subdir, notes, auto_merge: autoMerge, from_extension: true }),
      });
    } else {
      res = await apiFetch(`/api/brokers/${encodeURIComponent(currentBroker.broker_id)}/evidence/html`, {
        method: "POST",
        body: JSON.stringify({
          html: cap.html,
          source_url: cap.url,
          final_url: cap.url,
          title: cap.title,
          role,
          subdir,
          notes,
          auto_merge: autoMerge,
        }),
      });
    }

    currentBroker = res.broker;
    renderBroker();
    const kb = Math.round((res.evidence.size_bytes || 0) / 1024);
    showToast(`✓ Saved ${res.evidence.file_name} (${kb} KB)`, 3400);
    await refreshManualQueue();
  } catch (err) {
    showToast(`Freeze failed: ${err.message}`, 4500);
  } finally {
    btn.disabled = false;
    btn.textContent = "❄ Freeze & Save Active Tab (SingleFile HTML / Raw PDF)";
  }
}

async function saveCurrentBroker(toastMsg = "✓ Saved to local store") {
  if (!currentBroker) return;
  currentBroker.status = $("brokerStatusSelect").value;
  currentBroker.notes = $("brokerNotes").value;
  currentBroker.coverage.status = $("coverageStatus").value;
  currentBroker.coverage.summary = $("coverageSummary").value;
  try {
    currentBroker = await apiFetch(`/api/brokers/${encodeURIComponent(currentBroker.broker_id)}`, {
      method: "PUT",
      body: JSON.stringify({
        status: currentBroker.status,
        coverage: currentBroker.coverage,
        data_types: currentBroker.data_types,
        external_sources: currentBroker.external_sources,
        manual_needed: currentBroker.manual_needed,
        notes: currentBroker.notes,
      }),
    });
    await refreshAll(currentBroker.broker_id);
    showToast(toastMsg);
  } catch (err) {
    showToast(`Save failed: ${err.message}`, 4000);
  }
}

/* ---------- Event Binding ---------- */

function bindStaticEvents() {
  // Topbar Mode Toggle & Refresh
  $("btnModeWizard").addEventListener("click", () => setMode("wizard"));
  $("btnModeInspect").addEventListener("click", () => setMode("inspect"));
  $("btnRefresh").addEventListener("click", () => refreshAll());

  // Wizard Stepper
  document.querySelectorAll("#wizardStepper .step-pill").forEach((pill) => {
    pill.addEventListener("click", () => setStep(Number(pill.dataset.step)));
  });

  // Step 1: Gemini Key
  $("geminiKeyInput").addEventListener("input", () => {
    saveGeminiSettings();
    $("keyStatusBadge").textContent = "Not tested";
    $("keyStatusBadge").className = "pill pill-muted";
  });
  $("geminiModelSelect").addEventListener("change", saveGeminiSettings);
  $("btnToggleKeyVis").addEventListener("click", () => {
    const inp = $("geminiKeyInput");
    const isPwd = inp.type === "password";
    inp.type = isPwd ? "text" : "password";
    $("btnToggleKeyVis").textContent = isPwd ? "Hide" : "Show";
  });
  $("btnTestKey").addEventListener("click", async () => {
    const key = ($("geminiKeyInput").value || "").trim();
    const model = $("geminiModelSelect").value || "gemini-2.5-flash";
    if (!key) return showToast("Please enter a Gemini API key first");
    $("btnTestKey").disabled = true;
    $("keyStatusBadge").textContent = "Testing...";
    $("keyStatusBadge").className = "pill pill-blue";
    try {
      const res = await apiFetch("/api/gemini/test", {
        method: "POST",
        body: JSON.stringify({ api_key: key, model }),
      });
      $("keyStatusBadge").textContent = "✓ Valid";
      $("keyStatusBadge").className = "pill pill-green";
      $("keyTestMsg").textContent = res.message || `Connected to ${model}`;
      saveGeminiSettings();
    } catch (err) {
      $("keyStatusBadge").textContent = "Invalid";
      $("keyStatusBadge").className = "pill pill-red";
      $("keyTestMsg").textContent = err.message;
    } finally {
      $("btnTestKey").disabled = false;
    }
  });

  // Step 1: Dataset source toggle + CSV upload
  document.querySelectorAll('input[name="datasetSource"]').forEach((radio) => {
    radio.addEventListener("change", () => {
      const isCustom = getSelectedDatasetSource() === "custom";
      $("cardDatasetBundled").classList.toggle("active", !isCustom);
      $("cardDatasetCustom").classList.toggle("active", isCustom);
      $("customCsvUploadBox").classList.toggle("hidden", !isCustom);
      refreshDatasetPreview();
    });
  });

  $("csvFileInput").addEventListener("change", async (e) => {
    const file = e.target.files && e.target.files[0];
    if (!file) return;
    customCsvName = file.name;
    customCsvText = await file.text();
    $("customCsvFileInfo").textContent = `Loaded: ${file.name} (${Math.max(1, Math.round(file.size / 1024))} KB)`;
    await refreshDatasetPreview();
  });

  // Step 1: Filters
  $("chkPreciseGeo").addEventListener("change", refreshDatasetPreview);
  $("filterMatchMode").addEventListener("change", refreshDatasetPreview);
  $("filterSearchInput").addEventListener("input", scheduleDatasetPreview);
  $("filterLimitInput").addEventListener("input", scheduleDatasetPreview);
  $("btnStep1Next").addEventListener("click", () => {
    if (!datasetPreview || !datasetPreview.matched_count) {
      return showToast("Select at least 1 matching broker first");
    }
    setStep(2);
  });

  // Step 2: Function Cards & Start Batch
  const syncFnCards = () => {
    $("fnCardCoverage").classList.toggle("checked", $("chkFnCoverage").checked);
    $("fnCardDataTypes").classList.toggle("checked", $("chkFnDataTypes").checked);
    $("fnCardExternal").classList.toggle("checked", $("chkFnExternal").checked);
    renderStep2Summary();
  };
  $("chkFnCoverage").addEventListener("change", syncFnCards);
  $("chkFnDataTypes").addEventListener("change", syncFnCards);
  $("chkFnExternal").addEventListener("change", syncFnCards);
  $("chkSkipCompleted").addEventListener("change", renderStep2Summary);
  $("workersSelect").addEventListener("change", renderStep2Summary);

  $("btnStep2Back").addEventListener("click", () => setStep(1));
  $("btnStartBatch").addEventListener("click", async () => {
    const apiKey = ($("geminiKeyInput").value || "").trim();
    const model = $("geminiModelSelect").value || "gemini-2.5-flash";
    if (!apiKey) {
      showToast("Please enter your Gemini API key in Step 1");
      return setStep(1);
    }
    saveGeminiSettings();
    $("btnStartBatch").disabled = true;
    try {
      const res = await apiFetch("/api/batch/start", {
        method: "POST",
        body: JSON.stringify({
          api_key: apiKey,
          model,
          dataset: buildDatasetPayload(),
          functions: getSelectedFunctions(),
          skip_completed: $("chkSkipCompleted").checked,
          workers: Number($("workersSelect").value || 3),
        }),
      });
      batchStatus = res.status;
      renderBatchDashboard(batchStatus);
      setStep(3);
      startBatchPolling();
      showToast("Batch process started!");
    } catch (err) {
      showToast(`Failed to start batch: ${err.message}`, 4500);
    } finally {
      $("btnStartBatch").disabled = false;
    }
  });

  // Step 3: Batch Controls & Result Filter
  $("btnBatchPauseResume").addEventListener("click", async () => {
    try {
      const isPaused = batchStatus && batchStatus.state === "paused";
      const res = await apiFetch(isPaused ? "/api/batch/resume" : "/api/batch/pause", { method: "POST" });
      batchStatus = res.status;
      renderBatchDashboard(batchStatus);
    } catch (err) {
      showToast(err.message);
    }
  });
  $("btnBatchStop").addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/batch/stop", { method: "POST" });
      batchStatus = res.status;
      renderBatchDashboard(batchStatus);
      showToast("Stopping batch...");
    } catch (err) {
      showToast(err.message);
    }
  });
  $("btnBatchExport").addEventListener("click", () => triggerExport($("btnBatchExport")));
  $("btnGoToManual").addEventListener("click", () => setStep(4));

  document.querySelectorAll("#resultFilterBar .mini-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      resultFilter = chip.dataset.rfilt;
      document.querySelectorAll("#resultFilterBar .mini-chip").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      renderBatchDashboard(batchStatus);
    });
  });

  // Step 4: Manual Review Actions
  $("btnManualRefresh").addEventListener("click", () => refreshManualQueue());
  $("btnManualOpen5").addEventListener("click", () => {
    const urls = manualQueueItems.slice(0, 5).map((m) => m.url).filter(Boolean);
    if (!urls.length) return showToast("No pending manual URLs!");
    chrome.runtime.sendMessage({ type: "OPEN_URLS", urls, activateFirst: true });
    showToast(`Opened ${urls.length} manual review tab(s)`);
  });
  $("btnManualExportOnly").addEventListener("click", () => triggerExport($("btnManualExportOnly")));
  $("btnReanalyzeManual").addEventListener("click", async () => {
    const apiKey = ($("geminiKeyInput").value || "").trim();
    const model = $("geminiModelSelect").value || "gemini-2.5-flash";
    if (!apiKey) {
      showToast("Please enter your Gemini API key in Step 1 first");
      return setStep(1);
    }
    try {
      const brokerIds = sessionManualFrozenBrokers.size > 0 ? Array.from(sessionManualFrozenBrokers) : null;
      const res = await apiFetch("/api/batch/reanalyze-manual", {
        method: "POST",
        body: JSON.stringify({ api_key: apiKey, model, broker_ids: brokerIds }),
      });
      batchStatus = res.status;
      sessionManualFrozenBrokers.clear();
      renderBatchDashboard(batchStatus);
      setStep(3);
      startBatchPolling();
      showToast("Started Gemini Stage 2 re-analysis & Excel export!");
    } catch (err) {
      showToast(`Re-analyze error: ${err.message}`, 4200);
    }
  });

  // Inspector Events
  $("btnToggleQueue").addEventListener("click", () => $("queueDrawer").classList.toggle("hidden"));
  $("queueSearch").addEventListener("input", renderQueueList);
  $("queueFilter").addEventListener("change", renderQueueList);

  document.querySelectorAll("#statsStrip .stat-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      $("queueFilter").value = chip.dataset.qfilter;
      $("queueDrawer").classList.remove("hidden");
      renderQueueList();
    });
  });

  $("btnOpenNextManual5").addEventListener("click", async () => {
    try {
      const res = await apiFetch("/api/manual-batch");
      const items = (res.items || []).slice(0, 5);
      if (!items.length) return showToast("No pending manual URLs!");
      chrome.runtime.sendMessage({ type: "OPEN_URLS", urls: items.map((x) => x.url).filter(Boolean), activateFirst: true });
      $("queueDrawer").classList.add("hidden");
    } catch (err) {
      showToast(err.message);
    }
  });

  $("brokerSelect").addEventListener("change", (e) => loadBroker(e.target.value));
  $("btnPrev").addEventListener("click", () => {
    const idx = brokersList.findIndex((b) => currentBroker && b.broker_id === currentBroker.broker_id);
    if (idx > 0) loadBroker(brokersList[idx - 1].broker_id);
  });
  $("btnNext").addEventListener("click", () => {
    const idx = brokersList.findIndex((b) => currentBroker && b.broker_id === currentBroker.broker_id);
    if (idx >= 0 && idx < brokersList.length - 1) loadBroker(brokersList[idx + 1].broker_id);
  });

  document.querySelectorAll(".tab").forEach((t) => {
    t.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((x) => x.classList.remove("active"));
      t.classList.add("active");
      $(`tab-${t.dataset.tab}`).classList.add("active");
    });
  });

  $("scopeBrokered").addEventListener("click", () => {
    currentDtScope = "brokered";
    renderDataTypesTab();
  });
  $("scopeVisitor").addEventListener("click", () => {
    currentDtScope = "website_visitor";
    renderDataTypesTab();
  });

  $("btnOpenSeeds").addEventListener("click", () => {
    if (!currentBroker) return;
    const urls = (currentBroker.seed_urls || []).map((s) => s.url).filter(Boolean);
    if (!urls.length) return showToast("No seed URLs");
    chrome.runtime.sendMessage({ type: "OPEN_URLS", urls, activateFirst: true });
  });

  $("btnRunPrecollect").addEventListener("click", async () => {
    if (!currentBroker) return;
    const btn = $("btnRunPrecollect");
    btn.disabled = true;
    btn.textContent = "Collecting...";
    try {
      const res = await apiFetch(`/api/brokers/${encodeURIComponent(currentBroker.broker_id)}/precollect`, {
        method: "POST",
        body: JSON.stringify({ force: true }),
      });
      currentBroker = res.broker;
      await refreshAll(currentBroker.broker_id);
      showToast(`✓ Pre-collection done (${currentBroker.evidence_files.length} files)`);
    } catch (err) {
      showToast(`Pre-collection failed: ${err.message}`, 4000);
    } finally {
      btn.disabled = false;
      btn.textContent = "Auto Pre-Collect";
    }
  });

  $("btnSyncTab").addEventListener("click", () => syncActiveTab(false));
  $("btnExpand").addEventListener("click", async () => {
    const res = await chrome.runtime.sendMessage({ type: "EXPAND_ACCORDIONS" });
    if (res && res.ok) showToast(`Expanded ${res.opened} accordions`);
  });
  $("btnHighlight").addEventListener("click", async () => {
    const res = await chrome.runtime.sendMessage({ type: "HIGHLIGHT_PAGE" });
    if (res && res.ok) showToast(res.toggledOff ? "Highlights cleared" : `Highlighted ${res.count} keywords`);
  });
  $("btnScanTab").addEventListener("click", async () => {
    const box = $("scanPreview");
    box.classList.remove("hidden");
    box.textContent = "Scanning active tab...";
    try {
      const page = await chrome.runtime.sendMessage({ type: "GET_PAGE_HTML_FOR_SCAN" });
      if (!page || !page.ok) throw new Error((page && page.error) || "Unable to read tab");
      const res = await apiFetch("/api/analyze-text", {
        method: "POST",
        body: JSON.stringify({ html: page.html, role: $("captureRole").value, source_url: page.url }),
      });
      const a = res.analysis;
      box.innerHTML = `
        <div><strong>Coverage (${a.coverage_claims.length}):</strong> ${a.coverage_claims.slice(0, 4).map((c) => `${escapeHtml(c.value)} ${escapeHtml(c.unit)}`).join("; ") || "None"}</div>
        <div style="margin-top:4px;"><strong>Brokered CCPA (${a.data_types.brokered.ccpa_categories.length}):</strong> ${escapeHtml(a.data_types.brokered.ccpa_categories.join(", ") || "None")}</div>
      `;
    } catch (err) {
      box.textContent = `Scan failed: ${err.message}`;
    }
  });

  $("btnFreeze").addEventListener("click", () => freezeCurrentTab($("captureRole").value, $("captureSubdir").value));

  $("btnAddClaim").addEventListener("click", () => {
    if (!currentBroker) return;
    currentBroker.coverage.claims.push({
      metric_type: "consumers_profiles",
      value: "",
      unit: "",
      geography: "US",
      entity_scope: "official_claim",
      verbatim_quote: "",
      evidence_file: "",
      source_url: activeTab ? activeTab.url : "",
    });
    if (currentBroker.coverage.status === "unknown") currentBroker.coverage.status = "disclosed";
    renderBroker();
  });

  $("btnGrabCoverageQuote").addEventListener("click", async () => {
    const res = await chrome.runtime.sendMessage({ type: "GET_PAGE_SELECTION" });
    if (!res || !res.ok || !res.selection) return showToast("Select text on the page first");
    currentBroker.coverage.claims.push({
      metric_type: "consumers_profiles",
      value: "",
      unit: "",
      geography: "US",
      entity_scope: "official_claim",
      verbatim_quote: res.selection,
      evidence_file: "",
      source_url: res.url,
    });
    if (currentBroker.coverage.status === "unknown") currentBroker.coverage.status = "disclosed";
    renderBroker();
  });

  const addGran = () => {
    const val = ($("newGranularInput").value || "").trim();
    if (!val || !currentBroker) return;
    const bucket = currentBroker.data_types[currentDtScope];
    for (const piece of val.split(/[,;]+/)) {
      const clean = piece.trim().toLowerCase().replace(/\s+/g, "_");
      if (clean && !bucket.granular_types.includes(clean)) bucket.granular_types.push(clean);
    }
    bucket.granular_types.sort();
    $("newGranularInput").value = "";
    renderDataTypesTab();
  };
  $("btnAddGranular").addEventListener("click", addGran);
  $("newGranularInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") addGran();
  });

  $("btnGrabDtQuote").addEventListener("click", async () => {
    const res = await chrome.runtime.sendMessage({ type: "GET_PAGE_SELECTION" });
    if (!res || !res.ok || !res.selection) return showToast("Select text on the page first");
    currentBroker.data_types[currentDtScope].quotes.push({
      section: "Manual Selection",
      quote: res.selection,
      ccpa_categories: [],
      granular_types: [],
      evidence_file: "",
      source_url: res.url,
    });
    renderDataTypesTab();
  });

  $("btnGrabExtQuote").addEventListener("click", async () => {
    const res = await chrome.runtime.sendMessage({ type: "GET_PAGE_SELECTION" });
    if (!res || !res.ok || !res.selection) return showToast("Select text on the external page first");
    const cur = ($("extQuoteInput").value || "").trim();
    $("extQuoteInput").value = cur ? `${cur}\n${res.selection}` : res.selection;
  });

  $("btnSaveExternalTab").addEventListener("click", async () => {
    if (!currentBroker) return;
    await syncActiveTab(false);
    if (!activeTab || !activeTab.url) return showToast("Unable to read active tab URL");
    let quoteText = ($("extQuoteInput").value || "").trim();
    if (!quoteText) {
      const sel = await chrome.runtime.sendMessage({ type: "GET_PAGE_SELECTION" }).catch(() => null);
      if (sel && sel.ok && sel.selection) quoteText = sel.selection;
    }
    currentBroker.external_sources.push({
      source_type: $("extSourceType").value,
      title: activeTab.title || activeTab.url,
      url: activeTab.url,
      publisher: new URL(activeTab.url).hostname,
      archive_status: $("extArchiveStatus").value,
      evidence_file: "",
      exact_quote: quoteText,
      findings_coverage: "",
      findings_data_types: "",
      notes: "",
    });
    $("extQuoteInput").value = "";
    renderBroker();
    await saveCurrentBroker("✓ Saved external source URL + Exact Quote");
  });

  $("btnSave").addEventListener("click", () => saveCurrentBroker());
  $("btnDoneNext").addEventListener("click", async () => {
    $("brokerStatusSelect").value = "done";
    await saveCurrentBroker("✓ Marked as Done");
    const idx = brokersList.findIndex((b) => currentBroker && b.broker_id === currentBroker.broker_id);
    if (idx >= 0 && idx < brokersList.length - 1) await loadBroker(brokersList[idx + 1].broker_id);
  });

  try {
    chrome.tabs.onActivated.addListener(() => syncActiveTab(true));
    chrome.tabs.onUpdated.addListener((_, info) => {
      if (info.status === "complete") syncActiveTab(true);
    });
  } catch (_) {}
}

document.addEventListener("DOMContentLoaded", init);
