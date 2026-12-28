import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { filterByText } from "../lib/compact-selection.ts";
import { SYNC_FILTERS, filterSyncItems, initialSelection, isSelectable, sortSyncItems, syncConflictReason, syncDateBounds, syncDay, syncDiff, syncItemKey, syncPosition, syncSearchText, syncUsd, syncVnd } from "../lib/customer-sync-preview.ts";

const modal = readFileSync(new URL("../app/sheets/customer-sync-preview.tsx", import.meta.url), "utf8");
const page = readFileSync(new URL("../app/sheets/page.tsx", import.meta.url), "utf8");
const item = (status, act, default_selected = status === "ADD") => ({ customer_id: 1, date: "2026-12-11", ad_account_id: act, status, default_selected, customer_row: 4, internal_row: null });

test("D-133: mặc định hôm qua giờ Việt Nam, ép trong kỳ của nguồn", () => {
  assert.deepEqual(syncDateBounds("2026-12", new Date("2026-12-11T18:30:00Z")), { min: "2026-12-01", max: "2026-12-31", initial: "2026-12-11" });
  assert.equal(syncDateBounds("2026-12", new Date("2026-12-11T16:30:00Z")).initial, "2026-12-10");
  assert.equal(syncDateBounds("2026-11", new Date("2026-12-11T05:00:00Z")).initial, "2026-11-30");
  assert.equal(syncDateBounds("2027-02", new Date("2026-12-11T05:00:00Z")).max, "2027-02-28");
  assert.equal(syncDateBounds("2027-01", new Date("2026-12-31T05:00:00Z")).initial, "2027-01-01");
});

test("D-133: chỉ dòng Thêm mới được tích sẵn; dòng lệch, khớp, lỗi thì không", () => {
  const items = [item("ADD", "1"), item("CONFLICT", "2"), item("MATCHED", "3"), item("SKIPPED_ERROR", "4", true)];
  assert.deepEqual([...initialSelection(items)], [syncItemKey(items[0])]);
  assert.deepEqual(items.map(isSelectable), [true, true, false, false]);
  assert.deepEqual(SYNC_FILTERS.map(([key]) => filterSyncItems(items, key).length), [4, 1, 1, 1, 1]);
  assert.deepEqual(SYNC_FILTERS.map(([, label]) => label), ["Tất cả", "Thêm mới", "Lệch số tiền", "Lỗi", "Đã khớp"]);
});

test("D-133: khách theo dõi Chênh không tích sẵn nhưng vẫn chọn được, có cảnh báo vàng", () => {
  const row = { ...item("ADD", "1", false), warning: "Khách có theo dõi Chênh O:P — tự kiểm tra trước khi chọn" };
  assert.equal(initialSelection([row]).size, 0);
  assert.equal(isSelectable(row), true);
  assert.match(modal, /item\.warning && <div className="[^"]*--warning-soft[^"]*"/);
});

const full = (status, name, date, act, extra = {}) => ({ ...item(status, act), name, date, customer_id: name.length, account_name: null, customer_usd: null, internal_usd: null, ...extra });

test("D-133: sắp Lỗi → Lệch → Thêm mới → Đã khớp, trong nhóm theo Khách → Ngày", () => {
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

test("D-133: menu chỉ hiện với Admin; modal chỉ gọi endpoint preview và ghi rõ chưa ghi Sheet", () => {
  assert.match(page, /\.\.\.\(isAdmin \? \[\{ label: "Xem trước đồng bộ từ Sheet khách → Nội bộ"/);
  assert.match(page, /showSyncPreview && selected && isAdmin && \(/);
  assert.deepEqual(modal.match(/(post|put|patch|delete)Json(?=<|\()/g), ["postJson"]);
  assert.match(modal, /sync-from-customer-sheets\/preview/);
  assert.match(modal, /size="xl"/);
  assert.match(modal, /<Th>Ngày<\/Th><Th>TKQC<\/Th><Th>Trạng thái<\/Th><Th num>Sheet khách<\/Th><Th num>Nội bộ<\/Th><Th num>Chênh lệch<\/Th><Th>Ghi chú \/ Vị trí<\/Th>/);
  assert.match(modal, /chỉ xem trước đối chiếu — chưa ghi lên Sheet nội bộ/);
});
