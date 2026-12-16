"use strict";
const ALLOWED = ["https://api.vextech.vn", "http://localhost:8000"];
const $ = (id) => document.getElementById(id);
chrome.storage.local.get(["crmUrl", "bridgeToken"]).then(({ crmUrl, bridgeToken }) => {
  $("url").value = crmUrl || "https://api.vextech.vn";
  $("tok").value = bridgeToken || "";
});
$("save").addEventListener("click", async () => {
  let origin = "";
  try { origin = new URL($("url").value.trim()).origin; } catch (e) { /* để trống */ }
  if (!ALLOWED.includes(origin)) { $("s").textContent = "URL phải là " + ALLOWED.join(" hoặc "); return; }
  await chrome.storage.local.set({ crmUrl: origin, bridgeToken: $("tok").value.trim() });
  $("s").textContent = "Đã lưu.";
});
