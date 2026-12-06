import { createElement, type ReactNode } from "react";
import { MetaBillingLink } from "../../components/MetaBillingLink";
import type { AssetRow } from "../../components/workspace/AssetTable";
import type { AdsCheckSummary, PixelItem, ScannedAccountFields, ScanResult, SyncedAdAccount, SyncedBM, SyncedPageItem, ViaProfile } from "../../lib/api";
import { moneyText } from "../../lib/admin-utils.mjs";

export type Account = SyncedAdAccount & ScannedAccountFields;
export type CheckSummary = AdsCheckSummary & { live_count?: number; die_count?: number };
export type ScanRow = { via: ViaProfile; state: "wait" | "run" | "done" | "fail"; result?: ScanResult };

const disableReasons: Record<string, string> = {
  ADS_INTEGRITY_POLICY: "Vi phạm chính sách quảng cáo",
  ADS_IP_REVIEW: "Xét duyệt sở hữu trí tuệ",
  RISK_PAYMENT: "Rủi ro thanh toán",
  GRAY_ACCOUNT_SHUT_DOWN: "Tài khoản xám bị đóng",
  ADS_AFC_REVIEW: "Xét duyệt AFC",
  BUSINESS_INTEGRITY_RAR: "Vi phạm toàn vẹn doanh nghiệp",
  PERMANENT_CLOSE: "Đóng vĩnh viễn",
  UNUSED_RESELLER_ACCOUNT: "TK đại lý không dùng",
  UNUSED_ACCOUNT: "TK không hoạt động",
  UMBRELLA_AD_ACCOUNT: "TK umbrella",
  BUSINESS_MANAGER_INTEGRITY_POLICY: "BM vi phạm chính sách",
  MISREPRESENTED_AD_ACCOUNT: "Thông tin TK sai lệch",
  AOAB_DESHARE_LEGAL_ENTITY: "Gỡ chia sẻ pháp nhân",
  CTX_THREAD_REVIEW: "Xét duyệt hội thoại",
  COMPROMISED_AD_ACCOUNT: "TK bị xâm phạm",
};

export const roleNames: Record<string, string> = { ADMIN: "Quản trị", ADVERTISER: "Nhà quảng cáo", ANALYST: "Nhà phân tích" };

export const accountColumns = [
  { id: "billing", label: "Thanh toán" },
  { id: "type", label: "Loại TK" },
  { id: "bm1", label: "BM (Dòng 1)" },
  { id: "bm2", label: "BM (Dòng 2)" },
  { id: "balance", label: "Quỹ hiện có", currency: true, numeric: true },
  { id: "spend", label: "Tổng tiêu", currency: true, numeric: true },
  { id: "limit", label: "Limit/ngày", currency: true, numeric: true },
  { id: "threshold", label: "Ngưỡng", currency: true, numeric: true },
  { id: "threshold_rem", label: "Ngưỡng còn lại", currency: true, numeric: true },
  { id: "cap", label: "Giới hạn chi tiêu", currency: true, numeric: true },
  { id: "cap_rem", label: "Giới hạn còn lại", currency: true, numeric: true },
  { id: "currency", label: "Tiền tệ" },
  { id: "card", label: "Thẻ", billing: true },
  { id: "admins", label: "SL Admin", numeric: true },
  { id: "created", label: "Ngày tạo", numeric: true },
  { id: "next_bill", label: "Ngày lập hóa đơn", numeric: true },
  { id: "days_due", label: "Số ngày đến hạn TT", numeric: true },
  { id: "country", label: "Quốc gia" },
  { id: "disable_reason", label: "Lý do khóa" },
  { id: "timezone", label: "Múi giờ" },
];
export const bmColumns = [
  { id: "year", label: "Năm tạo", numeric: true }, { id: "accounts", label: "Số TKQC", numeric: true }, { id: "pages", label: "Fanpage", numeric: true },
];
export const pageColumns = [
  { id: "category", label: "Danh mục" }, { id: "likes", label: "Lượt thích", numeric: true }, { id: "followers", label: "Người theo dõi", numeric: true },
];
export const pixelColumns = [
  { id: "fired", label: "Lần bắn gần nhất" }, { id: "accounts", label: "TKQC dùng pixel", numeric: true }, { id: "created", label: "Ngày tạo", numeric: true },
];
export const viaColumns = [
  { id: "oauth", label: "OAuth Meta" }, { id: "accounts", label: "Số TKQC", numeric: true },
  { id: "businesses", label: "Số BM", numeric: true }, { id: "pages", label: "Fanpage", numeric: true },
];

