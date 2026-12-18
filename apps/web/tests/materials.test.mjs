import test from "node:test";
import assert from "node:assert/strict";
import { buildSaleBody, currentMonthKey, filterByBuyerKind, formatUsd, formatVndAmount, badgeTone, pageLabel, paginate, sumDecimals, normalizeQuantity, normalizeUnitPrice, paymentLabel, salePreview, saleTotal, buildSellBody, exportFileName, visibleTabIds, auditActionLabel, auditTone, auditSummary, formatVnTime, sellPreview, countViaLines, buildAssignmentImportBody, assignmentImportSummary, PAYMENT_OPTIONS } from "../lib/materials.mjs";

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
  assert.equal(paymentLabel("PAID"), "Đã thanh toán");
  assert.equal(paymentLabel("UNPAID"), "Chưa thanh toán");
  assert.deepEqual(PAYMENT_OPTIONS.map(([, label]) => label), ["Đã thanh toán", "Chưa thanh toán"]);
  assert.deepEqual(["Đã thanh toán", "Chưa thanh toán"].map(badgeTone), ["ok", "bad"]);
  assert.equal(currentMonthKey(new Date("2026-12-31T20:00:00Z")), "2027-01"); // đã sang 01/01 ở Việt Nam
});

test("formatVndAmount giữ dấu chấm nghìn cho cả số âm", () => {
  assert.equal(formatVndAmount("-5659000"), "-5.659.000 đ");
  assert.equal(formatVndAmount("-5659000.00"), "-5.659.000 đ");
  assert.equal(formatVndAmount("-0.4"), "0 đ");
  assert.equal(formatVndAmount("0"), "0 đ");
  assert.equal(formatVndAmount("abc"), "abc");
});

test("paginate cắt trang 20/50 và kẹp số trang", () => {
  const rows = Array.from({ length: 134 }, (_, i) => i + 1);
  const first = paginate(rows, 1, 20);
  assert.deepEqual([first.rows.length, first.pages, first.from, first.to, first.total], [20, 7, 1, 20, 134]);
  assert.equal(pageLabel(first), "Hiển thị 1–20 / 134 dòng");
  const last = paginate(rows, 99, 20);
  assert.deepEqual([last.page, last.rows.length, last.from, last.to], [7, 14, 121, 134]);
  assert.equal(paginate(rows, 1, 50).pages, 3);
  assert.equal(paginate(rows, 1, 7).rows.length, 20); // cỡ trang lạ -> mặc định 20
  const empty = paginate([], 3, 20);
  assert.deepEqual([empty.page, empty.pages, empty.from, empty.to], [1, 1, 0, 0]);
  assert.equal(pageLabel(empty), "Hiển thị 0–0 / 0 dòng");
});

test("badgeTone phân màu LIVE/DONE xanh, DIE/CHƯA TT đỏ, CRM xanh dương, khách lẻ khác màu", () => {
  assert.deepEqual(["LIVE", "DONE", "PAID"].map(badgeTone), ["ok", "ok", "ok"]);
  assert.deepEqual(["DIE", "CHƯA TT", "UNPAID"].map(badgeTone), ["bad", "bad", "bad"]);
  assert.equal(badgeTone("CRM"), "crm");
  assert.equal(badgeTone("RETAIL"), "retail");
  assert.equal(badgeTone("PENDING"), "warn");
  assert.equal(badgeTone("khác"), "muted");
});

test("sumDecimals cộng chính xác bằng BigInt", () => {
  assert.equal(sumDecimals(["1200000.00", "136000", "0.1", "0.2"]), "1336000.3");
  assert.equal(sumDecimals(["-5", "2"]), "-3");
  assert.equal(sumDecimals([]), "0");
  assert.equal(sumDecimals(["x", null, "3"]), "3");
});

test("sellPreview nhân đơn giá với số VIA bằng BigInt", () => {
  assert.equal(sellPreview(3, "6.3333"), "3 VIA × $6,3333 = $18,9999");
  assert.equal(sellPreview(25, "0.1"), "25 VIA × $0,10 = $2,50");
  assert.equal(sellPreview(2, "abc"), null);
  assert.equal(sellPreview(0, "5"), null);
});

