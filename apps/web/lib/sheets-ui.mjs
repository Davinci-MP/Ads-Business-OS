/** Giao diện /sheets (D-121): nhãn trạng thái tiếng Việt, chip lọc nhanh, dòng TỔNG. Chỉ trình bày — không đổi nghiệp vụ. */
import { sumDecimals } from "./materials.mjs";
import { statusInfo } from "./status-labels.mjs";

const LEGACY_TONE = { success: "good", warning: "warn", danger: "bad", info: "muted", neutral: "muted" };

/** Mã trạng thái thô → { label tiếng Việt, tone: good|warn|bad|muted, code gốc cho tooltip }. Nguồn nhãn: lib/status-labels.mjs. */
export function statusBadge(code) {
  const info = statusInfo(code);
  return { label: info.label, tone: LEGACY_TONE[info.tone], code: info.code };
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
