/* Service worker: gọi CRM thay trang SMIT (tránh CORS). Chỉ nói chuyện với 2 origin CRM đã khai báo. */
"use strict";

const ALLOWED_ORIGINS = ["https://api.vextech.vn", "http://localhost:8000"];
const CHUNK = 500;          // server nhận tối đa 2000/lần
const TIMEOUT_MS = 30000;

function crmOrigin(raw) {
  try {
    const u = new URL(String(raw || "").trim());
    return ALLOWED_ORIGINS.includes(u.origin) ? u.origin : null;
  } catch (e) { return null; }
}

async function postChunk(origin, token, accounts) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), TIMEOUT_MS);
  try {
    const res = await fetch(`${origin}/api/v1/adscheck/smit-sync`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Bridge-Token": token },
      body: JSON.stringify({ source: "extension", accounts }),
      signal: ctrl.signal,
    });
    if (res.status === 401) throw new Error("Bridge Token không đúng hoặc CRM chưa cấu hình ADSOS_SMIT_BRIDGE_TOKEN.");
    if (!res.ok) {
      let detail = "";
      try { detail = (await res.json()).detail || ""; } catch (e) { /* bỏ qua */ }
      throw new Error(`CRM trả lỗi ${res.status}${detail ? `: ${String(detail).slice(0, 120)}` : ""}`);
    }
    return await res.json();
  } catch (e) {
    if (e && e.name === "AbortError") throw new Error("CRM không phản hồi (quá 30 giây).");
    throw e;
  } finally { clearTimeout(timer); }
}

async function syncAll(accounts) {
  const { crmUrl = "https://api.vextech.vn", bridgeToken = "" } = await chrome.storage.local.get(["crmUrl", "bridgeToken"]);
  const origin = crmOrigin(crmUrl);
  if (!origin) throw new Error("CRM API URL chưa hợp lệ. Mở popup extension để cấu hình.");
  if (!String(bridgeToken).trim()) throw new Error("Chưa nhập Bridge Token. Mở popup extension để cấu hình.");
  const total = { total: 0, updated: 0, created: 0, skipped: 0, errors: 0 };
  for (let i = 0; i < accounts.length; i += CHUNK) {
    const r = await postChunk(origin, bridgeToken.trim(), accounts.slice(i, i + CHUNK));
    for (const k of Object.keys(total)) total[k] += Number(r[k] || 0);
  }
  return total;
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || message.type !== "smit-sync") return false;
  // Chỉ nhận từ content script chạy trên trang SMIT của chính extension này.
  if (sender.id !== chrome.runtime.id || !sender.url || new URL(sender.url).origin !== "https://adscheckv6.smit.vn") {
    sendResponse({ ok: false, error: "Nguồn gửi không hợp lệ." });
    return false;
  }
  syncAll(Array.isArray(message.accounts) ? message.accounts : [])
    .then((result) => sendResponse({ ok: true, result }))
    .catch((e) => sendResponse({ ok: false, error: e && e.message ? e.message : "Đồng bộ thất bại." }));
  return true; // phản hồi bất đồng bộ
});
