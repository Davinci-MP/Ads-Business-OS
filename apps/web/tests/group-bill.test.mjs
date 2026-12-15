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
