"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { Button, KpiCard, PageHeader } from "../../components/ui/index";
import { useEffect, useMemo, useState, type FormEvent } from "react";
import { AdminDataProvider, useAdminData } from "../../components/admin-data";
import { Empty, ErrorNotice, Modal, Pagination, ToastProvider, useToast } from "../../components/admin-ui";
import { usePersistentState, useUiPreferences } from "../../components/ui-preferences";
import { ApiError, FieldErrors, deleteJson, fetchJson, patchJson, postJson, putJson } from "../../lib/api";
import { convertAmount, formatMoney, plainAccountId } from "../../lib/currency";
import { isAdminUser, readStoredAuthUser } from "../../lib/rbac";
import type { Customer } from "../../types/admin";

type SavedCustomer = { customer_id: number };

export default function CustomersPage() {
  return <AdminDataProvider><ToastProvider><CustomersContent/></ToastProvider></AdminDataProvider>;
}

function CustomersContent() {
  const { data, customersLoading, errors, reload, reloadCustomers, accountsLoading, accountsError, reloadAccounts } = useAdminData();
  const { prefs, displayCurrency, fxRates, updatePreferences, customersCacheByMonth, setCustomersCacheForMonth, invalidatePageCache } = useUiPreferences();
  const toast = useToast();
  const router = useRouter();
  const [search, setSearch] = usePersistentState("adsos.customers.search", "");
  const [view, setView] = usePersistentState("adsos.customers.view", "table");
  const [page, setPage] = useState(1);
  const [size, setSize] = useState(20);
  const [editing, setEditing] = useState<Customer | "new" | null>(null);
  const [deleting, setDeleting] = useState<Customer | null>(null);
  const [purging, setPurging] = useState<Customer | null>(null);
  const [purgeReason, setPurgeReason] = useState("");
  const [purgeError, setPurgeError] = useState<string | null>(null);
  const [restoring, setRestoring] = useState<Customer | null>(null);
  const [name, setName] = useState("");
  const [telegram, setTelegram] = useState("");
  const [chat, setChat] = useState("");
  const [extraTelegrams, setExtraTelegrams] = useState<Array<{ chat_id: string; username: string }>>([]);
  const [fee, setFee] = useState("4");
  const [monthlyFee, setMonthlyFee] = useState("4");
  const [sheetUrl, setSheetUrl] = useState("");
  const [sheetTab, setSheetTab] = useState("");
  const [syncTime, setSyncTime] = useState("");
  const [dailyPaused, setDailyPaused] = useState(false);
  const [selection, setSelection] = useState<string[] | null>(null);
  const [accountSearch, setAccountSearch] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [syncingInternal, setSyncingInternal] = useState(false);
  const [mismatchOnly, setMismatchOnly] = usePersistentState("adsos.customers.mismatch_only", false);
  const [telegramFilter, setTelegramFilter] = usePersistentState<"all" | "linked" | "unlinked">("adsos.customers.telegram_filter", "all");
  const [statusFilter, setStatusFilter] = usePersistentState<"all" | "active" | "inactive">("adsos.customers.status_filter", "all");
  const [selectedMonth, setSelectedMonth] = useState(() => prefs.customers_month || new Date().toISOString().slice(0, 7));
  const [monthCustomers, setMonthCustomers] = useState<Customer[] | null>(() => customersCacheByMonth[prefs.customers_month || new Date().toISOString().slice(0, 7)] || null);
  const [reconcilingMonth, setReconcilingMonth] = useState(false);
  const [reconcileProblems, setReconcileProblems] = useState<Array<{ customer_id: number; name: string; reason: string }>>([]);
  const [selectedCustomerIds, setSelectedCustomerIds] = useState<number[]>([]);
  const [bulkFeeInput, setBulkFeeInput] = useState("4");
  const [bulkAlsoDefault, setBulkAlsoDefault] = useState(false);
  const [bulkFeeBusy, setBulkFeeBusy] = useState(false);
  // Quyền: Admin thấy đầy đủ thao tác; Staff ở chế độ chỉ xem đúng khách được giao (backend đã lọc scope).
  // null = chưa xác định (tránh nhấp nháy nút admin trước khi đọc được phiên); coi như không-phải-admin cho đến khi rõ.
  const [isAdmin, setIsAdmin] = useState<boolean | null>(null);
  const canManage = isAdmin === true;
  // Số TKQC đang gán theo phạm vi của Staff, lấy từ /dashboard/accounts (đã lọc scope, nằm trong allowlist).
  const [staffAcctCount, setStaffAcctCount] = useState<Map<number, number> | null>(null);
  const [staffAccountTotal, setStaffAccountTotal] = useState(0);

  useEffect(() => {
    const admin = isAdminUser(readStoredAuthUser());
    setIsAdmin(admin);
    if (admin) return;
    let active = true;
    fetchJson<Array<{ customer_id: number | null; meta_ad_account_id: string }>>("/dashboard/accounts")
      .then((accounts) => {
        if (!active) return;
        const counts = new Map<number, number>();
        for (const row of accounts) {
          if (row.customer_id != null) counts.set(row.customer_id, (counts.get(row.customer_id) ?? 0) + 1);
        }
        setStaffAcctCount(counts);
        setStaffAccountTotal(new Set(accounts.map(row => plainAccountId(row.meta_ad_account_id))).size);
      })
      .catch(() => { if (active) setStaffAcctCount(new Map()); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    const qParam = new URLSearchParams(window.location.search).get("q");
    if (qParam) setSearch(qParam);
  }, []);
  useEffect(() => {
    if (prefs.customers_month && prefs.customers_month !== selectedMonth) {
      setSelectedMonth(prefs.customers_month);
    }
  }, [prefs.customers_month]);
  useEffect(() => setPage(1), [search, size, mismatchOnly, telegramFilter, statusFilter, selectedMonth]);
  useEffect(() => {
    const cached = customersCacheByMonth[selectedMonth];
    if (cached) setMonthCustomers(cached);
    let active = true;
    fetchJson<Customer[]>(`/customers?month=${encodeURIComponent(selectedMonth)}`)
      .then((list) => {
        if (!active) return;
        setMonthCustomers(list);
        setCustomersCacheForMonth(selectedMonth, list);
      })
      .catch(() => { /* keep fallback data.customers */ });
    return () => { active = false; };
  }, [selectedMonth, data.customers, setCustomersCacheForMonth]);

  const effectiveCustomers = monthCustomers ?? data.customers;
  const isTelegramLinked = (customer: Customer) =>
    customer.telegram_linked ?? (
      !!(customer.telegram_chat_id || "").trim() ||
      (customer.extra_telegram_contacts || []).some(x => (x.chat_id || "").trim())
    );
  const baseMatched = effectiveCustomers.filter(customer =>
    `${customer.name} ${customer.telegram_username || ""} ${customer.telegram_chat_id || ""}`
      .toLowerCase().includes(search.toLowerCase()) &&
    (!mismatchOnly || customer.discrepancy_status === "MISMATCH"),
  );
  const statusCounts = {
    all: baseMatched.length,
    active: baseMatched.filter(customer => customer.is_active).length,
    inactive: baseMatched.filter(customer => !customer.is_active).length,
  };
  const searchMatched = baseMatched.filter(customer =>
    statusFilter === "all" ? true : statusFilter === "active" ? customer.is_active : !customer.is_active,
  );
  const telegramCounts = {
    all: searchMatched.length,
    linked: searchMatched.filter(isTelegramLinked).length,
    unlinked: searchMatched.filter(customer => !isTelegramLinked(customer)).length,
  };
  const rows = searchMatched.filter(customer =>
    telegramFilter === "all" ? true : telegramFilter === "linked" ? isTelegramLinked(customer) : !isTelegramLinked(customer),
  );
  const accountsFor = (id: number) => data.accounts.filter(account => account.customer_id === id || account.additional_customer_ids?.includes(id));
  // Số TKQC đang gán: Admin lấy từ adscheck (data.accounts), Staff lấy từ map scope /dashboard/accounts.
  const accountCountFor = (id: number) => canManage ? accountsFor(id).length : (staffAcctCount?.get(id) ?? 0);
  const totalAssignedAccounts = canManage
    ? data.accounts.filter(account => account.customer_id != null).length
    : staffAccountTotal;
  // Staff: /dashboard/accounts, /vias, /bms (adscheck) là admin-only nên provider sẽ 403 — ẩn các lỗi đó,
  // chỉ giữ lỗi liên quan tới danh sách khách.
  const visibleErrors = canManage ? errors : errors.filter(e => !/^(TKQC|BM|VIA):/.test(e));
  const selected = selection ?? (editing && editing !== "new" ? accountsFor(editing.id).map(account => account.act_id) : []);
  const visibleAccounts = useMemo(() => {
    const query = accountSearch.trim().toLocaleLowerCase("vi");
    if (!query) return data.accounts;
    const plainQuery = plainAccountId(query);
    return data.accounts.filter(account =>
      (account.name || "").toLocaleLowerCase("vi").includes(query) ||
      plainAccountId(account.act_id).toLowerCase().includes(plainQuery),
    );
  }, [accountSearch, data.accounts]);
  const formatVndInDisplay = (vndVal: string | number | null | undefined) => {
    if (vndVal === null || vndVal === undefined || vndVal === "") return "—";
    const num = Number(vndVal);
    if (!Number.isFinite(num)) return "—";
    return formatMoney(convertAmount(num, "VND", displayCurrency, fxRates), displayCurrency);
  };
  const open = (customer: Customer | "new") => {
    setEditing(customer);
    setName(customer === "new" ? "" : customer.name);
    setTelegram(customer === "new" ? "" : customer.telegram_username || "");
    setChat(customer === "new" ? "" : customer.telegram_chat_id || "");
    setExtraTelegrams(customer === "new" ? [] : (customer.extra_telegram_contacts || []).map(x => ({ ...x })));
    let defaultFee = "4";
    try { defaultFee = localStorage.getItem("adsos.new-customer-fee") || "4"; } catch { /* trình duyệt chặn lưu cục bộ */ }
    setFee(customer === "new" ? defaultFee : String(Number(customer.fee_rate) * 100));
    setMonthlyFee(customer === "new" ? defaultFee : String(Number(customer.monthly_fee_rate ?? customer.fee_rate) * 100));
    setSheetUrl(customer === "new" ? "" : customer.sheet_url || "");
    setSheetTab(customer === "new" ? "" : customer.sheet_tab_name || "");
    setSyncTime(customer === "new" ? "" : customer.sync_time || "");
    setDailyPaused(customer !== "new" && Boolean(customer.daily_report_paused));
    setSelection(null);
    setAccountSearch("");
    setFormError(null);
  };
  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (!editing || saving) return;
    setFormError(null);
    setSaving(true);
    let profileSaved = false;
    try {
      const normalizedFee = fee.trim();
      if (!/^\d{1,3}(\.\d{1,2})?$/.test(normalizedFee) || Number(normalizedFee) > 100) {
        throw new Error("Phí phải từ 0 đến 100%, tối đa hai chữ số thập phân.");
      }
      const [whole, fraction = ""] = normalizedFee.split(".");
      const units = BigInt(whole) * 100n + BigInt(fraction.padEnd(2, "0"));
      const rate = `${units / 10000n}.${String(units % 10000n).padStart(4, "0")}`;
      const body = {
        name: name.trim(),
        telegram_username: telegram.trim().replace(/^@/, "") || null,
        telegram_chat_id: chat.trim() || null,
        extra_telegram_contacts: extraTelegrams
          .map(x => ({ chat_id: x.chat_id.trim(), username: x.username.trim().replace(/^@/, "") }))
          .filter(x => x.chat_id || x.username),
        fee_rate: rate,
        sheet_url: sheetUrl.trim() || null,
        sheet_tab_name: sheetTab.trim() || null,
        sync_time: syncTime || null,
      };
      const result = editing === "new"
        ? await postJson<SavedCustomer>("/customers", body, { detailedErrors: true })
        : await patchJson<SavedCustomer>(`/customers/${editing.id}`, body, { detailedErrors: true });
      const normMonthly = monthlyFee.trim();
      if (/^\d{1,3}(\.\d{1,2})?$/.test(normMonthly) && Number(normMonthly) <= 100) {
        const [mw, mf = ""] = normMonthly.split(".");
        const mUnits = BigInt(mw) * 100n + BigInt(mf.padEnd(2, "0"));
        const mRateNum = Number(mUnits) / 10000;
        await putJson(`/customers/${result.customer_id}/monthly-fee`, {
          month: selectedMonth,
          fee_rate: mRateNum,
        });
      }
      if (editing !== "new" && dailyPaused !== Boolean(editing.daily_report_paused)) {
        await patchJson(`/customers/${editing.id}/daily-report-paused`, { paused: dailyPaused });
        invalidatePageCache("telegram:main");
      }
      profileSaved = true;
      const retained: Customer = {
        ...body,
        id: result.customer_id,
        recon_mode: "SIMPLE_FEE",
        is_active: true,
        daily_report_paused: dailyPaused,
        sheet_sync_approval_status: body.sheet_url && body.sheet_tab_name && body.sync_time ? "PENDING" : null,
      };
      setSelection(selected);
      setEditing(retained);
      if (!accountsLoading && !accountsError) {
        await putJson(`/customers/${result.customer_id}/ad-accounts`, { act_ids: selected }, { detailedErrors: true });
        toast("Đã lưu khách hàng, lịch đồng bộ và danh sách TKQC.");
        void reload();
      } else {
        toast("Đã lưu hồ sơ khách hàng.");
        void reloadCustomers();
      }
      setEditing(null);
      await reloadCustomers();
    } catch (error) {
      const message = error instanceof FieldErrors ? Object.entries(error.errors).map(([field, detail]) => `${field}: ${detail}`).join(" · ")
        : error instanceof Error ? error.message : "Không thể lưu khách hàng.";
      const status = error instanceof ApiError && !message.includes(`HTTP ${error.status}`) ? `HTTP ${error.status} · ` : "";
      setFormError(`${profileSaved ? "Đã lưu hồ sơ khách hàng. Chưa cập nhật TKQC. " : ""}${status}${message}`);
      if (profileSaved) void reloadCustomers();
    } finally {
      setSaving(false);
    }
  };
  const remove = async () => {
    if (!deleting) return;
    setSaving(true);
    try {
      await deleteJson(`/customers/${deleting.id}`);
      toast("Đã vô hiệu hóa khách hàng và đóng các phân công đang mở.");
      setDeleting(null);
      await reloadCustomers();
      void reloadAccounts();
    } catch (error) {
      toast(error instanceof Error ? error.message : "Không thể vô hiệu hóa khách hàng.", "error");
    } finally { setSaving(false); }
  };
  const openPurge = (customer: Customer) => { setPurgeReason(""); setPurgeError(null); setPurging(customer); };
  const purge = async () => {
    if (!purging || saving || !purgeReason.trim()) return;
    setSaving(true);
    setPurgeError(null);
    try {
      await deleteJson(`/customers/${purging.id}?permanent=true&reason=${encodeURIComponent(purgeReason.trim())}`);
      toast(`Đã xóa vĩnh viễn khách ${purging.name}.`);
      setSelectedCustomerIds(prev => prev.filter(id => id !== purging.id));
      setPurging(null);
      await reloadCustomers();
    } catch (error) {
      setPurgeError(error instanceof Error ? error.message : "Không thể xóa vĩnh viễn khách hàng.");
    } finally { setSaving(false); }
  };
  const restore = async () => {
    if (!restoring || saving) return;
    setSaving(true);
    try {
      await postJson(`/customers/${restoring.id}/restore`, {});
      toast(`Đã khôi phục khách ${restoring.name}.`);
      setRestoring(null);
      await reloadCustomers();
    } catch (error) {
      toast(error instanceof Error ? error.message : "Không thể khôi phục khách hàng.", "error");
    } finally { setSaving(false); }
  };
  const inactiveActions = (customer: Customer) => <>
    <button type="button" className="btn" onClick={() => setRestoring(customer)}>Khôi phục</button>
    <button type="button" className="btn danger" onClick={() => openPurge(customer)}>Xóa vĩnh viễn</button>
  </>;
  const approve = async (customer: Customer) => {
    try {
      await postJson(`/customers/${customer.id}/sheet-sync/approve`, { actor: "owner" });
      toast("Đã phê duyệt lịch ghi Google Sheets cho khách hàng.");
      await reloadCustomers();
    } catch (error) {
      toast(error instanceof Error ? error.message : "Không thể phê duyệt lịch đồng bộ.", "error");
    }
  };
  const approvalLabel = (status: string | null) => ({
    PENDING: "Chờ phê duyệt",
    APPROVED: "Đã phê duyệt",
    REVOKED: "Đã thu hồi",
  }[status || ""] || "Chưa phê duyệt");

  const syncInternalLinks = async () => {
    if (syncingInternal) return;
    setSyncingInternal(true);
    try {
      const res = await postJson<{
        matched_count: number;
        updated_count: number;
        hidden_tabs_skipped: number;
        error?: string;
      }>("/customers/sync-internal-sheet-links", {});
      if (res.error) {
        toast(res.error, "error");
      } else {
        toast(
          `Đã khớp ${res.matched_count} khách với Sheet Nội bộ (cập nhật ${res.updated_count} link, bỏ qua ${res.hidden_tabs_skipped} tab ẩn).`
        );
      }
      await reloadCustomers();
    } catch (error) {
      toast(error instanceof Error ? error.message : "Không thể đồng bộ Link Sheet Nội bộ.", "error");
    } finally {
      setSyncingInternal(false);
    }
  };

  const reconcileSelectedMonth = async () => {
    if (reconcilingMonth) return;
    setReconcilingMonth(true);
    try {
      const res = await postJson<{
        month: string;
        total_customers: number;
        matched_count: number;
        mismatch_count: number;
        no_data_count?: number;
        problems?: Array<{ customer_id: number; name: string; status: string; sheet_source: string | null; reason: string }>;
      }>("/customers/reconcile-month", { month: selectedMonth });
      const refreshed = await fetchJson<Customer[]>(`/customers?month=${encodeURIComponent(selectedMonth)}`);
      setMonthCustomers(refreshed);
      const problems = res.problems ?? [];
      setReconcileProblems(problems.map(p => ({ customer_id: p.customer_id, name: p.name, reason: p.reason })));
      const problemSuffix = problems.length ? ` · ${problems.length} khách có dữ liệu chi tiêu cần kiểm tra` : "";
      toast(
        `Đã đối soát tháng ${res.month}: ${res.matched_count} khớp · ${res.mismatch_count} khách lệch${problemSuffix}.`,
        problems.length ? "error" : "success",
      );
    } catch (error) {
      toast(error instanceof Error ? error.message : "Không thể đối soát tháng đã chọn.", "error");
    } finally {
      setReconcilingMonth(false);
    }
  };

  const [selYear, selMon] = selectedMonth.split("-");
  const monthShortLabel = `T${Number(selMon || 1)}`;
  const monthHeaderLabel = `ĐỐI SOÁT (${monthShortLabel}/${selYear})`;
  const pagedRows = rows.slice((page - 1) * size, page * size);
  const allVisibleSelected = pagedRows.length > 0 && pagedRows.every(c => selectedCustomerIds.includes(c.id));

  const toggleSelectAllVisible = () => {
    const visibleIds = pagedRows.map(c => c.id);
    if (allVisibleSelected) {
      setSelectedCustomerIds(prev => prev.filter(id => !visibleIds.includes(id)));
    } else {
      setSelectedCustomerIds(prev => [...new Set([...prev, ...visibleIds])]);
    }
  };

  const toggleSelectCustomer = (customerId: number) => {
    setSelectedCustomerIds(prev =>
      prev.includes(customerId) ? prev.filter(id => id !== customerId) : [...prev, customerId],
    );
  };

  const applyBulkMonthlyFee = async () => {
    if (!selectedCustomerIds.length || bulkFeeBusy) return;
    const normalized = bulkFeeInput.trim();
    if (!/^\d{1,3}(\.\d{1,2})?$/.test(normalized) || Number(normalized) > 100) {
      toast("Phí phải từ 0 đến 100%, tối đa 2 chữ số thập phân.", "error");
      return;
    }
    const [whole, fraction = ""] = normalized.split(".");
    const units = BigInt(whole) * 100n + BigInt(fraction.padEnd(2, "0"));
    const rateNum = Number(units) / 10000;
    setBulkFeeBusy(true);
    try {
      const res = await putJson<{ updated_count: number }>("/customers/monthly-fee/bulk", {
        customer_ids: selectedCustomerIds,
        month: selectedMonth,
        fee_rate: rateNum,
        also_update_default: bulkAlsoDefault,
      });
      const refreshed = await fetchJson<Customer[]>(`/customers?month=${encodeURIComponent(selectedMonth)}`);
      setMonthCustomers(refreshed);
      setCustomersCacheForMonth(selectedMonth, refreshed);
      setSelectedCustomerIds([]);
      toast(`Đã cập nhật phí ${normalized}% tháng ${selectedMonth} cho ${res.updated_count} khách.`);
    } catch (error) {
      toast(error instanceof Error ? error.message : "Không thể cập nhật phí hàng loạt.", "error");
    } finally {
      setBulkFeeBusy(false);
    }
  };

  return <>
    <PageHeader
      title="Khách hàng & đối soát"
      description="Quản lý hồ sơ, TKQC và lịch Google Sheets riêng cho từng khách hàng."
      menu={canManage ? [
        { label: syncingInternal ? "Đang đồng bộ…" : "↻ Tự đồng bộ Link Sheet Nội bộ", disabled: syncingInternal, onClick: () => void syncInternalLinks() },
        { label: "Tổng tài chính ↗", onClick: () => router.push("/customers/finance") },
      ] : undefined}
      primary={canManage ? <Button variant="primary" onClick={() => open("new")}>+ Thêm khách hàng</Button> : undefined}
    />
    <ErrorNotice message={visibleErrors.join(" · ") || null}/>
    {canManage && reconcileProblems.length > 0 && (
      <div className="mb-3 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs dark:border-amber-700 dark:bg-amber-950/40">
        <div className="mb-1 flex items-center justify-between gap-2">
          <strong>{reconcileProblems.length} khách có dữ liệu chi tiêu cần kiểm tra khi đối soát tháng {monthShortLabel}</strong>
          <button type="button" className="btn" onClick={() => setReconcileProblems([])}>Đóng</button>
        </div>
        <ul className="list-disc space-y-0.5 pl-5">
          {reconcileProblems.map(p => (
            <li key={p.customer_id}><strong>{p.name}</strong>: {p.reason}</li>
          ))}
        </ul>
      </div>
    )}
    <div className="cards mb-4"><KpiCard label="Khách hàng hoạt động" value={customersLoading && !data.customers.length ? "—" : data.customers.filter(customer => customer.is_active).length} note="Hồ sơ đang được vận hành"/><KpiCard label="TKQC đã gán" value={totalAssignedAccounts} note="Theo phân công hiện hành"/><KpiCard label="Có lịch Sheets" value={data.customers.filter(customer => customer.sync_time).length} note="Lịch chạy theo giờ Việt Nam"/><KpiCard label="Chờ phê duyệt" value={data.customers.filter(customer => customer.sheet_sync_approval_status === "PENDING").length} note="Chưa được phép ghi bảng thật" tone="warning"/></div>
    <section className="panel"><div className="filter-bar"><input aria-label="Tìm khách hàng" placeholder="Tìm tên, Telegram hoặc Chat ID…" value={search} onChange={event => setSearch(event.target.value)}/><div className="segmented"><button className={`btn ${view === "table" ? "active" : ""}`} onClick={() => setView("table")}>Dạng bảng</button><button className={`btn ${view === "grid" ? "active" : ""}`} onClick={() => setView("grid")}>Dạng thẻ</button></div><input type="month" aria-label="Tháng đối soát" value={selectedMonth} onChange={event => { if (event.target.value) { setSelectedMonth(event.target.value); void updatePreferences({ customers_month: event.target.value }); } }} className="rounded-md border border-slate-300 px-2.5 py-1.5 text-xs font-semibold" />{canManage && <button type="button" className="btn" disabled={reconcilingMonth} onClick={() => void reconcileSelectedMonth()}>{reconcilingMonth ? "Đang đối soát…" : "↻ Đối soát tháng đang chọn"}</button>}<button type="button" className={`btn ${mismatchOnly ? "primary" : ""}`} onClick={() => setMismatchOnly(v => !v)}>⚠️ Lệch chi tiêu</button><div className="segmented" role="group" aria-label="Lọc trạng thái khách hàng"><button type="button" className={`btn ${statusFilter === "all" ? "active" : ""}`} aria-pressed={statusFilter === "all"} onClick={() => setStatusFilter("all")}>Mọi trạng thái ({statusCounts.all})</button><button type="button" className={`btn ${statusFilter === "active" ? "active" : ""}`} aria-pressed={statusFilter === "active"} onClick={() => setStatusFilter("active")}>Hoạt động ({statusCounts.active})</button><button type="button" className={`btn ${statusFilter === "inactive" ? "active" : ""}`} aria-pressed={statusFilter === "inactive"} onClick={() => setStatusFilter("inactive")}>Đã vô hiệu hóa ({statusCounts.inactive})</button></div><div className="segmented" role="group" aria-label="Lọc trạng thái liên kết Telegram"><button type="button" className={`btn ${telegramFilter === "all" ? "active" : ""}`} onClick={() => setTelegramFilter("all")}>Tất cả ({telegramCounts.all})</button><button type="button" className={`btn ${telegramFilter === "unlinked" ? "active" : ""}`} onClick={() => setTelegramFilter("unlinked")}>Chưa liên kết TG ({telegramCounts.unlinked})</button><button type="button" className={`btn ${telegramFilter === "linked" ? "active" : ""}`} onClick={() => setTelegramFilter("linked")}>Đã liên kết TG ({telegramCounts.linked})</button></div>{canManage && <Link href="/clients" className="btn">Định tuyến BM</Link>}</div>
      {canManage && selectedCustomerIds.length > 0 && (
        <div className="mb-3 flex flex-wrap items-center gap-3 rounded-lg border border-sky-200 bg-sky-50 px-3 py-2 text-xs dark:border-sky-800 dark:bg-sky-950/40">
          <strong>Đã chọn {selectedCustomerIds.length} khách</strong>
          <label className="flex items-center gap-1.5">
            <span>% Phí mới:</span>
            <input
              type="number"
              min="0"
              max="100"
              step="0.01"
              value={bulkFeeInput}
              onChange={e => setBulkFeeInput(e.target.value)}
              className="w-20 rounded border border-slate-300 bg-white px-2 py-1 text-xs font-bold dark:border-slate-700 dark:bg-slate-900"
            />
          </label>
          <label className="flex items-center gap-1.5 cursor-pointer">
            <input
              type="checkbox"
              checked={bulkAlsoDefault}
              onChange={e => setBulkAlsoDefault(e.target.checked)}
            />
            <span>Áp dụng làm phí mặc định luôn</span>
          </label>
          <button type="button" className="btn primary" disabled={bulkFeeBusy} onClick={() => void applyBulkMonthlyFee()}>
            {bulkFeeBusy ? "Đang cập nhật…" : `Cập nhật phí tháng ${selectedMonth}`}
          </button>
          <button type="button" className="btn" disabled={bulkFeeBusy} onClick={() => setSelectedCustomerIds([])}>
            Bỏ chọn
          </button>
        </div>
      )}
      {!rows.length ? <Empty description={customersLoading ? "Đang đọc danh sách khách…" : "Không tìm thấy khách hàng phù hợp."}/> : view === "table" ? <div className="table-scroll"><table><thead><tr>{canManage && <th className="w-8"><input type="checkbox" aria-label="Chọn tất cả khách đang lọc" checked={allVisibleSelected} onChange={toggleSelectAllVisible}/></th>}<th>Khách hàng</th><th>Telegram</th><th>TKQC</th><th className="num">Chi tiêu Meta ({monthShortLabel})</th><th className="num">Chi tiêu báo cáo ({monthShortLabel})</th><th className="num">Chi tiêu bảng nội bộ ({monthShortLabel})</th><th className="num">{monthHeaderLabel}</th><th>Phí</th><th>Google Sheets</th><th>Trạng thái</th>{canManage && <th>Thao tác</th>}</tr></thead><tbody>{pagedRows.map(customer => {
        const metaVnd = customer.meta_spend_vnd ?? customer.meta_spend ?? null;
        const sheetVnd = customer.sheet_spend_vnd ?? customer.sheet_spend;
        const diffVnd = Number(customer.net_discrepancy_vnd ?? customer.spend_discrepancy ?? 0);
        const absDiffVnd = Number(customer.abs_discrepancy_vnd ?? customer.abs_discrepancy ?? Math.abs(diffVnd));
        const diffSign = diffVnd > 0 ? "+" : diffVnd < 0 ? "-" : "";
        const detailHref = `/customers/${customer.id}?month=${encodeURIComponent(selectedMonth)}`;
        return <tr key={customer.id}>{canManage && <td><input type="checkbox" aria-label={`Chọn ${customer.name}`} checked={selectedCustomerIds.includes(customer.id)} onChange={() => toggleSelectCustomer(customer.id)}/></td>}<td>{canManage ? <Link href={detailHref}><strong>{customer.name}</strong></Link> : <strong>{customer.name}</strong>}<small className="table-muted">Mã khách #{customer.id}</small></td><td>{!isTelegramLinked(customer) && (canManage ? <button type="button" className="pill warn no-underline" disabled={!customer.is_active} onClick={() => open(customer)} title="Bấm để Sửa và gán Chat ID Telegram">⚠ Chưa liên kết</button> : <span className="pill warn">⚠ Chưa liên kết</span>)}{customer.telegram_username ? `@${customer.telegram_username}` : customer.telegram_chat_id || ""}{customer.telegram_username && customer.telegram_chat_id && <small className="table-muted block">Chat ID: {customer.telegram_chat_id}</small>}{(customer.extra_telegram_contacts || []).map((ex, idx) => <small key={idx} className="table-muted block">+ {ex.username ? `@${ex.username}` : ""}{ex.chat_id ? ` (${ex.chat_id})` : ""}</small>)}</td><td>{accountCountFor(customer.id)}</td><td className="num mono tabular-nums">{formatVndInDisplay(metaVnd)}{customer.meta_error && <small className="table-muted block text-amber-700">{customer.meta_error}</small>}</td><td className="num mono tabular-nums">{formatVndInDisplay(sheetVnd)}{customer.sheet_error && <small className="table-muted block text-amber-700">{customer.sheet_error}</small>}</td><td className="num mono tabular-nums">{formatVndInDisplay(customer.internal_sheet_spend_vnd)}<small className="table-muted block">{customer.internal_sheet_error || (customer.internal_sheet_status === "MISSING" ? "Chưa gắn Sheet nội bộ" : customer.internal_sheet_status !== "OK" ? "Chưa đối soát nguồn nội bộ" : "Sheet nội bộ")}</small></td><td className="whitespace-nowrap">{(() => {
          const label = customer.discrepancy_status === "MATCHED" ? "✅ Khớp"
            : customer.discrepancy_status === "MISMATCH" ? `⚠ Lệch ${diffSign}${formatMoney(convertAmount(absDiffVnd, "VND", displayCurrency, fxRates), displayCurrency)}`
            : "— Chưa có số";
          const cls = customer.discrepancy_status === "MATCHED" ? "pill good no-underline"
            : customer.discrepancy_status === "MISMATCH" ? "pill warn no-underline" : "table-muted no-underline";
          return canManage ? <Link href={detailHref} className={cls}>{label}</Link> : <span className={cls}>{label}</span>;
        })()}</td><td>{Number(customer.monthly_fee_rate ?? customer.fee_rate) * 100}%</td><td>{customer.internal_sheet_tab_name || customer.sheet_tab_name || "Chưa cấu hình"}<div className="flex flex-wrap items-center gap-2 text-xs mt-0.5">{canManage && customer.internal_sheet_url && <a href={customer.internal_sheet_url} target="_blank" rel="noopener noreferrer" className="text-sky-600 hover:underline font-semibold" title={customer.internal_sheet_tab_name || "Sheet Nội bộ"}>Nội bộ ↗</a>}{customer.public_sheet_url && <a href={customer.public_sheet_url} target="_blank" rel="noopener noreferrer" className="text-emerald-600 hover:underline font-semibold" title="Link Sheet Khách xem (Public/Team)">Khách xem ↗</a>}</div><small className="table-muted">{customer.sync_time ? `${customer.sync_time} · ${approvalLabel(customer.sheet_sync_approval_status)}` : "Chưa đặt giờ"}</small></td><td><span className={`pill ${customer.is_active ? "good" : "warn"}`}>{customer.is_active ? "Hoạt động" : "Đã vô hiệu hóa"}</span></td>{canManage && <td><div className="page-actions">{customer.is_active ? <><button className="btn" onClick={() => open(customer)}>Sửa</button>{customer.sheet_sync_approval_status === "PENDING" && <button className="btn" onClick={() => void approve(customer)}>Phê duyệt lịch</button>}<button className="btn danger" onClick={() => setDeleting(customer)}>Xóa</button></> : inactiveActions(customer)}</div></td>}</tr>;
      })}</tbody></table></div> : <div className="customer-grid panel-body">{rows.slice((page - 1) * size, page * size).map(customer => <article className="customer-card" key={customer.id}><header><div className="admin-avatar">{customer.name.slice(0, 2).toUpperCase()}</div><div><h3>{customer.name}</h3><small className="muted">#{customer.id} · {customer.telegram_username ? `@${customer.telegram_username}` : customer.telegram_chat_id || "Chưa gắn Telegram"}</small>{!isTelegramLinked(customer) && <div><span className="pill warn">⚠ Chưa liên kết Telegram</span></div>}</div></header><dl><div><dt>TKQC đang gán</dt><dd>{accountCountFor(customer.id)}</dd></div><div><dt>Chi tiêu Meta ({monthShortLabel})</dt><dd>{formatVndInDisplay(customer.meta_spend_vnd ?? customer.meta_spend)}{customer.meta_error && <small className="block text-amber-700">{customer.meta_error}</small>}</dd></div><div><dt>Chi tiêu báo cáo ({monthShortLabel})</dt><dd>{formatVndInDisplay(customer.sheet_spend_vnd ?? customer.sheet_spend)}{customer.sheet_error && <small className="block text-amber-700">{customer.sheet_error}</small>}</dd></div><div><dt>Chi tiêu bảng nội bộ ({monthShortLabel})</dt><dd>{formatVndInDisplay(customer.internal_sheet_spend_vnd)}<small className="block text-slate-500">{customer.internal_sheet_error || (customer.internal_sheet_status === "MISSING" ? "Chưa gắn Sheet nội bộ" : customer.internal_sheet_status !== "OK" ? "Chưa đối soát nguồn nội bộ" : "Sheet nội bộ")}</small></dd></div><div><dt>Mức phí dịch vụ</dt><dd>{Number(customer.fee_rate) * 100}%</dd></div><div><dt>Giờ đồng bộ</dt><dd>{customer.sync_time || "Chưa đặt"}</dd></div><div><dt>Tab Sheets</dt><dd>{customer.sheet_tab_name || "Chưa cấu hình"}</dd></div></dl>{canManage && <div className="page-actions">{customer.is_active ? <><button className="btn" onClick={() => open(customer)}>Chỉnh sửa</button><button className="btn danger" onClick={() => setDeleting(customer)}>Xóa</button></> : inactiveActions(customer)}</div>}</article>)}</div>}
      <Pagination total={rows.length} page={page} size={size} onPage={setPage} onSize={setSize}/>
    </section>
    {canManage && editing && <Modal title={editing === "new" ? "Thêm khách hàng" : "Chỉnh sửa khách hàng"} onClose={() => { if (!saving) setEditing(null); }}>
      <form className="admin-form" onSubmit={event => void save(event)}>
        <label>Tên khách hàng<input required maxLength={255} value={name} onChange={event => setName(event.target.value)}/></label>
        <div className="form-grid">
          <label>Username Telegram<input maxLength={64} placeholder="@khachhang" value={telegram} onChange={event => setTelegram(event.target.value)}/></label>
          <label>Telegram Chat ID<input maxLength={64} value={chat} onChange={event => setChat(event.target.value)}/></label>
        </div>
        <div className="space-y-2">
          {extraTelegrams.map((item, idx) => (
            <div key={idx} className="flex flex-wrap items-center gap-2">
              <input
                maxLength={64}
                placeholder="@username phụ"
                value={item.username}
                onChange={e => setExtraTelegrams(prev => prev.map((x, i) => i === idx ? { ...x, username: e.target.value } : x))}
                className="flex-1 min-w-[140px]"
              />
              <input
                maxLength={64}
                placeholder="Chat ID phụ"
                value={item.chat_id}
                onChange={e => setExtraTelegrams(prev => prev.map((x, i) => i === idx ? { ...x, chat_id: e.target.value } : x))}
                className="flex-1 min-w-[140px]"
              />
              <button
                type="button"
                className="btn danger"
                onClick={() => setExtraTelegrams(prev => prev.filter((_, i) => i !== idx))}
              >
                Xóa
              </button>
            </div>
          ))}
          <button
            type="button"
            className="btn"
            onClick={() => setExtraTelegrams(prev => [...prev, { chat_id: "", username: "" }])}
          >
            + Thêm Telegram
          </button>
        </div>
        <div className="form-grid">
          <label>Phí dịch vụ mặc định (%)<input required type="number" min="0" max="100" step="0.01" value={fee} onChange={event => setFee(event.target.value)}/>
            <small>Phí là khoản riêng, không gộp vào chi tiêu Meta.</small>
          </label>
          <label>Phí riêng tháng {selectedMonth} (%)<input required type="number" min="0" max="100" step="0.01" value={monthlyFee} onChange={event => setMonthlyFee(event.target.value)}/>
            <small>Chỉ áp dụng cho tháng {selectedMonth}, không đổi các tháng cũ.</small>
          </label>
        </div>
        <label>URL Google Sheets<input type="url" maxLength={1024} placeholder="https://docs.google.com/spreadsheets/d/…" value={sheetUrl} onChange={event => setSheetUrl(event.target.value)}/></label>
        <div className="form-grid">
          <label>Tên tab Sheets<input maxLength={255} placeholder="JOKER" value={sheetTab} onChange={event => setSheetTab(event.target.value)}/></label>
          <label>Giờ đồng bộ<input type="time" step="60" value={syncTime} onChange={event => setSyncTime(event.target.value)}/></label>
        </div>
        {editing !== "new" && <>
          <label className="flex items-center gap-[8px] cursor-pointer">
            <input type="checkbox" checked={dailyPaused} disabled={saving} aria-describedby="daily-paused-note" onChange={event => setDailyPaused(event.target.checked)}/>
            <span>Tạm ngưng báo cáo ngày</span>
          </label>
          <small id="daily-paused-note" className="block">Khách không nhận báo cáo chi tiêu ngày và không bị cảnh báo thiếu số liệu. Các tin nhắn khác không đổi.</small>
        </>}
        <div aria-busy={accountsLoading}>
          {accountsError ? <>
            <label>Gắn / bỏ gắn TKQC</label>
            <div className="error-box">
              <span role="alert">Không tải được danh sách TKQC: {accountsError}</span>
              <button type="button" className="btn" disabled={accountsLoading || saving} onClick={() => void reloadAccounts()}>
                {accountsLoading ? "Đang tải…" : "Thử lại"}
              </button>
            </div>
          </> : accountsLoading ? <>
            <label>Gắn / bỏ gắn TKQC</label>
            <p className="muted" role="status">Đang tải danh sách TKQC…</p>
          </> : <>
            <label>
              Tìm TKQC
              <input type="search" placeholder="Tìm theo tên hoặc ID TKQC…" value={accountSearch}
                onChange={event => setAccountSearch(event.target.value)}
                onKeyDown={event => { if (event.key === "Enter") event.preventDefault(); }}/>
            </label>
            <label>
              Gắn / bỏ gắn TKQC
              <select multiple size={7} value={selected} disabled={saving} onChange={event => {
                const visibleIds = new Set(visibleAccounts.map(account => account.act_id));
                const hiddenSelection = selected.filter(id => !visibleIds.has(id));
                const visibleSelection = [...event.currentTarget.selectedOptions].map(option => option.value);
                setSelection([...hiddenSelection, ...visibleSelection]);
              }}>
                {visibleAccounts.map(account => (
                  <option key={account.act_id} value={account.act_id}>
                    {account.name} · {plainAccountId(account.act_id)} {account.customer_name ? `· ${account.customer_name}` : "· Chưa gán"}
                  </option>
                ))}
              </select>
              <small>{selected.length} TKQC đã chọn. Danh sách sau khi lưu là phân công hiện hành.</small>
            </label>
            {!visibleAccounts.length && <p className="muted" role="status">{accountSearch.trim() ? "Không tìm thấy TKQC phù hợp." : "Chưa có TKQC."}</p>}
          </>}
        </div>
        <ErrorNotice message={formError}/>
        <div className="form-footer">
          <button type="button" className="btn" disabled={saving} onClick={() => setEditing(null)}>Hủy</button>
          <button type="submit" className="btn primary" disabled={saving}>
            {saving ? "Đang lưu…" : "Lưu khách hàng"}
          </button>
        </div>
      </form>
    </Modal>}
    {canManage && restoring && <Modal title="Khôi phục khách hàng" onClose={() => { if (!saving) setRestoring(null); }}><div className="panel-body"><p>Khách hàng <strong>{restoring.name}</strong> (#{restoring.id}) sẽ hoạt động trở lại. TKQC đã bỏ gán không tự gán lại và lịch ghi Google Sheets cần được lưu, phê duyệt lại.</p><div className="form-footer"><button type="button" className="btn" disabled={saving} onClick={() => setRestoring(null)}>Hủy</button><button type="button" className="btn primary" disabled={saving} onClick={() => void restore()}>{saving ? "Đang xử lý…" : "Khôi phục"}</button></div></div></Modal>}
    {canManage && purging && <Modal title="Xóa vĩnh viễn khách hàng" onClose={() => { if (!saving) setPurging(null); }}><form className="panel-body" onSubmit={event => { event.preventDefault(); void purge(); }}>
      <p>Khách hàng <strong>{purging.name}</strong> (#{purging.id}) sẽ bị xóa hẳn khỏi hệ thống. <strong>Không thể hoàn tác.</strong></p>
      <p className="muted">Chỉ xóa được khách không còn TKQC, giao dịch, bill hoặc dữ liệu đối soát. Nhật ký thao tác vẫn được giữ.</p>
      <label className="block mt-3">Lý do xóa (bắt buộc)
        <input className="w-full" value={purgeReason} maxLength={500} required autoFocus disabled={saving} placeholder="Ví dụ: khách tạo thử, không sử dụng" onChange={event => setPurgeReason(event.target.value)}/>
      </label>
      {purgeError && <div role="alert" className="mt-3 whitespace-pre-line rounded-lg border border-red-300 bg-red-50 px-3 py-2 text-red-800 dark:border-red-800 dark:bg-red-950/40 dark:text-red-200">{purgeError}</div>}
      <div className="form-footer"><button type="button" className="btn" disabled={saving} onClick={() => setPurging(null)}>Hủy</button><button type="submit" className="btn danger" disabled={saving || !purgeReason.trim()}>{saving ? "Đang xóa…" : "Xóa vĩnh viễn"}</button></div>
    </form></Modal>}
    {canManage && deleting && <Modal title="Xác nhận xóa khách hàng" onClose={() => { if (!saving) setDeleting(null); }}><div className="panel-body"><p>Khách hàng <strong>{deleting.name}</strong> sẽ được vô hiệu hóa và bỏ gán khỏi TKQC hiện hành. Lịch sử, chi tiêu và nhật ký không bị xóa.</p><div className="form-footer"><button className="btn" disabled={saving} onClick={() => setDeleting(null)}>Hủy</button><button className="btn danger" disabled={saving} onClick={() => void remove()}>{saving ? "Đang xử lý…" : "Xóa an toàn"}</button></div></div></Modal>}
  </>;
}
