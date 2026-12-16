import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
const require = createRequire(import.meta.url);
const P = require("../parse.js");
const { createAutoSync, DEBOUNCE_MS } = require("../autosync.js");

const A = { account_id: "111111111111", balance: "1.00", spend: "10.00", status_text: "Hoạt động" };
const B = { account_id: "222222222222", balance: "2.00", spend: "20.00", status_text: "Vô hiệu hóa" };

test("hash ổn định: thứ tự dòng/khóa không ảnh hưởng, đổi spend/status thì đổi", () => {
  const h = P.hashAccounts([A, B]);
  assert.match(h, /^[0-9a-f]{14}$/);
  assert.equal(P.hashAccounts([B, A]), h);
  assert.equal(P.hashAccounts([{ status_text: A.status_text, spend: A.spend, balance: A.balance, account_id: A.account_id }, B]), h);
  assert.equal(P.hashAccounts([A, B]), h);
  assert.notEqual(P.hashAccounts([{ ...A, spend: "10.01" }, B]), h);
  assert.notEqual(P.hashAccounts([A, { ...B, status_text: "Hoạt động" }]), h);
  assert.notEqual(P.hashAccounts([A]), h);
});

// Bộ hẹn giờ giả: chạy tay để kiểm debounce chính xác.
function harness({ rows = [A, B], enabled = true, sendResult = { ok: true } } = {}) {
  const timers = new Map(); let nextId = 1;
  const h = { rows, enabled, sendResult, last: null, sent: [], reads: 0 };
  h.timers = timers;
  h.ctl = createAutoSync({
    readAccounts: () => { h.reads++; return h.rows; },
    hash: P.hashAccounts,
    send: async (accounts, source) => { h.sent.push({ accounts, source }); return h.sendResult; },
    isEnabled: async () => h.enabled,
    getLastHash: async () => h.last,
    setLastHash: async (x) => { h.last = x; },
    setTimer: (fn, ms) => { const id = nextId++; timers.set(id, { fn, ms }); return id; },
    clearTimer: (id) => timers.delete(id),
  });
  h.fire = async () => { const [id, t] = [...timers][0]; timers.delete(id); await t.fn(); await new Promise((r) => setImmediate(r)); };
  return h;
}

test("debounce 3000ms: nhiều thay đổi liên tiếp chỉ còn 1 hẹn giờ và chưa parse", () => {
  const h = harness();
  h.ctl.notify(); h.ctl.notify(); h.ctl.notify();
  assert.equal(DEBOUNCE_MS, 3000);
  assert.equal(h.timers.size, 1);
  assert.equal([...h.timers.values()][0].ms, 3000);
  assert.equal(h.reads, 0, "chưa parse trước khi DOM yên tĩnh");
});

test("gửi khi hash mới; lần sau cùng dữ liệu thì không gọi API; dữ liệu đổi thì gửi lại", async () => {
  const h = harness();
  h.ctl.notify(); await h.fire();
  assert.equal(h.sent.length, 1); assert.equal(h.sent[0].source, "auto");
  h.ctl.notify(); await h.fire();
  assert.equal(h.sent.length, 1, "cùng hash -> không gửi");
  h.rows = [A, { ...B, spend: "21.00" }];
  h.ctl.notify(); await h.fire();
  assert.equal(h.sent.length, 2);
});

test("bảng trống (0 dòng hợp lệ) -> bỏ qua, không gửi payload rỗng", async () => {
  const h = harness({ rows: [] });
  h.ctl.notify(); await h.fire();
  assert.equal(h.sent.length, 0);
  assert.equal(h.last, null);
});

test("lỗi gửi thì không nhớ hash để lần sau thử lại", async () => {
  const h = harness({ sendResult: { ok: false, error: "401" } });
  h.ctl.notify(); await h.fire();
  assert.equal(h.sent.length, 1); assert.equal(h.last, null);
  h.sendResult = { ok: true };
  h.ctl.notify(); await h.fire();
  assert.equal(h.sent.length, 2); assert.notEqual(h.last, null);
});

test("autoSyncEnabled=false: DOM đổi không gửi gì", async () => {
  const h = harness({ enabled: false });
  h.ctl.notify(); await h.fire();
  assert.equal(h.sent.length, 0); assert.equal(h.reads, 0);
});

test("FORCE_SYNC: bỏ qua hash và công tắc, hủy hẹn giờ đang chờ, bảng trống thì báo skipped", async () => {
  const h = harness({ enabled: false });
  h.ctl.notify();
  const first = await h.ctl.force();
  assert.equal(h.timers.size, 0);
  assert.equal(first.sent, true); assert.equal(h.sent[0].source, "force");
  const again = await h.ctl.force();       // cùng hash vẫn gửi
  assert.equal(again.sent, true); assert.equal(h.sent.length, 2);
  h.rows = [];
  assert.deepEqual(await h.ctl.force(), { skipped: "empty" });
  assert.equal(h.sent.length, 2);
});

test("không có UI nổi trên SMIT và manifest vẫn chỉ SMIT + CRM", () => {
  const content = readFileSync(new URL("../content.js", import.meta.url), "utf8");
  for (const bad of ["createElement", "attachShadow", "appendChild", "innerHTML", "vex-smit-bridge"]) assert.equal(content.includes(bad), false, bad);
  const m = JSON.parse(readFileSync(new URL("../manifest.json", import.meta.url), "utf8"));
  assert.deepEqual(m.permissions, ["storage"]);
  assert.deepEqual(m.host_permissions, ["https://adscheckv6.smit.vn/*", "https://api.vextech.vn/*", "http://localhost:8000/*"]);
  assert.deepEqual(m.content_scripts.map((c) => c.matches), [["https://adscheckv6.smit.vn/*"]]);
  assert.deepEqual(m.content_scripts[0].js, ["parse.js", "autosync.js", "content.js"]);
  const all = JSON.stringify({ p: m.permissions, h: m.host_permissions, c: m.content_scripts, b: m.background }).toLowerCase();
  for (const bad of ["facebook", "cookies", "<all_urls>", "webrequest", "scripting", "tabs"]) assert.equal(all.includes(bad), false, bad);
  for (const f of ["autosync.js", "content.js", "background.js", "popup.js", "parse.js"]) {
    const src = readFileSync(new URL(`../${f}`, import.meta.url), "utf8");
    assert.equal(/facebook\.com|chrome\.cookies|document\.cookie/.test(src), false, f);
  }
});
