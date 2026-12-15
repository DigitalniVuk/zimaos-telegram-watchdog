(() => {
  "use strict";

  const AUTO_REFRESH_MS = 10_000;
  const SUPPORTS_NATIVE_SWITCH = "switch" in HTMLInputElement.prototype;
  const SUPPORTS_POPOVER = Object.hasOwn(HTMLElement.prototype, "popover");
  const SUPPORTS_FOCUSGROUP = Object.hasOwn(HTMLElement.prototype, "focusGroup");
  const SUPPORTS_CLOSEDBY = "closedBy" in HTMLDialogElement.prototype;

  if (!SUPPORTS_NATIVE_SWITCH) {
    document.documentElement.classList.add("no-native-switch");
  }

  /* =========================================================================
     State
     ========================================================================= */
  const state = {
    status: null,
    config: null,
    watchers: [],
    alerts: [],
    activeTab: "tab-dashboard",
    selectedCategory: "all",
    alertSeverityFilter: "all",
    alertSearchQuery: "",
    openWatcherSettings: new Set(),
    dirtyTelegramForm: false,
    dirtyGlobalForm: false,
    isRefreshing: false,
    refreshTimerId: null,
    pendingToasts: [],
    lastSyncAt: null,
  };

  /* =========================================================================
     DOM Helpers
     ========================================================================= */
  const $ = (id) => document.getElementById(id);

  function el(tag, attrs = {}, children = []) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === undefined || v === null || v === false) continue;
      if (k === "class") {
        node.className = v;
      } else if (k === "text") {
        node.textContent = String(v);
      } else if (k === "dataset" && typeof v === "object") {
        for (const [dk, dv] of Object.entries(v)) {
          if (dv !== undefined && dv !== null) node.dataset[dk] = String(dv);
        }
      } else if (k === "style" && typeof v === "object") {
        for (const [sk, sv] of Object.entries(v)) {
          node.style.setProperty(sk, String(sv));
        }
      } else if (v === true) {
        node.setAttribute(k, "");
      } else {
        node.setAttribute(k, String(v));
      }
    }
    for (const child of Array.isArray(children) ? children : [children]) {
      if (child === null || child === undefined || child === false) continue;
      node.append(typeof child === "string" ? document.createTextNode(child) : child);
    }
    return node;
  }

  function svgIcon(paths, size = 18) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", String(size));
    svg.setAttribute("height", String(size));
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", "icon");

    for (const item of paths) {
      const shape = document.createElementNS(ns, item.tag || "path");
      for (const [k, v] of Object.entries(item)) {
        if (k === "tag") continue;
        shape.setAttribute(k, String(v));
      }
      svg.append(shape);
    }
    return svg;
  }

  const WATCHER_ICONS = {
    zap: [{ d: "M13 2 3 14h9l-1 8 10-12h-9l1-8Z" }],
    bolt: [{ d: "M13 2 3 14h9l-1 8 10-12h-9l1-8Z" }],
    power: [{ d: "M12 2v10" }, { d: "M18.4 6.6a9 9 0 1 1-12.77.04" }],
    thermometer: [{ d: "M14 4v10.54a4 4 0 1 1-4 0V4a2 2 0 0 1 4 0Z" }],
    temperature: [{ d: "M14 4v10.54a4 4 0 1 1-4 0V4a2 2 0 0 1 4 0Z" }],
    flame: [{ d: "M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.07-2.14-.22-4.05 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.15.43-2.29 1-3a2.5 2.5 0 0 0 2.5 2.5Z" }],
    snowflake: [
      { d: "M2 12h20" },
      { d: "M12 2v20" },
      { d: "m20 16-4-4 4-4" },
      { d: "m4 8 4 4-4 4" },
      { d: "m16 4-4 4-4-4" },
      { d: "m8 20 4-4 4 4" },
    ],
    "heart-pulse": [
      { d: "M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z" },
      { d: "M3.22 12H9.5l.5-1 2 4.5 2-7 1.5 3.5h5.27" },
    ],
    activity: [{ d: "M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2" }],
    cpu: [
      { tag: "rect", x: "4", y: "4", width: "16", height: "16", rx: "2" },
      { tag: "rect", x: "9", y: "9", width: "6", height: "6", rx: "1" },
      { d: "M15 2v2M15 20v2M2 15h2M2 9h2M20 15h2M20 9h2M9 2v2M9 20v2" },
    ],
    "hard-drive": [
      { d: "M22 12H2" },
      { d: "M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z" },
      { d: "M6 16h.01M10 16h.01" },
    ],
    box: [
      { d: "M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z" },
      { d: "m3.3 7 8.7 5 8.7-5" },
      { d: "M12 22V12" },
    ],
    container: [
      { d: "M22 7.7c0-.6-.4-1.2-.8-1.5l-6.3-3.9a1.72 1.72 0 0 0-1.7 0l-10.3 6c-.5.2-.9.8-.9 1.4v6.6c0 .5.4 1.2.8 1.5l6.3 3.9a1.72 1.72 0 0 0 1.7 0l10.3-6c.5-.3.9-1 .9-1.5Z" },
      { d: "M10 21.9V14L2.1 9.1" },
      { d: "m10 14 11.9-6.9" },
    ],
    shield: [
      { d: "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10Z" },
      { d: "m9 12 2 2 4-4" },
    ],
  };

  function watcherIcon(name, category) {
    const key = String(name || "").toLowerCase();
    if (WATCHER_ICONS[key]) return svgIcon(WATCHER_ICONS[key], 18);
    const cat = String(category || "").toLowerCase();
    if (cat.includes("power")) return svgIcon(WATCHER_ICONS.zap, 18);
    if (cat.includes("temp") || cat.includes("thermal")) return svgIcon(WATCHER_ICONS.thermometer, 18);
    if (cat.includes("docker") || cat.includes("container")) return svgIcon(WATCHER_ICONS.container, 18);
    if (cat.includes("resource") || cat.includes("storage")) return svgIcon(WATCHER_ICONS.cpu, 18);
    if (cat.includes("freeze") || cat.includes("health")) return svgIcon(WATCHER_ICONS["heart-pulse"], 18);
    return svgIcon(WATCHER_ICONS.shield, 18);
  }

  function enhanceSwitch(input) {
    if (!SUPPORTS_NATIVE_SWITCH && input) {
      input.setAttribute("role", "switch");
    }
    return input;
  }

  /* =========================================================================
     Formatting Helpers
     ========================================================================= */
  function formatUptime(seconds) {
    if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0) return "";
    const d = Math.floor(seconds / 86400);
    const h = Math.floor((seconds % 86400) / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    if (d > 0) return `Up ${d}d ${h}h`;
    if (h > 0) return `Up ${h}h ${m}m`;
    return `Up ${Math.max(1, m)}m`;
  }

  function formatRelativeTime(iso) {
    if (!iso) return "Never";
    const ts = Date.parse(iso);
    if (Number.isNaN(ts)) return String(iso);
    const diffSec = Math.round((Date.now() - ts) / 1000);
    if (diffSec < 5) return "Just now";
    if (diffSec < 60) return `${diffSec}s ago`;
    const mins = Math.floor(diffSec / 60);
    if (mins < 60) return `${mins}m ago`;
    const hours = Math.floor(mins / 60);
    if (hours < 24) return `${hours}h ago`;
    const days = Math.floor(hours / 24);
    return `${days}d ago`;
  }

  function formatLocalTimestamp(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return d.toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  }

  function humanizeKey(key) {
    return String(key)
      .replace(/[_-]+/g, " ")
      .replace(/\b\w/g, (ch) => ch.toUpperCase());
  }

  function statusLabel(status) {
    switch (String(status || "unknown").toLowerCase()) {
      case "ok":
        return "OK";
      case "recovery":
        return "Recovered";
      case "warning":
        return "Warning";
      case "critical":
        return "Critical";
      case "disabled":
        return "Disabled";
      case "info":
        return "Info";
      default:
        return "Unknown";
    }
  }

  function normalizePillStatus(statusOrSeverity) {
    const val = String(statusOrSeverity || "unknown").toLowerCase();
    if (val === "recovery") return "ok";
    if (["ok", "warning", "critical", "disabled", "info", "unknown"].includes(val)) return val;
    return "unknown";
  }

  function makeStatusPill(statusOrSeverity, customText) {
    const normalized = normalizePillStatus(statusOrSeverity);
    return el("span", { class: "status-pill", dataset: { status: normalized } }, [
      el("span", { class: "status-dot", "aria-hidden": "true" }),
      el("span", { class: "status-text", text: customText || statusLabel(statusOrSeverity) }),
    ]);
  }

  function clampPct(val) {
    const n = Number(val);
    if (!Number.isFinite(n)) return 0;
    return Math.max(0, Math.min(100, n));
  }

  /* =========================================================================
     API Client
     ========================================================================= */
  async function apiRequest(path, options = {}) {
    const headers = { Accept: "application/json", ...(options.headers || {}) };
    let body = options.body;
    if (body !== undefined && typeof body !== "string") {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(body);
    }

    const res = await fetch(path, { ...options, headers, body });
    const text = await res.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = { detail: text };
      }
    }
    if (!res.ok) {
      const errMsg =
        (data && (data.detail || data.error || data.message)) ||
        `HTTP ${res.status} ${res.statusText}`;
      throw new Error(typeof errMsg === "string" ? errMsg : JSON.stringify(errMsg));
    }
    return data;
  }

  /* =========================================================================
     Theme Toggle (modern-web-guidance: dark-mode-toggle)
     ========================================================================= */
  function initThemeToggle() {
    const meta = document.querySelector('meta[name="color-scheme"]');
    const btn = $("btn-theme-toggle");
    const mql = window.matchMedia("(prefers-color-scheme: dark)");

    const getSystemScheme = () => (mql.matches ? "dark" : "light");

    const getRenderedScheme = () => {
      if (meta.content === "dark") return "dark";
      if (meta.content === "light") return "light";
      return getSystemScheme();
    };

    const applyFromStorage = () => {
      try {
        const stored = localStorage.getItem("color-scheme");
        meta.content = stored === "light" || stored === "dark" ? stored : "light dark";
      } catch {
        meta.content = "light dark";
      }
    };

    btn.addEventListener("click", () => {
      const current = getRenderedScheme();
      const target = current === "dark" ? "light" : "dark";
      const system = getSystemScheme();

      if (target !== system) {
        meta.content = target;
        try {
          localStorage.setItem("color-scheme", target);
        } catch {}
      } else {
        meta.content = "light dark";
        try {
          localStorage.removeItem("color-scheme");
        } catch {}
      }
    });

    window.addEventListener("storage", (e) => {
      if (e.key === "color-scheme") {
        applyFromStorage();
      }
    });
  }

  /* =========================================================================
     Accessible Non-Blocking Toasts (Top Layer via popover="manual")
     ========================================================================= */
  function announceSR(message) {
    if (typeof document.ariaNotify === "function") {
      try {
        document.ariaNotify(message);
        return;
      } catch {}
    }
    const announcer = $("sr-announcer");
    if (!announcer) return;
    announcer.textContent = "";
    requestAnimationFrame(() => {
      announcer.textContent = message;
    });
  }

  function hasOpenModalDialog() {
    return Boolean(document.querySelector("dialog[open]"));
  }

  function syncToastStackVisibility() {
    const stack = $("toast-region");
    if (!stack) return;
    const hasToasts = stack.children.length > 0;
    if (SUPPORTS_POPOVER) {
      const isOpen = stack.matches(":popover-open");
      if (hasToasts && !isOpen) {
        try {
          stack.showPopover();
        } catch {
          stack.classList.add("is-open");
        }
      } else if (!hasToasts && isOpen) {
        try {
          stack.hidePopover();
        } catch {
          stack.classList.remove("is-open");
        }
      }
    } else {
      stack.classList.toggle("is-open", hasToasts);
    }
  }

  function showToast(message, tone = "info", durationMs = 5000) {
    if (hasOpenModalDialog()) {
      state.pendingToasts.push({ message, tone, durationMs });
      return;
    }

    const stack = $("toast-region");
    if (!stack) return;

    const priorFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    let timeoutId = null;
    let paused = false;

    const closeBtn = el(
      "button",
      {
        type: "button",
        class: "toast-close",
        "aria-label": "Dismiss notification",
      },
      [
        svgIcon(
          [
            { d: "M18 6 6 18" },
            { d: "m6 6 12 12" },
          ],
          15
        ),
      ]
    );

    const toast = el("div", { class: "toast-item", dataset: { tone } }, [
      el("span", { class: "toast-text", text: message }),
      closeBtn,
    ]);

    const dismiss = (manual = false) => {
      if (timeoutId) {
        clearTimeout(timeoutId);
        timeoutId = null;
      }
      const wasFocused = toast.contains(document.activeElement);
      const nextToast = toast.nextElementSibling || toast.previousElementSibling;
      toast.remove();
      syncToastStackVisibility();

      if (manual && wasFocused) {
        const nextBtn = nextToast?.querySelector(".toast-close");
        if (nextBtn instanceof HTMLElement) {
          nextBtn.focus();
        } else if (priorFocus && document.contains(priorFocus)) {
          priorFocus.focus();
        }
      }
    };

    const scheduleDismiss = () => {
      if (durationMs <= 0) return;
      if (timeoutId) clearTimeout(timeoutId);
      timeoutId = setTimeout(() => {
        if (!paused && !toast.contains(document.activeElement)) {
          dismiss(false);
        }
      }, durationMs);
    };

    closeBtn.addEventListener("click", () => dismiss(true));
    toast.addEventListener("mouseenter", () => {
      paused = true;
      if (timeoutId) clearTimeout(timeoutId);
    });
    toast.addEventListener("mouseleave", () => {
      paused = false;
      scheduleDismiss();
    });
    toast.addEventListener("focusin", () => {
      paused = true;
      if (timeoutId) clearTimeout(timeoutId);
    });
    toast.addEventListener("focusout", (e) => {
      if (!toast.contains(e.relatedTarget)) {
        paused = false;
        scheduleDismiss();
      }
    });

    stack.append(toast);
    syncToastStackVisibility();
    announceSR(message);
    scheduleDismiss();
  }

  function flushPendingToasts() {
    if (hasOpenModalDialog()) return;
    while (state.pendingToasts.length > 0) {
      const next = state.pendingToasts.shift();
      showToast(next.message, next.tone, next.durationMs);
    }
  }

  /* =========================================================================
     Native <dialog> Confirmations
     ========================================================================= */
  function confirmWithDialog(dialogEl) {
    return new Promise((resolve) => {
      const onClose = () => {
        const confirmed = dialogEl.returnValue === "confirm";
        dialogEl.returnValue = "";
        dialogEl.removeEventListener("close", onClose);
        updateRefreshIndicator();
        flushPendingToasts();
        resolve(confirmed);
      };
      dialogEl.addEventListener("close", onClose);
      dialogEl.returnValue = "";
      dialogEl.showModal();
      updateRefreshIndicator();
    });
  }

  function initDialogLightDismissFallback() {
    if (SUPPORTS_CLOSEDBY) return;
    const isOutside = (e, dialog) => {
      const r = dialog.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    for (const dialog of document.querySelectorAll('dialog[closedby="any"]')) {
      let pressedOutside = false;
      dialog.addEventListener("pointerdown", (e) => {
        pressedOutside = isOutside(e, dialog);
      });
      dialog.addEventListener("pointerup", (e) => {
        if (pressedOutside && isOutside(e, dialog)) dialog.close();
      });
    }
  }

  /* =========================================================================
     Accessible Tabs (focusgroup + roving tabindex fallback + hidden="until-found")
     ========================================================================= */
  function initTabs() {
    const tablist = document.querySelector('[role="tablist"]');
    const tabs = Array.from(tablist.querySelectorAll('[role="tab"]'));
    const panelMap = new Map(
      tabs.map((tab) => [tab.id, document.querySelector(`[role="tabpanel"][aria-labelledby="${tab.id}"]`)])
    );

    function selectTab(targetTab, { moveFocus = false } = {}) {
      state.activeTab = targetTab.id;
      for (const tab of tabs) {
        const selected = tab === targetTab;
        tab.setAttribute("aria-selected", String(selected));
        tab.toggleAttribute("focusgroupstart", selected);
        if (!SUPPORTS_FOCUSGROUP) {
          tab.tabIndex = selected ? 0 : -1;
        }
        const panel = panelMap.get(tab.id);
        if (panel) {
          panel.hidden = selected ? false : "until-found";
        }
      }
      targetTab.scrollIntoView({ block: "nearest", inline: "nearest" });
      if (moveFocus) targetTab.focus();
    }

    tabs.forEach((tab, idx) => {
      if (!SUPPORTS_FOCUSGROUP) {
        tab.tabIndex = tab.getAttribute("aria-selected") === "true" ? 0 : -1;
      }

      tab.addEventListener("click", () => selectTab(tab));

      // Selection follows focus when moving via keyboard arrows
      tab.addEventListener("focus", () => {
        if (tab.getAttribute("aria-selected") !== "true") {
          selectTab(tab);
        }
      });

      if (!SUPPORTS_FOCUSGROUP) {
        tab.addEventListener("keydown", (e) => {
          let nextIdx = null;
          if (e.key === "ArrowRight") nextIdx = (idx + 1) % tabs.length;
          else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + tabs.length) % tabs.length;
          else if (e.key === "Home") nextIdx = 0;
          else if (e.key === "End") nextIdx = tabs.length - 1;
          if (nextIdx !== null) {
            e.preventDefault();
            selectTab(tabs[nextIdx], { moveFocus: true });
          }
        });
      }

      const panel = panelMap.get(tab.id);
      if (panel) {
        panel.addEventListener("beforematch", () => selectTab(tab));
      }
    });
  }

  /* =========================================================================
     Auto-Refresh & Edit Protection
     ========================================================================= */
  function isUserEditing() {
    const active = document.activeElement;
    if (active && active.matches("input, textarea, select")) {
      // Allow background refresh if only searching alerts filter? Better to pause while ANY input is focused!
      return true;
    }
    if (hasOpenModalDialog()) return true;
    return false;
  }

  function updateRefreshIndicator() {
    const indicator = $("refresh-indicator");
    const text = $("refresh-indicator-text");
    if (!indicator || !text) return;

    if (hasOpenModalDialog()) {
      indicator.dataset.paused = "true";
      text.textContent = "Paused";
    } else if (isUserEditing()) {
      indicator.dataset.paused = "true";
      text.textContent = "Paused while editing";
    } else {
      indicator.dataset.paused = "false";
      text.textContent = "Auto 10s";
    }
  }

  function startAutoRefresh() {
    if (state.refreshTimerId) clearInterval(state.refreshTimerId);
    state.refreshTimerId = setInterval(() => {
      if (document.hidden) return;
      if (isUserEditing()) {
        updateRefreshIndicator();
        return;
      }
      refreshAll({ silent: true });
    }, AUTO_REFRESH_MS);

    document.addEventListener("focusin", updateRefreshIndicator);
    document.addEventListener("focusout", () => {
      // Slight delay so focus transfer settles before updating indicator
      setTimeout(updateRefreshIndicator, 50);
    });
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && !isUserEditing()) {
        refreshAll({ silent: true });
      }
    });
  }

  /* =========================================================================
     Rendering: Top Bar & Telemetry KPI Cards
     ========================================================================= */
  function renderHeaderAndKpis() {
    const st = state.status;
    if (!st) return;

    $("device-name-badge").textContent = st.device_name || "ZimaOS";

    const verStr = st.version ? `v${st.version}` : "v0.1.0";
    const shaStr = st.git_sha && st.git_sha !== "dev" ? ` (${String(st.git_sha).slice(0, 7)})` : "";
    $("version-badge").textContent = `${verStr}${shaStr}`;

    const uptimeEl = $("uptime-badge");
    const uptimeText = formatUptime(st.uptime_seconds);
    if (uptimeText) {
      uptimeEl.textContent = uptimeText;
      uptimeEl.hidden = false;
    } else {
      uptimeEl.hidden = true;
    }

    $("footer-boot-id").textContent = st.boot_id
      ? `Boot: ${String(st.boot_id).slice(0, 8)}`
      : "Boot: —";

    if (state.lastSyncAt) {
      $("footer-last-sync").textContent = `Last sync: ${formatLocalTimestamp(state.lastSyncAt)}`;
    }

    // 1. Overall Health
    const sum = st.summary || {};
    const ok = Number(sum.ok || 0);
    const warn = Number(sum.warning || 0);
    const crit = Number(sum.critical || 0);
    const disabled = Number(sum.disabled || 0);
    const unknown = Number(sum.unknown || 0);

    let overallStatus = "unknown";
    let overallLabel = "Checking…";
    if (crit > 0) {
      overallStatus = "critical";
      overallLabel = `${crit} Critical`;
    } else if (warn > 0) {
      overallStatus = "warning";
      overallLabel = `${warn} Warning`;
    } else if (ok > 0) {
      overallStatus = "ok";
      overallLabel = "All Clear";
    } else if (disabled > 0 && unknown === 0) {
      overallStatus = "disabled";
      overallLabel = "All Paused";
    }

    const headerBadge = $("header-health-badge");
    headerBadge.dataset.status = overallStatus;
    headerBadge.querySelector(".status-text").textContent = overallLabel;

    const kpiHealth = $("kpi-health");
    kpiHealth.dataset.status = overallStatus;
    $("kpi-health-value").textContent = overallLabel;
    const parts = [`${ok} OK`, `${warn} Warn`, `${crit} Crit`];
    if (disabled > 0) parts.push(`${disabled} Off`);
    $("kpi-health-sub").textContent = parts.join(" · ");

    // 2. AC Power & Battery
    const acWatcher = state.watchers.find((w) => w.id === "ac_power");
    const kpiPower = $("kpi-power");
    if (acWatcher) {
      const wStatus = acWatcher.enabled ? acWatcher.state?.status || "unknown" : "disabled";
      const m = acWatcher.state?.metrics || {};
      kpiPower.dataset.status = wStatus;

      if (!acWatcher.enabled) {
        $("kpi-power-value").textContent = "Disabled";
        $("kpi-power-sub").textContent = "Enable AC Power watcher to monitor";
      } else if (m.ac_online === true) {
        $("kpi-power-value").textContent = "AC Online";
        if (m.battery_present && m.battery_capacity !== null && m.battery_capacity !== undefined) {
          $("kpi-power-sub").textContent = `Battery ${m.battery_capacity}% · ${m.battery_status || "Present"}`;
        } else {
          $("kpi-power-sub").textContent = acWatcher.state?.summary || "Mains power connected";
        }
      } else if (m.ac_online === false) {
        $("kpi-power-value").textContent = "AC Power Lost";
        if (m.battery_present && m.battery_capacity !== null && m.battery_capacity !== undefined) {
          $("kpi-power-sub").textContent = `Battery ${m.battery_capacity}% (${m.battery_status || "Discharging"})`;
        } else {
          $("kpi-power-sub").textContent = acWatcher.state?.summary || "Mains adapter disconnected";
        }
      } else {
        $("kpi-power-value").textContent = m.battery_present ? `Battery ${m.battery_capacity ?? "—"}%` : "Unavailable";
        $("kpi-power-sub").textContent = acWatcher.state?.summary || "No power sensors detected";
      }
    }

    // 3. Peak Temperature
    const tempWatcher = state.watchers.find((w) => w.id === "temperature");
    const kpiTemp = $("kpi-temp");
    if (tempWatcher) {
      const wStatus = tempWatcher.enabled ? tempWatcher.state?.status || "unknown" : "disabled";
      const m = tempWatcher.state?.metrics || {};
      kpiTemp.dataset.status = wStatus;

      if (!tempWatcher.enabled) {
        $("kpi-temp-value").textContent = "Disabled";
        $("kpi-temp-sub").textContent = "Enable Temperature watcher to monitor";
      } else if (typeof m.max_c === "number" && Number.isFinite(m.max_c)) {
        $("kpi-temp-value").textContent = `${m.max_c.toFixed(1)}°C`;
        const sensorCount = Array.isArray(m.sensors) ? m.sensors.length : 0;
        const hottest = m.max_sensor ? String(m.max_sensor) : "Peak sensor";
        $("kpi-temp-sub").textContent = sensorCount > 1 ? `${hottest} · ${sensorCount} sensors` : hottest;
      } else {
        $("kpi-temp-value").textContent = "—";
        $("kpi-temp-sub").textContent = tempWatcher.state?.summary || "No thermal sensors detected";
      }
    }

    // 4. Telegram Bot
    const tg = st.telegram || {};
    const kpiTg = $("kpi-telegram");
    const tgPill = $("telegram-config-pill");
    const setupDot = $("tab-dot-settings");

    if (tg.configured) {
      kpiTg.dataset.status = "ok";
      $("kpi-telegram-value").textContent = tg.bot_username ? `@${tg.bot_username}` : "Connected";
      const chats = Number(tg.chat_count || 0);
      const cmds = tg.enable_commands ? "Commands On" : "Alerts Only";
      $("kpi-telegram-sub").textContent = `${chats} chat${chats === 1 ? "" : "s"} · ${cmds}`;

      tgPill.dataset.status = "ok";
      tgPill.querySelector(".status-text").textContent = tg.bot_username ? `@${tg.bot_username}` : "Configured";
      setupDot.hidden = true;
    } else {
      kpiTg.dataset.status = "warning";
      $("kpi-telegram-value").textContent = "Not Configured";
      $("kpi-telegram-sub").textContent = "Add bot token & Chat ID in Settings";

      tgPill.dataset.status = "warning";
      tgPill.querySelector(".status-text").textContent = "Setup Required";
      setupDot.hidden = false;
    }

    $("tab-count-watchers").textContent = String(state.watchers.length);
  }

  /* =========================================================================
     Rendering: Modular Watcher Metrics (Specialized + Generic Plugin Fallback)
     ========================================================================= */
  function makeMetricItem(label, value, { tone, meterPct, sub } = {}) {
    const children = [
      el("dt", { text: label, title: label }),
      el("dd", { text: value }),
    ];
    if (sub) {
      children.push(el("span", { class: "metric-sub", text: sub }));
    }
    if (typeof meterPct === "number" && Number.isFinite(meterPct)) {
      children.push(
        el("div", { class: "metric-meter", "aria-hidden": "true" }, [
          el("span", { class: "metric-meter-fill", style: { "--pct": `${clampPct(meterPct)}%` } }),
        ])
      );
    }
    return el("div", { class: "metric-item", dataset: tone ? { tone } : {} }, children);
  }

  function renderWatcherMetrics(watcher) {
    const m = watcher.state?.metrics;
    if (!m || typeof m !== "object" || Object.keys(m).length === 0) return null;
    const cfg = watcher.config || {};
    const items = [];

    if (watcher.id === "temperature" && Array.isArray(m.sensors) && m.sensors.length > 0) {
      const warnC = Number(cfg.warning_c ?? 70);
      const critC = Number(cfg.critical_c ?? 85);
      for (const s of m.sensors) {
        const temp = Number(s.temp_c);
        if (!Number.isFinite(temp)) continue;
        const label = s.label || s.chip || s.id || "Sensor";
        const chipPrefix = s.chip && s.label && !String(s.label).toLowerCase().includes(String(s.chip).toLowerCase())
          ? `${s.chip}: ${s.label}`
          : label;
        let tone = "ok";
        if (temp >= critC) tone = "critical";
        else if (temp >= warnC) tone = "warning";
        items.push(
          makeMetricItem(chipPrefix, `${temp.toFixed(1)}°C`, {
            tone,
            meterPct: clampPct((temp / Math.max(critC + 10, 100)) * 100),
          })
        );
      }
    } else if (watcher.id === "ac_power") {
      if (m.ac_online !== null && m.ac_online !== undefined) {
        items.push(
          makeMetricItem("Mains AC", m.ac_online ? "Online" : "OFFLINE", {
            tone: m.ac_online ? "ok" : "critical",
          })
        );
      }
      if (m.battery_present) {
        const pct = m.battery_capacity;
        const lowPct = Number(cfg.low_battery_pct ?? 20);
        const batTone = m.low_battery
          ? "warning"
          : typeof pct === "number" && pct <= lowPct && m.ac_online === false
          ? "critical"
          : "ok";
        items.push(
          makeMetricItem(
            "Battery Level",
            pct !== null && pct !== undefined ? `${pct}%` : "N/A",
            { tone: batTone, meterPct: typeof pct === "number" ? pct : undefined }
          )
        );
        if (m.battery_status) {
          items.push(makeMetricItem("Battery State", String(m.battery_status)));
        }
      }
    } else if (watcher.id === "resources") {
      if (typeof m.ram_pct === "number") {
        const ramWarn = Number(cfg.ram_warning_pct ?? 85);
        const ramCrit = Number(cfg.ram_critical_pct ?? 95);
        const tone = m.ram_pct >= ramCrit ? "critical" : m.ram_pct >= ramWarn ? "warning" : "ok";
        const sub =
          typeof m.ram_used_mb === "number" && typeof m.ram_total_mb === "number"
            ? `${(m.ram_used_mb / 1024).toFixed(1)} / ${(m.ram_total_mb / 1024).toFixed(1)} GB`
            : undefined;
        items.push(makeMetricItem("RAM Usage", `${m.ram_pct.toFixed(1)}%`, { tone, meterPct: m.ram_pct, sub }));
      }
      if (typeof m.disk_pct === "number") {
        const diskWarn = Number(cfg.disk_warning_pct ?? 85);
        const diskCrit = Number(cfg.disk_critical_pct ?? 95);
        const tone = m.disk_pct >= diskCrit ? "critical" : m.disk_pct >= diskWarn ? "warning" : "ok";
        const sub =
          typeof m.disk_used_gb === "number" && typeof m.disk_total_gb === "number"
            ? `${m.disk_used_gb.toFixed(1)} / ${m.disk_total_gb.toFixed(1)} GB`
            : undefined;
        items.push(makeMetricItem("Disk Usage", `${m.disk_pct.toFixed(1)}%`, { tone, meterPct: m.disk_pct, sub }));
      }
      if (typeof m.oom_kill_delta === "number") {
        items.push(
          makeMetricItem("OOM Kills (New)", String(m.oom_kill_delta), {
            tone: m.oom_kill_delta > 0 ? "critical" : "ok",
          })
        );
      }
    } else if (watcher.id === "system_freeze") {
      if (typeof m.load_1m === "number") {
        const perCore = typeof m.load_per_core === "number" ? m.load_per_core : null;
        const loadWarn = Number(cfg.load_per_core_warning ?? 3.0);
        const loadCrit = Number(cfg.load_per_core_critical ?? 6.0);
        const tone =
          perCore !== null
            ? perCore >= loadCrit
              ? "critical"
              : perCore >= loadWarn
              ? "warning"
              : "ok"
            : undefined;
        const cores = m.cpu_cores ? ` / ${m.cpu_cores}c` : "";
        items.push(makeMetricItem("1m Load", `${m.load_1m.toFixed(2)}${cores}`, { tone }));
      }
      if (typeof m.stall_lag_seconds === "number") {
        const stallThresh = Number(cfg.stall_threshold_seconds ?? 10);
        items.push(
          makeMetricItem("Loop Lag", `${m.stall_lag_seconds.toFixed(2)}s`, {
            tone: m.stall_lag_seconds >= stallThresh ? "critical" : "ok",
          })
        );
      }
      if (Array.isArray(m.hung_processes) || typeof m.hung_processes === "number") {
        const count = Array.isArray(m.hung_processes) ? m.hung_processes.length : m.hung_processes;
        items.push(
          makeMetricItem("Hung (D-State)", String(count), {
            tone: count > 0 ? "warning" : "ok",
          })
        );
      }
    } else if (watcher.id === "docker_health") {
      if (m.available === false) {
        items.push(makeMetricItem("Docker Socket", "Unavailable"));
      } else {
        if (typeof m.running === "number" && typeof m.total === "number") {
          items.push(makeMetricItem("Containers", `${m.running} / ${m.total} running`, { tone: "ok" }));
        }
        const unhealthy = Number(m.unhealthy || 0);
        const restarting = Number(m.restarting || 0);
        const failed = Number(m.failed || 0);
        items.push(
          makeMetricItem("Unhealthy", String(unhealthy), { tone: unhealthy > 0 ? "critical" : "ok" })
        );
        items.push(
          makeMetricItem("Restarting / Failed", `${restarting} / ${failed}`, {
            tone: restarting > 0 || failed > 0 ? "critical" : "ok",
          })
        );
      }
    }

    // Generic fallback for any custom drop-in .py plugin metrics (or unknown watcher)
    if (items.length === 0) {
      for (const [k, v] of Object.entries(m)) {
        if (v === null || v === undefined) continue;
        if (typeof v === "object") {
          if (Array.isArray(v)) {
            items.push(makeMetricItem(humanizeKey(k), `${v.length} item${v.length === 1 ? "" : "s"}`));
          }
          continue;
        }
        const display = typeof v === "boolean" ? (v ? "Yes" : "No") : String(v);
        items.push(makeMetricItem(humanizeKey(k), display));
        if (items.length >= 6) break;
      }
    }

    if (items.length === 0) return null;
    return el("dl", { class: "metrics-list" }, items);
  }

  /* =========================================================================
     Rendering: Dynamic Schema Form per Watcher
     ========================================================================= */
  function buildWatcherSettingsDetails(watcher) {
    const schema = Array.isArray(watcher.schema) ? watcher.schema : [];
    if (schema.length === 0) return null;

    const config = watcher.config || {};
    const fieldsWrap = el("div", { class: "watcher-config-fields" });

    for (const field of schema) {
      const inputId = `wcfg-${watcher.id}-${field.key}`;
      const value = config[field.key] !== undefined ? config[field.key] : field.default;

      if (field.type === "boolean") {
        const input = enhanceSwitch(
          el("input", {
            type: "checkbox",
            switch: true,
            id: inputId,
            name: field.key,
            checked: Boolean(value),
          })
        );
        const row = el("label", { class: "switch-row field-full", for: inputId }, [
          el("span", { class: "switch-copy" }, [
            el("span", { class: "switch-title", text: field.label }),
            field.description ? el("span", { class: "switch-desc", text: field.description }) : null,
          ]),
          input,
        ]);
        fieldsWrap.append(row);
      } else if (field.type === "select") {
        const select = el("select", { id: inputId, name: field.key });
        const options = Array.isArray(field.options) ? field.options : [];
        for (const opt of options) {
          const optVal = typeof opt === "object" && opt !== null ? opt.value : opt;
          const optLabel = typeof opt === "object" && opt !== null ? opt.label || opt.value : opt;
          const optionEl = el("option", {
            value: optVal,
            text: optLabel,
            selected: String(optVal) === String(value),
          });
          select.append(optionEl);
        }
        fieldsWrap.append(
          el("div", { class: "field" }, [
            el("label", { for: inputId, text: field.label }),
            select,
            field.description ? el("p", { class: "field-hint", text: field.description }) : null,
          ])
        );
      } else if (field.type === "number") {
        const input = el("input", {
          type: "number",
          id: inputId,
          name: field.key,
          value: value ?? "",
          min: field.min ?? undefined,
          max: field.max ?? undefined,
          step: field.step ?? "any",
        });
        const control = field.unit
          ? el("div", { class: "input-unit-wrap" }, [
              input,
              el("span", { class: "input-unit", "aria-hidden": "true", text: field.unit }),
            ])
          : input;

        fieldsWrap.append(
          el("div", { class: "field" }, [
            el("label", { for: inputId, text: field.label }),
            control,
            field.description ? el("p", { class: "field-hint", text: field.description }) : null,
          ])
        );
      } else {
        // string fallback
        const input = el("input", {
          type: "text",
          id: inputId,
          name: field.key,
          value: value ?? "",
          spellcheck: "false",
        });
        fieldsWrap.append(
          el("div", { class: "field field-full" }, [
            el("label", { for: inputId, text: field.label }),
            input,
            field.description ? el("p", { class: "field-hint", text: field.description }) : null,
          ])
        );
      }
    }

    const resetBtn = el("button", { type: "button", class: "btn btn-ghost btn-sm", text: "Defaults" });
    const saveBtn = el("button", { type: "submit", class: "btn btn-primary btn-sm", text: "Save Settings" });

    const form = el("form", { class: "watcher-config-form", novalidate: true }, [
      fieldsWrap,
      el("div", { class: "watcher-config-actions" }, [resetBtn, saveBtn]),
    ]);

    resetBtn.addEventListener("click", () => {
      for (const field of schema) {
        const ctrl = form.elements.namedItem(field.key);
        if (!ctrl) continue;
        if (field.type === "boolean") {
          ctrl.checked = Boolean(field.default);
        } else {
          ctrl.value = field.default ?? "";
        }
      }
      showToast(`Reset ${watcher.name} form to defaults — click Save Settings to apply.`, "info", 3500);
    });

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const newConfig = { ...(watcher.config || {}) };
      for (const field of schema) {
        const ctrl = form.elements.namedItem(field.key);
        if (!ctrl) continue;
        if (field.type === "boolean") {
          newConfig[field.key] = Boolean(ctrl.checked);
        } else if (field.type === "number") {
          const parsed = Number(ctrl.value);
          if (!Number.isFinite(parsed)) {
            showToast(`Enter a valid number for ${field.label}.`, "error");
            ctrl.focus();
            return;
          }
          if (field.min !== null && field.min !== undefined && parsed < field.min) {
            showToast(`${field.label} must be at least ${field.min}.`, "error");
            ctrl.focus();
            return;
          }
          if (field.max !== null && field.max !== undefined && parsed > field.max) {
            showToast(`${field.label} must be at most ${field.max}.`, "error");
            ctrl.focus();
            return;
          }
          newConfig[field.key] = parsed;
        } else {
          newConfig[field.key] = String(ctrl.value).trim();
        }
      }

      saveBtn.disabled = true;
      saveBtn.textContent = "Saving…";
      try {
        const updated = await apiRequest(`/api/watchers/${encodeURIComponent(watcher.id)}`, {
          method: "PUT",
          body: { enabled: Boolean(watcher.enabled), config: newConfig },
        });
        replaceWatcherInState(updated);
        state.openWatcherSettings.delete(watcher.id);
        renderWatchers();
        await fetchStatusOnly();
        renderHeaderAndKpis();
        showToast(`Saved settings for ${watcher.name}.`, "ok");
      } catch (err) {
        showToast(`Failed to save ${watcher.name}: ${err.message}`, "error");
      } finally {
        saveBtn.disabled = false;
        saveBtn.textContent = "Save Settings";
      }
    });

    const details = el("details", {
      class: "watcher-settings",
      open: state.openWatcherSettings.has(watcher.id),
    }, [
      el("summary", { text: "Configure Settings" }),
      form,
    ]);

    details.addEventListener("toggle", () => {
      if (details.open) {
        state.openWatcherSettings.add(watcher.id);
      } else {
        state.openWatcherSettings.delete(watcher.id);
      }
    });

    return details;
  }

  /* =========================================================================
     Rendering: Watchers Grid & Category Filter Pills
     ========================================================================= */
  function replaceWatcherInState(updated) {
    if (!updated || !updated.id) return;
    const idx = state.watchers.findIndex((w) => w.id === updated.id);
    if (idx >= 0) {
      state.watchers[idx] = updated;
    } else {
      state.watchers.push(updated);
    }
  }

  function renderCategoryFilters() {
    const container = $("category-filters");
    if (!container) return;

    const cats = new Set();
    let hasPlugins = false;
    for (const w of state.watchers) {
      if (w.category) cats.add(String(w.category).toLowerCase());
      if (w.source === "plugin") hasPlugins = true;
    }

    const filterEntries = [{ key: "all", label: "All" }];
    for (const cat of Array.from(cats).sort()) {
      filterEntries.push({ key: cat, label: humanizeKey(cat) });
    }
    if (hasPlugins) {
      filterEntries.push({ key: "__plugin__", label: "Plugins" });
    }

    if (!filterEntries.some((f) => f.key === state.selectedCategory)) {
      state.selectedCategory = "all";
    }

    container.replaceChildren(
      ...filterEntries.map((entry) => {
        const btn = el("button", {
          type: "button",
          class: "filter-pill",
          "aria-pressed": String(state.selectedCategory === entry.key),
          text: entry.label,
        });
        btn.addEventListener("click", () => {
          state.selectedCategory = entry.key;
          renderCategoryFilters();
          renderWatchers({ forceRebuild: true });
        });
        return btn;
      })
    );
  }

  function buildWatcherCard(watcher) {
    const effectiveStatus = watcher.enabled
      ? watcher.state?.status || "unknown"
      : "disabled";

    const toggleId = `toggle-watcher-${watcher.id}`;
    const toggle = enhanceSwitch(
      el("input", {
        type: "checkbox",
        switch: true,
        id: toggleId,
        class: "watcher-toggle",
        checked: Boolean(watcher.enabled),
        "aria-label": `Enable ${watcher.name}`,
      })
    );

    toggle.addEventListener("change", async () => {
      const nextEnabled = toggle.checked;
      toggle.disabled = true;
      try {
        const updated = await apiRequest(`/api/watchers/${encodeURIComponent(watcher.id)}`, {
          method: "PUT",
          body: { enabled: nextEnabled, config: watcher.config || {} },
        });
        replaceWatcherInState(updated);
        renderWatchers();
        await fetchStatusOnly();
        renderHeaderAndKpis();
        showToast(`${watcher.name} ${nextEnabled ? "enabled" : "disabled"}.`, "ok", 3500);
      } catch (err) {
        toggle.checked = !nextEnabled;
        showToast(`Could not update ${watcher.name}: ${err.message}`, "error");
      } finally {
        toggle.disabled = false;
      }
    });

    const titleChildren = [watcher.name || watcher.id];
    if (watcher.source === "plugin") {
      titleChildren.push(el("span", { class: "source-tag", text: "Plugin" }));
    }

    const header = el("header", { class: "watcher-head" }, [
      el("div", { class: "watcher-identity" }, [
        el("div", { class: "watcher-icon", "aria-hidden": "true" }, [
          watcherIcon(watcher.icon, watcher.category),
        ]),
        el("div", { class: "watcher-titles" }, [
          el("h3", {}, titleChildren),
          watcher.description ? el("p", { class: "watcher-desc", text: watcher.description }) : null,
        ]),
      ]),
      el("div", { class: "watcher-head-controls" }, [toggle]),
    ]);

    const summaryText = watcher.enabled
      ? watcher.state?.summary || "Waiting for first check…"
      : "Watcher disabled";

    const statusBar = el("div", { class: "watcher-status-bar" }, [
      makeStatusPill(effectiveStatus),
      el("span", { class: "watcher-summary", text: summaryText }),
    ]);

    const metricsEl = watcher.enabled ? renderWatcherMetrics(watcher) : null;
    const settingsDetails = buildWatcherSettingsDetails(watcher);

    const checkBtn = el(
      "button",
      {
        type: "button",
        class: "btn btn-ghost btn-sm",
        disabled: !watcher.enabled,
      },
      [
        svgIcon(
          [
            { d: "M21 12a9 9 0 1 1-2.64-6.36" },
            { tag: "polyline", points: "21 3 21 9 15 9" },
          ],
          14
        ),
        el("span", { text: "Check Now" }),
      ]
    );

    checkBtn.addEventListener("click", async () => {
      checkBtn.disabled = true;
      checkBtn.classList.add("is-loading");
      try {
        const res = await apiRequest(`/api/watchers/${encodeURIComponent(watcher.id)}/check`, {
          method: "POST",
          body: { notify: false },
        });
        const newState = res && res.state ? res.state : res;
        if (newState && typeof newState === "object") {
          watcher.state = newState;
        }
        renderWatchers();
        await fetchStatusOnly();
        renderHeaderAndKpis();
        const tone =
          watcher.state?.status === "critical"
            ? "error"
            : watcher.state?.status === "warning"
            ? "warning"
            : "ok";
        showToast(`${watcher.name}: ${watcher.state?.summary || "Check complete"}`, tone, 4000);
      } catch (err) {
        showToast(`Check failed for ${watcher.name}: ${err.message}`, "error");
      } finally {
        checkBtn.classList.remove("is-loading");
        checkBtn.disabled = !watcher.enabled;
      }
    });

    const checkedAt = watcher.state?.checked_at;
    const timeEl = el("time", {
      datetime: checkedAt || "",
      title: checkedAt ? formatLocalTimestamp(checkedAt) : "",
      text: checkedAt ? `Checked ${formatRelativeTime(checkedAt)}` : "Not checked yet",
    });

    const footer = el("footer", { class: "watcher-footer" }, [timeEl, checkBtn]);

    return el(
      "article",
      {
        class: "watcher-card",
        dataset: {
          watcherId: watcher.id,
          status: effectiveStatus,
          enabled: String(Boolean(watcher.enabled)),
        },
      },
      [header, statusBar, metricsEl, settingsDetails, footer]
    );
  }

  function renderWatchers({ forceRebuild = false } = {}) {
    const grid = $("watchers-grid");
    if (!grid) return;

    renderCategoryFilters();

    const filtered = state.watchers.filter((w) => {
      if (state.selectedCategory === "all") return true;
      if (state.selectedCategory === "__plugin__") return w.source === "plugin";
      return String(w.category || "").toLowerCase() === state.selectedCategory;
    });

    if (filtered.length === 0) {
      grid.replaceChildren(
        el("div", {
          class: "empty-state",
          text: state.watchers.length === 0
            ? "No watchers discovered yet."
            : "No watchers match this category filter.",
        })
      );
      return;
    }

    // Preserve any card whose settings panel is currently open during background refreshes
    const existingById = new Map();
    if (!forceRebuild) {
      for (const node of grid.querySelectorAll(".watcher-card[data-watcher-id]")) {
        existingById.set(node.dataset.watcherId, node);
      }
    }

    const fragment = document.createDocumentFragment();
    for (const watcher of filtered) {
      const existing = existingById.get(watcher.id);
      if (existing && state.openWatcherSettings.has(watcher.id)) {
        // Patch live status bar & metrics without resetting open settings inputs!
        const effectiveStatus = watcher.enabled ? watcher.state?.status || "unknown" : "disabled";
        existing.dataset.status = effectiveStatus;
        existing.dataset.enabled = String(Boolean(watcher.enabled));

        const oldStatusBar = existing.querySelector(".watcher-status-bar");
        if (oldStatusBar) {
          const summaryText = watcher.enabled
            ? watcher.state?.summary || "Waiting for first check…"
            : "Watcher disabled";
          oldStatusBar.replaceWith(
            el("div", { class: "watcher-status-bar" }, [
              makeStatusPill(effectiveStatus),
              el("span", { class: "watcher-summary", text: summaryText }),
            ])
          );
        }

        const oldMetrics = existing.querySelector(".metrics-list");
        const newMetrics = watcher.enabled ? renderWatcherMetrics(watcher) : null;
        if (oldMetrics && newMetrics) {
          oldMetrics.replaceWith(newMetrics);
        } else if (oldMetrics && !newMetrics) {
          oldMetrics.remove();
        } else if (!oldMetrics && newMetrics) {
          const detailsEl = existing.querySelector(".watcher-settings");
          if (detailsEl) detailsEl.before(newMetrics);
        }

        const timeEl = existing.querySelector(".watcher-footer time");
        if (timeEl) {
          const checkedAt = watcher.state?.checked_at;
          timeEl.setAttribute("datetime", checkedAt || "");
          timeEl.title = checkedAt ? formatLocalTimestamp(checkedAt) : "";
          timeEl.textContent = checkedAt ? `Checked ${formatRelativeTime(checkedAt)}` : "Not checked yet";
        }
        fragment.append(existing);
      } else {
        fragment.append(buildWatcherCard(watcher));
      }
    }

    grid.replaceChildren(fragment);
  }

  /* =========================================================================
     Rendering: Telegram & Global Settings Forms
     ========================================================================= */
  function hydrateSettingsForms({ force = false } = {}) {
    const cfg = state.config;
    if (!cfg) return;

    const tg = cfg.telegram || {};
    const gs = cfg.global_settings || {};

    if (force || !state.dirtyTelegramForm) {
      const tokenInput = $("input-bot-token");
      const tokenHint = $("token-hint");
      const clearBtn = $("btn-clear-token");

      if (tg.has_token) {
        const masked = tg.bot_token || "••••••";
        tokenInput.placeholder = `Saved token: ${masked}`;
        tokenHint.textContent = `Saved token (${masked}). Leave blank to keep the existing token, or paste a new token to replace it.`;
        clearBtn.hidden = false;
      } else {
        tokenInput.placeholder = "123456789:ABCdefGHIjklMNOpqrSTUvwxYZ";
        tokenHint.textContent = "Create a bot via @BotFather and paste its HTTP API token here.";
        clearBtn.hidden = true;
      }

      if (force) {
        tokenInput.value = "";
      }

      const chatIds = Array.isArray(tg.chat_ids) ? tg.chat_ids : [];
      $("input-chat-ids").value = chatIds.join(", ");
      $("input-enable-commands").checked = tg.enable_commands !== false;
      state.dirtyTelegramForm = false;
    }

    if (force || !state.dirtyGlobalForm) {
      $("input-device-name").value = cfg.device_name || "";
      $("input-check-interval").value = gs.check_interval_seconds ?? 15;
      $("input-cooldown").value = gs.default_cooldown_seconds ?? 300;
      $("input-notify-recovery").checked = gs.notify_recovery !== false;
      $("input-notify-startup").checked = gs.notify_startup !== false;
      state.dirtyGlobalForm = false;
    }
  }

  function parseChatIdsInput() {
    const raw = $("input-chat-ids").value || "";
    const parts = raw
      .split(/[\s,]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    return Array.from(new Set(parts));
  }

  function renderDetectedChats(chats) {
    const wrapper = $("detected-chats");
    const list = $("detected-chats-list");
    if (!wrapper || !list) return;

    if (!Array.isArray(chats) || chats.length === 0) {
      wrapper.hidden = true;
      return;
    }

    list.replaceChildren(
      ...chats.map((chat) => {
        const chatIdStr = String(chat.chat_id);
        const titleParts = [chat.title || (chat.username ? `@${chat.username}` : `Chat ${chatIdStr}`)];
        if (chat.username && chat.title && !chat.title.includes(chat.username)) {
          titleParts.push(`(@${chat.username})`);
        }
        if (chat.type) {
          titleParts.push(`· ${chat.type}`);
        }

        const btn = el("button", { type: "button", class: "detected-chat-btn" }, [
          el("span", { class: "detected-chat-main" }, [
            el("span", { class: "detected-chat-name", text: titleParts.join(" ") }),
            chat.last_text
              ? el("span", { class: "detected-chat-preview", text: `Last message: ${chat.last_text}` })
              : null,
          ]),
          el("span", { class: "detected-chat-id", text: `+ ${chatIdStr}` }),
        ]);

        btn.addEventListener("click", () => {
          const existing = parseChatIdsInput();
          if (!existing.includes(chatIdStr)) {
            existing.push(chatIdStr);
            $("input-chat-ids").value = existing.join(", ");
            state.dirtyTelegramForm = true;
            showToast(`Added Chat ID ${chatIdStr}. Click Save Telegram Settings to persist.`, "ok");
          } else {
            showToast(`Chat ID ${chatIdStr} is already in your list.`, "info", 3000);
          }
        });

        return el("li", {}, [btn]);
      })
    );

    wrapper.hidden = false;
  }

  function setValidateFeedback(message, tone) {
    const box = $("validate-result");
    if (!box) return;
    if (!message) {
      box.hidden = true;
      box.textContent = "";
      return;
    }
    box.dataset.tone = tone;
    box.textContent = message;
    box.hidden = false;
  }

  /* =========================================================================
     Rendering: Alert History
     ========================================================================= */
  function renderAlerts() {
    const container = $("alerts-container");
    const countBadge = $("tab-count-alerts");
    const subtitle = $("alerts-subtitle");
    const clearBtn = $("btn-clear-alerts");
    if (!container) return;

    const allAlerts = Array.isArray(state.alerts) ? state.alerts : [];
    countBadge.textContent = String(allAlerts.length);
    clearBtn.disabled = allAlerts.length === 0;

    const sevFilter = state.alertSeverityFilter;
    const query = state.alertSearchQuery.trim().toLowerCase();

    const filtered = allAlerts.filter((a) => {
      const sev = String(a.severity || a.status || "info").toLowerCase();
      if (sevFilter !== "all") {
        if (sevFilter === "recovery") {
          if (sev !== "recovery" && sev !== "ok") return false;
        } else if (sev !== sevFilter) {
          return false;
        }
      }
      if (query) {
        const hay = [a.watcher_name, a.watcher_id, a.title, a.message, a.severity]
          .filter(Boolean)
          .join(" ")
          .toLowerCase();
        if (!hay.includes(query)) return false;
      }
      return true;
    });

    subtitle.textContent =
      allAlerts.length === 0
        ? "No alerts recorded yet."
        : filtered.length === allAlerts.length
        ? `${allAlerts.length} recorded event${allAlerts.length === 1 ? "" : "s"} (newest first).`
        : `Showing ${filtered.length} of ${allAlerts.length} events.`;

    if (filtered.length === 0) {
      container.replaceChildren(
        el("div", {
          class: "empty-state",
          text:
            allAlerts.length === 0
              ? "All quiet — no alerts have been triggered yet."
              : "No alerts match your current filter.",
        })
      );
      return;
    }

    const tbody = el(
      "tbody",
      {},
      filtered.map((item) => {
        const sev = item.severity || item.status || "info";
        const watcherLabel = item.watcher_name || item.watcher_id || "System";
        const delivered = Boolean(item.delivered);
        const deliveryLabel = delivered
          ? "Sent"
          : item.delivery_error
          ? "Failed"
          : "Logged only";

        const deliveryChildren = [
          el("span", {
            class: "delivery-badge",
            dataset: { delivered: String(delivered) },
            text: deliveryLabel,
          }),
        ];
        if (item.delivery_error) {
          deliveryChildren.push(
            el("div", { class: "alert-msg-body", text: String(item.delivery_error) })
          );
        }

        return el("tr", {}, [
          el("td", {}, [makeStatusPill(sev)]),
          el("td", { text: watcherLabel }),
          el("td", {}, [
            el("time", {
              class: "mono",
              datetime: item.timestamp || "",
              title: item.timestamp || "",
              text: formatLocalTimestamp(item.timestamp),
            }),
          ]),
          el("td", {}, [
            item.title ? el("div", { class: "alert-msg-title", text: item.title }) : null,
            item.message ? el("div", { class: "alert-msg-body", text: item.message }) : null,
          ]),
          el("td", {}, deliveryChildren),
        ]);
      })
    );

    const table = el("table", { class: "alerts-table" }, [
      el("thead", {}, [
        el("tr", {}, [
          el("th", { scope: "col", text: "Severity" }),
          el("th", { scope: "col", text: "Watcher" }),
          el("th", { scope: "col", text: "Time" }),
          el("th", { scope: "col", text: "Details" }),
          el("th", { scope: "col", text: "Telegram" }),
        ]),
      ]),
      tbody,
    ]);

    container.replaceChildren(table);
  }

  /* =========================================================================
     Data Fetching
     ========================================================================= */
  function setConnectionError(err) {
    const banner = $("connection-banner");
    const detail = $("connection-banner-detail");
    if (!banner) return;
    if (err) {
      detail.textContent = `${err.message} — retrying automatically every 10s.`;
      banner.hidden = false;
      const headerBadge = $("header-health-badge");
      headerBadge.dataset.status = "critical";
      headerBadge.querySelector(".status-text").textContent = "Offline";
    } else {
      banner.hidden = true;
    }
  }

  async function fetchStatusOnly() {
    const data = await apiRequest("/api/status");
    state.status = data;
    state.lastSyncAt = new Date().toISOString();
    return data;
  }

  async function refreshAll({ silent = false, forceConfig = false } = {}) {
    if (state.isRefreshing) return;
    state.isRefreshing = true;

    const refreshBtn = $("btn-refresh");
    if (!silent && refreshBtn) {
      refreshBtn.classList.add("is-loading");
      refreshBtn.disabled = true;
    }

    try {
      const [statusData, watchersData, configData, alertsData] = await Promise.all([
        apiRequest("/api/status"),
        apiRequest("/api/watchers"),
        apiRequest("/api/config"),
        apiRequest("/api/alerts"),
      ]);

      state.status = statusData;
      state.watchers = Array.isArray(watchersData)
        ? watchersData
        : Array.isArray(statusData?.watchers)
        ? statusData.watchers
        : [];
      state.config = configData;
      state.alerts = Array.isArray(alertsData)
        ? alertsData
        : Array.isArray(statusData?.recent_alerts)
        ? statusData.recent_alerts
        : [];
      state.lastSyncAt = new Date().toISOString();

      setConnectionError(null);
      renderHeaderAndKpis();
      renderWatchers();
      hydrateSettingsForms({ force: forceConfig });
      renderAlerts();
    } catch (err) {
      setConnectionError(err);
      if (!silent) {
        showToast(`Refresh failed: ${err.message}`, "error");
      }
    } finally {
      state.isRefreshing = false;
      if (refreshBtn) {
        refreshBtn.classList.remove("is-loading");
        refreshBtn.disabled = false;
      }
    }
  }

  /* =========================================================================
     Event Handlers
     ========================================================================= */
  function bindEvents() {
    // Enhance static switches for non-Safari browsers
    for (const sw of document.querySelectorAll('input[type="checkbox"][switch]')) {
      enhanceSwitch(sw);
    }

    // Manual refresh & retry
    $("btn-refresh").addEventListener("click", () => refreshAll({ silent: false }));
    $("btn-retry-connection").addEventListener("click", () => refreshAll({ silent: false }));

    // Check All enabled watchers
    $("btn-check-all").addEventListener("click", async () => {
      const enabledWatchers = state.watchers.filter((w) => w.enabled);
      if (enabledWatchers.length === 0) {
        showToast("No enabled watchers to check.", "info");
        return;
      }
      const btn = $("btn-check-all");
      btn.disabled = true;
      btn.classList.add("is-loading");
      try {
        await Promise.all(
          enabledWatchers.map((w) =>
            apiRequest(`/api/watchers/${encodeURIComponent(w.id)}/check`, {
              method: "POST",
              body: { notify: false },
            })
          )
        );
        await refreshAll({ silent: true });
        showToast(`Checked ${enabledWatchers.length} enabled watcher${enabledWatchers.length === 1 ? "" : "s"}.`, "ok");
      } catch (err) {
        showToast(`Check All encountered an error: ${err.message}`, "error");
      } finally {
        btn.classList.remove("is-loading");
        btn.disabled = false;
      }
    });

    // Show/Hide Bot Token
    $("btn-toggle-token").addEventListener("click", () => {
      const input = $("input-bot-token");
      const btn = $("btn-toggle-token");
      const revealed = input.type === "password";
      input.type = revealed ? "text" : "password";
      btn.setAttribute("aria-pressed", String(revealed));
      btn.setAttribute("aria-label", revealed ? "Hide bot token" : "Show bot token");
    });

    // Track dirty state on settings forms so auto-refresh never clobbers unsaved edits
    $("form-telegram").addEventListener("input", () => {
      state.dirtyTelegramForm = true;
    });
    $("form-telegram").addEventListener("change", () => {
      state.dirtyTelegramForm = true;
    });
    $("form-global").addEventListener("input", () => {
      state.dirtyGlobalForm = true;
    });
    $("form-global").addEventListener("change", () => {
      state.dirtyGlobalForm = true;
    });

    // Verify Telegram Token
    $("btn-validate-token").addEventListener("click", async () => {
      const btn = $("btn-validate-token");
      const typedToken = $("input-bot-token").value.trim();
      btn.disabled = true;
      btn.textContent = "Verifying…";
      setValidateFeedback("", "ok");

      try {
        const payload = typedToken ? { bot_token: typedToken } : {};
        const res = await apiRequest("/api/telegram/validate", {
          method: "POST",
          body: payload,
        });
        if (res.ok) {
          const label = res.username ? `@${res.username}` : res.first_name || "Bot";
          const extra = res.first_name && res.username ? ` (${res.first_name})` : "";
          setValidateFeedback(`Verified successfully: ${label}${extra}`, "ok");
          showToast(`Telegram bot verified: ${label}`, "ok");
        } else {
          const msg = res.error || "Token validation failed.";
          setValidateFeedback(msg, "error");
          showToast(msg, "error");
        }
      } catch (err) {
        setValidateFeedback(err.message, "error");
        showToast(`Validation error: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "Verify Token";
      }
    });

    // Clear Saved Bot Token (with native <dialog> confirmation)
    $("btn-clear-token").addEventListener("click", async () => {
      const confirmed = await confirmWithDialog($("dialog-clear-token"));
      if (!confirmed) return;

      const btn = $("btn-clear-token");
      btn.disabled = true;
      try {
        await apiRequest("/api/config", {
          method: "PUT",
          body: { telegram: { clear_token: true } },
        });
        $("input-bot-token").value = "";
        setValidateFeedback("", "ok");
        await refreshAll({ silent: true, forceConfig: true });
        showToast("Saved Telegram bot token removed.", "ok");
      } catch (err) {
        showToast(`Could not clear token: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
      }
    });

    // Detect Chat IDs
    $("btn-detect-chat").addEventListener("click", async () => {
      const btn = $("btn-detect-chat");
      const typedToken = $("input-bot-token").value.trim();
      btn.disabled = true;
      btn.textContent = "Detecting…";

      try {
        const payload = typedToken ? { bot_token: typedToken } : {};
        const res = await apiRequest("/api/telegram/detect-chat", {
          method: "POST",
          body: payload,
        });
        if (!res.ok) {
          showToast(res.error || "Failed to detect chats.", "error");
          return;
        }
        const chats = Array.isArray(res.chats) ? res.chats : [];
        if (chats.length === 0) {
          $("detected-chats").hidden = true;
          showToast("No recent messages found. Send /start to your bot in Telegram, then try again.", "warning", 6500);
        } else {
          renderDetectedChats(chats);
          showToast(`Found ${chats.length} recent Telegram chat${chats.length === 1 ? "" : "s"}. Click one to add it.`, "ok");
        }
      } catch (err) {
        showToast(`Chat detection failed: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "Detect Chat ID";
      }
    });

    $("btn-dismiss-detected").addEventListener("click", () => {
      $("detected-chats").hidden = true;
    });

    // Save Telegram Settings
    $("form-telegram").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("btn-save-telegram");
      const typedToken = $("input-bot-token").value.trim();
      const chatIds = parseChatIdsInput();
      const enableCommands = $("input-enable-commands").checked;

      const telegramPayload = {
        chat_ids: chatIds,
        enable_commands: enableCommands,
      };
      if (typedToken) {
        telegramPayload.bot_token = typedToken;
      }

      btn.disabled = true;
      btn.textContent = "Saving…";
      try {
        await apiRequest("/api/config", {
          method: "PUT",
          body: { telegram: telegramPayload },
        });
        $("input-bot-token").value = "";
        state.dirtyTelegramForm = false;
        await refreshAll({ silent: true, forceConfig: true });
        showToast("Telegram settings saved.", "ok");
      } catch (err) {
        showToast(`Failed to save Telegram settings: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "Save Telegram Settings";
      }
    });

    // Send Test Alert
    $("btn-test-telegram").addEventListener("click", async () => {
      const btn = $("btn-test-telegram");
      const typedToken = $("input-bot-token").value.trim();
      const chatIds = parseChatIdsInput();

      const payload = {};
      if (typedToken) payload.bot_token = typedToken;
      if (chatIds.length > 0) payload.chat_ids = chatIds;

      btn.disabled = true;
      const labelSpan = btn.querySelector("span");
      if (labelSpan) labelSpan.textContent = "Sending…";

      try {
        const res = await apiRequest("/api/telegram/test", {
          method: "POST",
          body: payload,
        });
        if (res.ok) {
          const count = Array.isArray(res.results) ? res.results.length : chatIds.length || 1;
          showToast(`Test alert delivered to ${count} chat${count === 1 ? "" : "s"}!`, "ok");
        } else {
          showToast(res.error || "Test alert failed to send.", "error", 6500);
        }
      } catch (err) {
        showToast(`Test alert error: ${err.message}`, "error", 6500);
      } finally {
        btn.disabled = false;
        if (labelSpan) labelSpan.textContent = "Send Test Alert";
      }
    });

    // Save Global Settings
    $("form-global").addEventListener("submit", async (e) => {
      e.preventDefault();
      const deviceName = $("input-device-name").value.trim();
      const checkInterval = Number($("input-check-interval").value);
      const cooldown = Number($("input-cooldown").value);
      const notifyRecovery = $("input-notify-recovery").checked;
      const notifyStartup = $("input-notify-startup").checked;

      if (!Number.isFinite(checkInterval) || checkInterval < 5 || checkInterval > 3600) {
        showToast("Check Interval must be between 5 and 3600 seconds.", "error");
        $("input-check-interval").focus();
        return;
      }
      if (!Number.isFinite(cooldown) || cooldown < 0 || cooldown > 86400) {
        showToast("Alert Cooldown must be between 0 and 86400 seconds.", "error");
        $("input-cooldown").focus();
        return;
      }

      const btn = $("btn-save-global");
      btn.disabled = true;
      btn.textContent = "Saving…";
      try {
        await apiRequest("/api/config", {
          method: "PUT",
          body: {
            ...(deviceName ? { device_name: deviceName } : {}),
            global_settings: {
              check_interval_seconds: Math.round(checkInterval),
              default_cooldown_seconds: Math.round(cooldown),
              notify_recovery: notifyRecovery,
              notify_startup: notifyStartup,
            },
          },
        });
        state.dirtyGlobalForm = false;
        await refreshAll({ silent: true, forceConfig: true });
        showToast("Global settings saved.", "ok");
      } catch (err) {
        showToast(`Failed to save global settings: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "Save Global Settings";
      }
    });

    // Alert History Filters & Clear History (<dialog> confirmation)
    $("alerts-filter-severity").addEventListener("change", (e) => {
      state.alertSeverityFilter = e.target.value;
      renderAlerts();
    });

    $("alerts-filter-query").addEventListener("input", (e) => {
      state.alertSearchQuery = e.target.value;
      renderAlerts();
    });

    $("btn-clear-alerts").addEventListener("click", async () => {
      const confirmed = await confirmWithDialog($("dialog-clear-alerts"));
      if (!confirmed) return;

      const btn = $("btn-clear-alerts");
      btn.disabled = true;
      try {
        await apiRequest("/api/alerts", { method: "DELETE" });
        state.alerts = [];
        renderAlerts();
        showToast("Alert history cleared.", "ok");
      } catch (err) {
        showToast(`Could not clear alerts: ${err.message}`, "error");
      } finally {
        btn.disabled = state.alerts.length === 0;
      }
    });
  }

  /* =========================================================================
     Bootstrap
     ========================================================================= */
  document.addEventListener("DOMContentLoaded", () => {
    initThemeToggle();
    initDialogLightDismissFallback();
    initTabs();
    bindEvents();
    refreshAll({ silent: false, forceConfig: true });
    startAutoRefresh();
  });
})();