const count = new Intl.NumberFormat("vi-VN");

export function fmtDate(value?: string | null, withTime = false) {
  const date = value && new Date(value);
  if (!date || Number.isNaN(date.getTime())) return "—";
  return withTime ? date.toLocaleString("vi-VN") : date.toLocaleDateString("vi-VN");
}

export function accountStatus(account: Account): AssetRow["status"] {
  const code = account.account_status;
  const reason = account.disable_reason;
  const detail = reason && reason !== "NONE" ? disableReasons[reason] || reason : null;
  if (code === 1 || (code == null && account.status_dot === "LIVE")) return { tone: "live", label: "Hoạt động", detail };
  if (code === 3 || code === 8 || code === 9) return { tone: "warn", label: code === 9 ? "Gia hạn nợ" : "Nợ / Chưa thanh toán", detail };
  if (code === 7) return { tone: "warn", label: "Đang xét duyệt", detail };
  if (code === 100) return { tone: "warn", label: "Chờ đóng", detail };
  if (code === 101) return { tone: "idle", label: "Đã đóng", detail };
  if (code === 2 || account.status_dot === "DIE") return { tone: "die", label: "Vô hiệu hóa", detail };
  return { tone: "idle", label: "Không rõ", detail };
}

function snapshotLog(timestamp: string | null | undefined, detail?: string | null): AssetRow["log"] {
  if (!timestamp) return { label: "Chưa rõ", lines: ["Chưa có thời điểm đồng bộ.", ...(detail ? [detail] : [])] };
  return { label: "Đã đồng bộ", tone: "live", lines: [`Lần cập nhật gần nhất ${fmtDate(timestamp, true)}.`, ...(detail ? [detail] : [])] };
}

export function accountRow(account: Account, onOpenSpendCap?: (account: Account) => void): AssetRow {
  const status = accountStatus(account);
  const amount = account.amount_spent ?? account.total_spend;
  const currency = account.currency?.toUpperCase();
  const money = (value?: number | null) => value == null ? "—" : currency ? moneyText(value, currency) : `${value}`;
  const isBm = account.account_type === "BUSINESS" || account.account_type === "BM" || Boolean(account.owner_bm_id || account.bm_id);
  const bm1Base = account.owner_bm_name || account.owner_bm_id || account.business_name || account.bm_id || "—";
  const bm1 = account.via_has_access === false ? `${bm1Base} · ⚠ chưa gắn quyền cho VIA` : bm1Base;
  const bm2 = account.linked_bm_name || account.linked_bm_id || "—";
  const capVal = account.spend_cap && account.spend_cap > 0 ? money(account.spend_cap) : "Chưa đặt";
  const capCell: ReactNode = onOpenSpendCap
    ? createElement(
        "div",
        { className: "inline-flex items-center gap-1.5" },
        createElement("span", null, capVal),
        createElement(
          "button",
          {
            type: "button",
            className: "ws-button",
            style: { padding: "1px 6px", fontSize: 11 },
            onClick: () => onOpenSpendCap(account),
          },
          "+ Đặt giới hạn"
        )
      )
    : capVal;
  const disableLabel =
    account.disable_reason_label ||
    (account.disable_reason && account.disable_reason !== "NONE"
      ? disableReasons[account.disable_reason] || account.disable_reason
      : "Bình thường");
  return {
    key: `account:${account.id}`, id: account.act_id, name: account.name || String(account.act_id).replace(/^act_/, ""),
    source: account.via_profile_name || account.via_uid, status,
    log: snapshotLog(account.last_scanned_at || account.updated_at, status.detail),
    spend: currency && amount != null ? { currency, amount } : undefined,
    cells: {
      billing: createElement(MetaBillingLink, { accountId: account.act_id }),
      type: isBm ? "Business" : "Cá nhân",
      bm1,
      bm2,
      balance: money(account.balance),
      spend: money(amount),
      limit: account.ad_trust_dsl < 0 ? "Nolimit" : money(account.ad_trust_dsl),
      threshold: money(account.threshold_amount ?? account.threshold),
      threshold_rem: account.threshold_remaining != null ? money(account.threshold_remaining) : "—",
      cap: capCell,
      cap_rem: account.spend_cap_remaining != null ? money(account.spend_cap_remaining) : "—",
      currency: currency || "—",
      card: account.funding_source_summary || account.card_display || "Chưa gắn thẻ",
      admins: account.admin_count ?? "—",
      created: fmtDate(account.created_time_meta || account.created_time),
      next_bill: account.next_bill_date ? fmtDate(account.next_bill_date) : "—",
      days_due: account.days_to_due != null ? `${account.days_to_due} ngày` : "—",
      country: account.business_country_code || account.country_code || "—",
      disable_reason: disableLabel,
      timezone: account.timezone_display || account.timezone_name || "—",
    },
  };
}

