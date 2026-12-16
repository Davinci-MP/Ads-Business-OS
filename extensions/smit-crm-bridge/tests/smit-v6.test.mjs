import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
const require = createRequire(import.meta.url);
const P = require("../parse.js");

// Đúng 22 cột đang show của SMIT V6 (theo localStorage.adaccount_table_config).
const KEYS = ["checkbox", "account_status", "account", "owner", "balance", "thresh", "remain_thresh", "limit", "tong_tieu", "note", "currency_text",
  "user_role_text", "spend_cap", "card_amount", "ngay_lap_hoa_don", "so_ngay_den_ky_tt", "disable_reason_text", "ngay_tao_tai_khoan", "loai_tk",
  "timezone", "tao_tu_bm", "quoc_gia"];
const REAL = ["", "Hoạt động", "HT38(+7) 9/12 SAGA\n5523860191061880", "826074935024906", "76.850", "9.000.000", "8.923.150", "6.540.051", "1.382.379",
  "Thêm ghi chú", "VND-TS", "Quản trị viên", "Đặt giới hạn", "-\n7140\n1 more...", "2026-12-16", "0", "-", "2022-11-12", "Business",
  "Asia/Ho_Chi_Minh\n+7", "2K5 Nolimit agency\n826074935024906", "PH"];

// Node giả có API giống DOM đủ dùng: children, innerText, contains.
const node = (text, children = []) => {
  const n = { innerText: text, children, contains(o) { return o === n || children.some((c) => c.contains && c.contains(o)); } };
  return n;
};
const rowNode = (cells) => node(cells.join(" "), cells.map((c) => node(c, [node(c)])));   // mỗi ô có div con lồng bên trong
const config = (keys = KEYS) => JSON.stringify(keys.map((key) => ({ key, show: true })));

function grid(rows, { header = true, footer = true } = {}) {
  const nodes = [];
  if (header) nodes.push(rowNode(KEYS.map((k) => (k === "account_status" ? "TT" : k === "account" ? "Tài khoản" : k))));
  rows.forEach((r) => nodes.push(rowNode(r)));
  if (footer) nodes.push(rowNode(KEYS.map((k) => (k === "account" ? "Tài khoản quảng cáo: 3" : k === "currency_text" ? "MIX" : "1.234"))));
  const wrapper = node("wrap", nodes);       // div cha có số con khác 22
  return [wrapper, ...nodes, ...nodes.flatMap((n) => n.children)];
}

test("visibleColumnKeys: mảng đối tượng show/true-false, mảng chuỗi, object theo khóa, JSON lỗi", () => {
  const cfg = KEYS.map((key, i) => ({ key, show: i !== 9 }));            // ẩn cột note
  assert.deepEqual(P.visibleColumnKeys(JSON.stringify(cfg)), KEYS.filter((k) => k !== "note"));
  assert.deepEqual(P.visibleColumnKeys(JSON.stringify(KEYS)), KEYS);
  assert.deepEqual(P.visibleColumnKeys({ columns: KEYS.map((k) => ({ name: k, show: true })) }), KEYS);
  const byKey = Object.fromEntries(KEYS.map((k, i) => [k, { show: i !== 1 }]));
  assert.deepEqual(P.visibleColumnKeys(JSON.stringify(byKey)), KEYS.filter((k) => k !== "account_status"));
  assert.deepEqual(P.visibleColumnKeys("không phải json"), []);
  assert.deepEqual(P.visibleColumnKeys(null), []);
});

test("div grid 22 cột thật: bỏ header/tổng/div cha, ra đúng payload CRM", () => {
  const second = [...REAL]; second[2] = "Shop B\n7140123456789012"; second[10] = "USD"; second[4] = "154,59"; second[8] = "400,09";
  second[12] = "No limit"; second[1] = "Vô hiệu hóa";
  const { cells, columnMap } = P.findDivGridRows(grid([REAL, second]), config());
  assert.equal(cells.length, 2);
  const rows = cells.map((c) => P.parseRow(c, columnMap));
  assert.deepEqual(rows[0], {
    account_id: "5523860191061880", name: "HT38(+7) 9/12 SAGA", status_text: "Hoạt động", balance: "76850.00",
    spend: "1382379.00", spend_cap: "0.00", threshold: "9000000.00", daily_limit: "6540051.00", currency: "VND",
    bm_info: "2K5 Nolimit agency\n826074935024906",
  });
  assert.deepEqual(rows[1], {
    account_id: "7140123456789012", name: "Shop B", status_text: "Vô hiệu hóa", balance: "154.59", spend: "400.09", spend_cap: "0.00",
    threshold: "9000000.00", daily_limit: "6540051.00", currency: "USD", bm_info: "2K5 Nolimit agency\n826074935024906",
  });
});