test("buildSellBody gửi đúng 1 loại khách và khử trùng via_ids", () => {
  const base = { viaIds: [3, "3", 4], saleDate: "2026-12-10", unitPrice: "5", paymentStatus: "PAID", note: " gói A " };
  assert.deepEqual(buildSellBody({ ...base, party: { mode: "CRM", customerId: "7" } }).body,
    { via_ids: [3, 4], sale_date: "2026-12-10", unit_price_usd: "5", payment_status: "PAID", note: "gói A", customer_id: 7 });
  assert.deepEqual(buildSellBody({ ...base, note: "", paymentStatus: "x", party: { mode: "RETAIL", buyerName: " Lẻ A " } }).body,
    { via_ids: [3, 4], sale_date: "2026-12-10", unit_price_usd: "5", payment_status: "UNPAID", buyer_name: "Lẻ A" });
  assert.equal(buildSellBody({ ...base, party: { mode: "RETAIL", buyerId: "9", buyerName: "x" } }).body.buyer_id, 9);
  assert.match(buildSellBody({ ...base, viaIds: [], party: { mode: "CRM", customerId: 1 } }).error, /ít nhất 1 VIA/);
  assert.match(buildSellBody({ ...base, party: { mode: "CRM", customerId: "" } }).error, /khách CRM/);
  assert.match(buildSellBody({ ...base, party: { mode: "RETAIL" } }).error, /khách lẻ/);
  assert.match(buildSellBody({ ...base, unitPrice: "0", party: { mode: "CRM", customerId: 1 } }).error, /Đơn giá/);
});

test("countViaLines bỏ dòng trống và chú thích", () => {
  assert.equal(countViaLines("a|b\n\n# c\n// d\r\ne|f"), 2);
  assert.equal(countViaLines(""), 0);
});

test("exportFileName đặt tên theo khách và ngày bán", () => {
  assert.equal(exportFileName("Zed", "2026-12-18"), "via-ZED-20261218.txt");
  assert.equal(exportFileName("Nguyễn Đức An / VIP", "2026-01-05"), "via-NGUYEN-DUC-AN-VIP-20260105.txt");
  assert.equal(exportFileName("", ""), "via-KHACH.txt");
});

test("visibleTabIds: Staff có quyền thấy 5 tab, chỉ Admin thấy tab 6 Nhật ký", () => {
  assert.deepEqual(visibleTabIds({ admin: true, manager: true }), ["report", "sales", "vias", "assignments", "stock", "audit"]);
  assert.deepEqual(visibleTabIds({ admin: false, manager: true }), ["report", "sales", "vias", "assignments", "stock"]);
  assert.deepEqual(visibleTabIds({ admin: false, manager: false }), []);
});

test("nhật ký: nhãn, tông màu, tóm tắt tiếng Việt và giờ VN", () => {
  assert.equal(auditActionLabel("MATERIAL_VIA_EXPORTED"), "Xuất file .txt");
  assert.equal(auditActionLabel("MATERIAL_UNKNOWN_X"), "UNKNOWN_X");
  assert.deepEqual(["MATERIAL_SALE_DELETED", "MATERIAL_VIA_REVEALED", "MATERIAL_STAFF_ACCESS_CHANGED", "MATERIAL_SALE_CREATED"].map(auditTone), ["bad", "warn", "crm", "muted"]);
  assert.equal(auditSummary({ action: "MATERIAL_SALE_UPDATED", entity_id: "5", detail: { before: { payment_status: "UNPAID" }, after: { payment_status: "PAID" } } }), "Đơn #5: Chưa thanh toán → Đã thanh toán");
  assert.equal(auditSummary({ action: "MATERIAL_VIA_EXPORTED", entity_id: "bulk", detail: { count: 3 } }), "Xuất file .txt 3 VIA");
  assert.equal(auditSummary({ action: "MATERIAL_VIA_REVEALED", entity_id: "9", detail: { fb_uid: "6150" } }), "Xem bí mật VIA 6150");
  assert.equal(auditSummary({ action: "MATERIAL_STAFF_ACCESS_CHANGED", entity_id: "2", detail: { username: "nv1", after: false } }), "nv1: tắt quyền Kho & Bán nguyên liệu");
  assert.equal(formatVnTime("2026-12-10T05:00:00+00:00"), "10/12/2026 12:00");
  assert.equal(formatVnTime("2026-12-10T20:30:00Z"), "11/12/2026 03:30");
});

test("buildAssignmentImportBody: mặc định LIVE, không khách; có khách thì đổi sang số", () => {
  assert.deepEqual(buildAssignmentImportBody({ rawText: "1", date: "", status: "", customerId: "" }), { raw_text: "1", default_status: "LIVE" });
  assert.deepEqual(buildAssignmentImportBody({ rawText: "1", date: "2026-12-01", status: "DIE", customerId: "7" }), { raw_text: "1", default_status: "DIE", default_date: "2026-12-01", customer_id: 7 });
});

test("assignmentImportSummary hiển thị Mới/Cập nhật/Bỏ qua/Lỗi", () => {
  assert.equal(assignmentImportSummary({ created: 3, updated: 1, skipped: 2, errors: [{ line: 4 }] }), "Mới 3 · Cập nhật 1 · Bỏ qua 2 · Lỗi 1");
  assert.equal(assignmentImportSummary(null), "Mới 0 · Cập nhật 0 · Bỏ qua 0 · Lỗi 0");
});
