import { formatBalanceVnd } from "./vnd.mjs";

export type SyncStatus = "ADD" | "CONFLICT" | "MATCHED" | "SKIPPED_ERROR";
export type SyncFilter = "ALL" | "ADD" | "CONFLICT" | "SKIPPED_ERROR";

export type SyncItem = {
  customer_id: number;
  name: string;
  internal_tab_title: string;
  date: string | null;
  ad_account_id: string | null;
  account_name: string | null;
  currency: string | null;
  status: SyncStatus;
  customer_usd: string | null;
  customer_vnd: string | null;
  internal_usd: string | null;
  internal_vnd: string | null;
  diff_vnd: string | null;
  default_selected: boolean;
  message: string | null;
  /** Khách có theo dõi "Chênh": không tích sẵn, Admin tự kiểm tra rồi mới chọn. */
  warning: string | null;
  cells: string[];
  customer_row: number | null;
  internal_row: number | null;
};

export type SyncPreview = {
  dry_run: true;
  period: string;
  date_from: string;
  date_to: string;
  summary: { customers_checked: number; add: number; conflict: number; matched: number; skipped_error: number; internal_only: number };
  items: SyncItem[];
};

export const SYNC_FILTERS: [SyncFilter, string][] = [["ALL", "Tất cả"], ["ADD", "Thêm mới"], ["CONFLICT", "Lệch số tiền"], ["SKIPPED_ERROR", "Lỗi"]];

export const SYNC_STATUS: Record<SyncStatus, { text: string; tone: "info" | "warning" | "success" | "danger" }> = {
  ADD: { text: "Thêm mới", tone: "info" },
  CONFLICT: { text: "Lệch số tiền", tone: "warning" },
  MATCHED: { text: "Đã khớp", tone: "success" },
  SKIPPED_ERROR: { text: "Lỗi/bỏ qua", tone: "danger" },
};

/** Ngày đầu/cuối của kỳ `YYYY-MM`, và hôm qua theo giờ Việt Nam ép vào trong kỳ. */
export function syncDateBounds(period: string, now = new Date()): { min: string; max: string; initial: string } {
  const [year, month] = period.split("-").map(Number);
  const min = `${period}-01`;
  const max = `${period}-${String(new Date(Date.UTC(year, month, 0)).getUTCDate()).padStart(2, "0")}`;
  const yesterday = new Date(now.getTime() + 7 * 3_600_000 - 86_400_000).toISOString().slice(0, 10);  // VN = UTC+7, không đổi giờ mùa
  return { min, max, initial: yesterday < min ? min : yesterday > max ? max : yesterday };
}

export const syncItemKey = (item: SyncItem) =>
  [item.customer_id, item.date, item.ad_account_id, item.customer_row, item.internal_row].join("|");

export const isSelectable = (item: SyncItem) => item.status === "ADD" || item.status === "CONFLICT";

export const initialSelection = (items: SyncItem[]) =>
  new Set(items.filter((item) => isSelectable(item) && item.default_selected).map(syncItemKey));

export const filterSyncItems = (items: SyncItem[], filter: SyncFilter) =>
  filter === "ALL" ? items : items.filter((item) => item.status === filter);

export const syncVnd = (value: string | null) => value === null ? "—" : `${formatBalanceVnd(value)} đ`;

export const syncDiff = (value: string | null) =>
  value === null ? "—" : `${/^-|^0+$/.test(value) ? "" : "+"}${formatBalanceVnd(value)} đ`;

/** "568.38" → "568,38 USD"; giữ nguyên chuỗi thập phân, không qua số thực. */
export function syncUsd(value: string | null): string | null {
  if (value === null || /^-?0+(\.0+)?$/.test(value)) return null;
  const [whole, fraction = "00"] = value.split(".");
  return `${whole.replace(/\B(?=(\d{3})+(?!\d))/g, ".")},${fraction} USD`;
}

export const syncDay = (iso: string | null) => iso ? iso.split("-").reverse().slice(0, 2).join("/") : "—";