test("các ô đặc biệt: Đặt giới hạn / - / No limit / Thêm ghi chú / VND-TS / số kiểu VN", () => {
  const m = P.buildColumnMap([{ title: "", key: "spend_cap" }, { title: "", key: "limit" }, { title: "", key: "currency_text" }, { title: "", key: "balance" },
    { title: "", key: "tong_tieu" }, { title: "", key: "account" }], []);
  const row = (cells) => P.parseRow(cells, m);
  const base = ["Đặt giới hạn", "No limit", "VND-TS", "76.850", "1.382.379", "A\n123456789012345"];
  assert.deepEqual(row(base), { account_id: "123456789012345", name: "A", balance: "76850.00", spend: "1382379.00", spend_cap: "0.00", daily_limit: "0.00", currency: "VND" });
  assert.equal(row(["-", ...base.slice(1)]).spend_cap, undefined, '"-" = không rõ, không gửi (giữ giá trị cũ)');
  assert.equal(row(["1.000,50", ...base.slice(1)]).spend_cap, "1000.50");
  assert.equal(P.parseMoney("154,59"), "154.59");
  assert.equal(P.parseMoney("1.382.379"), "1382379.00");
  assert.equal(P.parseMoney("Thêm ghi chú"), null);
  assert.equal(P.normalizeCurrency("VND-TS"), "VND");
  assert.equal(P.normalizeCurrency("usd"), "USD");
  assert.equal(P.normalizeCurrency("-"), undefined);
});

test('tách tên + ID: "tên\\nID 12-18 số" và BM "tên BM\\nID"', () => {
  assert.deepEqual(P.splitAccountText("HT38(+7) 9/12 SAGA\n5523860191061880"), { id: "5523860191061880", name: "HT38(+7) 9/12 SAGA" });
  assert.deepEqual(P.splitAccountText("2K5 Nolimit agency\n826074935024906"), { id: "826074935024906", name: "2K5 Nolimit agency" });
});

test("isAccountCell: chỉ nhận ID 12-18 số ở dòng cuối; loại tiêu đề/tổng", () => {
  assert.equal(P.isAccountCell("A\n5523860191061880"), true);
  assert.equal(P.isAccountCell("Tài khoản"), false);
  assert.equal(P.isAccountCell("Tài khoản quảng cáo\n1234567890123"), false);
  assert.equal(P.isAccountCell("MIX"), false);
  assert.equal(P.isAccountCell("A\n12345"), false);
  assert.equal(P.isAccountCell(""), false);
});

test("config thiếu cột checkbox: dòng có thêm 1 ô vẫn map đúng", () => {
  const keys = KEYS.slice(1);   // config không liệt kê checkbox, dòng thật vẫn 22 ô
  const { cells, columnMap } = P.findDivGridRows(grid([REAL]), JSON.stringify(keys.map((key) => ({ key, show: true }))));
  assert.equal(cells.length, 1);
  assert.equal(columnMap.account, 2);
  assert.equal(P.parseRow(cells[0], columnMap).account_id, "5523860191061880");
});

test("không có config: dùng dòng tiêu đề TT/Tài khoản, map theo tiêu đề", () => {
  const nodes = grid([REAL]);
  const { cells, columnMap } = P.findDivGridRows(nodes, null);
  // Header giả dùng khóa làm tiêu đề cho cột lạ; cột TT + Tài khoản đủ để định vị dòng dữ liệu.
  assert.equal(cells.length, 1);
  assert.equal(P.parseRow(cells[0], columnMap).account_id, "5523860191061880");
  assert.equal(P.parseRow(cells[0], columnMap).status_text, "Hoạt động");
});

test("không phụ thuộc class hash: mã nguồn extension không chứa class của SMIT", () => {
  const fs = require("node:fs");
  for (const f of ["parse.js", "content.js"]) {
    const src = fs.readFileSync(new URL(`../${f}`, import.meta.url), "utf8");
    assert.equal(/f742bf70d4|e703a32411/.test(src), false, f);
  }
  const content = fs.readFileSync(new URL("../content.js", import.meta.url), "utf8");
  assert.match(content, /\.ads-check-container/);
});

test("khóa lệch số cột và không có header: trả rỗng (không đoán bừa)", () => {
  const { cells } = P.findDivGridRows(grid([REAL], { header: false }), JSON.stringify(["account", "balance", "x", "y", "z"].map((key) => ({ key, show: true }))));
  assert.deepEqual(cells, []);
});
