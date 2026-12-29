// Injected by single-file-cli before capturing the page:
// 1. Smoothly scrolls top-to-bottom to trigger lazy-loaded sections and animated
//    number counters (IntersectionObserver / CountUp / Odometer / ScrollTrigger)
//    and waits for animations to settle before SingleFile snapshots the DOM.
// 2. Expands collapsed privacy policy accordions, <details> tags, and FAQ drawers.
(function preparePageForAuditCapture() {
  try {
    const stepScrollAndSettle = () => {
      try {
        const vh = Math.max(window.innerHeight || 900, 600);
        const maxSteps = 20;
        let step = 0;
        const timer = setInterval(() => {
          const totalH = Math.max(
            document.body ? document.body.scrollHeight : 0,
            document.documentElement ? document.documentElement.scrollHeight : 0
          );
          const targetY = Math.min((step + 1) * Math.round(vh * 0.75), totalH);
          window.scrollTo(0, targetY);
          step++;
          if (targetY >= totalH || step >= maxSteps) {
            clearInterval(timer);
            // Jump once more to exact bottom in case lazy content expanded page height
            setTimeout(() => {
              const finalH = Math.max(
                document.body ? document.body.scrollHeight : 0,
                document.documentElement ? document.documentElement.scrollHeight : 0
              );
              window.scrollTo(0, finalH);
            }, 300);
          }
        }, 180);
      } catch (_) {}
    };

    const expandAccordions = () => {
      try {
        document.querySelectorAll("details").forEach((el) => {
          el.setAttribute("open", "true");
        });

        const toggles = document.querySelectorAll('[aria-expanded="false"]');
        let clicked = 0;
        for (const el of toggles) {
          if (clicked >= 40) break;
          const tag = el.tagName.toLowerCase();
          if (tag === "a" && el.getAttribute("href") && !el.getAttribute("href").startsWith("#")) {
            continue;
          }
          if (el.closest("header, nav, [role='navigation'], #onetrust-banner-sdk")) {
            continue;
          }
          const text = (el.textContent || "").trim().toLowerCase();
          if (!text || text.length > 220) continue;
          if (
            /(privacy|california|ccpa|cpra|category|categories|collect|personal|data|information|sensitive|share|sell|disclos|source|purpose|retention|coverage|faq|what|how|your rights|table|list|show more|read more|expand)/i.test(
              text
            )
          ) {
            try {
              el.click();
              clicked++;
            } catch (_) {}
          }
        }
      } catch (_) {}
    };

    if (document.readyState === "complete" || document.readyState === "interactive") {
      stepScrollAndSettle();
      setTimeout(expandAccordions, 800);
    } else {
      window.addEventListener("DOMContentLoaded", () => {
        stepScrollAndSettle();
        setTimeout(expandAccordions, 800);
      });
    }
  } catch (_) {}
})();
