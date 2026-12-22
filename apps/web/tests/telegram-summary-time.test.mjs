import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const page = readFileSync(new URL("../app/telegram/page.tsx", import.meta.url), "utf8");

test("D-127: cấu hình báo cáo ngày có ô giờ tin tổng kết Admin, đọc/ghi admin_summary_time", () => {
  assert.match(page, /Giờ gửi tin tổng kết Admin/);
  assert.match(page, /id="admin-summary-time"[\s\S]*type="time"/);
  assert.match(page, /admin_summary_time: adminSummaryTime/);
  assert.equal((page.match(/setAdminSummaryTime\(dailyCfg\.admin_summary_time \?\? ""\)/g) || []).length, 2);
});

test("D-127: để trống = mặc định D-126 và có nút quay về mặc định; hàng cấu hình wrap được trên mobile", () => {
  assert.match(page, /Dùng mặc định/);
  assert.match(page, /chốt lúc 17:00/);
  assert.match(page, /daily-summary-time flex items-center gap-\[10px\] flex-wrap/);
});

test("D-127: không đổi lịch gửi khách (send_time) và nút Lưu lịch gửi", () => {
  assert.match(page, /send_time: dailyTime/);
  assert.match(page, /Lưu lịch gửi/);
});
