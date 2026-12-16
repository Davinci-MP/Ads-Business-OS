/* Chạy CHỈ trên https://adscheckv6.smit.vn/*. Chỉ đọc bảng TKQC trong DOM, không đọc cookie/storage của Facebook. */
(function () {
  "use strict";
  const P = globalThis.SmitParse;
  if (!P || window.top !== window) return;

  function readConfigKeys() {
    try { return P.orderedKeysFromConfig(localStorage.getItem("adaccount_table_config")); } catch (e) { return []; }
  }

  const textOf = (el) => (el.innerText || el.textContent || "").trim();

  function candidateTables() {
    const out = [];
    document.querySelectorAll("table").forEach((table) => {
      const ths = [...table.querySelectorAll("thead th")];
      const rows = [...table.querySelectorAll("tbody tr")];
      if (ths.length && rows.length) out.push({ headers: ths, rows: rows.map((r) => [...r.children]) });
    });
    const grids = [...document.querySelectorAll('[role="grid"], [role="table"]')];
    grids.forEach((grid) => {
      const headers = [...grid.querySelectorAll('[role="columnheader"]')];
      const rows = [...grid.querySelectorAll('[role="row"]')]
        .map((r) => [...r.querySelectorAll('[role="cell"], [role="gridcell"]')]).filter((r) => r.length);
      if (headers.length && rows.length) out.push({ headers, rows });
    });
    return out;
  }

  /** Bảng nhận ra nhiều cột TKQC nhất (tránh nhầm bảng khác trên trang). */
  function readAccounts() {
    let best = null;
    for (const t of candidateTables()) {
      const headers = t.headers.map((h) => ({
        title: textOf(h),
        key: h.getAttribute("data-key") || h.getAttribute("data-field") || h.getAttribute("data-column") || h.getAttribute("data-id") || "",
      }));
      const columnMap = P.buildColumnMap(headers, readConfigKeys());
      const score = Object.keys(columnMap).length;
      if (!("account" in columnMap) && !("owner" in columnMap)) continue;
      if (!best || score > best.score) best = { t, columnMap, score };
    }
    if (!best) return [];
    const rows = best.t.rows.map((cells) => P.parseRow(cells.map(textOf), best.columnMap)).filter(Boolean);
    return P.dedupe(rows);
  }

  // ---- Thanh nổi (Shadow DOM để không đụng CSS của SMIT) ----
  const host = document.createElement("div");
  host.id = "vex-smit-bridge";
  host.style.cssText = "position:fixed;right:16px;bottom:16px;z-index:2147483647;";
  const shadow = host.attachShadow({ mode: "open" });
  shadow.innerHTML = `
    <style>
      .bar{font:13px/1.4 system-ui,sans-serif;background:#0f172a;color:#fff;border-radius:10px;padding:8px 12px;display:flex;align-items:center;gap:10px;box-shadow:0 6px 20px rgba(0,0,0,.3)}
      button{background:#2563eb;color:#fff;border:0;border-radius:8px;padding:6px 12px;font-weight:600;cursor:pointer}
      button:disabled{opacity:.5;cursor:default}
      .msg{max-width:320px}.ok{color:#86efac}.err{color:#fca5a5}
    </style>
    <div class="bar"><span class="count">Đang đọc bảng…</span><button type="button" disabled>Đồng bộ về VEX CRM</button><span class="msg" role="status"></span></div>`;
  const countEl = shadow.querySelector(".count");
  const btn = shadow.querySelector("button");
  const msg = shadow.querySelector(".msg");
  let current = [];

  function refresh() {
    current = readAccounts();
    countEl.textContent = current.length ? `${current.length} TKQC đang thấy` : "Chưa thấy bảng TKQC";
    btn.disabled = !current.length;
  }
  let timer = null;
  const schedule = () => { clearTimeout(timer); timer = setTimeout(refresh, 400); };
  new MutationObserver(schedule).observe(document.documentElement, { childList: true, subtree: true, characterData: true });
  window.addEventListener("scroll", schedule, true);

  btn.addEventListener("click", () => {
    refresh();
    if (!current.length) return;
    btn.disabled = true; msg.className = "msg"; msg.textContent = "Đang đồng bộ…";
    chrome.runtime.sendMessage({ type: "smit-sync", accounts: current }, (res) => {
      btn.disabled = false;
      if (chrome.runtime.lastError || !res) { msg.className = "msg err"; msg.textContent = "Không gọi được extension nền."; return; }
      if (!res.ok) { msg.className = "msg err"; msg.textContent = res.error || "Đồng bộ thất bại."; return; }
      const r = res.result;
      msg.className = "msg ok";
      msg.textContent = `Đã đồng bộ: ${r.updated} cập nhật, ${r.created} mới` + (r.skipped ? `, ${r.skipped} bỏ qua (chưa có trong CRM)` : "") + (r.errors ? `, ${r.errors} lỗi` : "");
    });
  });

  document.documentElement.appendChild(host);
  refresh();
})();
