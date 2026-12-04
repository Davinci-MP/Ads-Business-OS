"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  apiFetch,
  API_BASE,
  bulkAssignAccountsCustomer,
  fetchJson,
  fmtTime,
  getAdsCheckData,
  getVia2FA,
  postJson,
  SyncedAdAccount,
  ViaProfile,
  maxcareSyncReports,
  updateAdsCheckAccount,
} from "../../lib/api";
import { Pagination, useToast } from "../../components/admin-ui";
import { loadAllAccounts } from "../../components/admin-data";
import { PAGE_CACHE_TTL_MS, useUiPreferences } from "../../components/ui-preferences";
import { assignedDebtTotals, csvCell } from "../../lib/admin-utils.mjs";
import { convertAmount, formatMoney } from "../../lib/currency";
import CustomerSpendReportModal from "@/components/CustomerSpendReportModal";
import { MonoIcon } from "@/components/mono-icon";
import ShareBmAccountsModal from "@/components/ShareBmAccountsModal";
import RawViaImportModal from "@/components/RawViaImportModal";

type CustomerRef = {
  id: number;
  name: string;
  fee_rate?: string;
  monthly_fee_rate?: string;
  effective_fee_rate?: string;
  telegram_chat_id?: string | null;
};
type SyncedBMRef = { id: number; bm_id: string; name: string };

const TIMEZONES = [
  "Asia/Ho_Chi_Minh",
  "UTC",
  "America/Los_Angeles",
  "Europe/Moscow",
  "Asia/Dubai",
  "Asia/Karachi",
];

