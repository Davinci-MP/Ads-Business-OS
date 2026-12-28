import { formatBalanceVnd } from "./vnd.mjs";

export type SyncStatus = "ADD" | "CONFLICT" | "MATCHED" | "SKIPPED_ERROR";
export type SyncFilter = "TODO" | Exclude<SyncStatus, "MATCHED">;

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
  customer_rate: string | null;
  internal_rate: string | null;
  /** Lý do không ghi tự động được (trùng dòng, tỷ giá khác, bố cục không chắc): không cho tích. */
  blocked: string | null;
  message: string | null;
  /** Khách có theo dõi "Chênh": "Chọn tất cả" bỏ qua, Admin tự kiểm tra rồi tích từng dòng. */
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
  /** Cờ ghi thật của backend (chỉ đổi bằng biến môi trường). */
  writes_enabled: boolean;
};

export type SyncResultRow = { customer_id: number; name: string | null; date: string; ad_account_id: string; result: "ADDED" | "UPDATED" | "SKIPPED" | "FAILED" | "UNKNOWN"; message: string | null };
export type SyncExecuteResult = { summary: { added: number; updated: number; skipped: number; failed: number; unknown: number }; results: SyncResultRow[] };

export const SYNC_FILTERS: [SyncFilter, string][] = [["TODO", "Cần xử lý"], ["ADD", "Thêm mới"], ["CONFLICT", "Lệch số tiền"], ["SKIPPED_ERROR", "Lỗi"]];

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

export const isSelectable = (item: SyncItem) => (item.status === "ADD" || item.status === "CONFLICT") && !item.blocked;

/** Khách đang có dòng cần xử lý, tên A–Z, kèm số dòng. */
export function syncCustomers(items: SyncItem[]) {
  const customers = new Map<number, { id: number; name: string; count: number }>();
  for (const { customer_id: id, name } of filterSyncItems(items, "TODO")) {
    const entry = customers.get(id) ?? { id, name, count: 0 };
    entry.count += 1;
    customers.set(id, entry);
  }
  return [...customers.values()].sort((a, b) => a.name.localeCompare(b.name, "vi") || a.id - b.id);
}

/** Ô "Chọn tất cả" cho các dòng đang hiển thị. Dòng khách theo dõi Chênh không bao giờ được tích hàng loạt, nhưng vẫn bỏ tích được. */
export function syncSelectAll(visible: SyncItem[], selected: Set<string>) {
  const allowed = visible.filter(isSelectable);
  const bulk = allowed.filter((item) => !item.warning);
  const picked = allowed.some((item) => selected.has(syncItemKey(item)));
  const checked = bulk.length > 0 && bulk.every((item) => selected.has(syncItemKey(item)));
  const next = new Set(selected);
  if (checked || bulk.length === 0) allowed.forEach((item) => next.delete(syncItemKey(item)));
  else bulk.forEach((item) => next.add(syncItemKey(item)));
  return { checked, indeterminate: picked && !checked, disabled: bulk.length === 0 && !picked, skipped: allowed.length - bulk.length, next };
}

/** Tóm tắt lựa chọn cho hộp thoại xác nhận ghi. */
export function syncSelection(items: SyncItem[], selected: Set<string>) {
  const chosen = items.filter((item) => isSelectable(item) && selected.has(syncItemKey(item)));
  return {
    items: chosen,
    add: chosen.filter((item) => item.status === "ADD").length,
    conflict: chosen.filter((item) => item.status === "CONFLICT").length,
    customers: new Set(chosen.map((item) => item.customer_id)).size,
    warned: [...new Set(chosen.filter((item) => item.warning).map((item) => item.name))],
  };
}

/** Gửi kèm số liệu đang thấy: backend bỏ qua dòng nào đã đổi sau lần quét. Tiền giữ nguyên chuỗi, không qua số thực. */
export const syncExecuteBody = (preview: SyncPreview, items: SyncItem[]) => ({
  date_from: preview.date_from, date_to: preview.date_to, confirm: true,
  items: items.map(({ customer_id, date, ad_account_id, status, customer_usd, customer_vnd, customer_rate, internal_usd, internal_vnd, internal_rate }) =>
    ({ customer_id, date, ad_account_id, status, customer_usd, customer_vnd, customer_rate, internal_usd, internal_vnd, internal_rate })),
});

export const filterSyncItems = (items: SyncItem[], filter: SyncFilter) =>
  filter === "TODO" ? items.filter((item) => item.status !== "MATCHED") : items.filter((item) => item.status === filter);

const STATUS_ORDER: Record<SyncStatus, number> = { SKIPPED_ERROR: 0, CONFLICT: 1, ADD: 2, MATCHED: 3 };

/** Lỗi → Lệch → Thêm mới; trong nhóm theo Khách → Ngày → dòng trên Sheet. */
export const sortSyncItems = (items: SyncItem[]) => [...items].sort((a, b) =>
  STATUS_ORDER[a.status] - STATUS_ORDER[b.status] || a.name.localeCompare(b.name, "vi") || a.customer_id - b.customer_id
  || (a.date ?? "").localeCompare(b.date ?? "") || (a.customer_row ?? a.internal_row ?? 0) - (b.customer_row ?? b.internal_row ?? 0));

/** Chuỗi để lọc theo tên khách, tên TKQC hoặc ID TK (gõ kèm tiền tố act_ cũng được). */
export const syncSearchText = (item: SyncItem) =>
  [item.name, item.account_name, item.ad_account_id && `act_${item.ad_account_id}`].filter(Boolean).join("\n");

/** Vị trí dòng trên hai Sheet; null khi lỗi cấp khách (không gắn với dòng nào). */
export function syncPosition(item: SyncItem): string | null {
  const parts = [item.customer_row && `Sheet khách dòng ${item.customer_row}`, item.internal_row ? `Nội bộ dòng ${item.internal_row}` : item.status === "ADD" && "Nội bộ chưa có dòng"];
  return parts.filter(Boolean).join(" · ") || null;
}

/** Dòng lệch: khác ở cột nào (USD trống tương đương 0, giống quy tắc so khớp ở backend). */
export function syncConflictReason(item: SyncItem): string | null {
  if (item.status !== "CONFLICT") return null;
  const usd = (syncUsd(item.customer_usd) ?? "") !== (syncUsd(item.internal_usd) ?? "");
  const vnd = item.customer_vnd !== item.internal_vnd;
  const rate = item.customer_rate && item.internal_rate && item.customer_rate !== item.internal_rate;
  return `Khác ${[vnd && "VND", usd && "USD", rate && "tỷ giá"].filter(Boolean).join(" và ")}`;
}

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
