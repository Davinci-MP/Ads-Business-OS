import test from "node:test";
import assert from "node:assert/strict";
import { staffAuditCsv } from "../lib/staff-audit.ts";

const log = {
  id: 1, username: "Nguyễn Văn A", role: "ADMIN", action_type: "STAFF_CRUD",
  target_bm_id: "123", target_account_ids: null, recipient_info: null,
  status: "SUCCESS", detail: 'Đã lưu, tên "Nhân viên"\nDòng thứ hai', created_at: "2026-12-04T12:30:00Z",
};

test("staff audit CSV has UTF-8 BOM and exactly the seven requested columns", () => {
  const csv = staffAuditCsv([log]);
  assert.deepEqual([...Buffer.from(csv).subarray(0, 3)], [0xef, 0xbb, 0xbf]);
  assert.equal(csv.split("\r\n")[0], '\uFEFF"Thời gian","Người thực hiện","Vai trò","Hành động","Đối tượng","Trạng thái","Chi tiết"');
  assert.match(csv, /19:30:00/);
  assert.ok(csv.includes('"Nguyễn Văn A","ADMIN","STAFF_CRUD","123","SUCCESS"'));
  assert.ok(csv.includes('"Đã lưu, tên ""Nhân viên""\nDòng thứ hai"'));
});

test("staff audit CSV supports account targets, recipient fallback and Excel formula protection", () => {
  const csv = staffAuditCsv([{ ...log, username: null, role: null, created_at: null,
    target_bm_id: null, target_account_ids: ["111", "222"], detail: null, recipient_info: "=1+1",
  }]);
  assert.ok(csv.endsWith('"","Hệ thống","","STAFF_CRUD","111, 222","SUCCESS","\'=1+1"'));
});

test("empty staff audit export still contains the BOM and CSV header", () => {
  assert.equal(staffAuditCsv([]).split("\r\n").length, 1);
  assert.ok(staffAuditCsv([]).startsWith("\uFEFF"));
});

test("Telegram sends keep customer/type, status and full custom text in audit CSV", () => {
  const csv = staffAuditCsv([{ ...log, action_type: "TELEGRAM_SEND", target_bm_id: null,
    recipient_info: "customer:1:custom_text",
    detail: 'Tin nhắn văn bản cho khách #1 Khách A (type=custom_text, staff_id=2)\nNội dung: Chào, "khách"',
  }]);
  assert.ok(csv.includes('"TELEGRAM_SEND","","SUCCESS"'));
  assert.ok(csv.includes('khách #1 Khách A (type=custom_text, staff_id=2)\nNội dung: Chào, ""khách""'));
});
