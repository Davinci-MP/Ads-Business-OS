import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { filterByText } from "../lib/compact-selection.ts";
import { SYNC_FILTERS, filterSyncItems, isSelectable, sortSyncItems, syncConflictReason, syncCustomers, syncDateBounds, syncDay, syncDiff, syncExecuteBody, syncItemKey, syncPosition, syncSelectAll, syncSelection, syncSearchText, syncUsd, syncVnd } from "../lib/customer-sync-preview.ts";

const modal = readFileSync(new URL("../app/sheets/customer-sync-preview.tsx", import.meta.url), "utf8");
const page = readFileSync(new URL("../app/sheets/page.tsx", import.meta.url), "utf8");
const item = (status, act) => ({ customer_id: 1, date: "2026-12-11", ad_account_id: act, status, customer_row: 4, internal_row: null });

test("D-133: mặc định hôm qua giờ Việt Nam, ép trong kỳ của nguồn", () => {
  assert.deepEqual(syncDateBounds("2026-12", new Date("2026-12-11T18:30:00Z")), { min: "2026-12-01", max: "2026-12-31", initial: "2026-12-11" });
  assert.equal(syncDateBounds("2026-12", new Date("2026-12-11T16:30:00Z")).initial, "2026-12-10");
  assert.equal(syncDateBounds("2026-11", new Date("2026-12-11T05:00:00Z")).initial, "2026-11-30");
  assert.equal(syncDateBounds("2027-02", new Date("2026-12-11T05:00:00Z")).max, "2027-02-28");
  assert.equal(syncDateBounds("2027-01", new Date("2026-12-31T05:00:00Z")).initial, "2027-01-01");
});

test("D-133: quét xong không tích sẵn dòng nào; dòng khớp, lỗi không chọn được", () => {
  const items = [item("ADD", "1"), item("CONFLICT", "2"), item("MATCHED", "3"), item("SKIPPED_ERROR", "4")];
  assert.match(modal, /setResult\(data\); setSelected\(new Set\(\)\);/);
  assert.doesNotMatch(modal, /default_selected/);
  assert.deepEqual(items.map(isSelectable), [true, true, false, false]);
  assert.deepEqual(SYNC_FILTERS.map(([key]) => filterSyncItems(items, key).length), [3, 1, 1, 1]);  // không có chip hay dòng "Đã khớp"
  assert.deepEqual(SYNC_FILTERS.map(([, label]) => label), ["Cần xử lý", "Thêm mới", "Lệch số tiền", "Lỗi"]);
});

test("D-133: khách theo dõi Chênh vẫn tự chọn được, có cảnh báo vàng", () => {
  const row = { ...item("ADD", "1"), warning: "Khách có theo dõi Chênh O:P — tự kiểm tra trước khi chọn" };
  assert.equal(isSelectable(row), true);
  assert.match(modal, /item\.warning && <div className="[^"]*--warning-soft[^"]*"/);
});

const full = (status, name, date, act, extra = {}) => ({ ...item(status, act), name, date, customer_id: name.length, account_name: null, customer_usd: null, internal_usd: null, ...extra });

test("D-133: sắp Lỗi → Lệch → Thêm mới, trong nhóm theo Khách → Ngày", () => {
  const items = [full("MATCHED", "ANNA", "2026-12-01", "1"), full("ADD", "ANNA", "2026-12-02", "2"), full("CONFLICT", "ZED", "2026-12-01", "3"),
    full("CONFLICT", "ANNA", "2026-12-11", "4"), full("CONFLICT", "ANNA", "2026-12-09", "5"), full("SKIPPED_ERROR", "ZED", null, "6")];
  assert.deepEqual(sortSyncItems(items).map((row) => row.ad_account_id), ["6", "5", "4", "3", "2", "1"]);
  assert.equal(items[0].ad_account_id, "1");  // không đổi mảng gốc
});

