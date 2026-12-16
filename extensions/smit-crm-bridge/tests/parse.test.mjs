import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
const require = createRequire(import.meta.url);
const P = require("../parse.js");

const headers = (...titles) => titles.map((title) => ({ title, key: "" }));

test("splitAccountText: tách ID + tên, bỏ tiền tố act_", () => {
  assert.deepEqual(P.splitAccountText("Tên TK\n123456789"), { id: "123456789", name: "Tên TK" });
  assert.deepEqual(P.splitAccountText("act_123456789012345"), { id: "123456789012345", name: null });
  assert.deepEqual(P.splitAccountText("Shop 2024 - act_555666777888"), { id: "555666777888", name: "Shop 2024" });
  assert.deepEqual(P.splitAccountText("123456789012345"), { id: "123456789012345", name: null });
  assert.deepEqual(P.splitAccountText("chỉ tên"), { id: null, name: "chỉ tên" });
  assert.deepEqual(P.splitAccountText(""), { id: null, name: null });
});

test("parseMoney: VND/USD, dấu phẩy-chấm, làm tròn half-up bằng chuỗi, không giới hạn", () => {
  const cases = [["1.234.567 ₫", "1234567.00"], ["$1,234.50", "1234.50"], ["1.234,56", "1234.56"], ["1,234,567.89", "1234567.89"],
    ["1,234", "1234.00"], ["12,5", "12.50"], ["0.005", "0.01"], ["12.345", "12345.00"], ["9.9951", "10.00"], ["0.994", "0.99"], ["99.999", "99999.00"],
    ["-1.500.000", "-1500000.00"], ["(250,00)", "-250.00"], ["VND 99.000", "99000.00"], ["0", "0.00"]];
  for (const [raw, want] of cases) assert.equal(P.parseMoney(raw), want, raw);
  for (const raw of ["", "-", "—", null, "abc"]) assert.equal(P.parseMoney(raw), null, String(raw));
  assert.equal(P.parseMoney("Không giới hạn"), null);
  assert.equal(P.parseMoney("Không giới hạn", true), "0.00");
  assert.equal(P.parseMoney("999,995"), "999995.00");
  assert.equal(P.parseMoney("9.995"), "9995.00");
});

test("buildColumnMap: map theo tiêu đề thực tế, đổi thứ tự/ẩn cột vẫn đúng", () => {
  const a = P.buildColumnMap(headers("Trạng thái", "Tài khoản", "Số dư", "Tổng tiêu", "Tiền tệ", "Giới hạn chi tiêu", "Ngưỡng", "Limit", "Được tạo từ BM", "Lý do bị khóa", "ID gốc"), []);
  assert.deepEqual(a, { status_text: 0, account: 1, balance: 2, spend: 3, currency: 4, spend_cap: 5, threshold: 6, daily_limit: 7, bm_info: 8, disable_reason: 9, owner: 10 });
  const shuffled = P.buildColumnMap(headers("Số dư", "Tài khoản", "Tiền tệ"), []);   // cột bị ẩn bớt + đổi thứ tự
  assert.deepEqual(shuffled, { balance: 0, account: 1, currency: 2 });
});

test("buildColumnMap: khóa data-* nhận ra cột khi tiêu đề lạ; cấu hình chỉ dùng khi số cột khớp", () => {
  const h = [{ title: "???", key: "tong_tieu" }, { title: "Tài khoản", key: "" }, { title: "Cột lạ", key: "" }];
  assert.deepEqual(P.buildColumnMap(h, []), { spend: 0, account: 1 });
  assert.deepEqual(P.buildColumnMap(h, ["tong_tieu", "account", "spend_cap"]), { spend: 0, account: 1, spend_cap: 2 });
  assert.deepEqual(P.buildColumnMap(h, ["tong_tieu", "account"]), { spend: 0, account: 1 });  // lệch số cột -> bỏ qua cấu hình
});

