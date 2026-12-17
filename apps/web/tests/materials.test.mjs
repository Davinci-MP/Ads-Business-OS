import test from "node:test";
import assert from "node:assert/strict";
import { buildSaleBody, currentMonthKey, filterByBuyerKind, formatUsd, formatVndAmount, normalizeQuantity, normalizeUnitPrice, paymentLabel, salePreview, saleTotal } from "../lib/materials.mjs";

test("định dạng USD và VNĐ kiểu Việt Nam", () => {
  assert.equal(formatUsd("403.85"), "$403,85");
  assert.equal(formatUsd("5"), "$5,00");
  assert.equal(formatUsd("1234567.5"), "$1.234.567,50");
  assert.equal(formatUsd("-12.3"), "-$12,30");
  assert.equal(formatVndAmount("10325900"), "10.325.900 đ");
  assert.equal(formatVndAmount("10325900.000000"), "10.325.900 đ");
});

test("THÀNH TIỀN = số lượng × đơn giá chính xác, không lỗi float", () => {
  assert.equal(saleTotal("3", "0.1"), "0.30"); // float: 0.30000000000000004
  assert.equal(saleTotal("3", "5"), "15.00");
  assert.equal(saleTotal("2", "7.5"), "15.00");
  assert.equal(saleTotal("3", "0.125"), "0.375");
  assert.equal(saleTotal("1", "403.85"), "403.85");
  assert.equal(saleTotal("999999", "9999.9999"), "9999989900.0001"); // = 999999 × 10000 − 999999 × 0.0001
  assert.equal(saleTotal("0", "5"), null);
  assert.equal(saleTotal("1.5", "5"), null);
  assert.equal(saleTotal("2", "5.00001"), null);
  assert.equal(saleTotal("2", ""), null);
  assert.equal(normalizeQuantity(" 12 "), "12");
  assert.equal(normalizeUnitPrice("7,5"), null);
});

test("xem trước đơn bán", () => {
  assert.equal(salePreview("3", "5"), "3 × $5,00 = $15,00");
  assert.equal(salePreview("2", "7.5"), "2 × $7,50 = $15,00");
  assert.equal(salePreview("", "5"), null);
});

test("lọc khách CRM / khách lẻ", () => {
  const rows = [{ id: 1, customer_id: 4, buyer_id: null }, { id: 2, customer_id: null, buyer_id: 9 }, { id: 3, customer_id: null, buyer_id: 8 }];
  assert.deepEqual(filterByBuyerKind(rows, "CRM").map((r) => r.id), [1]);
  assert.deepEqual(filterByBuyerKind(rows, "RETAIL").map((r) => r.id), [2, 3]);
  assert.equal(filterByBuyerKind(rows, "ALL").length, 3);
});

test("buildSaleBody chỉ gửi một loại khách", () => {
  const base = { saleDate: "2026-12-05", itemType: "VIA", quantity: "2", unitPrice: "5", paymentStatus: "PAID" };
  assert.deepEqual(buildSaleBody({ ...base, party: { mode: "CRM", customerId: "7" } }).body,
    { sale_date: "2026-12-05", item_type: "VIA", quantity: 2, unit_price_usd: "5", payment_status: "PAID", customer_id: 7 });
  const retail = buildSaleBody({ ...base, party: { mode: "RETAIL", buyerName: "  Anh Lẻ " }, note: "x" }).body;
  assert.equal(retail.buyer_name, "Anh Lẻ");
  assert.equal(retail.customer_id, undefined);
  assert.equal(buildSaleBody({ ...base, party: { mode: "RETAIL", buyerId: "3", buyerName: "bỏ qua" } }).body.buyer_id, 3);
  assert.match(buildSaleBody({ ...base, party: { mode: "CRM", customerId: "" } }).error, /khách CRM/);
  assert.match(buildSaleBody({ ...base, party: { mode: "RETAIL" } }).error, /khách lẻ/);
  assert.match(buildSaleBody({ ...base, quantity: "0", party: { mode: "CRM", customerId: 1 } }).error, /Số lượng/);
  assert.match(buildSaleBody({ ...base, unitPrice: "-1", party: { mode: "CRM", customerId: 1 } }).error, /Đơn giá/);
  assert.match(buildSaleBody({ ...base, itemType: "BM", party: { mode: "CRM", customerId: 1 } }).error, /loại hàng/);
});

test("nhãn thanh toán và tháng hiện tại theo giờ Việt Nam", () => {
  assert.equal(paymentLabel("PAID"), "DONE");
  assert.equal(paymentLabel("UNPAID"), "CHƯA TT");
  assert.equal(currentMonthKey(new Date("2026-12-31T20:00:00Z")), "2027-01"); // đã sang 01/01 ở Việt Nam
});
