/* Background service worker for Data Broker Audit Workbench */

chrome.runtime.onInstalled.addListener(() => {
  if (chrome.sidePanel && chrome.sidePanel.setPanelBehavior) {
    chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});
  }
});

// Helper: encode ArrayBuffer to base64 safely in chunks
function arrayBufferToBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  const chunkSize = 32768;
  let binary = "";
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunkSize));
  }
  return btoa(binary);
}

async function getActiveTab() {
  const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
  return tabs[0] || null;
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || !message.type) return false;

  // Cross-origin fetch proxy used by SingleFile core running inside the active tab
  if (message.type === "SINGLEFILE_PROXY_FETCH") {
    (async () => {
      try {
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 5000);
        const resp = await fetch(message.url, {
          method: "GET",
          credentials: "include",
          signal: controller.signal,
        });
        clearTimeout(timer);
        const clen = Number(resp.headers.get("content-length") || 0);
        if (clen > 4 * 1024 * 1024) {
          sendResponse({ ok: false, error: "Resource exceeds 4 MB cap" });
          return;
        }
        const buf = await resp.arrayBuffer();
        if (buf.byteLength > 4 * 1024 * 1024) {
          sendResponse({ ok: false, error: "Resource exceeds 4 MB cap" });
          return;
        }
        const headersObj = {};
        resp.headers.forEach((v, k) => {
          headersObj[k] = v;
        });
        sendResponse({
          ok: true,
          status: resp.status,
          url: resp.url,
          headers: headersObj,
          dataBase64: arrayBufferToBase64(buf),
        });
      } catch (err) {
        sendResponse({ ok: false, error: String(err) });
      }
    })();
    return true;
  }

  if (message.type === "GET_ACTIVE_TAB") {
    getActiveTab()
      .then((tab) => sendResponse({ ok: true, tab }))
      .catch((err) => sendResponse({ ok: false, error: String(err) }));
    return true;
  }

  if (message.type === "OPEN_URLS") {
    (async () => {
      try {
        const urls = message.urls || [];
        for (const u of urls) {
          await chrome.tabs.create({ url: u, active: Boolean(message.activateFirst && u === urls[0]) });
        }
        sendResponse({ ok: true });
      } catch (err) {
        sendResponse({ ok: false, error: String(err) });
      }
    })();
    return true;
  }

  if (message.type === "EXPAND_ACCORDIONS") {
    (async () => {
      try {
        const tab = await getActiveTab();
        if (!tab || !tab.id) throw new Error("No active tab");
        const [{ result }] = await chrome.scripting.executeScript({
          target: { tabId: tab.id },
          func: () => {
            let opened = 0;
            document.querySelectorAll("details").forEach((d) => {
              if (!d.hasAttribute("open")) {
                d.setAttribute("open", "true");
                opened++;
              }
            });
            const toggles = document.querySelectorAll('[aria-expanded="false"]');
            for (const el of toggles) {
              if (opened >= 50) break;
              const tag = el.tagName.toLowerCase();
              if (tag === "a" && el.getAttribute("href") && !el.getAttribute("href").startsWith("#")) continue;
              if (el.closest("header, nav, [role='navigation'], #onetrust-banner-sdk")) continue;
              const txt = (el.textContent || "").trim();
              if (!txt || txt.length > 220) continue;
              if (/(privacy|california|ccpa|cpra|category|collect|personal|data|information|sensitive|share|sell|disclos|coverage|faq|what|how|table|show more|read more|expand)/i.test(txt)) {
                try {
                  el.click();
                  opened++;
                } catch (_) {}
              }
            }
            return { opened };
          },
        });
        sendResponse({ ok: true, ...result });
      } catch (err) {
        sendResponse({ ok: false, error: String(err) });
      }
    })();
    return true;
  }

  if (message.type === "HIGHLIGHT_PAGE") {
    (async () => {
      try {
        const tab = await getActiveTab();
        if (!tab || !tab.id) throw new Error("No active tab");
        const [{ result }] = await chrome.scripting.executeScript({
          target: { tabId: tab.id },
          func: () => {
            // Clear existing audit highlights if toggling
            const existing = document.querySelectorAll("mark[data-audit-hl]");
            if (existing.length > 0) {
              existing.forEach((m) => {
                const parent = m.parentNode;
                if (parent) {
                  parent.replaceChild(document.createTextNode(m.textContent || ""), m);
                  parent.normalize();
                }
              });
              return { toggledOff: true, count: 0 };
            }

            const covRe = /\b(?:\d[\d,\.]*\s*(?:\+|million|billion|thousand|M\b|B\b|%)\s+(?:US|U\.S\.|global|active|unique|consumer|adult|mobile|verified)?\s*(?:consumers?|households?|individuals?|profiles?|records?|devices?|MAIDs?|emails?|POIs?|locations?|attributes?|data\s+points?|voters?|businesses?))/gi;
            const dtRe = /\b(?:precise\s+geo-?location|geolocation|MAIDs?|mobile\s+ad(?:vertising)?\s+IDs?|social\s+security\s+number|SSN|driver'?s?\s+license|biometric|inferences?|commercial\s+information|browsing\s+history|purchase\s+history|credit\s+(?:score|header|history)|hashed\s+email|IP\s+address|date\s+of\s+birth|sensitive\s+personal\s+information|California\s+Customer\s+Records)\b/gi;

            let count = 0;
            const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, {
              acceptNode(node) {
                if (!node.nodeValue || node.nodeValue.trim().length < 4) return NodeFilter.FILTER_REJECT;
                const p = node.parentElement;
                if (!p) return NodeFilter.FILTER_REJECT;
                if (/^(SCRIPT|STYLE|NOSCRIPT|TEXTAREA|INPUT|MARK|SVG)$/i.test(p.tagName)) return NodeFilter.FILTER_REJECT;
                return NodeFilter.FILTER_ACCEPT;
              },
            });

            const nodes = [];
            while (walker.nextNode()) nodes.push(walker.currentNode);

            for (const textNode of nodes) {
              if (count > 250) break;
              const val = textNode.nodeValue;
              if (!covRe.test(val) && !dtRe.test(val)) continue;
              covRe.lastIndex = 0;
              dtRe.lastIndex = 0;

              const span = document.createElement("span");
              let html = val
                .replace(/&/g, "&amp;")
                .replace(/</g, "&lt;")
                .replace(/>/g, "&gt;");
              html = html.replace(covRe, (m) => {
                count++;
                return `<mark data-audit-hl="cov" style="background:#fde047;color:#111;padding:1px 3px;border-radius:3px;font-weight:600;">${m}</mark>`;
              });
              html = html.replace(dtRe, (m) => {
                count++;
                return `<mark data-audit-hl="dt" style="background:#bae6fd;color:#0c4a6e;padding:1px 3px;border-radius:3px;">${m}</mark>`;
              });
              span.innerHTML = html;
              textNode.parentNode.replaceChild(span, textNode);
            }
            return { toggledOff: false, count };
          },
        });
        sendResponse({ ok: true, ...result });
      } catch (err) {
        sendResponse({ ok: false, error: String(err) });
      }
    })();
    return true;
  }

  if (message.type === "GET_PAGE_SELECTION") {
    (async () => {
      try {
        const tab = await getActiveTab();
        if (!tab || !tab.id) throw new Error("No active tab");
        const [{ result }] = await chrome.scripting.executeScript({
          target: { tabId: tab.id },
          func: () => ({
            selection: (window.getSelection ? window.getSelection().toString() : "").trim(),
            url: window.location.href,
            title: document.title,
          }),
        });
        sendResponse({ ok: true, ...result });
      } catch (err) {
        sendResponse({ ok: false, error: String(err) });
      }
    })();
    return true;
  }

  if (message.type === "GET_PAGE_HTML_FOR_SCAN") {
    (async () => {
      try {
        const tab = await getActiveTab();
        if (!tab || !tab.id) throw new Error("No active tab");
        const [{ result }] = await chrome.scripting.executeScript({
          target: { tabId: tab.id },
          func: () => ({
            html: document.documentElement ? document.documentElement.outerHTML : "",
            text: document.body ? document.body.innerText : "",
            contentType: document.contentType || "",
            url: window.location.href,
            title: document.title,
          }),
        });
        sendResponse({ ok: true, ...result });
      } catch (err) {
        sendResponse({ ok: false, error: String(err) });
      }
    })();
    return true;
  }

  if (message.type === "CAPTURE_TAB_SINGLEFILE") {
    (async () => {
      try {
        const tab = await getActiveTab();
        if (!tab || !tab.id) throw new Error("No active tab");
        if (!tab.url || (!tab.url.startsWith("http://") && !tab.url.startsWith("https://"))) {
          throw new Error("Active tab is not an http(s) webpage");
        }

        // Check if active tab is Chrome's PDF viewer
        const isPdfByUrl = /\.pdf(?:$|[?#])/i.test(tab.url);
        let isPdf = isPdfByUrl;
        if (!isPdf) {
          try {
            const [{ result: ctype }] = await chrome.scripting.executeScript({
              target: { tabId: tab.id },
              func: () => document.contentType || "",
            });
            if (ctype && ctype.toLowerCase().includes("pdf")) {
              isPdf = true;
            }
          } catch (_) {
            // Chrome PDF viewer may block executeScript on some builds
          }
        }
        if (isPdf) {
          sendResponse({ ok: true, isPdf: true, url: tab.url, title: tab.title || "" });
          return;
        }

        // Step 1: Inject official SingleFile core library if not already loaded in this tab
        await chrome.scripting.executeScript({
          target: { tabId: tab.id },
          files: ["lib/single-file-core.js"],
        });

        // Step 2: Run capture_runner to initialize CORS proxy fetch & serialize page
        const [{ result }] = await chrome.scripting.executeScript({
          target: { tabId: tab.id },
          files: ["lib/capture_runner.js"],
        });

        if (!result || !result.ok) {
          throw new Error((result && result.error) || "SingleFile capture returned empty result");
        }

        // Upload directly from background service worker to local companion server
        // so giant HTML strings NEVER cross a second Chrome IPC message channel!
        if (message.brokerId) {
          const uploadResp = await fetch(
            `http://127.0.0.1:8765/api/brokers/${encodeURIComponent(message.brokerId)}/evidence/html`,
            {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                html: result.html,
                source_url: result.url || tab.url,
                final_url: result.url || tab.url,
                target_url: message.targetUrl || "",
                title: result.title || tab.title || "",
                role: message.role || "official_other",
                subdir: message.subdir || "",
                notes: message.notes || "",
                auto_merge: Boolean(message.autoMerge),
              }),
            }
          );
          const uploadJson = await uploadResp.json().catch(() => ({}));
          if (!uploadResp.ok) {
            throw new Error(uploadJson.error || `Upload HTTP ${uploadResp.status}`);
          }
          sendResponse({
            ok: true,
            isPdf: false,
            uploaded: true,
            evidence: uploadJson.evidence,
            broker: uploadJson.broker,
          });
          return;
        }

        sendResponse({
          ok: true,
          isPdf: false,
          uploaded: false,
          html: result.html,
          url: result.url || tab.url,
          title: result.title || tab.title || "",
        });
      } catch (err) {
        sendResponse({ ok: false, error: String(err) });
      }
    })();
    return true;
  }

  return false;
});
