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

  const containerEl = () => document.querySelector(".ads-check-container");

  /** SMIT V6: lưới div trong .ads-check-container (không có table/tr, không dựa vào class hash). */
  function readDivGrid() {
    const root = containerEl();
    if (!root) return [];
    let config = null;
    try { config = localStorage.getItem("adaccount_table_config"); } catch (e) { /* bỏ qua */ }
    const { cells, columnMap } = P.findDivGridRows(root.querySelectorAll("div"), config);
    return cells.map((row) => P.parseRow(row, columnMap)).filter(Boolean);
  }

  /** <table>/role=grid chuẩn: bảng nhận ra nhiều cột TKQC nhất. */
  function readStandardTables() {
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
    return best.t.rows.map((cells) => P.parseRow(cells.map(textOf), best.columnMap)).filter(Boolean);
  }

  function readAccounts() {
    const fromDivs = readDivGrid();
    return P.dedupe(fromDivs.length ? fromDivs : readStandardTables());
  }

  // ---- Chạy ngầm: không render bất cứ thứ gì lên giao diện SMIT ----
  const AS = globalThis.SmitAutoSync;
  const store = chrome.storage.local;

  const sync = AS.createAutoSync({
    readAccounts,
    hash: P.hashAccounts,
    isEnabled: async () => (await store.get("autoSyncEnabled")).autoSyncEnabled !== false,  // mặc định bật
    getLastHash: async () => (await store.get("lastSyncedHash")).lastSyncedHash || null,
    setLastHash: (h) => store.set({ lastSyncedHash: h }),
    send: (accounts, source) => new Promise((resolve) => {
      chrome.runtime.sendMessage({ type: "smit-sync", source, accounts }, (res) => {
        resolve(chrome.runtime.lastError || !res ? { ok: false, error: "Không gọi được extension nền." } : res);
      });
    }),
  });

  // Tải trang, bấm Reload của SMIT, đổi bộ lọc, cuộn bảng ảo hóa: DOM đổi -> debounce 3s rồi mới parse.
  // Theo dõi bên trong .ads-check-container; chưa có container (SPA đang tải) thì theo dõi document.body và chuyển vào khi nó xuất hiện.
  let observed = null;
  const observer = new MutationObserver(() => { attachObserver(); sync.notify(); });
  function attachObserver() {
    const target = containerEl() || document.body;
    if (!target || target === observed) return;
    observer.disconnect();
    observed = target;
    observer.observe(target, { childList: true, subtree: true, characterData: true });
  }
  attachObserver();
  window.addEventListener("scroll", () => { attachObserver(); sync.notify(); }, true);

  chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    if (!message || message.type !== "FORCE_SYNC" || sender.id !== chrome.runtime.id) return false;
    sync.force().then((out) => sendResponse(out.skipped ? { ok: false, error: "Chưa thấy bảng TKQC trên trang SMIT." } : out.result))
      .catch((e) => sendResponse({ ok: false, error: e && e.message ? e.message : "Đồng bộ thất bại." }));
    return true;
  });

  sync.notify();
})();
