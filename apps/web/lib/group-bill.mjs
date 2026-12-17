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
export function buildApproveBody({ customerId, amount, currency, duplicateWarning, confirmDuplicate, exchangeRate }) {
  const id = Number(customerId);
  if (!Number.isInteger(id) || id <= 0) return { error: "Chọn khách hàng trước khi duyệt." };
  const normalized = normalizeAmountInput(amount);
  if (normalized === null) return { error: "Nhập số tiền dương (vd 1500000 hoặc 250.5)." };
  if (!BILL_CURRENCIES.includes(currency)) return { error: "Chọn tiền tệ VND, USD hoặc USDT." };
  if (duplicateWarning && !confirmDuplicate) return { error: "Bill có cảnh báo trùng mã giao dịch: tick xác nhận nếu đây là khoản khác." };
  const body = { approve: true, customer_id: id, amount: normalized, currency, confirm_duplicate: Boolean(duplicateWarning && confirmDuplicate) };
  if (currency === "USDT" && String(exchangeRate ?? "").trim() !== "") {  // D-112: tỉ giá chỉ gửi cho bill USDT
    const rate = normalizeAmountInput(exchangeRate);
    if (rate === null) return { error: "Tỉ giá phải là số dương, dùng dấu chấm cho phần thập phân (vd 26200)." };
    body.exchange_rate = rate;
  }
  return { body };
}

/** Tách chuỗi thập phân dương thành { digits: BigInt, scale } để nhân chính xác, không qua Number/float. */
function toScaled(text) {
  const [int, frac = ""] = text.split(".");
  return { digits: BigInt(int + frac), scale: frac.length };
}

/** USDT × tỉ giá = VNĐ nguyên, làm tròn half-up bằng BigInt. Trả chuỗi số nguyên hoặc null nếu đầu vào không hợp lệ. */
export function convertUsdtToVnd(amount, rate) {
  const a = normalizeAmountInput(amount);
  const r = normalizeAmountInput(rate);
  if (a === null || r === null) return null;
  const x = toScaled(a);
  const y = toScaled(r);
  const product = x.digits * y.digits;
  const base = 10n ** BigInt(x.scale + y.scale);
  return String((product + base / 2n) / base);
}

/** 10480000 -> "10.480.000"; phần thập phân (nếu có) dùng dấu phẩy kiểu Việt Nam. */
export function formatVi(value) {
  const text = String(value ?? "").trim();
  if (!/^\d+(\.\d+)?$/.test(text)) return text;
  const [int, frac] = text.split(".");
  const grouped = int.replace(/\B(?=(\d{3})+(?!\d))/g, ".");
  const trimmed = frac ? frac.replace(/0+$/, "") : "";
  return trimmed ? `${grouped},${trimmed}` : grouped;
}

export function formatVnd(value) {
  return `${formatVi(value)} đ`;
}

/** Dòng xem trước dưới ô tỉ giá: "400 USDT × 26.200 = 10.480.000 đ". null nếu chưa đủ dữ liệu. */
export function previewUsdtVnd(amount, rate) {
  const vnd = convertUsdtToVnd(amount, rate);
  if (vnd === null) return null;
  return `${formatVi(normalizeAmountInput(amount))} USDT × ${formatVi(normalizeAmountInput(rate))} = ${formatVnd(vnd)}`;
}

/** Nhắc nhẹ trên thẻ bill: USDT mà chưa nhập tỉ giá (hoặc tỉ giá nhỏ bất thường) thì Sheet sẽ chưa được ghi. */
export function rateReminder(currency, rate) {
  if (currency !== "USDT") return "";
  const text = String(rate ?? "").trim();
  if (text === "") return "Chưa nhập tỉ giá: bill vẫn duyệt được nhưng chưa ghi dòng lên Sheet khách xem.";
  const normalized = normalizeAmountInput(text);
  if (normalized === null) return "Tỉ giá chưa hợp lệ: dùng số dương, dấu chấm cho phần thập phân (vd 26200).";
  return Number(normalized) < 1000 ? "Tỉ giá có vẻ quá thấp so với VNĐ/USDT, hãy kiểm tra lại (nhập 26200, không phải 26.2)." : "";
}

/** Huy hiệu trạng thái ghi Sheet sau khi duyệt (D-112). Chỉ bill đã duyệt mới có huy hiệu. */
export function sheetBadge(bill) {
  if (!bill || bill.status !== "APPROVED") return null;
  if (bill.sheet_sync_status === "SYNCED") {
    return { tone: "ok", label: `Đã ghi Sheet (Tab ${bill.sheet_tab_name ?? "?"} · Dòng ${bill.sheet_row ?? "?"})`, canRetry: false };
  }
  if (bill.sheet_sync_status === "FAILED" || bill.sheet_sync_status === "SKIPPED") {
    const fallback = bill.sheet_sync_status === "SKIPPED" ? "Chưa ghi Sheet." : "Ghi Sheet thất bại.";
    return { tone: "error", label: bill.sheet_sync_error || fallback, canRetry: true };
  }
  return { tone: "none", label: "Chưa ghi Sheet", canRetry: true };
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
