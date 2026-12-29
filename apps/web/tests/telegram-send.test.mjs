import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import ts from "typescript";

const require = createRequire(import.meta.url);
const source = readFileSync(new URL("../app/telegram/staff-send-panel.tsx", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022 },
});
const tick = () => new Promise((resolve) => setImmediate(resolve));
const customers = [{ id: 1, name: "Khách A", connected: true }, { id: 2, name: "Khách B", connected: false }];
const preview = { customer_name: "Khách A", preview_text: "Báo cáo", preview_digest: "server-digest",
  recipient: {}, connected: true, warnings: [] };

// Chạy các callback thật của component với API mock, không gửi Telegram.
async function panel(send = async () => ({ success: true })) {
  const slots = [], effects = [], requests = [];
  let cursor = 0, tree;
  const CompactMultiSelectList = () => null;
  const react = {
    useState(initial) {
      const i = cursor++;
      if (!(i in slots)) slots[i] = initial;
      return [slots[i], (value) => { slots[i] = typeof value === "function" ? value(slots[i]) : value; }];
    },
    useRef(initial) { const i = cursor++; return slots[i] ||= { current: initial }; },
    useCallback(callback, deps) {
      const i = cursor++;
      if (!slots[i] || deps.some((dep, index) => dep !== slots[i].deps[index])) slots[i] = { callback, deps };
      return slots[i].callback;
    },
    useEffect(effect, deps) {
      const i = cursor++;
      if (!slots[i] || deps.some((dep, index) => dep !== slots[i][index])) effects.push(effect);
      slots[i] = deps;
    },
  };
  const api = {
    async fetchJson(path) { requests.push({ path }); return path.endsWith("/customers") ? customers : []; },
    async postJson(path, body) {
      requests.push({ path, body });
      return path.endsWith("/preview") ? preview : send(body);
    },
  };
  const mocks = { react, "../../lib/api": api,
    "../../components/CompactMultiSelectList": { CompactMultiSelectList },
    "./topup-candidates": { __esModule: true, default: () => null } };
  const module = { exports: {} };
  const Parser = class { parseFromString(text) { return { querySelectorAll: () => [], body: { textContent: text } }; } };
  new Function("require", "module", "exports", "DOMParser", outputText)(
    (name) => mocks[name] || require(name), module, module.exports, Parser,
  );
  function render() {
    cursor = 0;
    tree = module.exports.default({});
    effects.splice(0).forEach((effect) => effect());
  }
  function descendants(node) {
    if (!node || typeof node !== "object") return [];
    if (Array.isArray(node)) return node.flatMap(descendants);
    return [node, ...descendants(node.props?.children)];
  }
  const all = () => descendants(tree);
  const text = (node) => !node ? "" : Array.isArray(node) ? node.map(text).join("")
    : typeof node === "object" ? text(node.props?.children) : String(node);
  const button = (label) => all().find((node) => node.type === "button" && text(node) === label);
  render(); await tick(); render();
  return { requests, render, button, all, text,
    select(id) { all().find((node) => node.type === CompactMultiSelectList).props.onChange([id]); render(); },
    edit(value) { all().find((node) => node.type === "textarea").props.onChange({ target: { value } }); render(); },
  };
}

test("Gửi ngay is always visible beside preview and validates recipient/text", async () => {
  const p = await panel();
  assert.equal(p.button("Gửi ngay").props.disabled, true);
  const controls = p.all().find((node) => node.type === "div" && Array.isArray(node.props.children)
    && node.props.children.includes(p.button("Gửi ngay")));
  assert.ok(controls.props.children.includes(p.button("Xem trước")));
  p.select(2); assert.equal(p.button("Gửi ngay").props.disabled, true);
  p.select(1); assert.equal(p.button("Gửi ngay").props.disabled, false);
  p.button("Tin nhắn văn bản").props.onClick(); p.render();
  for (const value of ["", "   ", "x".repeat(3501)]) {
    p.edit(value); assert.equal(p.button("Gửi ngay").props.disabled, true);
  }
  p.edit("Xin chào"); assert.equal(p.button("Gửi ngay").props.disabled, false);
});