test("D-133: lọc theo tên khách, tên TKQC, ID TK, không phân biệt dấu", () => {
  const items = [full("ADD", "Đông Á", "2026-12-01", "1486676398495855"), full("ADD", "NIKA", "2026-12-01", "796211631483777", { account_name: "Shop Hè" })];
  const ids = (query) => filterByText(items, query, syncSearchText).map((row) => row.name);
  assert.deepEqual(ids(" dong a "), ["Đông Á"]);
  assert.deepEqual(ids("shop he"), ["NIKA"]);
  assert.deepEqual(ids("act_7962"), ["NIKA"]);
  assert.equal(ids("").length, 2);
  assert.equal(ids("khong co").length, 0);
});

test("D-133: ghi chú nêu cột bị lệch và vị trí dòng hai Sheet", () => {
  const row = full("CONFLICT", "A", "2026-12-01", "1", { customer_vnd: "500", internal_vnd: "400", internal_usd: "0.00", customer_row: 12, internal_row: 9 });
  assert.equal(syncConflictReason(row), "Khác VND");
  assert.equal(syncConflictReason({ ...row, customer_usd: "5.00" }), "Khác VND và USD");
  assert.equal(syncConflictReason({ ...row, internal_vnd: "500", customer_usd: "5.00" }), "Khác USD");
  assert.equal(syncPosition(row), "Sheet khách dòng 12 · Nội bộ dòng 9");
  assert.equal(syncPosition(full("ADD", "A", "2026-12-01", "1")), "Sheet khách dòng 4 · Nội bộ chưa có dòng");
  assert.equal(syncPosition(full("SKIPPED_ERROR", "A", null, null, { customer_row: null })), null);
});

test("D-133: định dạng tiền không qua số thực, trống khác 0", () => {
  assert.equal(syncVnd(null), "—");
  assert.equal(syncVnd("0"), "0 đ");
  assert.equal(syncDiff("117846"), "+117.846 đ");
  assert.equal(syncDiff("-9064"), "-9.064 đ");
  assert.equal(syncDiff("0"), "0 đ");
  assert.equal(syncUsd("1568.38"), "1.568,38 USD");
  assert.equal(syncUsd("0.00"), null);
  assert.equal(syncDay("2026-12-11"), "11/12");
});

