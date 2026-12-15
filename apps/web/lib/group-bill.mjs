/** Duyệt bill AI từ nhóm Telegram (D-099). Số tiền luôn là chuỗi thập phân; không dùng Number cho tiền. */

export const BILL_CURRENCIES = ["VND", "USD", "USDT"];
const AMOUNT = /^\d{1,14}(\.\d{1,6})?$/;

/** Chuẩn hóa ô nhập: bỏ khoảng trắng; chỉ chấp nhận số thập phân thuần ('.' là dấu thập phân). */
export function normalizeAmountInput(value) {
  const text = String(value ?? "").trim().replace(/\s+/g, "");
  return AMOUNT.test(text) && Number(text) > 0 ? text : null;
}

/**
 * Tạo body gửi /telegram/topup-submissions/{id}/review. Trả { error } nếu thiếu khách/số tiền/tiền tệ,
 * hoặc bill có cảnh báo trùng mà Admin chưa xác nhận.
 */
export function buildApproveBody({ customerId, amount, currency, duplicateWarning, confirmDuplicate }) {
  const id = Number(customerId);
  if (!Number.isInteger(id) || id <= 0) return { error: "Chọn khách hàng trước khi duyệt." };
  const normalized = normalizeAmountInput(amount);
  if (normalized === null) return { error: "Nhập số tiền dương (vd 1500000 hoặc 250.5)." };
  if (!BILL_CURRENCIES.includes(currency)) return { error: "Chọn tiền tệ VND, USD hoặc USDT." };
  if (duplicateWarning && !confirmDuplicate) return { error: "Bill có cảnh báo trùng mã giao dịch: tick xác nhận nếu đây là khoản khác." };
  return { body: { approve: true, customer_id: id, amount: normalized, currency, confirm_duplicate: Boolean(duplicateWarning && confirmDuplicate) } };
}

/** Mức tin cậy AI -> nhãn; confidence là chuỗi 0..1 từ API. */
export function confidenceLabel(confidence) {
  const value = confidence === null || confidence === undefined ? NaN : Number(confidence);
  if (!Number.isFinite(value)) return "Không rõ";
  if (value >= 0.85) return "Cao";
  return value >= 0.6 ? "Trung bình" : "Thấp — kiểm tra kỹ";
}

/** Nhãn độ tin cậy gợi ý khách (D-101). Không có khách gợi ý hoặc `low` đều là "Chưa rõ" để Admin kiểm tra kỹ. */
export function suggestionBadge(customerId, confidence) {
  if (!customerId) return { label: "Chưa rõ", tone: "unknown" };
  if (confidence === "high") return { label: "Cao", tone: "high" };
  if (confidence === "medium") return { label: "Trung bình", tone: "medium" };
  return { label: "Chưa rõ", tone: "unknown" };
}

/** Khách điền sẵn: khách đã xác định chắc chắn (customer_id) trước, rồi gợi ý của AI. Không có thì để trống. */
export function initialCustomerId(bill) {
  const id = bill.customer_id || bill.suggested_customer_id;
  return id ? String(id) : "";
}

/** Khách thuộc Team/nhóm của bill lên đầu (giữ thứ tự tên), phần còn lại theo tên tiếng Việt. */
export function orderCustomers(customers, scopeIds) {
  const scope = new Set(scopeIds ?? []);
  const byName = (a, b) => a.name.localeCompare(b.name, "vi");
  const inScope = customers.filter((c) => scope.has(c.id)).sort(byName);
  const rest = customers.filter((c) => !scope.has(c.id)).sort(byName);
  return { inScope, rest };
}