const formatDebtVND = new Intl.NumberFormat("vi-VN", {
  minimumFractionDigits: 0,
  maximumFractionDigits: 0,
});
const formatDebtUSD = new Intl.NumberFormat("en-US", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

function ensureArray<T>(val: unknown): T[] {
  if (Array.isArray(val)) return val as T[];
  if (val && typeof val === "object") {
    const obj = val as Record<string, unknown>;
    if (Array.isArray(obj.items)) return obj.items as T[];
    if (Array.isArray(obj.vias)) return obj.vias as T[];
    if (Array.isArray(obj.bms)) return obj.bms as T[];
    if (Array.isArray(obj.data)) return obj.data as T[];
    if (Array.isArray(obj.accounts)) return obj.accounts as T[];
    if (Array.isArray(obj.customers)) return obj.customers as T[];
    if (Array.isArray(obj.pages)) return obj.pages as T[];
  }
  return [];
}

type AccountStatusKind = "LIVE" | "DEBT" | "DIE" | "OTHER";

function getAccountStatusKind(account: Pick<SyncedAdAccount, "account_status" | "status_dot" | "disable_reason" | "balance">): AccountStatusKind {
  const rawStatus = String(account.account_status ?? "").trim().toUpperCase();
  const rawDot = String(account.status_dot ?? "").trim().toUpperCase();
  const reason = String(account.disable_reason ?? "").trim().toUpperCase();
  if (rawStatus === "3" || rawStatus === "UNSETTLED" || rawStatus === "DEBT" || rawDot === "UNSETTLED" || rawDot === "DEBT" || reason === "UNSETTLED" || reason === "RISK_PAYMENT" || Number(account.balance ?? 0) > 0) {
    return "DEBT";
  }
  if (rawStatus === "2" || rawStatus === "DISABLED" || rawStatus === "DIE" || rawDot === "DIE") return "DIE";
  if (rawStatus === "1" && rawDot !== "DIE") return "LIVE";
  return "OTHER";
}

export default function AccountsPage() {
  const [accounts, setAccounts] = useState<SyncedAdAccount[]>([]);
  const [customers, setCustomers] = useState<CustomerRef[]>([]);
  const [vias, setVias] = useState<ViaProfile[]>([]);
  const [bms, setBms] = useState<SyncedBMRef[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<{ type: "success" | "error" | "info"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  const notify = useToast();
  const { displayCurrency, fxRates, getPageCache, setPageCache } = useUiPreferences();
  const [moreMenuOpen, setMoreMenuOpen] = useState(false);
  const [moreMenuPosition, setMoreMenuPosition] = useState({ top: 0, left: 0 });
  const moreMenuButtonRef = useRef<HTMLButtonElement>(null);
  const moreMenuRef = useRef<HTMLDivElement>(null);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);

  // Filters
  const [statusPill, setStatusPill] = useState<string>("ALL");
  const [accountTypeFilter, setAccountTypeFilter] = useState<string>("ALL");
  const [customerFilter, setCustomerFilter] = useState<string>("");
  const [viaFilter, setViaFilter] = useState<string>("");
  const [bmFilter, setBmFilter] = useState<string>("");
  const [currencyFilter, setCurrencyFilter] = useState<string>("");
  const [searchQuery, setSearchQuery] = useState<string>("");

  // Bulk Selection
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [bulkCustomerId, setBulkCustomerId] = useState<string>("");

  // Modals / Tools toggle
  const [showLegacyTools, setShowLegacyTools] = useState(false);
  const [showCustomerSpendModal, setShowCustomerSpendModal] = useState(false);
  const [showShareBmModal, setShowShareBmModal] = useState(false);
  const [showRawViaModal, setShowRawViaModal] = useState(false);
  const [otpCountdowns, setOtpCountdowns] = useState<Record<number, { code: string; rem: number }>>({});

  // Legacy Form States
  const [newCustomerName, setNewCustomerName] = useState("");
  const [newCustomerChatId, setNewCustomerChatId] = useState("");
  const [createActId, setCreateActId] = useState("");
  const [createName, setCreateName] = useState("");
  const [createBm, setCreateBm] = useState("");
  const [newTz, setNewTz] = useState(TIMEZONES[0]);

  const showToast = useCallback((text: string, type: "success" | "error" | "info" = "success") => {
    notify(text, type);
    setTimeout(() => {
      setToast((prev) => (prev?.text === text ? null : prev));
    }, 4000);
  }, [notify]);

  const loadData = useCallback(async (force = false) => {
    const cacheKey = "accounts:all";
    const cached = getPageCache<{
      accounts: SyncedAdAccount[];
      customers: CustomerRef[];
      vias: ViaProfile[];
      bms: SyncedBMRef[];
    }>(cacheKey);
    if (cached && !force) {
      setAccounts(cached.data.accounts);
      setCustomers(cached.data.customers);
      setVias(cached.data.vias);
      setBms(cached.data.bms);
      setLoading(false);
      if (Date.now() - cached.updatedAt <= PAGE_CACHE_TTL_MS) return;
    } else if (!cached) {
      setLoading(true);
    }
    try {
      setError(null);
      const [adsRes, custRes, viaRes, bmRes] = await Promise.all([
        loadAllAccounts(),
        fetchJson<CustomerRef[]>("/customers").catch(() => []),
        fetchJson<ViaProfile[]>("/vias").catch(() => []),
        getAdsCheckData({ tab: "group", page_size: 200 }).then((r) => r.items).catch(() => []),
      ]);

      const custArr = ensureArray<CustomerRef>(custRes);
      const viaArray = ensureArray<ViaProfile>(viaRes);
      const bmArr = ensureArray<SyncedBMRef>(bmRes);
      setAccounts(adsRes);
      setCustomers(custArr);
      setVias(viaArray);
      setBms(bmArr);
      setPageCache(cacheKey, { accounts: adsRes, customers: custArr, vias: viaArray, bms: bmArr });

      const otps: Record<number, { code: string; rem: number }> = {};
      viaArray.forEach((v) => {
        if (v.live_2fa?.code) {
          otps[v.id] = { code: v.live_2fa.code, rem: v.live_2fa.remaining_seconds || 30 };
        }
      });
      setOtpCountdowns(otps);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [getPageCache, setPageCache]);

  useEffect(() => {
    const timer = setInterval(() => {
      setOtpCountdowns((prev) => {
        const next: Record<number, { code: string; rem: number }> = {};
        let needsFetch = false;
        Object.entries(prev).forEach(([key, val]) => {
          const id = Number(key);
          if (val.rem <= 1) {
            next[id] = { code: val.code, rem: 30 };
            needsFetch = true;
          } else {
            next[id] = { code: val.code, rem: val.rem - 1 };
          }
        });
        if (needsFetch) {
          vias.forEach((v) => {
            if (v.has_2fa) {
              getVia2FA(v.id)
                .then((res) => {
                  if (res.code) {
                    setOtpCountdowns((cur) => ({
                      ...cur,
                      [v.id]: { code: res.code, rem: res.remaining_seconds || 30 },
                    }));
                  }
                })
                .catch(() => {});
            }
          });
        }
        return next;
      });
    }, 1000);
    return () => clearInterval(timer);
  }, [vias]);

  const viaLookup = useMemo(() => {
    const byId = new Map<number, ViaProfile>();
    const byUid = new Map<string, ViaProfile>();
    vias.forEach((v) => {
      byId.set(v.id, v);
      if (v.uid) byUid.set(v.uid, v);
    });
    return { byId, byUid };
  }, [vias]);

  useEffect(() => {
    void loadData();
    const urlParams = new URLSearchParams(window.location.search);
    if (urlParams.get("share") === "bridge") setShowShareBmModal(true);
    const cid = urlParams.get("customerId");
    if (cid) setCustomerFilter(cid);
    const query = urlParams.get("q");
    if (query) setSearchQuery(query);
  }, [loadData]);

  // Inline Assign Customer handler (1-Click)
  const handleInlineAssign = async (actId: string, custIdStr: string) => {
    const custId = custIdStr ? Number(custIdStr) : null;
    const targetCustomer = customers.find((c) => c.id === custId);
    try {
      setBusy(true);
      const res = await updateAdsCheckAccount(actId, { customer_id: custId });
      if (res.success) {
        setAccounts((prev) =>
          prev.map((acc) => acc.act_id === actId ? res.account : acc)
        );
        showToast(
          custId
            ? ` Đã gắn TKQC ${String(actId).replace(/^act_/, "")} cho khách hàng [${targetCustomer?.name || custId}]`
            : `ℹ Đã hủy gắn khách cho TKQC ${String(actId).replace(/^act_/, "")}`,
          "success"
        );
      }
    } catch (err) {
      showToast(` Lỗi khi gắn khách: ${err instanceof Error ? err.message : String(err)}`, "error");
    } finally {
      setBusy(false);
    }
  };

  useEffect(() => {
    if (!moreMenuOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      const target = event.target as Node;
      if (!moreMenuButtonRef.current?.contains(target) && !moreMenuRef.current?.contains(target)) {
        setMoreMenuOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMoreMenuOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [moreMenuOpen]);

  const handleInlineFee = async (account: SyncedAdAccount, value: string) => {
    const normalized = value.trim();
    const nextValue = normalized === "" ? null : Number(normalized);
    if (nextValue !== null && (!Number.isFinite(nextValue) || nextValue < 0 || nextValue > 100)) {
      showToast("Phí dịch vụ phải nằm trong khoảng 0–100%.", "error");
      return;
    }
    try {
      setBusy(true);
      const res = await updateAdsCheckAccount(account.act_id, { service_fee_percent: nextValue });
      setAccounts((current) => current.map((row) => row.act_id === account.act_id ? res.account : row));
      showToast(`Đã lưu phí dịch vụ cho ${String(account.act_id).replace(/^act_/, "")}.`);
    } catch (error) {
      showToast(error instanceof Error ? error.message : "Không lưu được phí dịch vụ.", "error");
    } finally {
      setBusy(false);
    }
  };

  // Bulk Assign Customer
  const handleBulkAssign = async () => {
    if (selectedIds.length === 0) return;
    const custId = bulkCustomerId ? Number(bulkCustomerId) : null;
    const targetCustomer = customers.find((c) => c.id === custId);
    try {
      setBusy(true);
      const res = await bulkAssignAccountsCustomer(selectedIds, custId);
      if (res.success) {
        setAccounts((prev) =>
          prev.map((acc) =>
            selectedIds.includes(acc.act_id)
              ? {
                  ...acc,
                  customer_id: custId,
                  customer_name: targetCustomer?.name || null,
                  is_assigned: Boolean(custId),
                }
              : acc
          )
        );
        showToast(
          custId
            ? ` Đã gắn ${res.updated_count} TKQC đã chọn cho khách [${targetCustomer?.name || custId}]`
            : `ℹ Đã hủy gắn khách cho ${res.updated_count} TKQC đã chọn`,
          "success"
        );
        setSelectedIds([]);
        setBulkCustomerId("");
      }
    } catch (err) {
      showToast(` Lỗi khi gắn hàng loạt: ${err instanceof Error ? err.message : String(err)}`, "error");
    } finally {
      setBusy(false);
    }
  };

  const checkSelectedSources = async () => {
    const viaIds = [...new Set(accounts.filter(a => selectedIds.includes(a.act_id)).map(a => a.via_profile_id).filter(id => id > 0))];
    if (!viaIds.length) { showToast("Tài khoản được chọn chưa có VIA nguồn hợp lệ.", "info"); return; }
    setBusy(true);
    try {
      const result = await maxcareSyncReports({ via_ids: viaIds, concurrency: 3 });
      showToast(`Đã đồng bộ ${result.done.length} VIA; ${result.failed.length} VIA lỗi nguồn.`, result.failed.length ? "info" : "success");
      await loadData();
    } catch (error: unknown) { showToast(error instanceof Error ? error.message : "Không thể kiểm tra nguồn tài khoản.", "error"); }
    finally { setBusy(false); }
  };

  // Export SMIT CSV
  const handleExportSMITCsv = () => {
    const targets = selectedIds.length > 0 ? accounts.filter((a) => selectedIds.includes(a.act_id)) : filteredRows;
    if (targets.length === 0) {
      showToast("Không có dữ liệu để xuất", "info");
      return;
    }

    const headers = [
      "STT",
      "ID Tài Khoản",
      "Tên TKQC",
      "Trạng Thái",
      "Khách Hàng",
      "VIA Nguồn",
      "Loại TK",
      "Dư Nợ",
      "Ngưỡng",
      "Hạn Mức Ngày",
      "Tổng Chi Tiêu",
      "Tiền Tệ",
      "Thẻ Thanh Toán",
      "Múi Giờ",
      "Cập Nhật Cuối",
    ];

    const csvRows = [headers.map(csvCell).join(",")];
    targets.forEach((acc, idx) => csvRows.push([
      idx + 1, acc.act_id.replace(/^act_/, ""), acc.name, acc.status_dot,
      acc.customer_name, acc.via_profile_name || acc.via_uid, acc.account_type,
      acc.balance, acc.threshold, acc.ad_trust_dsl, acc.total_spend, acc.currency,
      acc.card_display, acc.timezone_name, acc.updated_at,
    ].map(csvCell).join(",")));

    const blob = new Blob(["\uFEFF" + csvRows.join("\n")], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `ADSOS_SMIT_Accounts_${new Date().toISOString().slice(0, 10)}.csv`;
    a.click();
    URL.revokeObjectURL(url);
    showToast(` Đã xuất ${targets.length} tài khoản chuẩn SMIT CSV`, "success");
  };

  // Filter Logic
  const filteredRows = useMemo(() => {
    return accounts.filter((acc) => {
      // 1. Status Pill
      if (statusPill === "LIVE") {
        if (getAccountStatusKind(acc) !== "LIVE") return false;
      } else if (statusPill === "DIE") {
        if (getAccountStatusKind(acc) !== "DIE") return false;
      } else if (statusPill === "UNSETTLED") {
        if (getAccountStatusKind(acc) !== "DEBT") return false;
      } else if (statusPill === "UNASSIGNED") {
        if (acc.customer_id != null) return false;
      } else if (statusPill === "ASSIGNED") {
        if (acc.customer_id == null) return false;
      }

      // 1b. Account Type Filter (PERSONAL / BM / BUSINESS)
      if (accountTypeFilter === "PERSONAL") {
        if (acc.account_type && acc.account_type.toUpperCase() !== "PERSONAL") return false;
        if (!acc.account_type && acc.bm_id) return false;
      } else if (accountTypeFilter === "BM" || accountTypeFilter === "BUSINESS") {
        const isBm = (acc.account_type && (acc.account_type.toUpperCase() === "BM" || acc.account_type.toUpperCase() === "BUSINESS")) || Boolean(acc.bm_id);
        if (!isBm) return false;
      }

      // 2. Customer
      if (customerFilter && String(acc.customer_id) !== customerFilter) return false;

      // 3. VIA
      if (viaFilter && String(acc.via_profile_id) !== viaFilter) return false;

      // 4. BM
      if (bmFilter && acc.bm_id !== bmFilter) return false;

      // 5. Currency
      if (currencyFilter && (acc.currency || "VND").toUpperCase() !== currencyFilter.toUpperCase()) return false;

      // 6. Search (ID, Name, Card last4)
      if (searchQuery.trim()) {
        const q = searchQuery.toLowerCase().trim();
        const matchId = (acc.act_id || "").toLowerCase().includes(q) || `act_${acc.act_id}`.toLowerCase().includes(q);
        const matchName = (acc.name || "").toLowerCase().includes(q);
        const matchCard = (acc.payment_card_last4 || "").includes(q);
        const matchCustomer = (acc.customer_name || "").toLowerCase().includes(q);
        if (!matchId && !matchName && !matchCard && !matchCustomer) return false;
      }

      return true;
    });
  }, [accounts, statusPill, accountTypeFilter, customerFilter, viaFilter, bmFilter, currencyFilter, searchQuery]);

  useEffect(() => setPage(1), [searchQuery, statusPill, accountTypeFilter, customerFilter, viaFilter, bmFilter, currencyFilter, pageSize]);
  const pageRows = filteredRows.slice((page - 1) * pageSize, page * pageSize);

  // Overall KPI counts
  const kpis = useMemo(() => {
    const total = accounts.length;
    const live = accounts.filter((a) => getAccountStatusKind(a) === "LIVE").length;
    const die = accounts.filter((a) => getAccountStatusKind(a) === "DIE").length;
    const debt = accounts.filter((a) => getAccountStatusKind(a) === "DEBT").length;
    const assignedAccounts = accounts.filter((a) => a.customer_id != null);
    const assigned = assignedAccounts.length;
    const unassigned = total - assigned;
    const assignedDebt = assignedDebtTotals(assignedAccounts);
    return {
      total,
      live,
      die,
      debt,
      assigned,
      unassigned,
      totalDebtVND: assignedDebt.VND,
      totalDebtUSD: assignedDebt.USD,
    };
  }, [accounts]);

  // Select all checkboxes handler
  const handleToggleSelectAll = () => {
    const visibleIds = pageRows.map(a => a.act_id);
    if (visibleIds.every(id => selectedIds.includes(id))) setSelectedIds(ids => ids.filter(id => !visibleIds.includes(id)));
    else setSelectedIds(ids => [...new Set([...ids, ...visibleIds])]);
  };

  const handleToggleRow = (actId: string) => {
    setSelectedIds((prev) =>
      prev.includes(actId) ? prev.filter((id) => id !== actId) : [...prev, actId]
    );
  };

  const copyToClipboard = (text: string, label: string) => {
    void navigator.clipboard.writeText(text).then(() => showToast(`Đã sao chép ${label}.`, "info")).catch(() => showToast("Không thể sao chép vào bộ nhớ tạm.", "error"));
  };

  return (
    <div className="w-full space-y-6 text-white">
      {/* TOAST NOTIFICATION */}
      {toast && (
        <div
          className={`fixed bottom-6 right-6 z-50 flex items-center gap-3 px-5 py-3.5 rounded-2xl shadow-2xl border text-sm font-medium backdrop-blur-xl animate-bounce-once ${
            toast.type === "success"
              ? "bg-emerald-950/90 border-emerald-500/50 text-emerald-200"
              : toast.type === "error"
              ? "bg-rose-950/90 border-rose-500/50 text-rose-200"
              : "bg-slate-900/90 border-slate-700 text-slate-200"
          }`}
        >
          <span>{toast.text}</span>
          <button
            onClick={() => setToast(null)}
            className="text-slate-400 hover:text-white text-xs px-1.5 py-0.5 rounded"
          >
            <MonoIcon name="close" className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {/* ZONE 1: TOP HEADER & ACTIONS */}
      <div className="page-heading flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <div className="flex items-center gap-3">
            <span className="text-3xl"></span>
            <div>
              <h1 className="text-2xl font-bold tracking-tight text-white flex items-center gap-2">
                Quản Trị Tài Khoản Quảng Cáo
                <span className="text-xs font-semibold px-2.5 py-0.5 rounded-full bg-indigo-500/20 text-indigo-400 border border-indigo-500/30">
                  Tài sản quảng cáo
                </span>
              </h1>
              <p className="text-xs text-slate-400 mt-0.5">
                Quản lý tập trung toàn bộ TKQC cá nhân & BM, gán khách hàng 1-click, theo dõi số dư nợ và thẻ thanh toán.
              </p>
            </div>
          </div>
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          <button
            onClick={async () => {
              setBusy(true);
              try {
                const res = await postJson<{
                  total_c4_ids_found: number;
                  total_auto_assigned: number;
                  total_already_matched: number;
                  total_conflicts: number;
                  errors?: Array<{ error: string }>;
                }>("/adscheck/sync-c4-customers", {});
                await loadData(true);
                const errSuffix = res.errors?.length ? ` · ${res.errors.length} lỗi đọc Sheet` : "";
                showToast(
                  `Đọc được ${res.total_c4_ids_found} ID từ C4:C · Đã tự gán ${res.total_auto_assigned} TKQC · Đã khớp ${res.total_already_matched} TKQC${errSuffix}`,
                  res.errors?.length ? "info" : "success",
                );
              } catch (err) {
                showToast(err instanceof Error ? err.message : "Không thể đối chiếu cột C4:C.", "error");
              } finally {
                setBusy(false);
              }
            }}
            disabled={busy}
            className="flex items-center gap-1.5 bg-emerald-600 hover:bg-emerald-500 text-white px-3.5 py-2 rounded-lg text-xs font-bold shadow-sm transition disabled:opacity-50"
            title="Quét toàn bộ TKQC chưa có chủ và tự động gán theo cột C4:C của tất cả khách hàng"
          >
            ↻ Tự động gán C4:C
          </button>

          <button
            onClick={() => setShowShareBmModal(true)}
            className="flex items-center gap-1.5 bg-[#1f1f1f] hover:bg-[#282828] text-white border border-indigo-500/60 px-3.5 py-2 rounded-lg text-xs font-bold shadow-sm transition"
          >
            Chia sẻ BM / TKQC
          </button>

          <button
            onClick={() => void loadData(true)}
            disabled={loading || busy}
            className="flex items-center gap-1.5 bg-[#1f1f1f] hover:bg-[#282828] text-white px-3.5 py-2 rounded-lg text-xs font-bold border border-[#333333] transition"
          >
            ↻ Làm mới
          </button>

          <button
            onClick={handleExportSMITCsv}
            className="flex items-center gap-1.5 bg-[#2563eb] hover:bg-blue-500 text-white px-3.5 py-2 rounded-lg text-xs font-bold shadow-md transition"
          >
            Xuất CSV
          </button>

          <div className="relative">
            <button
              type="button"
              ref={moreMenuButtonRef}
              onClick={() => {
                if (moreMenuOpen) {
                  setMoreMenuOpen(false);
                  return;
                }
                const rect = moreMenuButtonRef.current?.getBoundingClientRect();
                if (rect) {
                  setMoreMenuPosition({
                    top: rect.bottom + 6,
                    left: Math.max(8, rect.right - 208),
                  });
                }
                setMoreMenuOpen(true);
              }}
              className="flex items-center gap-1 bg-[#1f1f1f] hover:bg-[#282828] text-slate-200 px-3 py-2 rounded-lg text-xs font-bold border border-[#333333] transition"
            >
              Thao tác khác ▾
            </button>
            {moreMenuOpen && typeof document !== "undefined" && createPortal(
              <div
                ref={moreMenuRef}
                className="fixed z-[9999] w-52 rounded-xl border border-[#333333] bg-[#181818] p-1.5 shadow-2xl space-y-1"
                style={{ top: moreMenuPosition.top, left: moreMenuPosition.left }}
              >
                <button
                  type="button"
                  onClick={() => {
                    setMoreMenuOpen(false);
                    setShowRawViaModal(true);
                  }}
                  className="w-full rounded-lg px-3 py-2 text-left text-xs font-semibold text-white hover:bg-[#282828]"
                >
                  Nạp Nguyên Liệu &amp; Quét Sâu
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setMoreMenuOpen(false);
                    setShowCustomerSpendModal(true);
                  }}
                  className="w-full rounded-lg px-3 py-2 text-left text-xs font-semibold text-sky-300 hover:bg-[#282828]"
                >
                  Báo cáo 4% Phí
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setMoreMenuOpen(false);
                    setShowLegacyTools((v) => !v);
                  }}
                  className="w-full rounded-lg px-3 py-2 text-left text-xs font-semibold text-slate-300 hover:bg-[#282828]"
                >
                  {showLegacyTools ? "Thu gọn thêm thủ công" : "Thêm TK / Khách thủ công"}
                </button>
              </div>,
              document.body,
            )}
          </div>
        </div>
      </div>

      {/* COLLAPSIBLE LEGACY TOOLS */}
      {showLegacyTools && (
        <div className="bg-[#181818] border border-[#282828] rounded-[8px] shadow-[0_8px_8px_rgba(0,0,0,0.3)] p-5 shadow-2xl backdrop-blur-md grid grid-cols-1 md:grid-cols-2 gap-6 animate-fade-in">
          {/* Thêm Khách Hàng */}
          <div className="bg-slate-900/90 border border-slate-800 rounded-xl p-4 space-y-3">
            <h3 className="text-sm font-semibold text-slate-200 flex items-center gap-2">
              <span></span> Tạo Khách Hàng Mới
            </h3>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <input
                value={newCustomerName}
                onChange={(e) => setNewCustomerName(e.target.value)}
                placeholder="Tên khách hàng (VD: KH Alpha)"
                className="bg-[#1E293B] border border-slate-700 text-slate-100 placeholder-slate-400 rounded-xl px-3.5 py-2 text-xs focus:border-indigo-500 focus:outline-none"
              />
              <input
                value={newCustomerChatId}
                onChange={(e) => setNewCustomerChatId(e.target.value)}
                placeholder="Telegram Chat ID (tùy chọn)"
                className="bg-[#1E293B] border border-slate-700 text-slate-100 placeholder-slate-400 rounded-xl px-3.5 py-2 text-xs focus:border-indigo-500 focus:outline-none"
              />
            </div>
            <button
              disabled={busy || !newCustomerName.trim()}
              onClick={async () => {
                try {
                  setBusy(true);
                  const res = await apiFetch(`${API_BASE}/api/v1/customers`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                      name: newCustomerName.trim(),
                      telegram_chat_id: newCustomerChatId.trim() || null,
                    }),
                  });
                  if (!res.ok) throw new Error(await res.text());
                  showToast(`Đã tạo khách hàng [${newCustomerName.trim()}]`, "success");
                  setNewCustomerName("");
                  setNewCustomerChatId("");
                  await loadData();
                } catch (e) {
                  showToast(`Lỗi: ${e instanceof Error ? e.message : String(e)}`, "error");
                } finally {
                  setBusy(false);
                }
              }}
              className="bg-emerald-600 hover:bg-emerald-500 text-white px-4 py-1.5 rounded-xl text-xs font-semibold disabled:opacity-50 transition"
            >
              + Tạo khách hàng
            </button>
          </div>

          {/* Thêm Account Thủ Công */}
          <div className="bg-slate-900/90 border border-slate-800 rounded-xl p-4 space-y-3">
            <h3 className="text-sm font-semibold text-slate-200 flex items-center gap-2">
              <span></span> Thêm Ad Account Thủ Công
            </h3>
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <input
                value={createActId}
                onChange={(e) => setCreateActId(e.target.value)}
                placeholder="ID TKQC (VD: 12345)"
                className="bg-[#1E293B] border border-slate-700 text-slate-100 placeholder-slate-400 rounded-xl px-3.5 py-2 text-xs focus:border-indigo-500 focus:outline-none"
              />
              <input
                value={createName}
                onChange={(e) => setCreateName(e.target.value)}
                placeholder="Tên account"
                className="bg-[#1E293B] border border-slate-700 text-slate-100 placeholder-slate-400 rounded-xl px-3.5 py-2 text-xs focus:border-indigo-500 focus:outline-none"
              />
              <input
                value={createBm}
                onChange={(e) => setCreateBm(e.target.value)}
                placeholder="BM ID (tùy chọn)"
                className="bg-[#1E293B] border border-slate-700 text-slate-100 placeholder-slate-400 rounded-xl px-3.5 py-2 text-xs focus:border-indigo-500 focus:outline-none"
              />
            </div>
            <button
              disabled={busy || !createActId.trim()}
              onClick={async () => {
                try {
                  setBusy(true);
                  const res = await apiFetch(`${API_BASE}/api/v1/ad-accounts`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                      meta_ad_account_id: createActId.trim(),
                      name: createName.trim() || `Tài khoản ${createActId.trim()}`,
                      timezone_name: newTz,
                      business_manager_id: createBm || null,
                    }),
                  });
                  if (!res.ok) throw new Error(await res.text());
                  showToast(`Đã thêm tài khoản [${createActId.trim()}]`, "success");
                  setCreateActId("");
                  setCreateName("");
                  setCreateBm("");
                  await loadData();
                } catch (e) {
                  showToast(`Lỗi: ${e instanceof Error ? e.message : String(e)}`, "error");
                } finally {
                  setBusy(false);
                }
              }}
              className="bg-indigo-600 hover:bg-indigo-500 text-white px-4 py-1.5 rounded-xl text-xs font-semibold disabled:opacity-50 transition"
            >
              + Thêm tài khoản
            </button>
          </div>
        </div>
      )}

      {/* ZONE 2: 5 KPI SUMMARY CARDS (đồng bộ VND | USD) */}
      <div className="grid grid-cols-2 lg:grid-cols-5 gap-3">
        <div className="bg-[#181818] border border-[#282828] rounded-[8px] p-4 shadow-sm">
          <span className="text-xs font-medium text-slate-400">Tổng TKQC</span>
          <div className="text-2xl font-bold font-mono tabular-nums text-white mt-1">{kpis.total}</div>
        </div>
        <div className="bg-[#181818] border border-[#0070f3]/30 rounded-[8px] p-4 shadow-sm">
          <span className="text-xs font-medium text-emerald-400">Hoạt động (LIVE)</span>
          <div className="text-2xl font-bold font-mono tabular-nums text-emerald-300 mt-1">{kpis.live}</div>
        </div>
        <div className="bg-[#181818] border border-[#f3727f]/30 rounded-[8px] p-4 shadow-sm">
          <span className="text-xs font-medium text-rose-400">Vô hiệu hóa (DIE)</span>
          <div className="text-2xl font-bold font-mono tabular-nums text-rose-300 mt-1">
            {kpis.die} <span className="text-xs font-normal text-amber-300">({kpis.debt} nợ)</span>
          </div>
        </div>
        <div className="bg-[#181818] border border-[#539df5]/30 rounded-[8px] p-4 shadow-sm">
          <span className="text-xs font-medium text-indigo-300">Đã gán / Chưa gán</span>
          <div className="text-2xl font-bold font-mono tabular-nums text-indigo-300 mt-1">
            {kpis.assigned} <span className="text-sm font-normal text-slate-400">/ {kpis.unassigned}</span>
          </div>
        </div>
        <div className="bg-[#181818] border border-[#282828] rounded-[8px] p-4 shadow-sm col-span-2 lg:col-span-1">
          <span className="text-xs font-medium text-slate-400">Tổng Dư nợ (Đã gán · {displayCurrency})</span>
          <div className="text-lg font-bold font-mono tabular-nums text-rose-400 mt-1.5 whitespace-nowrap">
            {formatMoney(
              convertAmount(kpis.totalDebtVND, "VND", displayCurrency, fxRates) +
                convertAmount(kpis.totalDebtUSD, "USD", displayCurrency, fxRates),
              displayCurrency,
            )}
          </div>
        </div>
      </div>

      {/* ZONE 3: STATUS PILLS & FILTERS TOOLBAR */}
      <div className="bg-[#181818] border border-[#282828] rounded-[8px] shadow-[0_8px_8px_rgba(0,0,0,0.3)] p-4 shadow-xl backdrop-blur-md space-y-4">
        {/* Status Pills */}
        <div className="flex items-center gap-2 overflow-x-auto pb-1 scrollbar-thin">
          <button
            onClick={() => setStatusPill("ALL")}
            className={`px-4 py-1.5 rounded-full text-xs font-bold uppercase tracking-[1.4px] transition ${
              statusPill === "ALL"
                ? "bg-[#0070f3] text-black shadow-md"
                : "bg-[#1f1f1f] text-[#b3b3b3] hover:text-white hover:bg-[#282828] border border-[#333333]"
            }`}
          >
            Tất cả ({kpis.total})
          </button>
          <button
            onClick={() => setStatusPill("LIVE")}
            className={`px-4 py-1.5 rounded-full text-xs font-bold uppercase tracking-[1.4px] transition flex items-center gap-1.5 ${
              statusPill === "LIVE"
                ? "bg-[#0070f3] text-black shadow-md"
                : "bg-[#1f1f1f] text-[#0070f3] hover:text-white hover:bg-[#282828] border border-[#333333]"
            }`}
          >
            <span></span> Live ({kpis.live})
          </button>
          <button
            onClick={() => setStatusPill("DIE")}
            className={`px-4 py-1.5 rounded-full text-xs font-bold uppercase tracking-[1.4px] transition flex items-center gap-1.5 ${
              statusPill === "DIE"
                ? "bg-[#f3727f] text-black shadow-md"
                : "bg-[#1f1f1f] text-[#f3727f] hover:text-white hover:bg-[#282828] border border-[#333333]"
            }`}
          >
            <span></span> Die ({kpis.die})
          </button>
          <button
            onClick={() => setStatusPill("UNSETTLED")}
            className={`px-4 py-1.5 rounded-full text-xs font-bold uppercase tracking-[1.4px] transition flex items-center gap-1.5 ${
              statusPill === "UNSETTLED"
                ? "bg-[#ffa42b] text-black shadow-md"
                : "bg-[#1f1f1f] text-[#ffa42b] hover:text-white hover:bg-[#282828] border border-[#333333]"
            }`}
          >
            <span></span> Nợ ({kpis.debt})
          </button>
          <button
            onClick={() => setStatusPill("UNASSIGNED")}
            className={`px-4 py-1.5 rounded-full text-xs font-bold uppercase tracking-[1.4px] transition flex items-center gap-1.5 ${
              statusPill === "UNASSIGNED"
                ? "bg-white text-black shadow-md"
                : "bg-[#1f1f1f] text-[#b3b3b3] hover:text-white hover:bg-[#282828] border border-[#333333]"
            }`}
          >
            <span></span> Chưa Gắn ({kpis.unassigned})
          </button>
          <button
            onClick={() => setStatusPill("ASSIGNED")}
            className={`px-4 py-1.5 rounded-full text-xs font-bold uppercase tracking-[1.4px] transition flex items-center gap-1.5 ${
              statusPill === "ASSIGNED"
                ? "bg-[#539df5] text-black shadow-md"
                : "bg-[#1f1f1f] text-[#539df5] hover:text-white hover:bg-[#282828] border border-[#333333]"
            }`}
          >
            <span></span> Đã Gắn ({kpis.assigned})
          </button>
        </div>

        {/* Dropdowns & Search Input */}
        <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-3 pt-2 border-t border-slate-800/60">
          <div>
            <label className="block text-[11px] font-medium text-slate-400 mb-1"> Loại Tài Khoản</label>
            <select
              value={accountTypeFilter}
              onChange={(e) => setAccountTypeFilter(e.target.value)}
              className="w-full bg-[#1f1f1f] border border-[#333333] text-white rounded-full px-3.5 py-2 text-xs focus:border-[#0070f3] focus:outline-none"
            >
              <option value="ALL">Tất cả loại TK</option>
              <option value="PERSONAL">TK Cá nhân (Personal)</option>
              <option value="BM">TK Doanh nghiệp (BM)</option>
            </select>
          </div>

          <div>
            <label className="block text-[11px] font-medium text-slate-400 mb-1"> Chọn Khách Hàng</label>
            <select
              value={customerFilter}
              onChange={(e) => setCustomerFilter(e.target.value)}
              className="w-full bg-[#1f1f1f] border border-[#333333] text-white rounded-full px-3.5 py-2 text-xs focus:border-[#0070f3] focus:outline-none"
            >
              <option value="">Tất cả khách hàng ({(customers || []).length})</option>
              {(customers || []).map((c) => (
                <option key={c.id} value={String(c.id)}>
                  {c.name}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-[11px] font-medium text-slate-400 mb-1"> Chọn VIA Nguồn</label>
            <select
              value={viaFilter}
              onChange={(e) => setViaFilter(e.target.value)}
              className="w-full bg-[#1f1f1f] border border-[#333333] text-white rounded-full px-3.5 py-2 text-xs focus:border-[#0070f3] focus:outline-none"
            >
              <option value="">Tất cả VIA ({(vias || []).length})</option>
              {(vias || []).map((v) => (
                <option key={v.id} value={String(v.id)}>
                  {v.profile_name} (UID: {v.uid})
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-[11px] font-medium text-slate-400 mb-1"> Chọn Business Manager (BM)</label>
            <select
              value={bmFilter}
              onChange={(e) => setBmFilter(e.target.value)}
              className="w-full bg-[#1f1f1f] border border-[#333333] text-white rounded-full px-3.5 py-2 text-xs focus:border-[#0070f3] focus:outline-none"
            >
              <option value="">Tất cả BM ({(bms || []).length})</option>
              {(bms || []).map((b) => (
                <option key={b.id} value={b.bm_id}>
                  {b.name} ({b.bm_id})
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-[11px] font-medium text-slate-400 mb-1"> Tiền tệ</label>
            <select
              value={currencyFilter}
              onChange={(e) => setCurrencyFilter(e.target.value)}
              className="w-full bg-[#1f1f1f] border border-[#333333] text-white rounded-full px-3.5 py-2 text-xs focus:border-[#0070f3] focus:outline-none"
            >
              <option value="">Tất cả tiền tệ</option>
              <option value="USD">USD ($)</option>
              <option value="VND">VND (₫)</option>
              <option value="EUR">EUR (€)</option>
              <option value="PHP">PHP (₱)</option>
            </select>
          </div>

          <div>
            <label className="block text-[11px] font-medium text-slate-400 mb-1"> Ô tìm kiếm nhanh</label>
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="ID, Tên TK, 4 số cuối thẻ..."
              className="w-full bg-[#1f1f1f] border border-[#333333] text-white placeholder-[#727272] rounded-full px-3.5 py-2 text-xs focus:border-[#0070f3] focus:outline-none"
            />
          </div>
        </div>
      </div>

      {/* FLOATING BULK ACTION TOOLBAR */}
      {selectedIds.length > 0 && (
        <div className="sticky top-4 z-40 bg-[#181818]/95 border border-[#0070f3]/40 rounded-[8px] p-4 shadow-[0_8px_24px_rgba(0,0,0,0.5)] backdrop-blur-xl flex flex-wrap items-center justify-between gap-4 animate-slide-down">
          <div className="flex items-center gap-3">
            <span className="w-2.5 h-2.5 rounded-full bg-indigo-400 animate-pulse" />
            <span className="text-sm font-semibold text-white">
              Đã chọn <span className="font-bold font-mono text-indigo-400">{selectedIds.length}</span> tài khoản
            </span>
          </div>

          <div className="flex items-center gap-3 flex-wrap">
            <div className="flex items-center gap-2">
              <span className="text-xs text-slate-300 font-medium"> Gắn cho khách:</span>
              <select
                value={bulkCustomerId}
                onChange={(e) => setBulkCustomerId(e.target.value)}
                className="bg-[#1E293B] border border-slate-700 text-slate-100 rounded-xl px-3 py-1.5 text-xs focus:border-indigo-500 focus:outline-none"
              >
                <option value="">— Chọn khách hàng —</option>
                {(customers || []).map((c) => (
                  <option key={c.id} value={String(c.id)}>
                    {c.name}
                  </option>
                ))}
              </select>
              <button
                disabled={busy}
                onClick={handleBulkAssign}
                className="bg-[#0070f3] hover:bg-[#1fdf64] text-black px-4 py-1.5 rounded-full text-xs font-bold uppercase tracking-[1.4px] shadow transition disabled:opacity-50"
              >
                Lưu Gắn Kết
              </button>
              <button
                type="button"
                onClick={() => setShowShareBmModal(true)}
                className="bg-indigo-600 hover:bg-indigo-500 text-white px-4 py-1.5 rounded-full text-xs font-bold uppercase tracking-[1.4px] shadow transition flex items-center gap-1.5"
              >
                <svg className="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" />
                  <circle cx="9" cy="7" r="4" />
                  <path d="M22 21v-2a4 4 0 0 0-3-3.87" />
                  <path d="M16 3.13a4 4 0 0 1 0 7.75" />
                </svg>
                Share BM / Gán TK
              </button>
            </div>

            <button
              onClick={handleExportSMITCsv}
              className="bg-[#1f1f1f] hover:bg-[#282828] text-white px-4 py-1.5 rounded-full text-xs font-bold uppercase tracking-[1.4px] border border-[#333333] transition"
            >
               Xuất {selectedIds.length} TK (CSV)
            </button>
            <button className="btn" disabled={busy} title="Đồng bộ số dư và trạng thái từ các VIA của tài khoản đã chọn; không thay đổi thẻ hoặc tài sản Meta." onClick={() => void checkSelectedSources()}>↻ Kiểm tra nguồn & số dư</button>

            <button
              onClick={() => setSelectedIds([])}
              className="text-slate-400 hover:text-white text-xs px-2 py-1"
            >
              Bỏ chọn
            </button>
          </div>
        </div>
      )}

      {/* FULL 15-COLUMN SMIT PRO DATA TABLE */}
      <div className="bg-[#181818] border border-[#282828] rounded-[8px] shadow-[0_8px_8px_rgba(0,0,0,0.3)] shadow-2xl overflow-hidden backdrop-blur-md">
        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-xs">
            <thead>
              <tr className="bg-[#1f1f1f] border-b border-[#282828] text-[#b3b3b3] font-bold uppercase tracking-[1.4px] text-[11px]">
                <th className="py-3 px-3 w-10 text-center">
                  <input
                    type="checkbox"
                    checked={pageRows.length > 0 && pageRows.every(a => selectedIds.includes(a.act_id))}
                    onChange={handleToggleSelectAll}
                    className="w-4 h-4 rounded bg-slate-800 border-slate-700 text-indigo-500 focus:ring-0 cursor-pointer accent-[#0070f3]"
                  />
                </th>
                <th className="py-3 px-2 w-10 text-center">STT</th>
                <th className="py-3 px-3">Trạng Thái</th>
                <th className="py-3 px-3">ID Tài Khoản</th>
                <th className="py-3 px-3">Tên TKQC</th>
                <th className="py-3 px-3 min-w-[180px]"> Khách Hàng Gắn Kết</th>
                <th className="py-3 px-3 min-w-[120px]">Phí dịch vụ %</th>
                <th className="py-3 px-3"> VIA Nguồn</th>
                <th className="py-3 px-3">Loại TK</th>
                <th className="py-3 px-3 text-right">Dư Nợ (Balance)</th>
                <th className="py-3 px-3 text-right">Ngưỡng</th>
                <th className="py-3 px-3 text-right">Limit Ngày</th>
                <th className="py-3 px-3 text-right">Tổng Tiêu</th>
                <th className="py-3 px-2 text-center">Tiền Tệ</th>
                <th className="py-3 px-3"> Thẻ TT</th>
                <th className="py-3 px-3">Múi Giờ</th>
                <th className="py-3 px-3">Cập Nhật</th>
                <th className="py-3 px-3 text-center">Thao tác</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#282828]">
              {loading ? (
                <tr>
                  <td colSpan={18} className="py-12 text-center text-slate-400">
                    <div className="flex flex-col items-center gap-2">
                      <span className="text-2xl animate-spin"></span>
                      <span>Đang đọc tài khoản quảng cáo đã đồng bộ…</span>
                    </div>
                  </td>
                </tr>
              ) : filteredRows.length === 0 ? (
                <tr>
                  <td colSpan={18} className="py-12 text-center text-slate-400">
                    Không tìm thấy tài khoản quảng cáo nào phù hợp với bộ lọc.
                  </td>
                </tr>
              ) : (
                pageRows.map((acc, index) => {
                  const isChecked = selectedIds.includes(acc.act_id);
                  const statusKind = getAccountStatusKind(acc);
                  const hasDebt = statusKind === "DEBT";

                  return (
                    <tr
                      key={acc.id || acc.act_id}
                      className={`hover:bg-slate-800/40 transition-colors ${
                        isChecked ? "bg-[#eef4ff]" : ""
                      }`}
                    >
                      {/* 1. Checkbox */}
                      <td className="py-3 px-3 text-center">
                        <input
                          type="checkbox"
                          checked={isChecked}
                          onChange={() => handleToggleRow(acc.act_id)}
                          className="w-4 h-4 rounded bg-slate-800 border-slate-700 text-indigo-500 focus:ring-0 cursor-pointer accent-[#0070f3]"
                        />
                      </td>

                      {/* 2. STT */}
                      <td className="py-3 px-2 text-center font-mono text-slate-400 text-[11px]">
                        {(page - 1) * pageSize + index + 1}
                      </td>

                      {/* 3. Trạng Thái Badge */}
                      <td className="py-3 px-3 whitespace-nowrap">
                        {statusKind === "DEBT" ? (
                          <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-amber-50 border border-amber-200 text-amber-700">
                            <span className="w-1.5 h-1.5 rounded-full bg-amber-500" />
                            Cần thanh toán
                          </span>
                        ) : statusKind === "LIVE" ? (
                          <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-emerald-50 border border-emerald-200 text-emerald-700">
                            <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 animate-pulse" />
                            Hoạt động
                          </span>
                        ) : statusKind === "DIE" ? (
                          <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-rose-50 border border-rose-200 text-rose-700">
                            <span className="w-1.5 h-1.5 rounded-full bg-rose-500" />
                            Die
                          </span>
                        ) : (
                          <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-semibold bg-amber-50 border border-amber-200 text-amber-700">
                            <span className="w-1.5 h-1.5 rounded-full bg-amber-500" />
                            Tạm dừng
                          </span>
                        )}
                      </td>

                      {/* 4. ID Tài Khoản + Copy */}
                      <td className="py-3 px-3 whitespace-nowrap">
                        <div className="flex items-center gap-1.5">
                          <span className="font-mono font-bold text-indigo-300">
                            {String(acc.act_id).replace(/^act_/, "")}
                          </span>
                          <button
                            onClick={() => copyToClipboard(String(acc.act_id).replace(/^act_/, ""), "Mã ID TKQC")}
                            title="Sao chép ID"
                            className="text-slate-400 hover:text-white p-0.5 rounded transition"
                          >
                            <MonoIcon name="copy" className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      </td>

                      {/* 5. Tên TKQC */}
                      <td className="py-3 px-3 font-medium text-slate-100 max-w-[200px] truncate" title={acc.name}>
                        {acc.name}
                      </td>

                      {/* 6.  Khách Hàng Gắn Kết (Inline Selector) */}
                      <td className="py-3 px-3">
                        <select
                          value={acc.customer_id ? String(acc.customer_id) : ""}
                          disabled={busy}
                          onChange={(e) => void handleInlineAssign(acc.act_id, e.target.value)}
                          className={`w-full text-xs font-semibold rounded-xl px-2.5 py-1.5 border transition focus:outline-none focus:ring-1 focus:ring-indigo-500 ${
                            acc.customer_id
                              ? "bg-[#eef4ff] border-indigo-500/50 text-indigo-200"
                              : "bg-[#1E293B] border-slate-700 text-slate-400 italic"
                          }`}
                        >
                          <option value=""> Chưa gán khách (Unassigned)</option>
                          {(customers || []).map((c) => (
                            <option key={c.id} value={String(c.id)} className="bg-slate-900 text-white not-italic">
                               {c.name}
                            </option>
                          ))}
                        </select>
                      </td>

                      <td className="py-3 px-3">
                        <input
                          type="number"
                          min="0"
                          max="100"
                          step="0.01"
                          disabled={busy}
                          key={`${acc.act_id}:${acc.customer_id ?? "unassigned"}:${acc.service_fee_percent ?? ""}`}
                          defaultValue={acc.service_fee_percent ?? (acc.customer_id ? Number(customers.find((customer) => customer.id === acc.customer_id)?.monthly_fee_rate ?? customers.find((customer) => customer.id === acc.customer_id)?.effective_fee_rate ?? customers.find((customer) => customer.id === acc.customer_id)?.fee_rate ?? 0) * 100 : "")}
                          onBlur={(event) => void handleInlineFee(acc, event.target.value)}
                          className="w-24 rounded-lg border border-[#333333] bg-[#1f1f1f] px-2 py-1 text-right font-mono text-xs text-white"
                          aria-label={`Phí dịch vụ ${String(acc.act_id).replace(/^act_/, "")}`}
                        />
                      </td>

                      {/* 7.  VIA Nguồn */}
                      <td className="py-3 px-3 whitespace-nowrap">
                        {acc.via_profile_name || acc.via_uid ? (
                          <div className="space-y-1">
                            <div className="font-semibold text-slate-200">{acc.via_profile_name || "VIA"}</div>
                            <div className="text-[11px] font-mono text-slate-400">{acc.via_uid}</div>
                            {(() => {
                              const linkedVia = acc.via_profile_id
                                ? viaLookup.byId.get(acc.via_profile_id)
                                : (acc.via_uid ? viaLookup.byUid.get(acc.via_uid) : undefined);
                              if (!linkedVia?.has_2fa) return null;
                              const otp = otpCountdowns[linkedVia.id];
                              const code = otp?.code || linkedVia.live_2fa?.code;
                              return (
                                <div className="flex items-center gap-1.5 pt-0.5">
                                  <div className="bg-[#0B0F19] px-2 py-0.5 rounded border border-[#374151] flex items-center gap-1.5 shadow-inner">
                                    <span className="font-mono text-xs font-bold text-emerald-400 tabular-nums">
                                      {code || "------"}
                                    </span>
                                    <span className="text-[10px] text-amber-400 font-mono font-bold tabular-nums">
                                      ({otp ? `${otp.rem}s` : "30s"})
                                    </span>
                                  </div>
                                  {code && (
                                    <button
                                      type="button"
                                      onClick={() => {
                                        navigator.clipboard.writeText(code);
                                        showToast(`Đã sao chép mã 2FA: ${code}`, "success");
                                      }}
                                      className="p-1 rounded bg-[#1F2937] hover:bg-gray-700 text-gray-300 text-xs transition"
                                      title="Sao chép 2FA"
                                    >
                                      <MonoIcon name="copy" className="h-3 w-3" />
                                    </button>
                                  )}
                                </div>
                              );
                            })()}
                          </div>
                        ) : (
                          <span className="text-slate-400 italic">—</span>
                        )}
                      </td>

                      {/* 8. Loại TK */}
                      <td className="py-3 px-3 whitespace-nowrap">
                        <span
                          className={`px-2 py-0.5 rounded text-[10px] font-bold ${
                            acc.account_type === "BM"
                              ? "bg-[#eef4ff] text-purple-300 border border-purple-500/30"
                              : "bg-blue-950/80 text-blue-300 border border-blue-500/30"
                          }`}
                        >
                          {acc.account_type || "PERSONAL"}
                        </span>
                        {acc.bm_id && (
                          <div className="text-[10px] font-mono text-slate-400 mt-0.5">{acc.bm_id}</div>
                        )}
                      </td>

                      {/* 9. Dư Nợ (Balance) */}
                      <td className="py-3 px-3 text-right font-mono font-bold whitespace-nowrap">
                        <span className={hasDebt ? "text-rose-400" : "text-slate-400"}>
                          {(acc.balance || 0).toLocaleString("en-US", { minimumFractionDigits: 1, maximumFractionDigits: 2 })}
                        </span>
                      </td>

                      {/* 10. Ngưỡng (Threshold) */}
                      <td className="py-3 px-3 text-right font-mono font-medium text-slate-300 whitespace-nowrap">
                        {(acc.threshold || 0).toLocaleString("en-US", { minimumFractionDigits: 1, maximumFractionDigits: 2 })}
                      </td>

                      {/* 11. Limit Ngày / Spend Cap */}
                      <td className="py-3 px-3 text-right font-mono font-medium text-slate-300 whitespace-nowrap">
                        {(acc.ad_trust_dsl || 0) > 0
                          ? (acc.ad_trust_dsl || 0).toLocaleString("en-US", { minimumFractionDigits: 0 })
                          : "No Limit"}
                      </td>

                      {/* 12. Tổng Chi Tiêu */}
                      <td className="py-3 px-3 text-right font-mono font-bold text-indigo-300 whitespace-nowrap">
                        {(acc.total_spend || 0).toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: 2 })}
                      </td>

                      {/* 13. Tiền Tệ */}
                      <td className="py-3 px-2 text-center font-mono font-bold text-slate-300 whitespace-nowrap">
                        {acc.currency || "VND"}
                      </td>

                      {/* 14.  Thẻ TT */}
                      <td className="py-3 px-3 whitespace-nowrap">
                        {acc.payment_card_last4 ? (
                          <span className="inline-flex items-center gap-1 font-mono text-slate-200 bg-slate-800/80 px-2 py-0.5 rounded border border-slate-700">
                            <span></span>
                            <span>{acc.payment_card_brand || "CARD"} - {acc.payment_card_last4}</span>
                          </span>
                        ) : (
                          <span className="text-slate-400 italic">Chưa gắn thẻ</span>
                        )}
                      </td>

                      {/* 15. Múi Giờ */}
                      <td className="py-3 px-3 text-slate-400 text-[11px] whitespace-nowrap">
                        {acc.timezone_name || "GMT+7"}
                      </td>

                      {/* 16. Cập Nhật Cuối */}
                      <td className="py-3 px-3 text-slate-400 text-[11px] whitespace-nowrap">
                        {acc.updated_at ? fmtTime(acc.updated_at) : "—"}
                      </td>

                      {/* 17. Thao tác */}
                      <td className="py-3 px-3 text-center whitespace-nowrap">
                        <button
                          type="button"
                          onClick={() => {
                            setSelectedIds([acc.act_id]);
                            setShowShareBmModal(true);
                          }}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-[#1f1f1f] hover:bg-[#282828] text-indigo-400 hover:text-indigo-300 border border-[#333333] hover:border-indigo-500/50 text-[11px] font-medium transition"
                          title="Chia sẻ quyền BM & gán TKQC này"
                        >
                          <svg className="w-3 h-3" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
                            <path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" />
                            <circle cx="9" cy="7" r="4" />
                            <path d="M22 21v-2a4 4 0 0 0-3-3.87" />
                            <path d="M16 3.13a4 4 0 0 1 0 7.75" />
                          </svg>
                          Share BM / Gán TK
                        </button>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>

      <Pagination total={filteredRows.length} page={page} size={pageSize} onPage={setPage} onSize={setPageSize} />

      {/* Customer Spend & 4% Rental Fee Modal */}
      <CustomerSpendReportModal
        isOpen={showCustomerSpendModal}
        onClose={() => setShowCustomerSpendModal(false)}
      />
      <ShareBmAccountsModal
        open={showShareBmModal}
        onClose={() => setShowShareBmModal(false)}
        accounts={accounts}
        customers={customers}
        bms={bms}
        initialAccountIds={selectedIds}
      />
      <RawViaImportModal
        open={showRawViaModal}
        onClose={() => setShowRawViaModal(false)}
        onSuccess={() => void loadData()}
      />
    </div>
  );
}
