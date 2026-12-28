import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { SYNC_FILTERS, filterSyncItems, initialSelection, isSelectable, syncDateBounds, syncDay, syncDiff, syncItemKey, syncUsd, syncVnd } from "../lib/customer-sync-preview.ts";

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
  assert.deepEqual(SYNC_FILTERS.map(([key]) => filterSyncItems(items, key).length), [4, 1, 1, 1]);
  assert.deepEqual(SYNC_FILTERS.map(([, label]) => label), ["Tất cả", "Thêm mới", "Lệch số tiền", "Lỗi"]);
});

test("D-133: khách theo dõi Chênh không tích sẵn nhưng vẫn chọn được, có cảnh báo vàng", () => {
  const row = { ...item("ADD", "1", false), warning: "Khách có theo dõi Chênh O:P — tự kiểm tra trước khi chọn" };
  assert.equal(initialSelection([row]).size, 0);
  assert.equal(isSelectable(row), true);
  assert.match(modal, /item\.warning && <div className="[^"]*--warning-soft[^"]*"/);
});

test("D-133: định dạng tiền không qua số thực, trống khác 0", () => {
  assert.equal(syncVnd(null), "—");
  assert.equal(syncVnd("0"), "0 đ");
  assert.equal(syncDiff("9064"), "+9.064 đ");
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
  assert.match(modal, /chỉ xem trước đối chiếu — chưa ghi lên Sheet nội bộ/);
});
