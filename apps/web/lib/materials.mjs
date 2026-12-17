/** Kho nguyên liệu (D-113). Tiền/số lượng luôn là chuỗi thập phân; tính bằng BigInt, KHÔNG dùng Number cho tiền. */
import { formatVi, normalizeAmountInput } from "./group-bill.mjs";
import { formatVnd as formatVndSigned } from "./vnd.mjs";

export const ITEM_TYPES = ["TKQC", "VIA", "PAGE", "OTHER"];
export const BUYER_KINDS = [["ALL", "Tất cả khách"], ["CRM", "Khách CRM"], ["RETAIL", "Khách lẻ"]];

/** "403.85" -> "$403,85" (dấu phẩy thập phân kiểu Việt Nam, luôn ≥ 2 chữ số thập phân). */
export function formatUsd(value) {
  const text = String(value ?? "").trim();
  if (!/^-?\d+(\.\d+)?$/.test(text)) return text;
  const negative = text.startsWith("-");
  const [int, frac = ""] = text.replace("-", "").split(".");
  const grouped = int.replace(/\B(?=(\d{3})+(?!\d))/g, ".");
  return `${negative ? "-" : ""}$${grouped},${frac.padEnd(2, "0")}`;
}

/** "-5659000.00" -> "-5.659.000 đ" (hỗ trợ số âm, làm tròn half-up bằng BigInt). Giá trị không phải số trả nguyên văn. */
export function formatVndAmount(value) {
  const text = String(value ?? "").trim();
  return /^[+-]?\d+(\.\d+)?$/.test(text) ? `${formatVndSigned(text)} đ` : text;
}

/** Cộng các chuỗi thập phân bằng BigInt (thang 1e6), trả chuỗi thập phân; giá trị không hợp lệ bị bỏ qua. */
export function sumDecimals(values) {
  let total = 0n;
  for (const v of values) {
    const m = /^(-?)(\d+)(?:\.(\d+))?$/.exec(String(v ?? "").trim());
    if (!m) continue;
    const n = BigInt(m[2]) * 1000000n + BigInt((m[3] ?? "").slice(0, 6).padEnd(6, "0"));
    total += m[1] ? -n : n;
  }
  const neg = total < 0n;
  const abs = (neg ? -total : total).toString().padStart(7, "0");
  const frac = abs.slice(-6).replace(/0+$/, "");
  return `${neg ? "-" : ""}${abs.slice(0, -6)}${frac ? "." + frac : ""}`;
}

export const PAGE_SIZES = [20, 50];

/** Cắt 1 trang: page bắt đầu từ 1, tự kẹp vào khoảng hợp lệ. */
export function paginate(rows, page, size) {
  const pageSize = PAGE_SIZES.includes(size) ? size : PAGE_SIZES[0];
  const pages = Math.max(1, Math.ceil(rows.length / pageSize));
  const current = Math.min(Math.max(1, Number(page) || 1), pages);
  const start = (current - 1) * pageSize;
  return { rows: rows.slice(start, start + pageSize), page: current, pages, total: rows.length, from: rows.length ? start + 1 : 0, to: Math.min(rows.length, start + pageSize) };
}

/** "Hiển thị 1–20 / 134 dòng" */
export function pageLabel({ from, to, total }) {
  return `Hiển thị ${from}–${to} / ${total} dòng`;
}

/** Tên tông màu cho badge: LIVE/DONE → ok, DIE/CHƯA TT → bad, CRM → crm, RETAIL → retail, còn lại → muted. */
export function badgeTone(value) {
  switch (String(value ?? "").trim().toUpperCase()) {
    case "LIVE": case "DONE": case "PAID": case "ĐÃ THANH TOÁN": case "ĐÃ VỀ": return "ok";
    case "DIE": case "CHƯA TT": case "UNPAID": case "CHƯA THANH TOÁN": return "bad";
    case "PENDING": case "CHỜ VỀ": return "warn";
    case "CRM": return "crm";
    case "RETAIL": return "retail";
    default: return "muted";
  }
}

/** Số lượng nguyên dương dạng chuỗi -> chuỗi, hoặc null. */
export function normalizeQuantity(value) {
  const text = String(value ?? "").trim();
  return /^[1-9]\d{0,5}$/.test(text) ? text : null;
}

/** Đơn giá USD: số dương, tối đa 4 chữ số thập phân. */
export function normalizeUnitPrice(value) {
  const text = normalizeAmountInput(value);
  return text !== null && (text.split(".")[1] ?? "").length <= 4 ? text : null;
}

/** THÀNH TIỀN = Số lượng × Đơn giá, chính xác (BigInt). Trả chuỗi USD ≥ 2 chữ số thập phân, hoặc null. */
export function saleTotal(quantity, unitPrice) {
  const q = normalizeQuantity(quantity);
  const p = normalizeUnitPrice(unitPrice);
  if (q === null || p === null) return null;
  const [int, frac = ""] = p.split(".");
  const raw = (BigInt(int + frac) * BigInt(q)).toString().padStart(frac.length + 1, "0");
  const whole = raw.slice(0, raw.length - frac.length) || "0";
  const decimals = raw.slice(raw.length - frac.length).replace(/0+$/, "").padEnd(2, "0");
  return `${whole}.${decimals}`;
}

/** Dòng xem trước đơn bán: "3 × $5,00 = $15,00". */
export function salePreview(quantity, unitPrice) {
  const total = saleTotal(quantity, unitPrice);
  if (total === null) return null;
  return `${normalizeQuantity(quantity)} × ${formatUsd(normalizeUnitPrice(unitPrice))} = ${formatUsd(total)}`;
}

