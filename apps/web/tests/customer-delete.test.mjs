import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const page = readFileSync(new URL("../app/customers/page.tsx", import.meta.url), "utf8");

test("D-129: khách đã vô hiệu hóa có Khôi phục và Xóa vĩnh viễn ở cả bảng lẫn thẻ, không còn nút bị khóa", () => {
  assert.equal((page.match(/: inactiveActions\(customer\)\}/g) || []).length, 2);
  assert.match(page, /setRestoring\(customer\)\}>Khôi phục</);
  assert.match(page, /openPurge\(customer\)\}>Xóa vĩnh viễn</);
  assert.doesNotMatch(page, /btn danger" disabled=\{!customer\.is_active\}/);
});

test("D-129: chỉ Admin mở được hộp thoại; xóa hẳn phải có lý do và gọi permanent=true", () => {
  assert.match(page, /\{canManage && purging && <Modal/);
  assert.match(page, /\{canManage && restoring && <Modal/);
  assert.match(page, /\?permanent=true&reason=\$\{encodeURIComponent\(purgeReason\.trim\(\)\)\}/);
  assert.match(page, /disabled=\{saving \|\| !purgeReason\.trim\(\)\}/);
  assert.match(page, /Không thể hoàn tác/);
  assert.match(page, /\/customers\/\$\{restoring\.id\}\/restore/);
});

test("D-129: lỗi 409 hiện trong hộp thoại, giữ từng dòng ràng buộc", () => {
  assert.match(page, /role="alert" className="[^"]*whitespace-pre-line[^"]*"[^>]*>\{purgeError\}/);
});

test("deleteJson giữ nguyên danh sách ràng buộc tiếng Việt của máy chủ khi gặp 409", async () => {
  const { deleteJson } = await import("../lib/api.ts");
  const detail = "Không thể xóa vĩnh viễn khách A vì còn dữ liệu đang gắn:\n• Bill/phiếu nạp tiền: 2\n• TKQC đang gán: 1";
  const original = globalThis.fetch;
  globalThis.fetch = async () => new Response(JSON.stringify({ detail }), { status: 409 });
  try {
    await assert.rejects(deleteJson("/customers/2?permanent=true&reason=x"), error => error.status === 409 && error.message === detail);
  } finally { globalThis.fetch = original; }
});

test("bộ lọc trạng thái có đủ 3 nhóm và đưa về trang 1", () => {
  for (const value of ["all", "active", "inactive"]) assert.ok(page.includes(`setStatusFilter("${value}")`));
  assert.match(page, /Đã vô hiệu hóa \(\{statusCounts\.inactive\}\)/);
  assert.match(page, /setPage\(1\), \[[^\]]*statusFilter/);
});
