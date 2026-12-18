/** Giao diện /sheets (D-121): nhãn trạng thái tiếng Việt, chip lọc nhanh, dòng TỔNG. Chỉ trình bày — không đổi nghiệp vụ. */
import { sumDecimals } from "./materials.mjs";

const STATUS = {
  SUCCESS: ["Thành công", "good"],
  RUNNING: ["Đang chạy", "muted"],
  SOURCE_ROWS_CLASSIFIED: ["Đã phân loại", "good"],
  VALID: ["Hợp lệ", "good"],
  READY: ["Sẵn sàng", "good"],
  CONFIRMED_PARTIAL: ["Xác nhận một phần", "warn"],
  NEEDS_REVIEW: ["Cần kiểm tra", "warn"],
  NEEDS_CONFIRMATION: ["Cần xác nhận", "warn"],
  PARTIAL: ["Một phần", "warn"],
  SOURCE_ERROR: ["Lỗi nguồn", "bad"],
  STRUCTURE_ERROR: ["Lỗi cấu trúc", "bad"],
  FAILED: ["Thất bại", "bad"],
  ERROR: ["Lỗi", "bad"],
};

/** Mã trạng thái thô → { label tiếng Việt, tone: good|warn|bad|muted, code gốc cho tooltip }. */
export function statusBadge(code) {
  const raw = String(code ?? "").trim();
  if (!raw) return { label: "Chưa rõ", tone: "muted", code: "" };
  const hit = STATUS[raw.toUpperCase()];
  if (hit) return { label: hit[0], tone: hit[1], code: raw };
  return { label: /ERROR|FAIL/i.test(raw) ? "Lỗi" : raw, tone: /ERROR|FAIL/i.test(raw) ? "bad" : "warn", code: raw };
}

export const TONE_CLASS = {
  good: "bg-emerald-500/10 text-emerald-400 border border-emerald-500/30",
  warn: "bg-amber-500/10 text-amber-400 border border-amber-500/30",
  bad: "bg-rose-500/10 text-rose-400 border border-rose-500/30",
  muted: "bg-slate-800 text-slate-400 border border-[#333333]",
};

export const QUICK_FILTERS = [["all", "Tất cả"], ["review", "Cần kiểm tra"], ["negative", "Số dư âm"], ["unlinked", "Chưa gắn khách"]];

export function isNegativeAmount(value) {
  const text = String(value ?? "").trim();
  return /^-\d+(\.\d+)?$/.test(text) && !/^-0+(\.0+)?$/.test(text);
}

/** row = { tab, customerName, closing } */
export function matchesQuickFilter(row, filter) {
  const tab = row.tab || {};
  if (filter === "review") {
    return (tab.issues?.length ?? 0) > 0 || tab.completeness_status === "NEEDS_REVIEW"
      || tab.profile_status === "SOURCE_ERROR" || tab.profile_status === "STRUCTURE_ERROR";
  }
  if (filter === "negative") return isNegativeAmount(row.closing);
  if (filter === "unlinked") return !row.customerName;
  return true;
}

/** Tên hồ sơ nội bộ trùng hệt tên tab (không phân biệt hoa/thường, bỏ khoảng trắng thừa) → chỉ cần dấu "Đã gắn". */
export function sameName(a, b) {
  const norm = (v) => String(v ?? "").replace(/\s+/g, " ").trim().toLowerCase();
  return Boolean(norm(a)) && norm(a) === norm(b);
}

/** Dòng TỔNG: cộng chuỗi thập phân bằng BigInt, không dùng float. */
export function totalsRow(rows) {
  return {
    opening: sumDecimals(rows.map((r) => r.opening)),
    spend: sumDecimals(rows.map((r) => r.spend)),
    fee: sumDecimals(rows.map((r) => r.fee)),
    closing: sumDecimals(rows.map((r) => r.closing)),
  };
}
