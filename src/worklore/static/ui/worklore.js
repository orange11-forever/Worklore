(() => {
  "use strict";

  const VALID_THEMES = new Set(["light", "dark", "system"]);
  const scope = document.body.dataset.contextScope;
  const version = Number(document.body.dataset.contextVersion);
  const CHANNEL_NAME = scope ? `worklore:${scope}` : "worklore";
  const channel = typeof BroadcastChannel !== "undefined" ? new BroadcastChannel(CHANNEL_NAME) : null;
  let tabStale = false;
  let swapController = null;
  let lastPathSearch = window.location.pathname + window.location.search;

  function announce(text) {
    const live = document.getElementById("wl-live");
    if (!live || !text) return;
    live.textContent = "";
    window.setTimeout(() => {
      live.textContent = text;
    }, 20);
  }

  /* ── 1. Partial swap ─────────────────────────────────────── */
  function focusRegion(target) {
    const heading = target.querySelector("h1, h2, [data-focus]") || target;
    if (!heading.hasAttribute("tabindex")) heading.setAttribute("tabindex", "-1");
    heading.focus({ preventScroll: false });
    return heading.textContent ? heading.textContent.trim() : "";
  }

  async function swap(url, targetSelector, options = {}) {
    const { method = "GET", body = null, push = true } = options;
    const target = document.querySelector(targetSelector);
    if (!target) {
      window.location.assign(url);
      return false;
    }

    if (push && !window.history.state) {
      window.history.replaceState({ wlSwapTarget: targetSelector }, "", window.location.href);
    }

    if (swapController) swapController.abort();
    const controller = new AbortController();
    swapController = controller;

    const busyTimer = window.setTimeout(() => {
      target.setAttribute("aria-busy", "true");
      target.classList.add("wl-loading");
    }, 300);

    try {
      const res = await fetch(url, {
        method,
        body,
        headers: { "X-Worklore-Partial": "1" },
        credentials: "same-origin",
        signal: controller.signal,
      });
      if (!res.ok) {
        window.location.assign(res.url || url);
        return false;
      }
      const html = await res.text();
      const vary = (res.headers.get("vary") || "").toLowerCase();
      const head = html.trimStart().toLowerCase();
      if (!vary.includes("x-worklore-partial") || head.startsWith("<!doctype") || head.startsWith("<html")) {
        window.location.assign(res.url || url);
        return false;
      }
      if (swapController !== controller) return false;
      target.innerHTML = html;
      const finalUrl = res.url || url;
      if (push) {
        window.history.pushState({ wlSwapTarget: targetSelector }, "", finalUrl);
      }
      lastPathSearch = window.location.pathname + window.location.search;
      const title = focusRegion(target);
      if (title) announce(title);
      return true;
    } catch (err) {
      if (err && err.name === "AbortError") return false;
      window.location.assign(url);
      return false;
    } finally {
      window.clearTimeout(busyTimer);
      if (swapController === controller) {
        swapController = null;
        target.removeAttribute("aria-busy");
        target.classList.remove("wl-loading");
      }
    }
  }

  document.addEventListener("click", (event) => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return;
    }
    const link = event.target.closest("a[data-swap]");
    if (!link || !link.href) return;
    event.preventDefault();
    swap(link.href, link.dataset.swap);
  });

  window.addEventListener("popstate", (event) => {
    const currentPathSearch = window.location.pathname + window.location.search;
    if (currentPathSearch === lastPathSearch) return;
    lastPathSearch = currentPathSearch;
    const selector = event.state && event.state.wlSwapTarget;
    if (selector && document.querySelector(selector)) {
      swap(window.location.href, selector, { push: false });
    } else if (event.state && event.state.wlSwapTarget) {
      window.location.reload();
    }
  });

  /* ── 2. Sidebar mobile drawer & desktop collapse ─────────── */
  const root = document.documentElement;
  const backdrop = document.querySelector("[data-sidebar-backdrop]");
  const toggleBtn = document.querySelector("[data-sidebar-toggle]");
  const collapseBtn = document.querySelector("[data-sidebar-collapse]");

  function setDrawerOpen(open) {
    if (open) {
      root.dataset.sidebar = "open";
    } else if (root.dataset.sidebar === "open") {
      delete root.dataset.sidebar;
    }
    if (backdrop) backdrop.hidden = !open;
    if (toggleBtn) toggleBtn.setAttribute("aria-expanded", open ? "true" : "false");
  }

  const desktop = window.matchMedia("(min-width: 961px)");
  const mobile = window.matchMedia("(max-width: 640px)");
  function setDesktopCollapsed(collapsed) {
    if (collapsed) root.dataset.sidebar = "collapsed";
    else delete root.dataset.sidebar;
    if (collapseBtn) {
      collapseBtn.setAttribute("aria-expanded", String(!collapsed));
      collapseBtn.setAttribute("aria-label", collapsed ? "展开侧栏" : "折叠侧栏");
    }
  }

  function syncSidebar() {
    let collapsed = false;
    try {
      collapsed = window.localStorage.getItem("wl:sidebar-collapsed") === "1";
    } catch {}
    setDrawerOpen(false);
    setDesktopCollapsed(desktop.matches && collapsed);
  }
  syncSidebar();
  desktop.addEventListener("change", syncSidebar);
  mobile.addEventListener("change", syncSidebar);

  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => setDrawerOpen(root.dataset.sidebar !== "open"));
  }
  if (backdrop) {
    backdrop.addEventListener("click", () => setDrawerOpen(false));
  }
  if (collapseBtn) {
    collapseBtn.addEventListener("click", () => {
      const nextCollapsed = root.dataset.sidebar !== "collapsed";
      setDesktopCollapsed(nextCollapsed);
      try {
        window.localStorage.setItem("wl:sidebar-collapsed", nextCollapsed ? "1" : "0");
      } catch {}
    });
  }

  /* ── 3. Theme switching ──────────────────────────────────── */
  function applyTheme(theme) {
    if (!VALID_THEMES.has(theme)) return;
    root.dataset.theme = theme;
    document.cookie = `wl_theme=${theme}; Path=/; Max-Age=31536000; SameSite=Lax`;
    document.querySelectorAll("form[data-theme-menu] button[name='theme']").forEach((btn) => {
      const active = btn.value === theme;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-pressed", active ? "true" : "false");
    });
    const menu = document.querySelector("form[data-theme-menu]")?.closest("details");
    if (menu) menu.open = false;
    announce("已切换主题");
  }

  /* ── 4. Cross-tab organization staleness ─────────────────── */
  function markTabStale(orgName) {
    tabStale = true;
    const banner = document.querySelector("[data-stale-banner]");
    if (banner) {
      const text = banner.querySelector("[data-stale-text]");
      if (text && orgName) {
        text.textContent = `你已在其他标签页切换到「${orgName}」，这个页面已过期。`;
      }
      banner.hidden = false;
    }
    document.querySelectorAll("[data-write], form[data-org-switch] button").forEach((el) => {
      el.disabled = true;
      el.setAttribute("aria-disabled", "true");
    });
    announce("组织已切换，当前页面已过期");
  }

  if (channel && scope) {
    // Only a server-rendered page can confirm a switch. This also covers
    // creating/joining an organization and returning to the original one.
    const report = (probe) => channel.postMessage({ type: "context", version, probe });
    channel.addEventListener("message", ({ data }) => {
      if (data?.type !== "context") return;
      if (data.version > version && !tabStale) markTabStale();
      if (data.probe && data.version < version) report(false);
    });
    window.addEventListener("pageshow", () => report(true));
  } else if (channel) {
    channel.addEventListener("message", (event) => {
      const data = event.data;
      if (!data || data.type !== "org-switched") return;
      const myOrgId = document.body.dataset.orgId || "";
      if (!myOrgId || (data.orgId && data.orgId === myOrgId)) return;
      markTabStale(data.orgName || "");
    });
  }

  /* ── 5. Form handling: theme, org switch, swap, guard ────── */
  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement)) return;
    const submitter = event.submitter;

    if (form.matches("form[data-theme-menu]")) {
      event.preventDefault();
      if (submitter && submitter.value) applyTheme(submitter.value);
      return;
    }

    if (form.dataset.wlSubmitting === "1" || (tabStale && form.method === "post")) {
      event.preventDefault();
      return;
    }

    if (!scope && form.matches("form[data-org-switch]") && channel) {
      const orgId = submitter && "value" in submitter ? submitter.value : "";
      const orgName = submitter && submitter.dataset ? submitter.dataset.orgName || "" : "";
      const myOrgId = document.body.dataset.orgId || "";
      if (orgId && orgId !== myOrgId) {
        channel.postMessage({ type: "org-switched", orgId, orgName });
      }
    }

    form.dataset.wlSubmitting = "1";
    const submitButtons = Array.from(
      form.querySelectorAll("button[type='submit'], input[type='submit'], button:not([type])")
    ).filter((btn) => !btn.disabled);
    window.setTimeout(() => {
      submitButtons.forEach((btn) => {
        btn.disabled = true;
      });
    }, 0);

    if (form.matches("form[data-swap]")) {
      event.preventDefault();
      const method = (form.getAttribute("method") || "GET").toUpperCase();
      const action = form.getAttribute("action") || window.location.href;
      const fd = new FormData(form);
      if (submitter && submitter.name) fd.append(submitter.name, submitter.value);
      let url = action;
      let body = null;
      if (method === "GET") {
        const u = new URL(action, window.location.origin);
        u.search = new URLSearchParams(fd).toString();
        url = u.toString();
      } else {
        body = fd;
      }
      swap(url, form.dataset.swap, { method, body }).finally(() => {
        delete form.dataset.wlSubmitting;
        submitButtons.forEach((btn) => {
          if (tabStale && btn.hasAttribute("data-write")) return;
          btn.disabled = false;
        });
      });
    }
  });

  /* ── 6. Logout & copy buttons ────────────────────────────── */
  const issuedInvite = document.getElementById("invite-token");
  if (issuedInvite) {
    window.addEventListener("pagehide", () => {
      issuedInvite.value = "";
      issuedInvite.removeAttribute("value");
    });
    window.addEventListener("pageshow", (event) => {
      if (event.persisted) window.location.replace("/invitations");
    });
  }

  document.addEventListener("click", async (event) => {
    const logoutBtn = event.target.closest("button[data-logout]");
    if (logoutBtn) {
      const token = document.querySelector("meta[name='csrf-token']")?.content || "";
      const errEl = document.getElementById("session-error");
      logoutBtn.disabled = true;
      if (errEl) errEl.hidden = true;
      try {
        const res = await fetch("/session", {
          method: "DELETE",
          headers: { "X-CSRF-Token": token, "X-Context-Version": String(version) },
          credentials: "same-origin",
        });
        if (res.status !== 204 && res.status !== 401) throw new Error("Logout failed");
        window.location.replace("/");
      } catch {
        if (errEl) {
          errEl.textContent = "退出失败，请刷新后重试。";
          errEl.hidden = false;
        }
        announce("退出失败，请刷新后重试");
        logoutBtn.disabled = false;
      }
      return;
    }

    const targetBtn = event.target.closest("button[data-copy-target]");
    if (targetBtn) {
      const input = document.getElementById(targetBtn.dataset.copyTarget);
      if (!(input instanceof HTMLInputElement)) return;
      try {
        await navigator.clipboard.writeText(input.value);
        targetBtn.textContent = "已复制";
        announce("已复制");
      } catch {
        input.select();
        targetBtn.textContent = "请手动复制";
        announce("已选中，请手动复制");
      }
      return;
    }
    const copyBtn = event.target.closest("button[data-copy]");
    if (copyBtn && navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(copyBtn.dataset.copy || "").then(() => announce("已复制")).catch(() => {});
    }
  });

  /* ── 7. Quick Jump (Ctrl K) & global shortcuts ───────────── */
  const jumpDialog = document.getElementById("wl-jump");
  const jumpInput = jumpDialog ? jumpDialog.querySelector("input[name='q']") : null;
  const jumpResults = jumpDialog ? jumpDialog.querySelector("[data-jump-results]") : null;
  let jumpItems = [];
  let jumpIndex = 0;

  function collectJumpItems() {
    const items = [];
    document.querySelectorAll(".wl-sidebar a[href]").forEach((a) => {
      const label = a.textContent.replace(/\s+/g, " ").trim();
      const href = a.getAttribute("href");
      if (label && href) items.push({ label, run: () => window.location.assign(href) });
    });
    items.push(
      { label: "切换浅色主题", run: () => applyTheme("light") },
      { label: "切换深色主题", run: () => applyTheme("dark") },
      { label: "跟随系统主题", run: () => applyTheme("system") }
    );
    return items;
  }

  function renderJumpList(query) {
    if (!jumpResults) return;
    const q = (query || "").trim().toLowerCase();
    const filtered = jumpItems.filter((item) => !q || item.label.toLowerCase().includes(q));
    jumpResults.textContent = "";
    jumpIndex = 0;
    if (!filtered.length) {
      const empty = document.createElement("p");
      empty.className = "wl-muted";
      empty.textContent = "没有匹配项";
      jumpResults.appendChild(empty);
      return;
    }
    filtered.forEach((item, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "wl-menu__item";
      btn.setAttribute("role", "option");
      btn.setAttribute("aria-selected", idx === 0 ? "true" : "false");
      btn.textContent = item.label;
      btn.addEventListener("click", () => {
        if (jumpDialog && jumpDialog.open) jumpDialog.close();
        item.run();
      });
      jumpResults.appendChild(btn);
    });
  }

  function openJump() {
    if (!jumpDialog) return;
    jumpItems = collectJumpItems();
    if (jumpInput) jumpInput.value = "";
    renderJumpList("");
    if (!jumpDialog.open) jumpDialog.showModal();
    if (jumpInput) jumpInput.focus();
  }

  if (jumpInput) {
    jumpInput.addEventListener("input", () => renderJumpList(jumpInput.value));
    jumpInput.addEventListener("keydown", (event) => {
      if (!jumpResults) return;
      const options = Array.from(jumpResults.querySelectorAll("button[role='option']"));
      if (!options.length) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        jumpIndex = (jumpIndex + (event.key === "ArrowDown" ? 1 : -1) + options.length) % options.length;
        options.forEach((opt, i) => opt.setAttribute("aria-selected", i === jumpIndex ? "true" : "false"));
        options[jumpIndex]?.scrollIntoView({ block: "nearest" });
      } else if (event.key === "Enter") {
        event.preventDefault();
        options[jumpIndex]?.click();
      }
    });
  }

  document.addEventListener("click", (event) => {
    if (event.target.closest("[data-jump-open]")) {
      event.preventDefault();
      openJump();
    }
  });

  function isTypingTarget(el) {
    if (!el || !(el instanceof Element)) return false;
    return el.matches("input, textarea, select") || el.isContentEditable;
  }

  let gPrefixAt = 0;
  document.addEventListener("keydown", (event) => {
    const key = event.key.toLowerCase();
    if ((event.ctrlKey || event.metaKey) && key === "k") {
      event.preventDefault();
      if (jumpDialog && jumpDialog.open) {
        jumpDialog.close();
      } else {
        openJump();
      }
      return;
    }

    if (event.key === "Escape") {
      if (jumpDialog && jumpDialog.open) {
        event.preventDefault();
        jumpDialog.close();
      }
      if (root.dataset.sidebar === "open") {
        setDrawerOpen(false);
      }
      document.querySelectorAll("details.wl-menu[open]").forEach((d) => {
        d.open = false;
      });
      return;
    }

    if (event.ctrlKey || event.metaKey || event.altKey || isTypingTarget(event.target) || (jumpDialog && jumpDialog.open)) {
      return;
    }

    const now = Date.now();
    if (gPrefixAt && now - gPrefixAt < 800) {
      gPrefixAt = 0;
      const dest = { i: "/inbox", w: "/me/work", p: "/private" }[key];
      const navLink = dest ? document.querySelector(`.wl-sidebar a[href="${dest}"]`) : null;
      if (navLink) {
        event.preventDefault();
        window.location.assign(dest);
      }
      return;
    }
    if (key === "g") {
      gPrefixAt = now;
    }
  });

  /* ── 8. Collapsible persistence & member picker filter ───── */
  document.querySelectorAll("details[data-collapsible][data-key]").forEach((el) => {
    const key = `wl:${el.dataset.key}`;
    try {
      const saved = window.localStorage.getItem(key);
      if (saved === "1") el.open = true;
      else if (saved === "0") el.open = false;
      el.addEventListener("toggle", () => {
        try {
          window.localStorage.setItem(key, el.open ? "1" : "0");
        } catch {}
      });
    } catch {}
  });

  document.addEventListener("input", (event) => {
    const search = event.target.closest(".wl-member-picker__search");
    if (!search) return;
    const picker = search.closest(".wl-member-picker");
    if (!picker) return;
    const q = search.value.trim().toLowerCase();
    picker.querySelectorAll(".wl-member-picker__item").forEach((row) => {
      row.hidden = Boolean(q) && !row.textContent.toLowerCase().includes(q);
    });
  });

  const decision = document.querySelector("[data-review-check]");
  if (decision) {
    const form = decision.querySelector("[data-review-approve]");
    const button = form.querySelector("button[value=approve]");
    const checks = Array.from(form.querySelectorAll("input[type=checkbox]"));
    const dialog = decision.querySelector("[data-approval-dialog]");
    const narrow = window.matchMedia("(max-width: 639px)");
    let expired = false;
    let confirmed = false;
    const update = () => {
      const left = checks.filter(item => !item.checked).length;
      button.textContent = left ? "批准（还剩 " + left + " 项）" : "批准";
      button.disabled = left > 0 || expired || tabStale || narrow.matches;
      if (button.disabled && dialog.open) dialog.close();
    };
    const validate = async () => {
      if (expired || tabStale || document.hidden) return;
      try {
        const result = await fetch(decision.dataset.reviewCheck, {cache:"no-store"});
        if (result.ok && (await result.json()).fingerprint === form.elements.fingerprint.value) return;
      } catch {
        decision.querySelector("[data-review-warning]").textContent = "无法核对当前授权，请刷新后重试。";
      }
      expired = true;
      decision.querySelector("[data-review-warning]").hidden = false;
      decision.querySelectorAll("button, input, textarea").forEach(item => { item.disabled = true; });
      update();
    };
    checks.forEach(item => item.addEventListener("change", () => {
      update();
      const evidence = document.getElementById(item.value);
      if (item.checked && evidence && !evidence.dataset.seen) {
        evidence.dataset.seen = "true";
        evidence.scrollIntoView({block:"start"});
      }
    }));
    form.addEventListener("submit", event => {
      if (confirmed && !button.disabled) return;
      event.preventDefault();
      event.stopPropagation();
      if (!button.disabled && !dialog.open) dialog.showModal();
    });
    dialog.querySelector("[data-review-back]").addEventListener("click", () => dialog.close());
    dialog.querySelector("[data-review-commit]").addEventListener("click", async event => {
      event.currentTarget.disabled = true;
      await validate();
      if (!dialog.open || expired || tabStale || button.disabled) return;
      confirmed = true;
      dialog.close();
      form.requestSubmit(button);
    });
    dialog.addEventListener("close", () => {
      if (!expired && !tabStale) dialog.querySelector("[data-review-commit]").disabled = false;
    });
    narrow.addEventListener("change", update);
    document.addEventListener("visibilitychange", validate);
    window.addEventListener("focus", validate);
    window.setInterval(validate, 15000);
    update();
  }
  window.worklore = { swap, announce };
})();
