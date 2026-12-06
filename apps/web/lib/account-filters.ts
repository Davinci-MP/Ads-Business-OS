// Bộ lọc kết hợp (AND) cho bảng TKQC /adscheck: ID BM, List ID tài khoản (+ Loại trừ), gộp nhiều trạng thái.
// Hàm thuần — không phụ thuộc React để test bằng `node --test`.

export type StatusGroup = "LIVE" | "UNSETTLED" | "IN_REVIEW" | "DIE";

export const STATUS_GROUP_OPTIONS: { value: StatusGroup; label: string }[] = [
  { value: "LIVE", label: "Hoạt động" },
  { value: "UNSETTLED", label: "Cần thanh toán" },
  { value: "IN_REVIEW", label: "Đang xét duyệt" },
  { value: "DIE", label: "Vô hiệu hóa" },
];

type AccountLike = {
  act_id?: string | null;
  account_status?: number | null;
  status_dot?: string | null;
  bm_id?: string | null;
  owner_bm_id?: string | null;
  linked_bm_id?: string | null;
};

export type AccountIdListFilter = { ids: string[]; exclude: boolean };

export function normalizeBmId(raw: string | null | undefined): string {
  return String(raw ?? "").trim();
}

/** Chuẩn hóa 1 ID TKQC: bỏ `act_`, khoảng trắng/ký tự không phải số. */
export function normalizeAccountId(raw: string | null | undefined): string {
  return String(raw ?? "").trim().replace(/^act_/i, "").replace(/\s+/g, "");
}

/** Tách textarea theo dòng / dấu phẩy / chấm phẩy / khoảng trắng; bỏ `act_`, bỏ rỗng, khử trùng (giữ thứ tự). */
export function parseAccountIdList(text: string | null | undefined): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  for (const part of String(text ?? "").split(/[\r\n,;\s]+/)) {
    const id = normalizeAccountId(part);
    if (id && !seen.has(id)) {
      seen.add(id);
      out.push(id);
    }
  }
  return out;
}

/** Nhóm trạng thái của 1 TKQC theo account_status Meta (fallback status_dot). */
export function accountStatusGroup(acc: Pick<AccountLike, "account_status" | "status_dot">): StatusGroup {
  const code = acc.account_status;
  if (code !== undefined && code !== null) {
    const n = Number(code);
    if (n === 1) return "LIVE";
    if (n === 3) return "UNSETTLED";
    if (n === 7) return "IN_REVIEW";
    return "DIE";
  }
  const dot = String(acc.status_dot || "").toUpperCase();
  if (dot === "LIVE" || dot === "ACTIVE") return "LIVE";
  if (dot === "UNSETTLED") return "UNSETTLED";
  if (dot === "IN_REVIEW") return "IN_REVIEW";
  return "DIE";
}

/** Khớp BM sở hữu, BM client (linked) và bm_id chính của TK. */
export function matchesBmId(acc: AccountLike, bmId: string): boolean {
  const target = normalizeBmId(bmId);
  if (!target) return true;
  return [acc.owner_bm_id, acc.linked_bm_id, acc.bm_id].some((v) => normalizeBmId(v) === target);
}

/** ids rỗng → không lọc (kể cả khi bật Loại trừ). Loại trừ đảo kết quả. */
export function matchesAccountIdList(acc: AccountLike, filter: AccountIdListFilter): boolean {
  if (!filter.ids.length) return true;
  const hit = filter.ids.includes(normalizeAccountId(acc.act_id));
  return filter.exclude ? !hit : hit;
}

export function matchesStatuses(acc: AccountLike, statuses: readonly StatusGroup[]): boolean {
  if (!statuses.length) return true;
  return statuses.includes(accountStatusGroup(acc));
}

export type CombinedFilters = {
  bmId: string;
  idList: AccountIdListFilter;
  statuses: readonly StatusGroup[];
};

/** AND của cả 3 bộ lọc. */
export function applyCombinedFilters<T extends AccountLike>(accounts: T[], f: CombinedFilters): T[] {
  return accounts.filter(
    (acc) => matchesBmId(acc, f.bmId) && matchesAccountIdList(acc, f.idList) && matchesStatuses(acc, f.statuses),
  );
}

/** Số đếm mỗi trạng thái, tính trên tập đã qua BM + List ID (không áp bộ lọc trạng thái) để số luôn khớp khi tick. */
export function countByStatus<T extends AccountLike>(accounts: T[], f: Omit<CombinedFilters, "statuses">): Record<StatusGroup, number> {
  const counts: Record<StatusGroup, number> = { LIVE: 0, UNSETTLED: 0, IN_REVIEW: 0, DIE: 0 };
  for (const acc of accounts) {
    if (matchesBmId(acc, f.bmId) && matchesAccountIdList(acc, f.idList)) counts[accountStatusGroup(acc)] += 1;
  }
  return counts;
}

/** Danh sách ID mà list nhập có nhưng không tìm thấy trong dữ liệu (để báo người dùng). */
export function missingAccountIds<T extends AccountLike>(accounts: T[], ids: string[]): string[] {
  const have = new Set(accounts.map((a) => normalizeAccountId(a.act_id)));
  return ids.filter((id) => !have.has(id));
}
