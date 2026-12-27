import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { filterByName } from "../lib/compact-selection.ts";
import { moneyText, resendSummary, rowState, spendText, statusLabel, summaryTimeWarning } from "../lib/daily-report.ts";

const panel = readFileSync(new URL("../app/telegram/daily-report-resend-panel.tsx", import.meta.url), "utf8");
const page = readFileSync(new URL("../app/telegram/page.tsx", import.meta.url), "utf8");
const row = { sheet_status: "OK", yesterday_row_missing: false, yesterday_spend: "1500000", currency: "VND", yesterday_totals: { VND: "1500000" }, already_sent_today: false, will_send: true };

test("D-130: tóm tắt sau khi gửi đúng mẫu, không báo đã gửi Admin khi chưa gửi được", () => {
  const done = resendSummary({ sent: 3, skipped: 5, errors: 0, admin_summary: "SENT" });
  assert.deepEqual(done, { ok: true, text: "Đã gửi 3 khách · Bỏ qua 5 · Lỗi 0 · Đã gửi báo cáo tổng hợp về bot Admin" });
  const queued = resendSummary({ sent: 3, skipped: 5, errors: 1, admin_summary: "QUEUED" });
  assert.equal(queued.ok, false);
  assert.doesNotMatch(queued.text, /Đã gửi báo cáo tổng hợp/);
});

test("D-130: cảnh báo khi giờ tổng kết sớm hơn giờ gửi, nêu rõ 00:00 là nửa đêm", () => {
  assert.match(summaryTimeWarning("00:00", "09:10"), /sớm hơn giờ gửi khách \(09:10\).*nửa đêm.*12:00/);
  assert.match(summaryTimeWarning("08:00", "09:10"), /sớm hơn/);
  assert.doesNotMatch(summaryTimeWarning("08:00", "09:10"), /nửa đêm/);
  for (const time of ["", "09:10", "12:00"]) assert.equal(summaryTimeWarning(time, "09:10"), null);
  assert.match(page, /summaryTimeWarning\(adminSummaryTime, dailyTime\)/);
});

test("D-130: tiền, trạng thái và cột gửi", () => {
  assert.equal(moneyText(null, "VND"), "—");
  assert.match(moneyText("-700000", "VND"), /-700\.000/);
  assert.match(spendText({ ...row, yesterday_totals: { USD: "12.5", VND: "100" } }), /12,50 USD · 100/);
  assert.equal(statusLabel({ ...row, yesterday_row_missing: true }).text, "Không có dòng hôm qua");
  assert.equal(statusLabel({ ...row, sheet_status: "STRUCTURE_ERROR" }).tone, "danger");
  assert.equal(rowState(row).text, "Sẽ gửi");
  assert.equal(rowState({ ...row, already_sent_today: true, will_send: false }).text, "Đã gửi");
  assert.equal(rowState({ ...row, will_send: false }).text, "Không cần gửi");
});

test("D-130: panel nằm trong tab báo cáo; gửi luôn qua Modal, checkbox mặc định bỏ tick", () => {
  assert.match(page, /<DailyReportResendPanel \/>/);
  assert.match(panel, /onClick=\{openConfirm\}/);
  assert.match(panel, /useState\(false\);\s*const \[error/);
  assert.match(panel, /const openConfirm = \(\) => \{\s*setIncludeSent\(false\)/);
  assert.match(panel, /include_already_sent: includeSent/);
  assert.match(panel, /<Th num>Chi tiêu hôm qua<\/Th><Th num>Số dư<\/Th>/);
});

test("Lọc tên khách: không phân biệt hoa/thường, dấu; ô trống trả đủ danh sách", () => {
  const rows = [{ name: "NIKA" }, { name: "Đức Hunter" }, { name: "hunter vip" }];
  const names = (query) => filterByName(rows, query).map((r) => r.name);
  assert.deepEqual(names("HUNTER"), ["Đức Hunter", "hunter vip"]);
  assert.deepEqual(names("  nik "), ["NIKA"]);
  assert.deepEqual(names("duc"), ["Đức Hunter"]);
  assert.deepEqual(names("   "), rows.map((r) => r.name));
  assert.deepEqual(names("không có"), []);
});

test("Lọc tên khách chỉ ở client: ô lọc trước nút Kiểm tra, số khách nhận và nội dung gửi không theo bộ lọc", () => {
  assert.ok(panel.indexOf('placeholder="Lọc tên khách hàng..."') < panel.indexOf("Kiểm tra số liệu\"}</Button>"));
  assert.match(panel, /onChange=\{\(e\) => setNameFilter\(e\.target\.value\)\}/);
  assert.match(panel, /Hiển thị \{rows\.length\}\/\{result\.customers\.length\} khách/);
  assert.match(panel, /const recipients = counts \? \(includeSent \? counts\.resendable : counts\.pending_send\) : null/);
  assert.match(panel, /"\/telegram\/daily-report\/resend-updated", \{ include_already_sent: includeSent \}\)/);
});