test("orderedKeysFromConfig: mảng chuỗi, mảng đối tượng, JSON lỗi", () => {
  assert.deepEqual(P.orderedKeysFromConfig('["account","balance","khac","tong_tieu"]'), ["account", "balance", "tong_tieu"]);
  assert.deepEqual(P.orderedKeysFromConfig({ columns: [{ key: "account", visible: true }, { key: "balance", visible: false }, { field: "spend_cap" }] }), ["account", "spend_cap"]);
  assert.deepEqual(P.orderedKeysFromConfig("không phải json"), []);
  assert.deepEqual(P.orderedKeysFromConfig(null), []);
});

test("parseRow: dòng SMIT đầy đủ -> payload CRM; thiếu ô thì bỏ trường (không gửi 0)", () => {
  const map = P.buildColumnMap(headers("Tài khoản", "Trạng thái", "Số dư", "Tổng tiêu", "Giới hạn chi tiêu", "Ngưỡng", "Limit", "Tiền tệ", "Được tạo từ BM", "Lý do bị khóa"), []);
  const row = P.parseRow(["Tài khoản demo\n123456789012345", "Đang hoạt động", "1.250.000 ₫", "9.876.543,5", "Không giới hạn", "500.000", "$1,500.50", "VND", "BM A\n111222333444", "-"], map);
  assert.deepEqual(row, { account_id: "123456789012345", name: "Tài khoản demo", status_text: "Đang hoạt động", balance: "1250000.00", spend: "9876543.50",
    spend_cap: "0.00", threshold: "500000.00", daily_limit: "1500.50", currency: "VND", bm_info: "BM A\n111222333444", disable_reason: "-" });
  const sparse = P.parseRow(["act_999888777666", "Vô hiệu hóa"], P.buildColumnMap(headers("Tài khoản", "Trạng thái", "Số dư"), []));
  assert.deepEqual(sparse, { account_id: "999888777666", status_text: "Vô hiệu hóa" });
  assert.equal(P.parseRow(["không có id", "x"], P.buildColumnMap(headers("Tài khoản", "Trạng thái"), [])), null);
});

test("parseRow: lấy ID từ cột ID gốc khi cột Tài khoản không có số", () => {
  const map = P.buildColumnMap(headers("Tài khoản", "ID gốc"), []);
  assert.equal(P.parseRow(["Chỉ tên", "act_123456789012345"], map).account_id, "123456789012345");
});

test("dedupe: dòng sau thắng", () => {
  assert.deepEqual(P.dedupe([{ account_id: "1", balance: "1.00" }, { account_id: "2" }, { account_id: "1", balance: "2.00" }]),
    [{ account_id: "1", balance: "2.00" }, { account_id: "2" }]);
});

test("an toàn VIA: manifest chỉ có quyền SMIT + CRM, không có Facebook/cookies", () => {
  const m = JSON.parse(readFileSync(new URL("../manifest.json", import.meta.url), "utf8"));
  assert.equal(m.manifest_version, 3);
  assert.deepEqual(m.permissions, ["storage"]);
  assert.deepEqual(m.host_permissions, ["https://adscheckv6.smit.vn/*", "https://api.vextech.vn/*", "http://localhost:8000/*"]);
  assert.deepEqual(m.content_scripts.map((c) => c.matches), [["https://adscheckv6.smit.vn/*"]]);
  const all = JSON.stringify({ p: m.permissions, h: m.host_permissions, c: m.content_scripts, b: m.background, o: m.optional_permissions, e: m.externally_connectable }).toLowerCase();
  for (const bad of ["facebook", "cookies", "<all_urls>", "webrequest", "scripting", "tabs", "*://*/*"]) assert.equal(all.includes(bad), false, bad);
  for (const f of ["content.js", "background.js", "popup.js", "parse.js"]) {
    const src = readFileSync(new URL(`../${f}`, import.meta.url), "utf8");
    assert.equal(/facebook\.com|chrome\.cookies|document\.cookie/.test(src), false, `${f} không được đụng Facebook/cookie`);
  }
});