export function bmRow(item: SyncedBM): AssetRow {
  const verified = item.verified_status?.toLowerCase() === "verified";
  return {
    key: `bm:${item.id}`, id: item.bm_id, name: item.name || item.bm_id, source: item.via_profile_name || item.via_uid,
    status: { label: verified ? "Đã xác minh" : item.verified_status ? "Chưa xác minh" : "Không rõ", tone: verified ? "live" : "idle" },
    log: snapshotLog(item.updated_at), cells: { year: item.created_year || "—", accounts: item.ad_account_count, pages: item.page_count },
  };
}

export function pageRow(item: SyncedPageItem): AssetRow {
  return {
    key: `page:${item.id}`, id: item.page_id, name: item.name || item.page_id, source: item.via_profile_name || item.via_uid,
    status: { label: item.is_published ? "Đã đăng" : "Chưa đăng", tone: item.is_published ? "live" : "idle" },
    log: snapshotLog(item.updated_at), cells: { category: item.category || "—", likes: count.format(item.likes_count ?? 0), followers: count.format(item.followers_count ?? 0) },
  };
}

export function pixelRow(item: PixelItem): AssetRow {
  const fired = item.last_fired_time && new Date(item.last_fired_time).getTime();
  const recent = typeof fired === "number" && Date.now() - fired <= 7 * 86400000;
  const status: AssetRow["status"] = item.is_unavailable ? { label: "Không khả dụng", tone: "die" }
    : recent ? { label: "Đang hoạt động", tone: "live" }
      : fired ? { label: "Lâu không bắn", tone: "warn" } : { label: "Chưa bắn sự kiện", tone: "idle" };
  return {
    key: `pixel:${item.pixel_id}`, id: item.pixel_id, name: item.name || "Pixel", status,
    log: { label: "Sự kiện", lines: [`Lần bắn gần nhất ${fmtDate(item.last_fired_time, true)}.`, ...item.accounts.map((account) => account.name || String(account.act_id).replace(/^act_/, ""))] },
    cells: { fired: fmtDate(item.last_fired_time), accounts: item.accounts.length, created: fmtDate(item.creation_time) },
  };
}

export function scanLabel(state: ScanRow["state"]) {
  return { wait: "Đang chờ", run: "Đang quét", done: "Đã quét", fail: "Quét thất bại" }[state];
}

