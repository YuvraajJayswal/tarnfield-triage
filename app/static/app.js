(function () {
  "use strict";

  const NOTIF_KIND_LABELS = {
    BATCH_DIGEST: "Daily Assignment Digest",
    FILE_ASSIGNED: "Submission Assigned",
    FILE_ESCALATED: "Escalated / Returned",
    BROKER_REMINDER: "Broker Follow-Up Reminder",
    CLOSED_INCOMPLETE: "Closed — Missing Info",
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

  // Show "waking up" overlay if a navigation/action takes > 3s (Render Free cold start).
  let wakeTimer = null;
  function showWakeLater() {
    clearTimeout(wakeTimer);
    wakeTimer = setTimeout(() => {
      const el = document.getElementById("waking-overlay");
      if (el) el.classList.add("show");
    }, 3000);
  }
  function hideWake() {
    clearTimeout(wakeTimer);
    const el = document.getElementById("waking-overlay");
    if (el) el.classList.remove("show");
  }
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
    }
    showWakeLater();
  });
  window.addEventListener("pageshow", () => hideWake());

  // Notification bell polling (every 30s, vanilla JS, no websockets).
  const bellBtn = document.getElementById("bell-btn");
  const bellDropdown = document.getElementById("bell-dropdown");
  const bellBadge = document.getElementById("bell-badge");
  const bellList = document.getElementById("bell-list");

  async function refreshUnreadCount() {
    if (!bellBadge) return;
    try {
      const resp = await fetch("/api/notifications/unread-count", { credentials: "same-origin" });
      if (!resp.ok) return;
      const data = await resp.json();
      const count = Number(data.unread_count || 0);
      bellBadge.textContent = String(count);
      bellBadge.style.display = count > 0 ? "inline-block" : "none";
    } catch (_err) {
      // Ignore transient poll failure
    }
  }

  async function loadLatestNotifications() {
    if (!bellList) return;
    try {
      const resp = await fetch("/api/notifications/latest", { credentials: "same-origin" });
      if (!resp.ok) return;
      const data = await resp.json();
      const items = data.items || [];
      if (!items.length) {
        bellList.innerHTML = '<div class="bell-dd-item"><span class="muted">You are all caught up — no notifications yet.</span></div>';
        return;
      }
      bellList.innerHTML = items
        .map((n) => {
          const kindLabel = NOTIF_KIND_LABELS[n.kind] || "Notification";
          const when = (n.created_at || "").slice(0, 16).replace("T", " ");
          return (
            `<a class="bell-dd-item ${n.read_at ? "" : "unread"}" href="${escapeHtml(n.link || "/notifications")}">` +
            `<strong>${escapeHtml(n.title)}</strong>` +
            `<small>${escapeHtml(kindLabel)} &middot; ${escapeHtml(when)} UTC</small>` +
            `</a>`
          );
        })
        .join("");
    } catch (_err) {
      bellList.innerHTML = '<div class="bell-dd-item"><span class="muted">Unable to load notifications right now.</span></div>';
    }
  }

  if (bellBtn && bellDropdown) {
    bellBtn.addEventListener("click", async (ev) => {
      ev.stopPropagation();
      const willOpen = !bellDropdown.classList.contains("open");
      bellDropdown.classList.toggle("open", willOpen);
      if (willOpen) await loadLatestNotifications();
    });
    document.addEventListener("click", () => bellDropdown.classList.remove("open"));
    bellDropdown.addEventListener("click", (ev) => ev.stopPropagation());
    refreshUnreadCount();
    setInterval(refreshUnreadCount, 30000);
  }

  // Expose helper for inline fetch forms (CSRF header).
  window.tarnfieldFetch = async function (url, options) {
    const opts = Object.assign({ credentials: "same-origin" }, options || {});
    const headers = Object.assign({}, opts.headers || {});
    if (opts.method && opts.method.toUpperCase() !== "GET") {
      headers["X-CSRF-Token"] = getCookie("tarnfield_csrf");
    }
    opts.headers = headers;
    showWakeLater();
    try {
      return await fetch(url, opts);
    } finally {
      hideWake();
    }
  };
})();
