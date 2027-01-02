(function () {
  "use strict";

  const NOTIF_KIND_LABELS = {
    BATCH_DIGEST: "Intake digest",
    FILE_ASSIGNED: "Assigned to you",
    FILE_ESCALATED: "Escalated",
    BROKER_REMINDER: "Broker follow-up",
    CLOSED_INCOMPLETE: "Closed (incomplete)",
  };

  function getCookie(name) {
    const match = document.cookie.match(new RegExp("(?:^|; )" + name + "=([^;]*)"));
    return match ? decodeURIComponent(match[1]) : "";
  }

  function escapeHtml(str) {
    const div = document.createElement("div");
    div.textContent = str == null ? "" : String(str);
    return div.innerHTML;
  }

  function cleanNotifTitle(raw) {
    let s = String(raw || "Notification").trim();
    s = s.replace(/^\[Tarnfield (?:Underwriting|Commercial Insurance)\]\s*/i, "");
    s = s.replace(/\s*-\s*Batch\s+\d{4}-\d{2}-\d{2}$/, "");
    s = s.replace(/(\d+)\s+new\s+submission\(s\)\s+assigned/i, (_, n) =>
      n === "1" ? "1 new submission assigned" : n + " new submissions assigned"
    );
    s = s.replace(/^File assigned:\s*/i, "Assigned: ");
    s = s.replace(/^File escalated\/returned:\s*/i, "Escalated: ");
    return s;
  }

  function getWorkspaceTz() {
    const tz = (document.body && document.body.getAttribute("data-workspace-tz")) || "";
    return tz.trim() || "Asia/Kolkata";
  }

  // Format UTC ISO timestamp in the Admin-configured workspace timezone (never hardcoded GMT/UTC).
  function formatLocalTime(isoStr) {
    if (!isoStr) return "—";
    const d = new Date(isoStr);
    if (isNaN(d.getTime())) return isoStr;
    const tz = getWorkspaceTz();
    try {
      const datePart = new Intl.DateTimeFormat("en-GB", {
        day: "numeric",
        month: "short",
        timeZone: tz,
      }).format(d);
      const timePart = new Intl.DateTimeFormat("en-US", {
        hour: "numeric",
        minute: "2-digit",
        hour12: true,
        timeZone: tz,
      }).format(d);
      return `${datePart}, ${timePart}`;
    } catch (_e) {
      return d.toLocaleString();
    }
  }

  function applyLocalTimes(root) {
    const tz = getWorkspaceTz();
    (root || document).querySelectorAll("[data-utc-time]").forEach((el) => {
      const iso = el.getAttribute("data-utc-time");
      if (iso) {
        el.textContent = formatLocalTime(iso);
        el.setAttribute("title", "Timezone: " + tz);
      }
    });
  }

  // Toast notifications
  function showToast(message, kind) {
    if (!message) return;
    let stack = document.getElementById("toast-stack");
    if (!stack) {
      stack = document.createElement("div");
      stack.id = "toast-stack";
      stack.className = "toast-stack";
      document.body.appendChild(stack);
    }
    const toast = document.createElement("div");
    toast.className = "toast " + (kind === "err" ? "toast-err" : kind === "ok" ? "toast-ok" : "");
    toast.setAttribute("role", "status");
    toast.textContent = message;
    stack.appendChild(toast);
    setTimeout(() => {
      toast.style.opacity = "0";
      toast.style.transition = "opacity 0.25s ease";
      setTimeout(() => toast.remove(), 260);
    }, 4500);
  }
  window.tarnfieldToast = showToast;

  // Modern thin top progress bar loader + 60s Retry button
  let slowTimer = null;
  let retryTimer = null;
  function startLoader(labelText) {
    const bar = document.getElementById("top-loader");
    const status = document.getElementById("loader-status");
    const statusText = document.getElementById("loader-status-text");
    const retryBtn = document.getElementById("loader-retry-btn");
    if (bar) bar.classList.add("active");
    if (retryBtn) retryBtn.style.display = "none";
    if (statusText) {
      statusText.textContent = labelText || "Loading your workspace. This can take up to a minute the first time.";
    }
    clearTimeout(slowTimer);
    clearTimeout(retryTimer);
    slowTimer = setTimeout(() => {
      if (status) status.classList.add("show");
    }, 3000);
    retryTimer = setTimeout(() => {
      if (retryBtn) retryBtn.style.display = "inline-flex";
    }, 60000);
  }
  function stopLoader() {
    clearTimeout(slowTimer);
    clearTimeout(retryTimer);
    const bar = document.getElementById("top-loader");
    const status = document.getElementById("loader-status");
    if (bar) bar.classList.remove("active");
    if (status) status.classList.remove("show");
  }
  window.tarnfieldStartLoader = startLoader;
  window.tarnfieldStopLoader = stopLoader;

  let navSkelTimer = null;
  function showNavigationLoader() {
    startLoader("Loading page…");
    clearTimeout(navSkelTimer);
    navSkelTimer = setTimeout(() => {
      const skel = document.getElementById("page-skeleton");
      if (skel) {
        document.body.classList.add("nav-loading");
        skel.classList.add("show");
      }
    }, 120);
  }
  function resetNavigationLoader() {
    clearTimeout(navSkelTimer);
    document.body.classList.remove("nav-loading");
    const skel = document.getElementById("page-skeleton");
    if (skel) skel.classList.remove("show");
    stopLoader();
  }
  window.tarnfieldNavLoader = showNavigationLoader;

  // Trigger loader when clicking internal navigation links (sidebar, tabs, KPIs, pagination)
  document.addEventListener("click", (ev) => {
    const link = ev.target && ev.target.closest ? ev.target.closest("a[href]") : null;
    if (!link) return;
    if (ev.defaultPrevented || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey || ev.button !== 0) return;
    if (link.hasAttribute("download") || link.getAttribute("target") === "_blank") return;
    const rawHref = link.getAttribute("href") || "";
    if (!rawHref || rawHref.startsWith("#") || rawHref.startsWith("javascript:") || rawHref.startsWith("mailto:")) return;
    if (rawHref.startsWith("/api/")) return; // file downloads / exports stay on current page
    try {
      const url = new URL(link.href, window.location.href);
      if (url.origin !== window.location.origin) return;
      if (url.pathname === window.location.pathname && url.search === window.location.search && url.hash) return;
      showNavigationLoader();
    } catch (_e) {
      // ignore invalid url
    }
  });

  // CSRF hidden input injection for POST forms + loader start
  document.addEventListener("submit", (ev) => {
    const form = ev.target;
    if (form && form.tagName === "FORM" && (form.method || "").toUpperCase() === "POST") {
      if (!form.querySelector('input[name="csrf_token"]')) {
        const csrf = getCookie("tarnfield_csrf");
        if (csrf) {
          const inp = document.createElement("input");
          inp.type = "hidden";
          inp.name = "csrf_token";
          inp.value = csrf;
          form.appendChild(inp);
        }
      }
      if (!form.hasAttribute("data-no-loader")) {
        startLoader(form.getAttribute("data-loader-text") || undefined);
      }
    } else if (form && form.tagName === "FORM" && !form.hasAttribute("data-no-loader")) {
      showNavigationLoader();
    }
  });
  window.addEventListener("pageshow", () => resetNavigationLoader());

  // Helper for inline fetch calls (CSRF header + loader)
  window.tarnfieldFetch = async function (url, options) {
    const opts = Object.assign({ credentials: "same-origin" }, options || {});
    const headers = Object.assign({}, opts.headers || {});
    if (opts.method && opts.method.toUpperCase() !== "GET") {
      headers["X-CSRF-Token"] = getCookie("tarnfield_csrf");
    }
    opts.headers = headers;
    startLoader();
    try {
      return await fetch(url, opts);
    } finally {
      stopLoader();
    }
  };

  // Mobile sidebar drawer
  const sidebar = document.getElementById("sidebar");
  const sidebarBackdrop = document.getElementById("sidebar-backdrop");
  const mobileMenuBtn = document.getElementById("mobile-menu-btn");
  function closeSidebar() {
    if (sidebar) sidebar.classList.remove("open");
    if (sidebarBackdrop) sidebarBackdrop.classList.remove("open");
  }
  if (mobileMenuBtn && sidebar && sidebarBackdrop) {
    mobileMenuBtn.addEventListener("click", () => {
      sidebar.classList.toggle("open");
      sidebarBackdrop.classList.toggle("open");
    });
    sidebarBackdrop.addEventListener("click", closeSidebar);
  }

  // Dropdown menus (Bell & User menu)
  const bellBtn = document.getElementById("bell-btn");
  const bellPanel = document.getElementById("bell-panel");
  const bellCount = document.getElementById("bell-count");
  const bellSidebarBadge = document.getElementById("sidebar-unread-badge");
  const bellList = document.getElementById("bell-list");
  const markAllBtn = document.getElementById("bell-mark-all");

  const userBtn = document.getElementById("user-menu-btn");
  const userPanel = document.getElementById("user-menu-panel");

  function closeDropdowns() {
    if (bellPanel) bellPanel.classList.remove("open");
    if (userPanel) userPanel.classList.remove("open");
  }
  document.addEventListener("click", closeDropdowns);

  function setUnreadBadges(count) {
    const c = Number(count || 0);
    if (bellCount) {
      bellCount.textContent = String(c);
      bellCount.style.display = c > 0 ? "inline-block" : "none";
    }
    if (bellSidebarBadge) {
      bellSidebarBadge.textContent = String(c);
      bellSidebarBadge.style.display = c > 0 ? "inline-block" : "none";
    }
  }

  async function refreshUnreadCount() {
    if (!bellCount && !bellSidebarBadge) return;
    try {
      const resp = await fetch("/api/notifications/unread-count", { credentials: "same-origin" });
      if (resp.status === 401) {
        window.location.href = "/login?err=" + encodeURIComponent("Your session has expired. Please sign in again.");
        return;
      }
      if (!resp.ok) return;
      const data = await resp.json();
      setUnreadBadges(data.unread_count);
    } catch (_err) {
      // Ignore transient failure
    }
  }

  async function loadLatestNotifications() {
    if (!bellList) return;
    try {
      const resp = await fetch("/api/notifications/latest", { credentials: "same-origin" });
      if (resp.status === 401) {
        window.location.href = "/login?err=" + encodeURIComponent("Your session has expired. Please sign in again.");
        return;
      }
      if (!resp.ok) return;
      const data = await resp.json();
      const items = (data.items || []).slice(0, 5);
      if (!items.length) {
        bellList.innerHTML = '<div class="dd-item"><span class="muted">You are all caught up.</span></div>';
        return;
      }
      bellList.innerHTML = items
        .map((n) => {
          const kindLabel = NOTIF_KIND_LABELS[n.kind] || "Notification";
          const when = formatLocalTime(n.created_at);
          return (
            `<a class="dd-item ${n.read_at ? "" : "unread"}" href="${escapeHtml(n.link || "/notifications")}">` +
            `<strong>${escapeHtml(cleanNotifTitle(n.title))}</strong>` +
            `<small>${escapeHtml(kindLabel)} &middot; ${escapeHtml(when)}</small>` +
            `</a>`
          );
        })
        .join("");
    } catch (_err) {
      bellList.innerHTML = '<div class="dd-item"><span class="muted">Unable to load notifications right now.</span></div>';
    }
  }

  if (bellBtn && bellPanel) {
    bellBtn.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      const willOpen = !bellPanel.classList.contains("open");
      closeDropdowns();
      bellPanel.classList.toggle("open", willOpen);
      if (willOpen) await loadLatestNotifications();
    });
    bellPanel.addEventListener("click", (ev) => ev.stopPropagation());
    if (markAllBtn) {
      markAllBtn.addEventListener("click", async () => {
        const r = await window.tarnfieldFetch("/api/notifications/read-all", { method: "POST" });
        if (r.ok) {
          setUnreadBadges(0);
          await loadLatestNotifications();
          showToast("All notifications marked as read.", "ok");
        }
      });
    }
    refreshUnreadCount();
    setInterval(refreshUnreadCount, 30000);
  }

  if (userBtn && userPanel) {
    userBtn.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const willOpen = !userPanel.classList.contains("open");
      closeDropdowns();
      userPanel.classList.toggle("open", willOpen);
    });
    userPanel.addEventListener("click", (ev) => ev.stopPropagation());
  }

  // Slide-out drawer helpers
  function openDrawer(drawerId) {
    const drawer = document.getElementById(drawerId);
    const backdrop = document.getElementById("drawer-backdrop");
    if (!drawer) return;
    document.querySelectorAll(".drawer.open").forEach((d) => d.classList.remove("open"));
    if (backdrop) backdrop.classList.add("open");
    drawer.classList.add("open");
  }
  function closeDrawers() {
    document.querySelectorAll(".drawer.open").forEach((d) => d.classList.remove("open"));
    const backdrop = document.getElementById("drawer-backdrop");
    if (backdrop) backdrop.classList.remove("open");
  }
  window.openDrawer = openDrawer;
  window.closeDrawers = closeDrawers;

  document.addEventListener("click", (ev) => {
    if (ev.target && (ev.target.id === "drawer-backdrop" || ev.target.closest("[data-close-drawer]"))) {
      closeDrawers();
    }
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      closeDrawers();
      closeDropdowns();
      closeSidebar();
    }
  });

  // Initial pass
  document.addEventListener("DOMContentLoaded", () => {
    applyLocalTimes(document);

    // Show toast from server-rendered ?msg= or data-toast attributes
    const toastEl = document.getElementById("initial-toast");
    if (toastEl && toastEl.getAttribute("data-message")) {
      showToast(toastEl.getAttribute("data-message"), toastEl.getAttribute("data-kind") || "ok");
    }

    // Retry button on slow loader
    const retryBtn = document.getElementById("loader-retry-btn");
    if (retryBtn) {
      retryBtn.addEventListener("click", () => window.location.reload());
    }

    // Auto-clickable rows
    document.querySelectorAll("tr[data-href]").forEach((row) => {
      row.addEventListener("click", (ev) => {
        if (ev.target.closest("a, button, input, select, textarea, form")) return;
        const href = row.getAttribute("data-href");
        if (href) {
          showNavigationLoader();
          window.location.href = href;
        }
      });
    });

    // Collapsible message toggle (Outbox)
    document.querySelectorAll("[data-toggle-body]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = document.getElementById(btn.getAttribute("data-toggle-body"));
        if (!target) return;
        const hidden = target.style.display === "none";
        target.style.display = hidden ? "block" : "none";
        btn.textContent = hidden ? "Hide message" : "Show message";
      });
    });
  });

  window.formatLocalTime = formatLocalTime;
  window.applyLocalTimes = applyLocalTimes;
})();