export function viaRow(via: ViaProfile, scan?: ScanRow): AssetRow {
  const status: AssetRow["status"] = via.uid_live_status === "LIVE" ? { label: "Live", tone: "live" }
    : via.uid_live_status === "DIE" ? { label: "Die", tone: "die" } : { label: "Chưa xác minh", tone: "idle" };
  const counts = scan?.result?.counts;
  const log: AssetRow["log"] = scan ? {
    label: scanLabel(scan.state), tone: scan.state === "fail" ? "die" : scan.state === "done" ? "live" : "idle",
    lines: [scan.result?.error || (counts ? `${counts.accounts} TKQC · ${counts.bms} BM · ${counts.pages} Page · ${counts.pixels} Pixel` : scanLabel(scan.state)),
      ...(scan.result?.warnings ?? [])],
  } : snapshotLog(via.last_synced_at, via.meta_user_name);
  return {
    key: `via:${via.id}`, id: via.uid, name: via.profile_name || via.uid, source: via.meta_user_name, note: via.note, status, log,
    cells: { oauth: via.token_status === "ACTIVE" ? "Đã cấp quyền" : via.token_status === "EXPIRED" ? "Hết hạn" : "Chưa cấp quyền",
      accounts: via.ad_account_count, businesses: via.bm_count, pages: via.page_count },
  };
}

export type AdAccountFilterParams = {
  viaId?: string;
  status?: string;
  search?: string;
  accountType?: string;
  currency?: string;
  customerFilter?: "ALL" | "ASSIGNED" | "UNASSIGNED";
  cardFilter?: "ALL" | "HAS_CARD" | "NO_CARD";
  metricFilter?: "ALL" | "HAS_SPEND" | "HAS_BALANCE" | "NOLIMIT";
};

export function resolveAccountStatusGroup(acc: Pick<Account, "account_status" | "status_dot">): "LIVE" | "UNSETTLED" | "IN_REVIEW" | "DIE" {
  const code = acc.account_status;
  if (code !== undefined && code !== null) {
    if (Number(code) === 1) return "LIVE";
    if (Number(code) === 3) return "UNSETTLED";
    if (Number(code) === 7) return "IN_REVIEW";
    return "DIE";
  }
  const dot = String(acc.status_dot || "").toUpperCase();
  if (dot === "LIVE" || dot === "ACTIVE") return "LIVE";
  if (dot === "UNSETTLED") return "UNSETTLED";
  if (dot === "IN_REVIEW") return "IN_REVIEW";
  return "DIE";
}

export function filterAdAccounts(accounts: Account[], params: AdAccountFilterParams): Account[] {
  const q = (params.search || "").trim().toLowerCase();
  return accounts.filter((acc) => {
    if (params.viaId && acc.via_profile_id != null && String(acc.via_profile_id) !== params.viaId) {
      return false;
    }
    if (params.status) {
      const group = resolveAccountStatusGroup(acc);
      if (group !== params.status) return false;
    }
    if (params.accountType) {
      const hasBm = Boolean(acc.bm_id || acc.owner_bm_id || acc.linked_bm_id || acc.account_type === "BM");
      const acctType = hasBm ? "BM" : "PERSONAL";
      if (acctType !== params.accountType) return false;
    }
    if (params.currency && params.currency !== "Mix") {
      if (String(acc.currency || "USD").toUpperCase() !== params.currency.toUpperCase()) return false;
    }
    if (params.customerFilter === "ASSIGNED" && acc.customer_id == null) return false;
    if (params.customerFilter === "UNASSIGNED" && acc.customer_id != null) return false;
    const hasCard = Boolean(
      (acc.funding_source_summary && acc.funding_source_summary !== "Chưa gắn thẻ") ||
      (acc.card_display && acc.card_display !== "Chưa gắn thẻ")
    );
    if (params.cardFilter === "HAS_CARD" && !hasCard) return false;
    if (params.cardFilter === "NO_CARD" && hasCard) return false;
    const spent = Number(acc.amount_spent ?? acc.total_spend ?? 0);
    const bal = Number(acc.balance ?? 0);
    if (params.metricFilter === "HAS_SPEND" && spent <= 0) return false;
    if (params.metricFilter === "HAS_BALANCE" && bal <= 0) return false;
    if (params.metricFilter === "NOLIMIT" && Number(acc.ad_trust_dsl ?? 0) >= 0) return false;
    if (q) {
      const hay = [
        acc.act_id,
        acc.name,
        acc.owner_bm_id,
        acc.owner_bm_name,
        acc.linked_bm_id,
        acc.linked_bm_name,
        acc.business_name,
        acc.bm_id,
        acc.funding_source_summary,
        acc.customer_name,
      ]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}
