"use strict";
const ALLOWED = ["https://api.vextech.vn", "http://localhost:8000"];
const SMIT = "https://adscheckv6.smit.vn/*";
const $ = (id) => document.getElementById(id);

function renderLast(r) {
  const el = $("st");
  if (!r) { el.textContent = "Chưa có lần đồng bộ nào."; return; }
  const when = r.time ? new Date(r.time).toLocaleString("vi-VN") : "—";
  const stats = r.total != null ? `Tổng đọc ${r.total} / Cập nhật ${r.updated ?? 0} / Bỏ qua (chưa có trong CRM) ${r.skipped ?? 0}` : "";
  el.innerHTML = "";
  const line = (text, cls) => { const d = document.createElement("div"); if (cls) d.className = cls; d.textContent = text; el.appendChild(d); };
  line(`Lần gần nhất: ${when}`);
  if (stats) line(stats, r.error ? "" : "ok");
  if (r.error) line(`Lỗi: ${r.error}`, "err");
}

chrome.storage.local.get(["crmUrl", "bridgeToken", "autoSyncEnabled", "lastSyncResult"]).then((v) => {
  $("url").value = v.crmUrl || "https://api.vextech.vn";
  $("tok").value = v.bridgeToken || "";
  $("auto").checked = v.autoSyncEnabled !== false;   // mặc định bật
  renderLast(v.lastSyncResult);
});
chrome.storage.onChanged.addListener((c, area) => { if (area === "local" && c.lastSyncResult) renderLast(c.lastSyncResult.newValue); });

$("auto").addEventListener("change", () => chrome.storage.local.set({ autoSyncEnabled: $("auto").checked }));

$("save").addEventListener("click", async () => {
  let origin = "";
  try { origin = new URL($("url").value.trim()).origin; } catch (e) { /* để trống */ }
  if (!ALLOWED.includes(origin)) { $("s").textContent = "URL phải là " + ALLOWED.join(" hoặc "); return; }
  await chrome.storage.local.set({ crmUrl: origin, bridgeToken: $("tok").value.trim() });
  $("s").textContent = "Đã lưu.";
});

$("now").addEventListener("click", async () => {
  $("s").textContent = "Đang đồng bộ…";
  // Host permission của SMIT cho phép tìm tab theo URL mà không cần quyền "tabs".
  const tabs = await chrome.tabs.query({ url: SMIT });
  if (!tabs.length) { $("s").textContent = "Hãy mở trang adscheck-pro trên SMIT trước."; return; }
  let res = null;
  try { res = await chrome.tabs.sendMessage(tabs[0].id, { type: "FORCE_SYNC" }); } catch (e) { /* content script chưa nạp */ }
  $("s").textContent = !res ? "Chưa liên lạc được với trang SMIT (hãy tải lại trang)." : res.ok ? "Đã gửi xong." : (res.error || "Đồng bộ thất bại.");
});
