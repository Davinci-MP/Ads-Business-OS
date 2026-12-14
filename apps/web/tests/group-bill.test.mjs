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
