import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { crossCheckNote, holdSettingsError, rowState, statusLabel } from "../lib/daily-report.ts";

const page = readFileSync(new URL("../app/telegram/page.tsx", import.meta.url), "utf8");
const missing = { sheet_status: "OK", yesterday_row_missing: true };

test("D-132: badge vàng chỉ khi thiếu dòng và dữ liệu nội bộ có chi tiêu", () => {
  assert.deepEqual(statusLabel({ ...missing, missing_input_check: "POSSIBLE_MISSING_INPUT" }), { text: "Nghi quên nhập (SMIT có tiêu)", tone: "warning" });
  for (const check of ["UNKNOWN", "NO_SPEND", null, undefined]) {
    assert.equal(statusLabel({ ...missing, missing_input_check: check }).text, "Không có dòng hôm qua");
  }
  assert.equal(statusLabel({ ...missing, yesterday_row_missing: false, missing_input_check: "POSSIBLE_MISSING_INPUT" }).text, "Đã có số liệu");
  assert.equal(crossCheckNote({ ...missing, missing_input_check: "UNKNOWN" }), "Chưa đối chiếu được SMIT");
  for (const check of ["NO_SPEND", "POSSIBLE_MISSING_INPUT", null]) assert.equal(crossCheckNote({ ...missing, missing_input_check: check }), null);
});

test("D-132: khách bị giữ lại hiện rõ là chờ nhập", () => {
  assert.equal(rowState({ ...missing, held_for_input: true, will_send: false }).text, "Giữ lại chờ nhập");
  assert.equal(rowState({ ...missing, held_for_input: true, already_sent_today: true }).text, "Đã gửi");
});

test("D-132: bật nhắc phải có Chat ID nhóm và giờ hợp lệ", () => {
  assert.match(holdSettingsError("20", "", true, "08:50"), /Chat ID nhóm nhân viên/);
  assert.match(holdSettingsError("20", "-100123", true, ""), /giờ nhắc/);
  assert.equal(holdSettingsError("20", "-100123", true, "08:50"), null);
  assert.equal(holdSettingsError("20", "", false, "08:50"), null);
});

test("D-132: tab Báo cáo đọc/ghi công tắc và giờ nhắc", () => {
  assert.match(page, /staff_reminder_enabled: reminderOn, staff_reminder_time: reminderTime/);
  assert.equal((page.match(/setReminderOn\(dailyCfg\.staff_reminder_enabled \?\? false\)/g) || []).length, 2);
  assert.match(page, /aria-label="Giờ nhắc nhóm nhân viên"/);
});
