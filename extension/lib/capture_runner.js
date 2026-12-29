/* Executed in the active tab (ISOLATED world) after lib/single-file-core.js is injected.
   Initializes SingleFile with a CORS-free background fetch proxy and returns standalone HTML.
   Automatically downscales huge embedded media if needed to stay well under Chrome's 64 MiB IPC limit. */
(async function runAuditSingleFileCapture() {
  try {
    if (!window.singlefile || typeof window.singlefile.getPageData !== "function") {
      return { ok: false, error: "window.singlefile not available in tab" };
    }

    // Remove temporary audit highlights before freezing so evidence HTML is clean
    document.querySelectorAll("mark[data-audit-hl]").forEach((m) => {
      const parent = m.parentNode;
      if (parent) {
        parent.replaceChild(document.createTextNode(m.textContent || ""), m);
        parent.normalize();
      }
    });

    // Scroll smoothly to bottom and wait for lazy sections & animated number counters to settle
    try {
      const origY = window.scrollY || 0;
      const vh = Math.max(window.innerHeight || 900, 600);
      const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
      let curY = 0;
      for (let step = 0; step < 24; step++) {
        const totalH = Math.max(
          document.body ? document.body.scrollHeight : 0,
          document.documentElement ? document.documentElement.scrollHeight : 0
        );
        curY = Math.min(curY + Math.round(vh * 0.8), totalH);
        window.scrollTo(0, curY);
        await sleep(160);
        if (curY >= totalH) break;
      }
      // Wait for count-up / odometer animations to reach their final numbers
      await sleep(2200);
      window.scrollTo(0, origY);
      await sleep(150);
    } catch (_) {}

    const nativeFetch = window.fetch.bind(window);
    const decodeBase64 = (b64) => {
      const bin = atob(b64);
      const out = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
      return out;
    };

    if (!window.__auditSingleFileInitialized) {
      window.singlefile.init({
        fetch: async (url, options = {}) => {
          try {
            const ctrl = new AbortController();
            const t = setTimeout(() => ctrl.abort(), 5000);
            const resp = await nativeFetch(url, { ...options, signal: ctrl.signal });
            clearTimeout(t);
            if (resp && resp.ok) return resp;
          } catch (_) {
            // Fall through to extension background CORS-free fetch
          }
          const proxied = await chrome.runtime.sendMessage({
            type: "SINGLEFILE_PROXY_FETCH",
            url,
            options: { method: "GET" },
          });
          if (!proxied || !proxied.ok) {
            throw new Error((proxied && proxied.error) || "Proxy fetch failed");
          }
          const bytes = decodeBase64(proxied.dataBase64 || "");
          return {
            status: proxied.status || 200,
            ok: (proxied.status || 200) >= 200 && (proxied.status || 200) < 300,
            url: proxied.url || url,
            headers: new Headers(proxied.headers || {}),
            arrayBuffer: async () => bytes.buffer,
            text: async () => new TextDecoder().decode(bytes),
          };
        },
      });
      window.__auditSingleFileInitialized = true;
    }

    const runCapture = async (maxResourceSizeMB, blockImages = false) => {
      const capturePromise = window.singlefile.getPageData({
        removeHiddenElements: false,
        removeUnusedStyles: true,
        removeUnusedFonts: true,
        removeFrames: true,
        removeImports: true,
        removeScripts: true,
        compressHTML: true,
        compressCSS: false,
        loadDeferredContent: false,
        loadDeferredImages: false,
        blockScripts: true,
        blockAudios: true,
        blockVideos: true,
        blockImages,
        insertSingleFileComment: true,
        insertMetaCSP: true,
        insertMetaNoIndex: false,
        maxResourceSizeEnabled: true,
        maxResourceSize: maxResourceSizeMB,
        maxParallelRequestsPerHost: 6,
        networkTimeout: 5000,
        url: window.location.href,
      });
      const timeoutPromise = new Promise((_, reject) =>
        setTimeout(() => reject(new Error("SingleFile capture timed out after 25s")), 25000)
      );
      return Promise.race([capturePromise, timeoutPromise]);
    };

    // Pass 1: Normal audit quality (1 MB max per individual asset, unused CSS/fonts pruned)
    let pageData = await runCapture(1, false);
    let html = String(pageData.content || "");

    // Pass 2: If page had dozens of huge images (>35 MB total), tighten per-asset cap to 0.15 MB
    if (html.length > 35_000_000) {
      pageData = await runCapture(0.15, false);
      html = String(pageData.content || "");
    }

    // Pass 3: Extreme media-heavy fallback — keep full CSS + layout + 100% text, omit raw images
    if (html.length > 45_000_000) {
      pageData = await runCapture(0.1, true);
      html = String(pageData.content || "");
    }

    return {
      ok: true,
      html,
      title: pageData.title || document.title || "",
      url: window.location.href,
    };
  } catch (err) {
    return { ok: false, error: String(err) };
  }
})();
