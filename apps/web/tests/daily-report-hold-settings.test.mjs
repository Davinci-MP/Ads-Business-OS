import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { holdSettingsError } from "../lib/daily-report.ts";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
const page = read("../app/telegram/page.tsx");
const list = read("../app/telegram/daily-report-customer-list.tsx");
const customers = read("../app/customers/page.tsx");

test("D-131: kiểm tra ngưỡng tạm hoãn và Chat ID nhóm nhân viên", () => {
  for (const ratio of ["0", "20", "100"]) assert.equal(holdSettingsError(ratio, ""), null);
  for (const ratio of ["", "101", "-1", "2.5", "abc"]) assert.match(holdSettingsError(ratio, ""), /Ngưỡng tạm hoãn/);
  assert.equal(holdSettingsError("20", " -1001234567890 "), null);
  for (const chat of ["@nhom", "-0", "12a"]) assert.match(holdSettingsError("20", chat), /Chat ID/);
});

test("D-131: tab Báo cáo có 2 ô cấu hình mới, đọc/ghi đúng trường và xếp 1 cột trên điện thoại", () => {
  assert.match(page, /Ngưỡng tạm hoãn \(%\)/);
  assert.match(page, /Chat ID nhóm nhân viên nhắc cập nhật/);
  assert.match(page, /min_updated_ratio_pct: Number\(minUpdatedRatio\), notify_staff_chat_id: staffChatId\.trim\(\)/);
  assert.equal((page.match(/setMinUpdatedRatio\(String\(dailyCfg\.min_updated_ratio_pct \?\? 20\)\)/g) || []).length, 2);
  assert.match(page, /grid grid-cols-1 gap-\[12px\] mb-\[14px\] sm:grid-cols-2/);
});

test("D-131: tạm ngưng/bật lại dùng endpoint riêng ở cả hai trang", () => {
  assert.match(list, /patchJson\(`\/customers\/\$\{id\}\/daily-report-paused`, \{ paused: value \}\)/);
  assert.match(list, /Hiện khách tạm ngưng/);
  assert.match(customers, /Tạm ngưng báo cáo ngày/);
  assert.match(customers, /dailyPaused !== Boolean\(editing\.daily_report_paused\)/);
});