test("D-133: menu chỉ hiện với Admin; ghi phải qua hộp thoại xác nhận, cờ máy chủ và khóa bấm đúp", () => {
  assert.match(page, /\.\.\.\(isAdmin \? \[\{ label: "Xem trước đồng bộ từ Sheet khách → Nội bộ"/);
  assert.match(page, /showSyncPreview && selected && isAdmin && \(/);
  assert.deepEqual(modal.match(/(post|put|patch|delete)Json(?=<|\()/g), ["postJson", "postJson"]);
  assert.match(modal, /sync-from-customer-sheets\/execute/);
  assert.match(modal, /disabled=\{busy \|\| !result\.writes_enabled \|\| chosen\.items\.length === 0\} onClick=\{\(\) => setConfirming\(true\)\}/);
  assert.match(modal, /if \(!result \|\| writeLock\.current\) return;/);
  assert.match(modal, /\["Đã khớp", result\.summary\.matched\]/);
  assert.match(modal, /sync-from-customer-sheets\/preview/);
  assert.match(modal, /size="xl"/);
  assert.match(modal, /<Th>Ngày<\/Th><Th>TKQC<\/Th><Th>Trạng thái<\/Th><Th num>Sheet khách<\/Th><Th num>Nội bộ<\/Th><Th num>Chênh lệch<\/Th><Th>Ghi chú \/ Vị trí<\/Th>/);
  assert.match(modal, /Đang chọn khách có theo dõi Chênh O:P/);
});

test("D-133: dòng bị chặn không tích được; tóm tắt xác nhận và dữ liệu gửi giữ nguyên chuỗi tiền", () => {
  const rows = [full("ADD", "NIKA", "2026-12-01", "1", { customer_vnd: "250117846", customer_rate: null }), full("CONFLICT", "BOWL", "2026-12-01", "2", { warning: "Chênh", customer_usd: "27.11", customer_rate: "27000", internal_rate: "27000" }),
    full("CONFLICT", "BOWL", "2026-12-02", "3", { blocked: "Tỷ giá khác" }), full("MATCHED", "BOWL", "2026-12-03", "4")];
  assert.equal(isSelectable(rows[2]), false);
  const chosen = syncSelection(rows, new Set(rows.map(syncItemKey)));
  assert.deepEqual([chosen.items.length, chosen.add, chosen.conflict, chosen.customers, chosen.warned], [2, 1, 1, 1, ["BOWL"]]);
  const body = syncExecuteBody({ date_from: "2026-12-01", date_to: "2026-12-03" }, chosen.items);
  assert.equal(body.confirm, true);
  assert.deepEqual([body.items[0].customer_vnd, body.items[1].customer_usd, body.items[1].customer_rate], ["250117846", "27.11", "27000"]);
  assert.equal("name" in body.items[0], false);
  assert.equal(syncConflictReason({ ...rows[1], internal_usd: "27.11", customer_vnd: "1", internal_vnd: "1", internal_rate: "26500" }), "Khác tỷ giá");
});

test("D-133: dropdown khách đếm dòng cần xử lý, sắp A–Z, tách khách trùng tên", () => {
  const items = [full("ADD", "SAGA", "2026-12-01", "1", { customer_id: 7 }), full("CONFLICT", "SAGA", "2026-12-02", "2", { customer_id: 7 }), full("MATCHED", "SAGA", "2026-12-03", "3", { customer_id: 7 }),
    full("SKIPPED_ERROR", "Đông Á", null, null, { customer_id: 8 }), full("ADD", "ALL", "2026-12-01", "4", { customer_id: 9 }), full("ADD", "ALL", "2026-12-01", "5", { customer_id: 3 }), full("MATCHED", "NIKA", "2026-12-01", "6", { customer_id: 2 })];
  assert.deepEqual(syncCustomers(items), [{ id: 3, name: "ALL", count: 1 }, { id: 9, name: "ALL", count: 1 }, { id: 8, name: "Đông Á", count: 1 }, { id: 7, name: "SAGA", count: 2 }]);
});

test("D-133: Chọn tất cả chỉ tích dòng đang hiển thị được phép, bỏ qua Chênh, lỗi và dòng bị chặn", () => {
  const [add, conflict, blocked, error, warned, other] = [full("ADD", "BOWL", "2026-12-01", "1"), full("CONFLICT", "BOWL", "2026-12-01", "2"), full("ADD", "NIKA", "2026-12-01", "3", { blocked: "Có thể sai ID TK" }),
    full("SKIPPED_ERROR", "SAGA", "2026-12-01", "4"), full("ADD", "TOMMY", "2026-12-01", "5", { warning: "Chênh" }), full("ADD", "ẨN", "2026-12-01", "6")];
  const visible = [add, conflict, blocked, error, warned], keys = (...rows) => new Set(rows.map(syncItemKey));
  const state = ({ checked, indeterminate, disabled, skipped }) => [checked, indeterminate, disabled, skipped];

  const none = syncSelectAll(visible, keys(other));
  assert.deepEqual(state(none), [false, false, false, 1]);
  assert.deepEqual(none.next, keys(other, add, conflict));  // dòng bị bộ lọc ẩn giữ nguyên
  const some = syncSelectAll(visible, keys(add));
  assert.deepEqual(state(some), [false, true, false, 1]);
  assert.deepEqual(some.next, keys(add, conflict));
  const every = syncSelectAll(visible, keys(other, add, conflict, warned));
  assert.deepEqual(state(every), [true, false, false, 1]);
  assert.deepEqual(every.next, keys(other));
  // Chỉ còn khách theo dõi Chênh: không tích hàng loạt được, chỉ bỏ tích được
  assert.deepEqual(state(syncSelectAll([warned], new Set())), [false, false, true, 1]);
  assert.deepEqual(state(syncSelectAll([warned], keys(warned))), [false, true, false, 1]);
  assert.equal(syncSelectAll([warned], keys(warned)).next.size, 0);
  assert.deepEqual(state(syncSelectAll([blocked, error], new Set())), [false, false, true, 0]);
});
