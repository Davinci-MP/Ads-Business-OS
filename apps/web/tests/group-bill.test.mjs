import test from "node:test";
import assert from "node:assert/strict";
import { buildApproveBody, confidenceLabel, normalizeAmountInput } from "../lib/group-bill.mjs";

test("normalizeAmountInput chỉ nhận số thập phân dương thuần", () => {
  assert.equal(normalizeAmountInput(" 1500000 "), "1500000");
  assert.equal(normalizeAmountInput("250.5"), "250.5");
  for (const bad of ["", "0", "-5", "1.500.000", "1,5", "1e3", "abc", "1.1234567", "999999999999999"]) assert.equal(normalizeAmountInput(bad), null, bad);
});

test("buildApproveBody giữ số tiền dạng chuỗi và bắt buộc khách/tiền tệ", () => {
  const ok = buildApproveBody({ customerId: "7", amount: "1450000", currency: "VND" });
  assert.deepEqual(ok.body, { approve: true, customer_id: 7, amount: "1450000", currency: "VND", confirm_duplicate: false });
  assert.match(buildApproveBody({ customerId: "", amount: "1", currency: "VND" }).error, /khách/);
  assert.match(buildApproveBody({ customerId: 1, amount: "0", currency: "VND" }).error, /số tiền/);
  assert.match(buildApproveBody({ customerId: 1, amount: "5", currency: "EUR" }).error, /tiền tệ/);
});

test("bill nghi trùng cần xác nhận rõ mới được duyệt", () => {
  const dup = { customerId: 1, amount: "5", currency: "USDT", duplicateWarning: "Trùng phiếu #3" };
  assert.match(buildApproveBody(dup).error, /trùng/);
  assert.equal(buildApproveBody({ ...dup, confirmDuplicate: true }).body.confirm_duplicate, true);
});

test("confidenceLabel", () => {
  assert.equal(confidenceLabel("0.93"), "Cao");
  assert.equal(confidenceLabel("0.7"), "Trung bình");
  assert.match(confidenceLabel("0.2"), /Thấp/);
  assert.equal(confidenceLabel(null), "Không rõ");
});

import { initialCustomerId, orderCustomers, suggestionBadge } from "../lib/group-bill.mjs";

test("suggestionBadge: low hoặc chưa có khách đều là Chưa rõ", () => {
  assert.deepEqual(suggestionBadge(5, "high"), { label: "Cao", tone: "high" });
  assert.equal(suggestionBadge(5, "medium").label, "Trung bình");
  assert.equal(suggestionBadge(5, "low").label, "Chưa rõ");
  assert.equal(suggestionBadge(null, "high").label, "Chưa rõ");
  assert.equal(suggestionBadge(5, undefined).label, "Chưa rõ");
});

test("initialCustomerId điền sẵn gợi ý nhưng ưu tiên khách đã xác định", () => {
  assert.equal(initialCustomerId({ customer_id: null, suggested_customer_id: 9 }), "9");
  assert.equal(initialCustomerId({ customer_id: 3, suggested_customer_id: 9 }), "3");
  assert.equal(initialCustomerId({ customer_id: null, suggested_customer_id: null }), "");
});

test("orderCustomers xếp khách cùng Team lên đầu", () => {
  const all = [{ id: 1, name: "Zed" }, { id: 2, name: "Ánh" }, { id: 3, name: "Bình" }, { id: 4, name: "An" }];
  const { inScope, rest } = orderCustomers(all, [1, 3]);
  assert.deepEqual(inScope.map((c) => c.id), [3, 1]);
  assert.deepEqual(rest.map((c) => c.id), [4, 2]);
  assert.deepEqual(orderCustomers(all, undefined).inScope, []);
});

import { convertUsdtToVnd, formatVi, formatVnd, previewUsdtVnd, rateReminder, sheetBadge } from "../lib/group-bill.mjs";

test("USDT × tỉ giá dùng BigInt, không lỗi float, làm tròn half-up", () => {
  assert.equal(convertUsdtToVnd("400", "26200"), "10480000");
  assert.equal(convertUsdtToVnd("0.1", "26199.5"), "2620"); // 2619.95 -> 2620
  assert.equal(convertUsdtToVnd("0.3", "3"), "1"); // 0.9 -> 1, float cho 0.8999…
  assert.equal(convertUsdtToVnd("1.5", "1"), "2"); // half-up
  assert.equal(convertUsdtToVnd("1.4", "1"), "1");
  assert.equal(convertUsdtToVnd("12345678.123456", "26200.5"), "323462939674"); // số lớn vẫn chính xác
  assert.equal(convertUsdtToVnd("400", ""), null);
  assert.equal(convertUsdtToVnd("400", "0"), null);
  assert.equal(convertUsdtToVnd("abc", "26200"), null);
});

test("định dạng VNĐ và dòng xem trước", () => {
  assert.equal(formatVi("10480000"), "10.480.000");
  assert.equal(formatVi("26200.5"), "26.200,5");
  assert.equal(formatVnd("1500000"), "1.500.000 đ");
  assert.equal(previewUsdtVnd("400", "26200"), "400 USDT × 26.200 = 10.480.000 đ");
  assert.equal(previewUsdtVnd("400", ""), null);
});

test("buildApproveBody gửi exchange_rate chỉ cho USDT", () => {
  const usdt = buildApproveBody({ customerId: 1, amount: "400", currency: "USDT", exchangeRate: " 26200 " });
  assert.equal(usdt.body.exchange_rate, "26200");
  assert.equal(buildApproveBody({ customerId: 1, amount: "400", currency: "USDT", exchangeRate: "" }).body.exchange_rate, undefined);
  assert.equal(buildApproveBody({ customerId: 1, amount: "400", currency: "VND", exchangeRate: "26200" }).body.exchange_rate, undefined);
  assert.match(buildApproveBody({ customerId: 1, amount: "400", currency: "USDT", exchangeRate: "26,200" }).error, /Tỉ giá/);
});

test("nhắc tỉ giá và huy hiệu ghi Sheet", () => {
  assert.match(rateReminder("USDT", ""), /Chưa nhập tỉ giá/);
  assert.match(rateReminder("USDT", "26.2"), /quá thấp/);
  assert.equal(rateReminder("USDT", "26200"), "");
  assert.equal(rateReminder("VND", ""), "");
  assert.deepEqual(sheetBadge({ status: "APPROVED", sheet_sync_status: "SYNCED", sheet_tab_name: "T12/2026", sheet_row: 5 }),
    { tone: "ok", label: "Đã ghi Sheet (Tab T12/2026 · Dòng 5)", canRetry: false });
  const failed = sheetBadge({ status: "APPROVED", sheet_sync_status: "FAILED", sheet_sync_error: "Cần quyền Editor" });
  assert.deepEqual(failed, { tone: "error", label: "Cần quyền Editor", canRetry: true });
  assert.equal(sheetBadge({ status: "PENDING" }), null);
});