/** Lọc theo loại khách: CRM (customer_id) / RETAIL (buyer_id) / ALL. */
export function filterByBuyerKind(rows, kind) {
  if (kind === "CRM") return rows.filter((r) => r.customer_id);
  if (kind === "RETAIL") return rows.filter((r) => r.buyer_id && !r.customer_id);
  return rows;
}

export const PAYMENT_OPTIONS = [["PAID", "Đã thanh toán"], ["UNPAID", "Chưa thanh toán"]];

export function paymentLabel(status) {
  return status === "PAID" ? "Đã thanh toán" : "Chưa thanh toán";
}

/** Đơn giá × số VIA đang chọn (BigInt, không dùng Number). Trả "$18,00" hoặc null nếu đơn giá/số lượng sai. */
export function sellPreview(count, unitPrice) {
  const total = saleTotal(String(count), unitPrice);
  if (total === null) return null;
  return `${count} VIA × ${formatUsd(normalizeUnitPrice(unitPrice))} = ${formatUsd(total)}`;
}

/** Body POST /materials/vias/sell; không bao giờ gửi cả khách CRM lẫn khách lẻ. */
export function buildSellBody({ viaIds, saleDate, party, unitPrice, paymentStatus, note }) {
  const ids = [...new Set((viaIds ?? []).map(Number).filter((n) => Number.isInteger(n) && n > 0))];
  if (ids.length === 0) return { error: "Chọn ít nhất 1 VIA để xuất." };
  if (!/^\d{4}-\d{2}-\d{2}$/.test(String(saleDate ?? ""))) return { error: "Chọn ngày bán." };
  const price = normalizeUnitPrice(unitPrice);
  if (price === null) return { error: "Đơn giá USD phải dương, tối đa 4 chữ số thập phân." };
  const body = { via_ids: ids, sale_date: saleDate, unit_price_usd: price, payment_status: paymentStatus === "PAID" ? "PAID" : "UNPAID" };
  if (note && String(note).trim()) body.note = String(note).trim();
  if (party?.mode === "CRM") {
    const id = Number(party.customerId);
    if (!Number.isInteger(id) || id <= 0) return { error: "Chọn khách CRM." };
    body.customer_id = id;
  } else {
    const buyerId = Number(party?.buyerId);
    const name = String(party?.buyerName ?? "").trim();
    if (Number.isInteger(buyerId) && buyerId > 0) body.buyer_id = buyerId;
    else if (name) body.buyer_name = name;
    else return { error: "Chọn hoặc nhập tên khách lẻ." };
  }
  return { body };
}

/** Đếm dòng lỗi/thành công từ văn bản dán dàn VIA để báo nhanh trước khi gửi (chỉ đếm, không đọc bí mật). */
export function countViaLines(text) {
  return String(text ?? "").split(/\r?\n/).filter((ln) => ln.trim() && !/^\s*(#|\/\/)/.test(ln)).length;
}

/**
 * Tạo body POST /materials/sales. party: { mode: "CRM", customerId } hoặc { mode: "RETAIL", buyerId?, buyerName? }.
 * Không bao giờ gửi cả khách CRM lẫn khách lẻ.
 */
export function buildSaleBody({ saleDate, party, itemType, quantity, unitPrice, paymentStatus, note }) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(String(saleDate ?? ""))) return { error: "Chọn ngày bán." };
  if (!ITEM_TYPES.includes(itemType)) return { error: "Chọn loại hàng." };
  const qty = normalizeQuantity(quantity);
  if (qty === null) return { error: "Số lượng phải là số nguyên dương." };
  const price = normalizeUnitPrice(unitPrice);
  if (price === null) return { error: "Đơn giá USD phải dương, tối đa 4 chữ số thập phân." };
  const body = { sale_date: saleDate, item_type: itemType, quantity: Number(qty), unit_price_usd: price, payment_status: paymentStatus === "PAID" ? "PAID" : "UNPAID" };
  if (note) body.note = note;
  if (party?.mode === "CRM") {
    const id = Number(party.customerId);
    if (!Number.isInteger(id) || id <= 0) return { error: "Chọn khách CRM." };
    body.customer_id = id;
  } else {
    const buyerId = Number(party?.buyerId);
    const name = String(party?.buyerName ?? "").trim();
    if (Number.isInteger(buyerId) && buyerId > 0) body.buyer_id = buyerId;
    else if (name) body.buyer_name = name;
    else return { error: "Chọn hoặc nhập tên khách lẻ." };
  }
  return { body };
}

/** Giá trị mặc định ô chọn tháng: YYYY-MM theo giờ Việt Nam. */
export function currentMonthKey(now = new Date()) {
  const vn = new Date(now.getTime() + 7 * 3600 * 1000);
  return `${vn.getUTCFullYear()}-${String(vn.getUTCMonth() + 1).padStart(2, "0")}`;
}

export { formatVi };

/** Tên file xuất cho khách: "ZED", "2026-12-18" -> "via-ZED-20261218.txt" (bỏ dấu, chỉ A-Z0-9). */
export function exportFileName(customerName, saleDate) {
  const slug = String(customerName ?? "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/đ/gi, "d")
    .toUpperCase().replace(/[^A-Z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40);
  const day = String(saleDate ?? "").replace(/-/g, "");
  return `via-${slug || "KHACH"}${/^\d{8}$/.test(day) ? `-${day}` : ""}.txt`;
}
