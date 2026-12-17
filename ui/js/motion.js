/* Quant Lab Motion Layer — powered by Ola (smooth numeric interpolation) + Anime.js (UI choreography) */
(function (global) {
  "use strict";

  const _reducedMotion = () =>
    Boolean(global.matchMedia && global.matchMedia("(prefers-reduced-motion: reduce)").matches);

  const _olaStore = new WeakMap();
  const _seenBuckets = new Map();

  function _flashTick(el, delta) {
    if (!el || _reducedMotion() || !Number.isFinite(delta) || Math.abs(delta) < 1e-9) return;
    const cls = delta > 0 ? "ql-tick-up" : "ql-tick-down";
    el.classList.remove("ql-tick-up", "ql-tick-down");
    void el.offsetWidth;
    el.classList.add(cls);
    clearTimeout(el._qlFlashTimer);
    el._qlFlashTimer = setTimeout(() => {
      el.classList.remove("ql-tick-up", "ql-tick-down");
    }, 680);
  }

  /**
   * Smoothly interpolate a numeric readout using Ola, with optional up/down tick flash.
   * Stops its rAF loop automatically once settled (zero idle CPU).
   */
  function tweenNumber(el, target, formatter, opts = {}) {
    if (!el) return;
    const num = Number(target);
    const fmt = typeof formatter === "function" ? formatter : (v) => String(v);
    if (!Number.isFinite(num)) {
      el.textContent = fmt(target);
      return;
    }

    const duration = Number(opts.duration || 420);
    const shouldFlash = opts.flash !== false;
    const epsilon = Number(opts.epsilon || 1e-4);
    const rec = _olaStore.get(el);

    if (_reducedMotion() || typeof global.Ola !== "function") {
      if (rec && shouldFlash && Math.abs(num - rec.target) > epsilon) {
        _flashTick(el, num - rec.target);
      }
      _olaStore.set(el, { target: num, ola: null, raf: 0 });
      el.textContent = fmt(num);
      return;
    }

    if (!rec || !rec.ola) {
      const ola = global.Ola({ v: num }, duration);
      _olaStore.set(el, { target: num, ola, raf: 0 });
      el.textContent = fmt(num);
      return;
    }

    const prevTarget = rec.target;
    if (Math.abs(num - prevTarget) <= epsilon) {
      el.textContent = fmt(num);
      return;
    }

    if (shouldFlash) _flashTick(el, num - prevTarget);
    rec.target = num;
    rec.ola.set({ v: num }, duration);
    if (rec.raf) cancelAnimationFrame(rec.raf);

    const startedAt = performance.now();
    const step = (now) => {
      const cur = Number(rec.ola.v);
      const done = now - startedAt >= duration + 90 || Math.abs(cur - rec.target) <= epsilon;
      if (done) {
        el.textContent = fmt(rec.target);
        rec.raf = 0;
        return;
      }
      el.textContent = fmt(cur);
      rec.raf = requestAnimationFrame(step);
    };
    rec.raf = requestAnimationFrame(step);
  }

  function _clearTransformProps(targets) {
    const list = Array.isArray(targets) ? targets : [targets];
    list.forEach((node) => {
      if (!node || !node.style) return;
      node.style.transform = "";
      node.style.opacity = "";
    });
  }

  /**
   * Staggered entrance when switching top-level views (Desk / Pods / Workshop / Research / Settings).
   */
  function enterView(viewEl) {
    if (!viewEl || _reducedMotion() || typeof global.anime !== "function") return;
    const items = Array.from(
      viewEl.querySelectorAll(":scope > .panel, :scope > .desk-hero, :scope > .kpi-grid, :scope > .pods-grid > .coin-card")
    ).filter((el) => el.offsetParent !== null);
    if (!items.length) return;
    global.anime.remove(items);
    global.anime({
      targets: items,
      opacity: [0, 1],
      translateY: [8, 0],
      duration: 240,
      delay: global.anime.stagger(35, { start: 0 }),
      easing: "easeOutCubic",
      complete: () => _clearTransformProps(items),
    });
  }

  /**
   * Subtle fade-slide when switching sub-tabs inside Desk or Research views.
   */
  function enterTabPane(paneEl) {
    if (!paneEl || _reducedMotion() || typeof global.anime !== "function") return;
    global.anime.remove(paneEl);
    global.anime({
      targets: paneEl,
      opacity: [0, 1],
      translateY: [5, 0],
      duration: 180,
      easing: "easeOutQuad",
      complete: () => _clearTransformProps(paneEl),
    });
  }

  /**
   * Crisp modal entrance animation.
   */
  function popModal(modalEl) {
    if (!modalEl || _reducedMotion() || typeof global.anime !== "function") return;
    global.anime.remove(modalEl);
    global.anime({
      targets: modalEl,
      opacity: [0, 1],
      scale: [0.955, 1],
      translateY: [10, 0],
      duration: 220,
      easing: "easeOutQuint",
      complete: () => _clearTransformProps(modalEl),
    });
  }

  /**
   * Smooth height + opacity expand/collapse for details and formula panels.
   */
  function toggleCollapse(el, show) {
    if (!el) return;
    if (_reducedMotion() || typeof global.anime !== "function") {
      el.style.display = show ? "block" : "none";
      return;
    }
    global.anime.remove(el);
    if (show) {
      el.style.display = "block";
      el.style.overflow = "hidden";
      const targetH = el.scrollHeight;
      global.anime({
        targets: el,
        height: [0, targetH],
        opacity: [0, 1],
        duration: 200,
        easing: "easeOutCubic",
        complete: () => {
          el.style.height = "";
          el.style.overflow = "";
          el.style.opacity = "";
        },
      });
    } else {
      const startH = el.scrollHeight;
      el.style.overflow = "hidden";
      global.anime({
        targets: el,
        height: [startH, 0],
        opacity: [1, 0],
        duration: 160,
        easing: "easeInCubic",
        complete: () => {
          el.style.display = "none";
          el.style.height = "";
          el.style.overflow = "";
          el.style.opacity = "";
        },
      });
    }
  }

  /**
   * Attention pulse on status badges or result banners.
   */
  function pulseElement(el) {
    if (!el || _reducedMotion() || typeof global.anime !== "function") return;
    global.anime.remove(el);
    global.anime({
      targets: el,
      scale: [1, 1.025, 1],
      duration: 300,
      easing: "easeInOutQuad",
      complete: () => _clearTransformProps(el),
    });
  }

  /**
   * Highlight brand-new rows (fills / signal timeline) arriving on live polls.
   * First render populates the seen bucket silently; subsequent polls animate only newly arrived rows.
   */
  function highlightNewItems(container, selector, keyAttr, bucketName) {
    if (!container) return;
    const nodes = Array.from(container.querySelectorAll(selector));
    const keys = nodes.map((n) => n.getAttribute(keyAttr)).filter(Boolean);
    const prev = _seenBuckets.get(bucketName);
    if (!prev) {
      _seenBuckets.set(bucketName, new Set(keys));
      return;
    }
    const freshNodes = [];
    nodes.forEach((n) => {
      const k = n.getAttribute(keyAttr);
      if (k && !prev.has(k)) {
        freshNodes.push(n);
      }
    });
    keys.forEach((k) => prev.add(k));
    if (prev.size > 400) {
      _seenBuckets.set(bucketName, new Set(keys));
    }
    if (!freshNodes.length || _reducedMotion()) return;
    freshNodes.forEach((n) => {
      n.classList.add("ql-row-fresh");
      setTimeout(() => n.classList.remove("ql-row-fresh"), 2200);
    });
    if (typeof global.anime === "function") {
      global.anime({
        targets: freshNodes,
        opacity: [0, 1],
        translateX: [-8, 0],
        duration: 280,
        delay: global.anime.stagger(35),
        easing: "easeOutCubic",
        complete: () => _clearTransformProps(freshNodes),
      });
    }
  }

  function resetSeen() {
    _seenBuckets.clear();
  }

  global.QLMotion = {
    tweenNumber,
    enterView,
    enterTabPane,
    popModal,
    toggleCollapse,
    pulseElement,
    highlightNewItems,
    resetSeen,
  };
})(window);