for (const [label, type, text] of [["Báo cáo ngày", "daily_report", null], ["Nhắc nạp tiền", "topup_reminder", null],
  ["Tin nhắn văn bản", "custom_text", "Xin chào"]]) {
  test(`direct ${type} sends without preview/digest and refreshes history`, async () => {
    const p = await panel();
    p.select(1); p.button(label).props.onClick(); p.render();
    if (text) p.edit(text);
    await p.button("Gửi ngay").props.onClick(); p.render();
    assert.deepEqual(p.requests.filter((r) => r.body), [{ path: "/telegram/customer-messages/send",
      body: { customer_id: 1, type, report_date: null, text } }]);
    assert.equal(p.requests.filter((r) => r.path.endsWith("/history")).length, 2);
    assert.ok(p.all().some((node) => node.props?.role === "status" && p.text(node) === "Đã gửi cho Khách A."));
  });
}

test("both send controls share an immediate lock, preview digest stays on confirmation", async () => {
  let resolve;
  const pending = new Promise((done) => { resolve = done; });
  const p = await panel(() => pending);
  p.select(1);
  await p.button("Xem trước").props.onClick(); p.render();
  const confirm = p.button("Xác nhận gửi").props.onClick;
  const direct = p.button("Gửi ngay").props.onClick;
  const first = confirm();
  await direct(); // ngay cùng tick, trước khi React render lại
  p.render();
  assert.equal(p.requests.filter((r) => r.path.endsWith("/send")).length, 1);
  assert.equal(p.requests.at(-1).body.preview_digest, preview.preview_digest);
  assert.equal(p.all().filter((node) => node.type === "button" && p.text(node) === "Đang gửi…"
    && node.props.disabled).length, 2);
  assert.equal(p.button("Xem trước").props.disabled, true);
  resolve({ success: true }); await first; p.render();
  assert.equal(p.button("Gửi ngay").props.disabled, false);
});

test("direct send shows server errors and refreshes history after failure", async () => {
  const p = await panel(async () => { throw new Error("Thử lại sau 60 giây."); });
  p.select(1); await p.button("Gửi ngay").props.onClick(); p.render();
  assert.ok(p.all().some((node) => node.props?.role === "alert" && p.text(node) === "Thử lại sau 60 giây."));
  assert.equal(p.requests.filter((r) => r.path.endsWith("/history")).length, 2);
  assert.equal(p.button("Gửi ngay").props.disabled, false);
});

test("changing report date invalidates the old preview and direct send uses the current form", async () => {
  const p = await panel();
  p.select(1); await p.button("Xem trước").props.onClick(); p.render();
  p.all().find((node) => node.type === "input" && node.props.type === "date")
    .props.onChange({ target: { value: "2026-12-01" } });
  p.render();
  assert.equal(p.button("Xác nhận gửi"), undefined);
  await p.button("Gửi ngay").props.onClick();
  assert.deepEqual(p.requests.find((r) => r.path.endsWith("/send")).body,
    { customer_id: 1, type: "daily_report", report_date: "2026-12-01", text: null });
});

test("Admin có tab Gửi tin & Nhắc nạp dùng lại StaffSendPanel; Staff vẫn vào thẳng khu vực gửi tin", () => {
  const page = readFileSync(new URL("../app/telegram/page.tsx", import.meta.url), "utf8");
  assert.match(page, /return isAdmin \? <TelegramManagementPage \/> : <StaffSendPanel \/>;/);
  assert.match(page, /\{ id: "send", label: "7\. Gửi tin & Nhắc nạp" \}/);
  assert.match(page, /\{activeTab === "send" && <StaffSendPanel admin \/>\}/);
  assert.doesNotMatch(page, /customer-messages|TopupCandidates/);  // không nhân đôi logic gửi tin
  assert.match(source, /<TopupCandidates admin=\{admin\}/);
});
