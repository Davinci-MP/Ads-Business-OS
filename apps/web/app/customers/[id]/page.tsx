"use client";

import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { useParams } from "next/navigation";
import Link from "next/link";
import {
  fetchJson,
  patchJson,
  postJson,
  putJson,
  type ClientBMPreference,
  type SyncedAdAccount,
} from "../../../lib/api";
import { loadAllAccounts } from "../../../components/admin-data";
import { ErrorNotice, Modal } from "../../../components/admin-ui";
import { useUiPreferences } from "../../../components/ui-preferences";
import { moneyText, sumMoney } from "../../../lib/admin-utils.mjs";
import { convertAmount, formatMoney, plainAccountId } from "../../../lib/currency";
import CustomerSheets from "../../customer-sheets";
import CustomerYearSummary from "../../customer-year-summary";
import ClientBMPreferenceModal from "../../../components/client-bm-preference-modal";
import { ExtensionKeyBox } from "../../../components/ExtensionKeyBox";
import type { Customer } from "../../../types/admin";

type CustomerReport = {
  customer: {
    id: number;
    name: string;
    fee_rate: string;
    monthly_fee_rate?: string | null;
    recon_mode: string;
    profit_share_enabled: boolean;
    budget_alert_threshold_vnd?: string | null;
    internal_sheet_url?: string | null;
    internal_sheet_tab_name?: string | null;
    public_sheet_url?: string | null;
    extra_telegram_contacts?: Array<{ chat_id: string; username: string }>;
  };
  ad_habit_profile?: {
    usual_hours: number[];
    usual_hours_summary: string;
    known_name_tokens: string[];
    sample_count: number;
  };
  meta_source_label: string;
  company_reference_state: string;
  daily_spend: {
    rows: {
      business_date: string;
      meta_spend: number | null;
      manual_spend: number | null;
      fee: number | null;
      billing_total: number | null;
      manual_by_currency?: Record<string, number>;
      fee_by_currency?: Record<string, number>;
      meta_source: string;
      campaign_count: number;
    }[];
    meta_mode: string;
    meta_source_label: string;
    note: string;
  };
  accounts_history: {
    ad_account_meta_id: string | null;
    status: string | null;
    valid_from: string | null;
    valid_to: string | null;
  }[];
  campaigns: {
    meta_campaign_id: string;
    name: string;
    recognition_status: string | null;
    report_period_start: string | null;
    report_period_end: string | null;
    meta_status: string | null;
  }[];
  deposits_usdt: {
    tx_hash: string;
    amount: string;
    currency: string;
    occurred_at: string | null;
  }[];
  account_summary_by_day: {
    business_date: string;
    ad_account_meta_id: string;
    currency: string;
    total_observed: number | null;
    total_sheet: number | null;
    delta_account_day: number | null;
    match_status: string | null;
    baseline_confirmed: boolean;
    campaign_set_complete: boolean;
    campaigns: {
      campaign_meta_id: string | null;
      observed_spend: string | null;
      match_status: string;
      review_kind: string;
    }[];
  }[];
  reviews: {
    id: number;
    review_kind: string;
    match_status: string;
    business_date: string;
    ad_account_meta_id: string;
    campaign_meta_id: string | null;
    observed_spend: string | null;
    sheet_spend: string | null;
  }[];
  sheet_c4_suggestions?: {
    source_id: number | null;
    c4_act_ids: string[];
    suggested_account_ids: string[];
    already_matched: Array<{ act_id: string; name: string; status_dot: string | null }>;
    conflicts: Array<{
      act_id: string;
      name: string;
      current_customer_id: number;
      current_customer_name: string;
    }>;
    missing_in_system: string[];
  };
  spend_reconciliation?: {
    period: string;
    discrepancy_month?: string;
    sheet_source: string;
    sheet_error?: string | null;
    sheet_spend: string | null;
    meta_spend: string;
    spend_discrepancy: string | null;
    abs_discrepancy?: string | null;
    sheet_spend_vnd?: string | null;
    meta_spend_vnd?: string | null;
    net_discrepancy_vnd?: string | null;
    abs_discrepancy_vnd?: string | null;
    discrepancy_status: string;
    crm_account_count?: number;
    sheet_account_count?: number;
    mismatched_accounts_count?: number;
    discrepancy_summary?: string;
    currency: string;
    accounts: Array<{
      act_id: string;
      name: string;
      currency: string;
      status_dot: string;
      assigned: boolean;
      in_c4: boolean;
      meta_spend: string;
      meta_spend_native?: string;
      meta_spend_vnd?: string;
      sheet_row_spend: string | null;
      sheet_row_spend_vnd?: string | null;
      diff?: string;
      diff_vnd?: string;
      abs_diff?: string;
      abs_diff_vnd?: string;
      reason?: string;
    }>;
  };
  fee_note: string;
  error?: string;
};

type DetailTab = "accounts" | "finance" | "settings";
type AccountStatusFilter = "ALL" | "LIVE" | "WARNING" | "DIE";

export default function CustomerDetailPage() {
  const params = useParams<{ id: string }>();
  const id = Array.isArray(params.id) ? params.id[0] : params.id;
  const { displayCurrency, fxRates, customerReportCache, setCustomerReportCache } = useUiPreferences();

  const [selectedMonth, setSelectedMonth] = useState(() => {
    if (typeof window !== "undefined") {
      const m = new URLSearchParams(window.location.search).get("month");
      if (m && /^\d{4}-\d{2}$/.test(m)) return m;
    }
    return new Date().toISOString().slice(0, 7);
  });
  const cacheKey = `${id || ""}:${selectedMonth}`;
  const [report, setReport] = useState<CustomerReport | null>(() => (customerReportCache[cacheKey] as CustomerReport) || null);
  const [profile, setProfile] = useState<Customer | null>(null);
  const [bmPref, setBmPref] = useState<ClientBMPreference | null>(null);
  const [allAccounts, setAllAccounts] = useState<SyncedAdAccount[]>([]);
  const [loading, setLoading] = useState(() => !customerReportCache[cacheKey]);
  const [error, setError] = useState<string | null>(null);

  const [activeTab, setActiveTab] = useState<DetailTab>("accounts");
  const [statusFilter, setStatusFilter] = useState<AccountStatusFilter>("ALL");
  const [accountQuery, setAccountQuery] = useState("");
  const [copiedMsg, setCopiedMsg] = useState<string | null>(null);

  const [showBmModal, setShowBmModal] = useState(false);
  const [showEditModal, setShowEditModal] = useState(false);
  const [showAssignModal, setShowAssignModal] = useState(false);
  const [saving, setSaving] = useState(false);
  const [modalError, setModalError] = useState<string | null>(null);
  const [c4SyncMsg, setC4SyncMsg] = useState<string | null>(null);
  const [dismissMissingC4, setDismissMissingC4] = useState(false);
  const [ignoredConflicts, setIgnoredConflicts] = useState<string[]>([]);

  // Edit profile form states
  const [editName, setEditName] = useState("");
  const [editTgUser, setEditTgUser] = useState("");
  const [editTgChat, setEditTgChat] = useState("");
  const [editExtraTelegrams, setEditExtraTelegrams] = useState<Array<{ chat_id: string; username: string }>>([]);
  const [editFee, setEditFee] = useState("4");
  const [editMonthlyFee, setEditMonthlyFee] = useState("4");
  const [editSheetUrl, setEditSheetUrl] = useState("");
  const [editSheetTab, setEditSheetTab] = useState("");
  const [editSyncTime, setEditSyncTime] = useState("");
  const [editInternalSheetUrl, setEditInternalSheetUrl] = useState("");
  const [editInternalSheetTab, setEditInternalSheetTab] = useState("");
  const [editPublicSheetUrl, setEditPublicSheetUrl] = useState("");
  const [reconcileBusy, setReconcileBusy] = useState(false);
  const [reconcileMsg, setReconcileMsg] = useState<string | null>(null);

  // Assign TKQC modal states
  const [assignSelection, setAssignSelection] = useState<string[]>([]);
  const [assignSearch, setAssignSearch] = useState("");
  const [thresholdInput, setThresholdInput] = useState("");
  const [thresholdSaving, setThresholdSaving] = useState(false);

  const loadAll = useCallback(async () => {
    if (!id) return;
    const cached = customerReportCache[cacheKey] as CustomerReport | undefined;
    if (cached) {
      setReport(cached);
      setLoading(false);
    } else {
      setLoading(true);
    }
    setError(null);
    const [repRes, bmRes, custRes, accRes] = await Promise.allSettled([
      fetchJson<CustomerReport>(`/reports/customers/${id}?month=${encodeURIComponent(selectedMonth)}`),
      fetchJson<ClientBMPreference>(`/clients/${id}/bm-preferences`),
      fetchJson<Customer[]>("/customers"),
      loadAllAccounts(),
    ]);

    if (repRes.status === "fulfilled") {
      if (repRes.value && "error" in repRes.value && repRes.value.error) {
        setError(repRes.value.error);
      } else {
        setReport(repRes.value);
        setCustomerReportCache(cacheKey, repRes.value);
        setThresholdInput(repRes.value.customer?.budget_alert_threshold_vnd ?? "");
      }
    } else if (!cached) {
      setError(repRes.reason instanceof Error ? repRes.reason.message : "Không thể tải hồ sơ khách hàng.");
    }

    if (bmRes.status === "fulfilled") setBmPref(bmRes.value);
    if (custRes.status === "fulfilled") {
      const found = custRes.value.find((item) => item.id === Number(id)) || null;
      setProfile(found);
    }
    if (accRes.status === "fulfilled") setAllAccounts(accRes.value);
    setLoading(false);
  }, [id, selectedMonth]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const assignedAccounts = useMemo(
    () => allAccounts.filter((acc) => acc.customer_id === Number(id)),
    [allAccounts, id]
  );

  const accountCounts = useMemo(() => {
    let live = 0;
    let warning = 0;
    let die = 0;
    for (const acc of assignedAccounts) {
      const dot = (acc.status_dot || "").toUpperCase();
      if (dot === "LIVE") live += 1;
      else if (dot === "WARNING") warning += 1;
      else if (dot === "DIE") die += 1;
    }
    return { live, warning, die, total: assignedAccounts.length };
  }, [assignedAccounts]);

  const filteredAssignedAccounts = useMemo(() => {
    const q = accountQuery.trim().toLowerCase();
    return assignedAccounts.filter((acc) => {
      const dot = (acc.status_dot || "").toUpperCase();
      if (statusFilter !== "ALL" && dot !== statusFilter) return false;
      if (q) {
        const plainQ = plainAccountId(q);
        const hay = `${plainAccountId(acc.act_id)} act_${plainAccountId(acc.act_id)} ${acc.name || ""}`.toLowerCase();
        if (!hay.includes(q) && !hay.includes(plainQ)) return false;
      }
      return true;
    });
  }, [accountQuery, assignedAccounts, statusFilter]);

  const suggestedIdSet = useMemo(
    () => new Set(report?.sheet_c4_suggestions?.suggested_account_ids || []),
    [report?.sheet_c4_suggestions?.suggested_account_ids]
  );

  const visibleAssignModalAccounts = useMemo(() => {
    const q = assignSearch.trim().toLowerCase();
    const filtered = !q
      ? allAccounts
      : allAccounts.filter((acc) => {
          const clean = plainAccountId(acc.act_id).toLowerCase();
          return `${acc.name || ""} ${clean} act_${clean}`.toLowerCase().includes(q);
        });
    return [...filtered].sort((a, b) => {
      const aClean = a.act_id.replace(/^act_/, "");
      const bClean = b.act_id.replace(/^act_/, "");
      const aHit = suggestedIdSet.has(aClean) ? 1 : 0;
      const bHit = suggestedIdSet.has(bClean) ? 1 : 0;
      return bHit - aHit;
    });
  }, [allAccounts, assignSearch, suggestedIdSet]);

  const latestDaily = useMemo(() => {
    const rows = report?.daily_spend.rows || [];
    return rows.length ? rows[rows.length - 1] : null;
  }, [report?.daily_spend.rows]);

  const totalUsdtMatched = useMemo(() => {
    const list = report?.deposits_usdt || [];
    if (!list.length) return null;
    return sumMoney(list.map((d) => d.amount));
  }, [report?.deposits_usdt]);

  const spendByCurrencyText = useMemo(() => {
    const groups = new Map<string, (string | number)[]>();
    for (const acc of assignedAccounts) {
      const list = groups.get(acc.currency) || [];
      list.push(acc.total_spend);
      groups.set(acc.currency, list);
    }
    return [...groups].map(([cur, vals]) => moneyText(sumMoney(vals), cur)).join(" · ") || "Chưa có dữ liệu";
  }, [assignedAccounts]);

  const copyText = (value: string, label: string) => {
    void navigator.clipboard?.writeText(value);
    setCopiedMsg(`Đã copy ${label}`);
    setTimeout(() => setCopiedMsg(null), 2000);
  };

  const openEditProfile = () => {
    if (!report) return;
    const c = report.customer;
    setEditName(profile?.name || c.name);
    setEditTgUser(profile?.telegram_username || "");
    setEditTgChat(profile?.telegram_chat_id || "");
    setEditExtraTelegrams((profile?.extra_telegram_contacts ?? c.extra_telegram_contacts ?? []).map((x) => ({ ...x })));
    setEditFee(String(Number(profile?.fee_rate ?? c.fee_rate) * 100));
    setEditMonthlyFee(String(Number(c.monthly_fee_rate ?? profile?.monthly_fee_rate ?? c.fee_rate) * 100));
    setEditSheetUrl(profile?.sheet_url || "");
    setEditSheetTab(profile?.sheet_tab_name || "");
    setEditSyncTime(profile?.sync_time || "");
    setEditInternalSheetUrl(profile?.internal_sheet_url ?? c.internal_sheet_url ?? "");
    setEditInternalSheetTab(profile?.internal_sheet_tab_name ?? c.internal_sheet_tab_name ?? "");
    setEditPublicSheetUrl(profile?.public_sheet_url ?? c.public_sheet_url ?? "");
    setModalError(null);
    setShowEditModal(true);
  };

  const saveEditProfile = async (e: FormEvent) => {
    e.preventDefault();
    if (!id || saving) return;
    setSaving(true);
    setModalError(null);
    try {
      const normalizedFee = editFee.trim();
      if (!/^\d{1,3}(\.\d{1,2})?$/.test(normalizedFee) || Number(normalizedFee) > 100) {
        throw new Error("Phí phải từ 0 đến 100%, tối đa 2 chữ số thập phân.");
      }
      const [whole, fraction = ""] = normalizedFee.split(".");
      const units = BigInt(whole) * 100n + BigInt(fraction.padEnd(2, "0"));
      const rate = `${units / 10000n}.${String(units % 10000n).padStart(4, "0")}`;
      await patchJson(`/customers/${id}`, {
        name: editName.trim(),
        telegram_username: editTgUser.trim().replace(/^@/, "") || null,
        telegram_chat_id: editTgChat.trim() || null,
        extra_telegram_contacts: editExtraTelegrams
          .map((x) => ({ chat_id: x.chat_id.trim(), username: x.username.trim().replace(/^@/, "") }))
          .filter((x) => x.chat_id || x.username),
        fee_rate: rate,
        sheet_url: editSheetUrl.trim() || null,
        sheet_tab_name: editSheetTab.trim() || null,
        internal_sheet_url: editInternalSheetUrl.trim() || null,
        internal_sheet_tab_name: editInternalSheetTab.trim() || null,
        public_sheet_url: editPublicSheetUrl.trim() || null,
        sync_time: editSyncTime || null,
      });
      const normMonthly = editMonthlyFee.trim();
      if (/^\d{1,3}(\.\d{1,2})?$/.test(normMonthly) && Number(normMonthly) <= 100) {
        const [mw, mf = ""] = normMonthly.split(".");
        const mUnits = BigInt(mw) * 100n + BigInt(mf.padEnd(2, "0"));
        await putJson(`/customers/${id}/monthly-fee`, {
          month: selectedMonth,
          fee_rate: Number(mUnits) / 10000,
        });
      }
      setShowEditModal(false);
      await loadAll();
    } catch (err) {
      setModalError(err instanceof Error ? err.message : "Không thể cập nhật hồ sơ.");
    } finally {
      setSaving(false);
    }
  };

  const openAssignModal = () => {
    setAssignSelection(assignedAccounts.map((a) => a.act_id));
    setAssignSearch("");
    setModalError(null);
    setShowAssignModal(true);
  };

  const saveAssignAccounts = async (e: FormEvent) => {
    e.preventDefault();
    if (!id || saving) return;
    setSaving(true);
    setModalError(null);
    try {
      await putJson(`/customers/${id}/ad-accounts`, { act_ids: assignSelection });
      setShowAssignModal(false);
      await loadAll();
    } catch (err) {
      setModalError(err instanceof Error ? err.message : "Không thể cập nhật danh sách TKQC.");
    } finally {
      setSaving(false);
    }
  };

  const unassignAccount = async (actId: string) => {
    if (!id || saving) return;
    setSaving(true);
    try {
      const next = assignedAccounts.filter((a) => a.act_id !== actId).map((a) => a.act_id);
      await putJson(`/customers/${id}/ad-accounts`, { act_ids: next });
      await loadAll();
    } finally {
      setSaving(false);
    }
  };

  const approveSheetSync = async () => {
    if (!id || saving) return;
    setSaving(true);
    try {
      await postJson(`/customers/${id}/sheet-sync/approve`, { actor: "owner" });
      await loadAll();
    } finally {
      setSaving(false);
    }
  };

  const syncFromSheetC4 = async (forceActIds?: string[]) => {
    if (!id || saving) return;
    setSaving(true);
    setC4SyncMsg(null);
    try {
      const res = await postJson<{
        auto_assigned: Array<{ act_id: string }>;
        already_matched: Array<{ act_id: string }>;
        conflicts: Array<{ act_id: string }>;
        missing_in_system: string[];
      }>(`/customers/${id}/sync-ad-accounts-from-sheet`, {
        force_act_ids: forceActIds || [],
      });
      setC4SyncMsg(
        `Đã tự gán ${res.auto_assigned.length} TKQC từ cột C4:C (${res.already_matched.length} đã khớp, ${res.conflicts.length} xung đột, ${res.missing_in_system.length} chưa có trên hệ thống).`
      );
      setDismissMissingC4(false);
      await loadAll();
    } catch (err) {
      setC4SyncMsg(err instanceof Error ? err.message : "Không đồng bộ được TKQC từ Sheet.");
    } finally {
      setSaving(false);
    }
  };

  if (error) {
    return (
      <div className="w-full space-y-4">
        <ErrorNotice message={error} retry={() => void loadAll()} />
        <Link href="/customers" className="btn">
          ← Quay lại /customers
        </Link>
      </div>
    );
  }

  if (loading && !report) {
    return <p className="loading">Đang tải hồ sơ khách hàng…</p>;
  }

  if (!report) return null;

  const c = report.customer;
  const feePct = `${(Number(profile?.fee_rate ?? c.fee_rate) * 100).toLocaleString("vi-VN")}%`;
  const tgUsername = profile?.telegram_username;
  const tgChatId = profile?.telegram_chat_id;
  const isActive = profile ? profile.is_active : true;
  const approvalStatus = profile?.sheet_sync_approval_status;

  return (
    <div className="w-full space-y-5">
      {/* Tầng 1: Header hồ sơ CRM gọn */}
      <header className="rounded-xl border border-slate-300 bg-white p-5 shadow-sm dark:border-slate-700 dark:bg-slate-900">
        <div className="flex flex-col justify-between gap-4 lg:flex-row lg:items-center">
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="rounded-md bg-slate-100 px-2 py-0.5 font-mono text-xs font-bold text-slate-700 tabular-nums dark:bg-slate-800 dark:text-slate-200">
                #{c.id}
              </span>
              <h1 className="m-0 text-2xl font-black tracking-tight text-slate-900 dark:text-slate-50">
                {profile?.name || c.name}
              </h1>
              <span className={`pill ${isActive ? "good" : "warn"}`}>
                {isActive ? "Hoạt động" : "Đã vô hiệu hóa"}
              </span>
              {approvalStatus === "PENDING" && <span className="pill warn">Sheets: Chờ duyệt</span>}
              {approvalStatus === "APPROVED" && <span className="pill good">Sheets: Đã duyệt</span>}
              <span className="rounded-full border border-blue-200 bg-blue-50 px-2.5 py-0.5 text-xs font-bold text-blue-700 tabular-nums dark:border-blue-800 dark:bg-blue-950/60 dark:text-blue-300">
                Phí {feePct}
              </span>
            </div>

            <ExtensionKeyBox customerId={c.id} />

            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-600 dark:text-slate-300">
              {tgUsername || tgChatId ? (
                <button
                  type="button"
                  onClick={() => copyText(tgChatId || `@${tgUsername}`, "Telegram")}
                  className="inline-flex items-center gap-1.5 rounded-full border border-slate-300 bg-slate-50 px-3 py-1 font-medium text-slate-800 transition hover:bg-slate-100 tabular-nums dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
                  title="Bấm để copy"
                >
                  <span>Telegram:</span>
                  {tgUsername && <strong>@{tgUsername}</strong>}
                  {tgChatId && <span className="font-mono">({tgChatId})</span>}
                  <span className="text-[10px] text-[#0070f3]">{copiedMsg ? "✓" : "Copy"}</span>
                </button>
              ) : (
                <span className="rounded-full border border-dashed border-slate-300 px-3 py-1 text-slate-500">
                  Chưa gắn Telegram
                </span>
              )}

              {profile?.sheet_url && (
                <a
                  href={profile.sheet_url}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 rounded-full border border-emerald-300 bg-emerald-50 px-3 py-1 font-semibold text-emerald-800 hover:bg-emerald-100 dark:border-emerald-800 dark:bg-emerald-950/50 dark:text-emerald-300"
                >
                  Mở Google Sheet {profile.sheet_tab_name ? `(${profile.sheet_tab_name})` : ""} ↗
                </a>
              )}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Link href="/customers" className="btn">
              ← Danh sách khách
            </Link>
            <button type="button" className="btn" onClick={openEditProfile}>
              Chỉnh sửa hồ sơ
            </button>
            <button type="button" className="btn primary" onClick={openAssignModal}>
              + Gán TKQC
            </button>
          </div>
        </div>
      </header>

      {/* Tầng 2: Hàng 4 KPI tài chính & tài nguyên lõi */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <article className="rounded-xl border border-slate-300 bg-white p-4 shadow-sm dark:border-slate-700 dark:bg-slate-900">
          <p className="m-0 text-xs font-bold uppercase tracking-wider text-slate-600 dark:text-slate-300">
            Nạp USDT (Matched)
          </p>
          <div className="mt-2 text-2xl font-black text-[#0070f3] tabular-nums">
            {totalUsdtMatched !== null ? `${totalUsdtMatched} USDT` : "Chưa có giao dịch"}
          </div>
          <p className="mt-1 text-xs font-medium text-slate-500 tabular-nums">
            {report.deposits_usdt.length} giao dịch khớp · Phí {feePct}
          </p>
        </article>

        <article className="rounded-xl border border-slate-300 bg-white p-4 shadow-sm dark:border-slate-700 dark:bg-slate-900">
          <p className="m-0 text-xs font-bold uppercase tracking-wider text-slate-600 dark:text-slate-300">
            Chi tiêu (Kỳ gần nhất / Lũy kế)
          </p>
          <div className="mt-2 text-2xl font-black text-slate-900 tabular-nums dark:text-slate-50">
            {latestDaily?.meta_spend != null
              ? moneyText(latestDaily.meta_spend, "USD")
              : spendByCurrencyText}
          </div>
          <p className="mt-1 text-xs font-medium text-slate-500 tabular-nums">
            {latestDaily ? `Ngày ${latestDaily.business_date}` : "Tổng lũy kế TKQC đang gán"}
          </p>
        </article>

        <article className="rounded-xl border border-slate-300 bg-white p-4 shadow-sm dark:border-slate-700 dark:bg-slate-900">
          <p className="m-0 text-xs font-bold uppercase tracking-wider text-slate-600 dark:text-slate-300">
            Phí dịch vụ ({feePct})
          </p>
          <div className="mt-2 text-2xl font-black text-[#f59e0b] tabular-nums">
            {latestDaily?.fee != null ? moneyText(latestDaily.fee, "USD") : "Chưa phát sinh"}
          </div>
          <p className="mt-1 text-xs font-medium text-slate-500">Khoản riêng, không gộp vào Meta</p>
        </article>

        <article
          className={`rounded-xl border bg-white p-4 shadow-sm dark:bg-slate-900 ${
            accountCounts.die > 0
              ? "border-rose-300 dark:border-rose-900/60"
              : accountCounts.warning > 0
              ? "border-amber-300 dark:border-amber-900/60"
              : "border-slate-300 dark:border-slate-700"
          }`}
        >
          <p className="m-0 text-xs font-bold uppercase tracking-wider text-slate-600 dark:text-slate-300">
            TKQC LIVE / Tổng gán
          </p>
          <div className="mt-2 text-2xl font-black text-slate-900 tabular-nums dark:text-slate-50">
            <span className="text-emerald-600">{accountCounts.live} LIVE</span>{" "}
            <span className="text-base font-bold text-slate-500">/ {accountCounts.total} TKQC</span>
          </div>
          <p className="mt-1 text-xs font-medium text-slate-500 tabular-nums">
            {accountCounts.warning} cảnh báo · {accountCounts.die} DIE
          </p>
        </article>
      </div>

      {/* Tầng 3: Chia Tab nghiệp vụ rõ ràng */}
      <nav aria-label="Nghiệp vụ khách hàng" className="flex flex-wrap gap-2 border-b border-slate-200 pb-3 dark:border-slate-700">
        {(
          [
            { key: "accounts", label: `TKQC đang gán (${accountCounts.total})` },
            { key: "finance", label: "Công nợ & Google Sheet" },
            { key: "settings", label: "Cấu hình & Ghi chú" },
          ] as const
        ).map((tab) => (
          <button
            key={tab.key}
            type="button"
            onClick={() => setActiveTab(tab.key)}
            className={`rounded-full px-4 py-1.5 text-xs font-bold uppercase tracking-wider transition ${
              activeTab === tab.key
                ? "bg-[#0070f3] text-white shadow-sm"
                : "border border-slate-300 bg-white text-slate-700 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
            }`}
          >
            {tab.label}
          </button>
        ))}
      </nav>

      {report.spend_reconciliation?.discrepancy_status === "MISMATCH" && (
        <div className="rounded-xl border border-amber-300 bg-amber-50 px-4 py-2.5 text-xs font-semibold text-amber-950 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-100 flex flex-wrap items-center justify-between gap-2">
          <span>
            ⚠️ Lệch chi tiêu tháng {report.spend_reconciliation.period}: Sheet gửi khách{" "}
            <strong>{moneyText(report.spend_reconciliation.sheet_spend || "0", report.spend_reconciliation.currency)}</strong>{" "}
            ↔ Meta CRM{" "}
            <strong>{moneyText(report.spend_reconciliation.meta_spend, report.spend_reconciliation.currency)}</strong>{" "}
            (Chênh lệch{" "}
            <strong>
              {Number(report.spend_reconciliation.spend_discrepancy || 0) >= 0 ? "+" : ""}
              {moneyText(report.spend_reconciliation.spend_discrepancy || "0", report.spend_reconciliation.currency)}
            </strong>)
          </span>
          <button type="button" className="btn" onClick={() => setActiveTab("finance")}>
            Xem đối soát &amp; Backup →
          </button>
        </div>
      )}

      {/* TAB 1: TKQC đang gán */}
      {activeTab === "accounts" && (
        <div className="space-y-4">
          {c4SyncMsg && (
            <div className="rounded-xl border border-blue-300 bg-blue-50 px-4 py-2.5 text-xs font-semibold text-blue-900 dark:border-blue-800 dark:bg-blue-950/50 dark:text-blue-200">
              {c4SyncMsg}
            </div>
          )}

          {(() => {
            const missing = dismissMissingC4
              ? []
              : report.sheet_c4_suggestions?.missing_in_system || [];
            const conflicts = (report.sheet_c4_suggestions?.conflicts || []).filter(
              (item) => !ignoredConflicts.includes(item.act_id)
            );
            if (missing.length === 0 && conflicts.length === 0) return null;
            return (
              <section className="rounded-xl border border-amber-300 bg-amber-50 p-4 text-amber-950 shadow-sm dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-100">
                <h3 className="m-0 text-sm font-extrabold uppercase tracking-wide">
                  Cảnh báo đối chiếu TKQC từ Sheet (C4:C)
                </h3>
                {missing.length > 0 && (
                  <div className="mt-2 space-y-2 text-xs">
                    <p className="m-0 font-semibold">
                      Các ID có trên Sheet nhưng chưa tồn tại trong dữ liệu TKQC hệ thống:
                    </p>
                    <div className="flex flex-wrap gap-1.5 font-mono">
                      {missing.map((actId) => (
                        <span key={actId} className="rounded bg-white px-2 py-0.5 font-bold text-amber-900 shadow-sm dark:bg-slate-900 dark:text-amber-200">
                          {plainAccountId(actId)}
                        </span>
                      ))}
                    </div>
                    <div className="flex flex-wrap gap-2 pt-1">
                      <Link href="/adscheck" className="btn primary">
                        Quét lại VIA / Meta →
                      </Link>
                      <button
                        type="button"
                        className="btn"
                        onClick={() => setDismissMissingC4(true)}
                      >
                        Bỏ qua cảnh báo này
                      </button>
                    </div>
                  </div>
                )}

                {conflicts.length > 0 && (
                  <div className="mt-3 space-y-2 border-t border-amber-200 pt-3 text-xs dark:border-amber-800">
                    <p className="m-0 font-semibold">
                      Các ID trên Sheet nhưng đang gán cho khách hàng khác (không tự ghi đè):
                    </p>
                    {conflicts.map((item) => (
                      <div
                        key={item.act_id}
                        className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-white px-3 py-2 dark:bg-slate-900"
                      >
                        <div>
                          <code className="font-bold">{plainAccountId(item.act_id)}</code> ({item.name}) · Đang gán cho:{" "}
                          <strong>{item.current_customer_name}</strong>
                        </div>
                        <div className="flex gap-2">
                          <button
                            type="button"
                            className="btn primary"
                            disabled={saving}
                            onClick={() => void syncFromSheetC4([item.act_id])}
                          >
                            Chuyển về khách này
                          </button>
                          <button
                            type="button"
                            className="btn"
                            onClick={() => setIgnoredConflicts((prev) => [...prev, item.act_id])}
                          >
                            Giữ nguyên
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </section>
            );
          })()}

          <section className="panel">
            <div className="panel-heading">
              <div>
                <h2 className="text-lg font-extrabold">Danh sách TKQC đang gán</h2>
                <p className="text-xs">Lọc nhanh theo trạng thái hoặc đồng bộ tự động từ cột C4:C của Google Sheet.</p>
              </div>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  className="btn"
                  disabled={saving}
                  onClick={() => void syncFromSheetC4()}
                >
                  Đồng bộ &amp; Tự gán từ Sheet (C4:C)
                </button>
                <button type="button" className="btn primary" onClick={openAssignModal}>
                  Gán / Gỡ hàng loạt
                </button>
              </div>
            </div>

            <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
              <input
                type="search"
                placeholder="Tìm theo ID TKQC hoặc tên TKQC..."
                value={accountQuery}
                onChange={(e) => setAccountQuery(e.target.value)}
                className="w-full max-w-sm rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm dark:border-slate-700 dark:bg-slate-900"
              />
              <div className="flex flex-wrap gap-1.5">
                {(
                  [
                    { key: "ALL", label: `Tất cả (${accountCounts.total})` },
                    { key: "LIVE", label: `LIVE (${accountCounts.live})` },
                    { key: "WARNING", label: `Cảnh báo (${accountCounts.warning})` },
                    { key: "DIE", label: `DIE (${accountCounts.die})` },
                  ] as const
                ).map((item) => (
                  <button
                    key={item.key}
                    type="button"
                    onClick={() => setStatusFilter(item.key)}
                    className={`rounded-full px-3 py-1 text-xs font-bold transition ${
                      statusFilter === item.key
                        ? "bg-slate-900 text-white dark:bg-slate-100 dark:text-slate-900"
                        : "border border-slate-300 bg-slate-100 text-slate-700 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
                    }`}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
            </div>

            {filteredAssignedAccounts.length === 0 ? (
              <p className="py-6 text-center text-sm text-slate-500">
                {assignedAccounts.length === 0
                  ? "Khách hàng này chưa được gán TKQC nào."
                  : "Không có TKQC phù hợp bộ lọc."}
              </p>
            ) : (
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>ID TKQC</th>
                      <th>Tên tài khoản</th>
                      <th>Trạng thái</th>
                      <th className="text-right">Chi tiêu lũy kế</th>
                      <th className="text-right">Số dư / Ngưỡng</th>
                      <th>Thao tác</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredAssignedAccounts.map((acc) => {
                      const dot = (acc.status_dot || "UNKNOWN").toUpperCase();
                      const pillClass = dot === "LIVE" ? "good" : dot === "DIE" ? "bad" : "warn";
                      return (
                        <tr key={acc.act_id}>
                          <td className="mono tabular-nums">{plainAccountId(acc.act_id)}</td>
                          <td>
                            <strong>{acc.name}</strong>
                          </td>
                          <td>
                            <span className={`pill ${pillClass}`}>{dot}</span>
                          </td>
                          <td className="mono text-right font-bold text-[#0070f3] tabular-nums">
                            {moneyText(acc.total_spend, acc.currency)}
                          </td>
                          <td className="mono text-right tabular-nums">
                            {moneyText(acc.balance, acc.currency)}
                          </td>
                          <td>
                            <button
                              type="button"
                              className="btn danger"
                              disabled={saving}
                              onClick={() => void unassignAccount(acc.act_id)}
                            >
                              Gỡ
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          {report.campaigns.length === 0 && report.accounts_history.length === 0 ? (
            <p className="rounded-xl border border-slate-200 bg-slate-50 px-4 py-3 text-xs font-medium text-slate-500 dark:border-slate-800 dark:bg-slate-900/50">
              Chưa có chiến dịch và lịch sử gán TKQC nào được ghi nhận.
            </p>
          ) : (
            <details className="rounded-xl border border-slate-300 bg-white p-4 dark:border-slate-700 dark:bg-slate-900">
              <summary className="cursor-pointer text-sm font-bold">
                Chiến dịch ({report.campaigns.length}) &amp; Lịch sử gán TKQC ({report.accounts_history.length})
              </summary>
              <div className="mt-4 space-y-4">
                {report.campaigns.length > 0 && (
                  <div className="table-scroll">
                    <table>
                      <thead>
                        <tr>
                          <th>Campaign ID</th>
                          <th>Tên</th>
                          <th>Nhận diện</th>
                          <th>Kỳ</th>
                          <th>Meta</th>
                        </tr>
                      </thead>
                      <tbody>
                        {report.campaigns.map((cmp) => (
                          <tr key={cmp.meta_campaign_id}>
                            <td className="mono tabular-nums">{cmp.meta_campaign_id}</td>
                            <td>{cmp.name}</td>
                            <td>{cmp.recognition_status ?? "—"}</td>
                            <td className="tabular-nums">
                              {cmp.report_period_start ?? "—"} → {cmp.report_period_end ?? "—"}
                            </td>
                            <td>{cmp.meta_status ?? "—"}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}

                {report.accounts_history.length > 0 && (
                  <div className="table-scroll">
                    <table>
                      <thead>
                        <tr>
                          <th>Account</th>
                          <th>Trạng thái</th>
                          <th>Từ</th>
                          <th>Đến</th>
                        </tr>
                      </thead>
                      <tbody>
                        {report.accounts_history.map((h, i) => (
                          <tr key={`${h.ad_account_meta_id}-${i}`}>
                            <td className="mono tabular-nums">{h.ad_account_meta_id ?? "—"}</td>
                            <td>{h.status ?? "—"}</td>
                            <td className="tabular-nums">{h.valid_from ?? "—"}</td>
                            <td className="tabular-nums">{h.valid_to ?? "hiện tại"}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </details>
          )}
        </div>
      )}

      {/* TAB 2: Công nợ & Google Sheet */}
      {activeTab === "finance" && (
        <div className="space-y-5">
          <section className="panel">
            <div className="panel-heading">
              <div>
                <h2 className="text-lg font-extrabold">Đối soát Sheet Khách ↔ Meta CRM &amp; Backup Nội bộ</h2>
                <p className="text-xs">
                  So sánh chi tiêu Sheet gửi khách với Meta CRM theo từng ID TKQC và backup an toàn vào Sheet Nội bộ (giữ nguyên ô công thức =).
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <input
                  type="month"
                  aria-label="Tháng đối soát"
                  value={selectedMonth}
                  onChange={(e) => { if (e.target.value) setSelectedMonth(e.target.value); }}
                  className="rounded-md border border-slate-300 px-2.5 py-1.5 text-xs font-semibold dark:border-slate-700 dark:bg-slate-800"
                />
                <button
                  type="button"
                  className="btn primary"
                  disabled={reconcileBusy}
                  onClick={async () => {
                    if (!id || reconcileBusy) return;
                    setReconcileBusy(true);
                    setReconcileMsg(null);
                    try {
                      const res = await postJson<{
                        written_count: number;
                        skipped_unchanged: number;
                        item?: { status?: string; reason?: string; preserved_formula_cells?: string[] };
                      }>(`/customers/${id}/reconcile-and-backup`, { dry_run: false, period: selectedMonth });
                      const st = res.item?.status || "DONE";
                      const fCount = res.item?.preserved_formula_cells?.length || 0;
                      setReconcileMsg(
                        res.item?.reason ||
                          `Đã đối soát & backup tháng ${selectedMonth} (${st}${fCount ? `, giữ nguyên ${fCount} ô công thức` : ""}).`
                      );
                      await loadAll();
                    } catch (err) {
                      setReconcileMsg(err instanceof Error ? err.message : "Không thể đối soát & backup.");
                    } finally {
                      setReconcileBusy(false);
                    }
                  }}
                >
                  {reconcileBusy ? "Đang đối soát…" : "↻ Đối soát & Backup ngay"}
                </button>
              </div>
            </div>
            {reconcileMsg && (
              <div className="mb-3 rounded-lg border border-sky-200 bg-sky-50 px-3 py-2 text-xs font-semibold text-sky-900 dark:border-sky-800 dark:bg-sky-950/40 dark:text-sky-200">
                {reconcileMsg}
              </div>
            )}
            {report.spend_reconciliation && (
              <div className="space-y-3">
                <div className="grid grid-cols-1 gap-3 md:grid-cols-4">
                  <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-700">
                    <div className="text-xs font-bold uppercase text-slate-500">TKQC gán CRM / Sheet</div>
                    <div className="mt-1 text-base font-extrabold tabular-nums">
                      {report.spend_reconciliation.crm_account_count ?? 0} / {report.spend_reconciliation.sheet_account_count ?? 0} TKQC
                    </div>
                  </div>
                  <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-700">
                    <div className="text-xs font-bold uppercase text-slate-500">Trên Meta vs Trên Sheet</div>
                    <div className="mt-1 text-sm font-extrabold tabular-nums">
                      {formatMoney(convertAmount(report.spend_reconciliation.meta_spend_vnd ?? report.spend_reconciliation.meta_spend, "VND", displayCurrency, fxRates), displayCurrency)}
                      {" / "}
                      {(report.spend_reconciliation.sheet_spend_vnd ?? report.spend_reconciliation.sheet_spend) !== null
                        ? formatMoney(convertAmount(report.spend_reconciliation.sheet_spend_vnd ?? report.spend_reconciliation.sheet_spend, "VND", displayCurrency, fxRates), displayCurrency)
                        : "Chưa có số"}
                    </div>
                  </div>
                  <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-700">
                    <div className="text-xs font-bold uppercase text-slate-500">Số TKQC bị lệch</div>
                    <div className={`mt-1 text-base font-extrabold tabular-nums ${(report.spend_reconciliation.mismatched_accounts_count ?? 0) > 0 ? "text-rose-600" : "text-emerald-600"}`}>
                      {report.spend_reconciliation.mismatched_accounts_count ?? 0} TKQC
                    </div>
                  </div>
                  <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-700">
                    <div className="text-xs font-bold uppercase text-slate-500">Tổng lệch tuyệt đối</div>
                    <div className={`mt-1 text-base font-extrabold tabular-nums ${Number(report.spend_reconciliation.abs_discrepancy_vnd ?? report.spend_reconciliation.abs_discrepancy ?? 0) > 0 ? "text-rose-600" : "text-emerald-600"}`}>
                      {formatMoney(convertAmount(report.spend_reconciliation.abs_discrepancy_vnd ?? report.spend_reconciliation.abs_discrepancy ?? 0, "VND", displayCurrency, fxRates), displayCurrency)}
                    </div>
                  </div>
                </div>
                {report.spend_reconciliation.accounts.length > 0 && (
                  <div className="table-scroll">
                    <table>
                      <thead>
                        <tr>
                          <th>ID TKQC &amp; Tên</th>
                          <th>Có trên C4:C</th>
                          <th className="text-right">Trên Meta ({displayCurrency})</th>
                          <th className="text-right">Trên Sheet ({displayCurrency})</th>
                          <th className="text-right">Chênh lệch (+/-)</th>
                          <th>Kết luận</th>
                        </tr>
                      </thead>
                      <tbody>
                        {report.spend_reconciliation.accounts.map((acc) => {
                          const reason = acc.reason || "MATCHED";
                          const metaVnd = acc.meta_spend_vnd ?? acc.meta_spend;
                          const sheetVnd = acc.sheet_row_spend_vnd ?? acc.sheet_row_spend;
                          const diffVnd = Number(acc.diff_vnd ?? acc.diff ?? 0);
                          const reasonLabel =
                            reason === "INACTIVE_IN_MONTH" ? "Không dùng tháng này (0 đ)" :
                            reason === "MISSING_ON_SHEET" ? "Thiếu ID trên Sheet" :
                            reason === "SHEET_UNDER" ? "Sheet nhập thiếu" :
                            reason === "SHEET_OVER" ? "Sheet nhập thừa" :
                            reason === "MISSING_IN_CRM" ? "Thiếu trên CRM" :
                            "Khớp";
                          const isMismatch = reason !== "MATCHED" && reason !== "INACTIVE_IN_MONTH";
                          return (
                            <tr key={acc.act_id}>
                              <td>
                                <div className="mono font-semibold">{plainAccountId(acc.act_id)}</div>
                                <small className="table-muted">{acc.name}</small>
                              </td>
                              <td>{acc.in_c4 ? "✓ Có" : reason === "INACTIVE_IN_MONTH" ? "— Không dùng" : "✕ Thiếu"}</td>
                              <td className="mono text-right tabular-nums">
                                {formatMoney(convertAmount(metaVnd, "VND", displayCurrency, fxRates), displayCurrency)}
                                {acc.meta_spend_native && acc.currency && acc.currency.toUpperCase() !== "VND" ? (
                                  <div className="text-[11px] font-normal text-slate-400">
                                    ({moneyText(acc.meta_spend_native, acc.currency)})
                                  </div>
                                ) : null}
                              </td>
                              <td className="mono text-right tabular-nums">
                                {sheetVnd !== null ? formatMoney(convertAmount(sheetVnd, "VND", displayCurrency, fxRates), displayCurrency) : "—"}
                              </td>
                              <td className={`mono text-right font-bold tabular-nums ${isMismatch ? "text-rose-600" : ""}`}>
                                {diffVnd > 0 ? "+" : ""}{formatMoney(convertAmount(diffVnd, "VND", displayCurrency, fxRates), displayCurrency)}
                              </td>
                              <td>
                                {reason === "INACTIVE_IN_MONTH" ? (
                                  <span className="inline-flex items-center rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-semibold text-slate-500 dark:bg-slate-800 dark:text-slate-400">
                                    {reasonLabel}
                                  </span>
                                ) : (
                                  <span className={`pill ${reason === "MATCHED" ? "good" : "warn"}`}>
                                    {reason === "MATCHED" ? `✅ ${reasonLabel}` : `⚠️ ${reasonLabel}`}
                                  </span>
                                )}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )}
          </section>

          <CustomerSheets customerId={c.id} />
          <CustomerYearSummary customerId={c.id} singleCustomerMode />

          <section className="panel">
            <div className="panel-heading">
              <div>
                <h2 className="text-lg font-extrabold">Nạp USDT (Matched)</h2>
                <p className="text-xs">Đơn vị riêng, không trộn với phí dịch vụ.</p>
              </div>
            </div>
            {report.deposits_usdt.length === 0 ? (
              <p className="text-sm text-slate-500">Chưa có giao dịch MATCHED.</p>
            ) : (
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Tx Hash</th>
                      <th className="text-right">Số lượng</th>
                      <th>Thời gian</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.deposits_usdt.map((d) => (
                      <tr key={d.tx_hash}>
                        <td className="mono tabular-nums">{d.tx_hash}</td>
                        <td className="mono text-right font-bold tabular-nums">
                          {d.amount} {d.currency}
                        </td>
                        <td className="tabular-nums">{d.occurred_at ?? "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="panel">
            <div className="panel-heading">
              <div>
                <h2 className="text-lg font-extrabold">Chi tiêu theo ngày</h2>
                <p className="text-xs">Cột chính tính theo USD; tiền tệ khác hiển thị riêng.</p>
              </div>
            </div>
            {report.daily_spend.rows.length === 0 ? (
              <p className="text-sm text-slate-500">Chưa có dữ liệu chi tiêu theo ngày.</p>
            ) : (
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>Ngày</th>
                      <th className="text-right">Meta</th>
                      <th className="text-right">Manual</th>
                      <th className="text-right">Phí</th>
                      <th className="text-right">Billing</th>
                      <th>Nguồn</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.daily_spend.rows.map((row) => (
                      <tr key={row.business_date}>
                        <td className="tabular-nums">{row.business_date}</td>
                        <td className="mono text-right tabular-nums">{row.meta_spend ?? "—"}</td>
                        <td className="mono text-right tabular-nums">{row.manual_spend ?? "—"}</td>
                        <td className="mono text-right tabular-nums">{row.fee ?? "—"}</td>
                        <td className="mono text-right font-bold tabular-nums">{row.billing_total ?? "—"}</td>
                        <td>{row.meta_source}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          {report.account_summary_by_day.length === 0 ? (
            <p className="rounded-xl border border-slate-200 bg-slate-50 px-4 py-3 text-xs font-medium text-slate-500 dark:border-slate-800 dark:bg-slate-900/50">
              Chưa có dữ liệu đối chiếu chi tiết theo ngày.
            </p>
          ) : (
            <details className="rounded-xl border border-slate-300 bg-white p-4 dark:border-slate-700 dark:bg-slate-900">
              <summary className="cursor-pointer text-sm font-bold">
                Đối chiếu chi tiết theo account + ngày ({report.account_summary_by_day.length} dòng)
              </summary>
              <div className="table-scroll mt-3">
                <table>
                  <thead>
                    <tr>
                      <th>Ngày</th>
                      <th>Account</th>
                      <th>Đơn vị</th>
                      <th className="text-right">Quan sát</th>
                      <th className="text-right">Baseline</th>
                      <th className="text-right">Chênh lệch</th>
                      <th>Kết luận</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.account_summary_by_day.map((row, idx) => (
                      <tr key={`${row.business_date}-${row.ad_account_meta_id}-${idx}`}>
                        <td className="tabular-nums">{row.business_date}</td>
                        <td className="mono tabular-nums">{row.ad_account_meta_id}</td>
                        <td>{row.currency}</td>
                        <td className="mono text-right tabular-nums">{row.total_observed ?? "—"}</td>
                        <td className="mono text-right tabular-nums">{row.total_sheet ?? "—"}</td>
                        <td className="mono text-right tabular-nums">{row.delta_account_day ?? "—"}</td>
                        <td>
                          <strong>{row.match_status ?? "—"}</strong>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          )}
        </div>
      )}

      {/* TAB 3: Cấu hình & Ghi chú */}
      {activeTab === "settings" && (
        <div className="space-y-5">
          <section className="panel">
            <div className="panel-heading">
              <div>
                <h2 className="text-lg font-extrabold">Cấu hình Telegram &amp; Google Sheets</h2>
                <p className="text-xs">Thông tin liên kết bot và lịch đồng bộ riêng của khách.</p>
              </div>
              <div className="flex gap-2">
                {approvalStatus === "PENDING" && (
                  <button type="button" className="btn" disabled={saving} onClick={() => void approveSheetSync()}>
                    Phê duyệt lịch Sheets
                  </button>
                )}
                <button type="button" className="btn primary" onClick={openEditProfile}>
                  Chỉnh sửa cấu hình
                </button>
              </div>
            </div>
            <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
              <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-700">
                <div className="text-xs font-bold uppercase text-slate-500">Telegram</div>
                <div className="mt-1 font-semibold">
                  {tgUsername ? `@${tgUsername}` : "Chưa có username"}
                </div>
                <div className="font-mono text-xs text-slate-500 tabular-nums">
                  Chat ID: {tgChatId || "Chưa gắn"}
                </div>
              </div>
              <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-700">
                <div className="text-xs font-bold uppercase text-slate-500">Google Sheets</div>
                <div className="mt-1 font-semibold">{profile?.sheet_tab_name || "Chưa cấu hình tab"}</div>
                <div className="text-xs text-slate-500 tabular-nums">
                  Giờ đồng bộ: {profile?.sync_time || "Chưa đặt"} · {approvalStatus || "Chưa duyệt"}
                </div>
              </div>
              <div className="rounded-lg border border-slate-200 p-3 dark:border-slate-700">
                <div className="text-xs font-bold uppercase text-slate-500">Phí dịch vụ</div>
                <div className="mt-1 font-semibold tabular-nums">Phí dịch vụ: {feePct}</div>
                <div className="text-xs text-slate-500">
                  Tính riêng trên chi tiêu, không gộp vào Meta.
                </div>
              </div>
            </div>
            <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-2">
              <div className="rounded-lg border border-sky-200 bg-sky-50/40 p-3.5 dark:border-sky-800 dark:bg-sky-950/20">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-bold uppercase text-sky-700 dark:text-sky-300">Link Sheet Nội bộ (Admin Backup)</span>
                  {(profile?.internal_sheet_url || report?.customer?.internal_sheet_url) && (
                    <a
                      href={(profile?.internal_sheet_url || report?.customer?.internal_sheet_url) ?? "#"}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="text-xs font-semibold text-sky-700 hover:underline dark:text-sky-300"
                    >
                      Mở Sheet Nội bộ ↗
                    </a>
                  )}
                </div>
                <div className="mt-1 text-xs font-semibold">
                  Tab: {profile?.internal_sheet_tab_name || report?.customer?.internal_sheet_tab_name || "Chưa khớp tab"}
                </div>
                <div className="mt-0.5 truncate font-mono text-[11px] text-slate-500">
                  {profile?.internal_sheet_url || report?.customer?.internal_sheet_url || "Chưa gắn link (bấm Tự đồng bộ Link Sheet Nội bộ ở /customers)"}
                </div>
              </div>
              <div className="rounded-lg border border-emerald-200 bg-emerald-50/40 p-3.5 dark:border-emerald-800 dark:bg-emerald-950/20">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-bold uppercase text-emerald-700 dark:text-emerald-300">Link Sheet Khách hàng (Public/Team)</span>
                  {(profile?.public_sheet_url || report?.customer?.public_sheet_url) && (
                    <a
                      href={(profile?.public_sheet_url || report?.customer?.public_sheet_url) ?? "#"}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="text-xs font-semibold text-emerald-700 hover:underline dark:text-emerald-300"
                    >
                      Mở Sheet Khách ↗
                    </a>
                  )}
                </div>
                <div className="mt-1 truncate font-mono text-[11px] text-slate-500">
                  {profile?.public_sheet_url || report?.customer?.public_sheet_url || "Chưa gắn link Sheet Khách / Team"}
                </div>
              </div>
            </div>
            <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-2">
              <div className="rounded-lg border border-slate-200 p-4 dark:border-slate-700">
                <div className="text-xs font-bold uppercase text-slate-500">Ngưỡng nhắc nạp tiền (VNĐ)</div>
                <p className="mt-1 text-xs text-slate-500">
                  Tự động cảnh báo qua Telegram cho khách &amp; Admin khi số dư thực tế (đã trừ tiền trôi Meta) ≤ ngưỡng này (mặc định ≤ 0 đ).
                </p>
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  <input
                    type="number"
                    min="0"
                    step="1000"
                    placeholder="VD: 1000000"
                    className="w-48 rounded-md border border-slate-300 px-3 py-1.5 text-sm tabular-nums dark:border-slate-700 dark:bg-slate-800"
                    value={thresholdInput}
                    onChange={(e) => setThresholdInput(e.target.value)}
                  />
                  <button
                    type="button"
                    className="btn primary"
                    disabled={thresholdSaving}
                    onClick={async () => {
                      if (!id) return;
                      setThresholdSaving(true);
                      try {
                        await postJson(`/customers/${id}/budget-alert`, {
                          threshold_vnd: thresholdInput.trim() ? Number(thresholdInput.trim()) : null,
                        });
                        await loadAll();
                      } finally {
                        setThresholdSaving(false);
                      }
                    }}
                  >
                    {thresholdSaving ? "Đang lưu…" : "Lưu ngưỡng"}
                  </button>
                  <button
                    type="button"
                    className="btn"
                    disabled={thresholdSaving}
                    onClick={async () => {
                      if (!id) return;
                      setThresholdSaving(true);
                      try {
                        await postJson(`/customers/${id}/budget-alert`, { threshold_vnd: null });
                        setThresholdInput("");
                        await loadAll();
                      } finally {
                        setThresholdSaving(false);
                      }
                    }}
                  >
                    Xóa ngưỡng
                  </button>
                </div>
              </div>
              <div className="rounded-lg border border-slate-200 p-4 dark:border-slate-700">
                <div className="text-xs font-bold uppercase text-slate-500">Khung giờ set ads quen thuộc</div>
                <div className="mt-1 text-sm font-semibold">
                  {report.ad_habit_profile?.usual_hours_summary || "Chưa đủ dữ liệu"}
                </div>
                <div className="mt-1 text-xs text-slate-500">
                  Đã học từ {report.ad_habit_profile?.sample_count ?? 0} chiến dịch
                  {report.ad_habit_profile?.known_name_tokens?.length
                    ? ` · Từ khóa quen: ${report.ad_habit_profile.known_name_tokens.slice(0, 8).join(", ")}`
                    : ""}
                </div>
              </div>
            </div>
          </section>

          <section className="rounded-xl border border-slate-800 bg-[#111827] p-5 text-gray-100">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <strong className="text-base text-white">Phân Quyền Multi-BM &amp; Bộ Nhớ Định Tuyến</strong>
                <span
                  className={`rounded-full px-2.5 py-0.5 text-xs font-bold ${
                    bmPref?.is_configured
                      ? "bg-emerald-500/20 text-emerald-300"
                      : "bg-amber-500/20 text-amber-300"
                  }`}
                >
                  {bmPref?.is_configured ? "Đã ghi nhớ" : "Chưa thiết lập"}
                </span>
              </div>
              <button
                type="button"
                onClick={() => setShowBmModal(true)}
                className="rounded-lg bg-purple-600 px-3.5 py-1.5 text-xs font-bold text-white hover:bg-purple-700"
              >
                Chỉnh Sửa Phân Quyền (1-Click)
              </button>
            </div>
            <div className="grid grid-cols-1 gap-3 rounded-lg bg-[#1A2234] p-3 text-xs sm:grid-cols-3">
              <div>
                <span className="block text-[11px] text-gray-400">BM Chỉ Định</span>
                <strong className="text-sm text-purple-300">
                  {bmPref?.bm_full_name || bmPref?.bm_name || "BM 1 (Mặc định)"}
                </strong>
              </div>
              <div>
                <span className="block text-[11px] text-gray-400">Vai Trò BM</span>
                <strong className="text-sm text-blue-300">
                  {bmPref?.bm_role_label || "Nhân viên (EMPLOYEE)"}
                </strong>
              </div>
              <div>
                <span className="block text-[11px] text-gray-400">Quyền Hạn TKQC</span>
                <strong className="text-sm text-emerald-300">
                  {bmPref?.ad_account_access_label || "Truy cập đầy đủ (FULL)"}
                </strong>
              </div>
            </div>
          </section>
        </div>
      )}

      {/* Modal: Chỉnh sửa hồ sơ */}
      {showEditModal && (
        <Modal title="Chỉnh sửa hồ sơ khách hàng" onClose={() => { if (!saving) setShowEditModal(false); }}>
          <form className="admin-form" onSubmit={(e) => void saveEditProfile(e)}>
            <label>
              Tên khách hàng
              <input required maxLength={255} value={editName} onChange={(e) => setEditName(e.target.value)} />
            </label>
            <div className="form-grid">
              <label>
                Username Telegram
                <input maxLength={64} placeholder="@khachhang" value={editTgUser} onChange={(e) => setEditTgUser(e.target.value)} />
              </label>
              <label>
                Telegram Chat ID
                <input maxLength={64} value={editTgChat} onChange={(e) => setEditTgChat(e.target.value)} />
              </label>
            </div>
            <div className="space-y-2">
              {editExtraTelegrams.map((item, idx) => (
                <div key={idx} className="flex flex-wrap items-center gap-2">
                  <input
                    maxLength={64}
                    placeholder="@username phụ"
                    value={item.username}
                    onChange={(e) => setEditExtraTelegrams((prev) => prev.map((x, i) => (i === idx ? { ...x, username: e.target.value } : x)))}
                    className="flex-1 min-w-[140px]"
                  />
                  <input
                    maxLength={64}
                    placeholder="Chat ID phụ"
                    value={item.chat_id}
                    onChange={(e) => setEditExtraTelegrams((prev) => prev.map((x, i) => (i === idx ? { ...x, chat_id: e.target.value } : x)))}
                    className="flex-1 min-w-[140px]"
                  />
                  <button
                    type="button"
                    className="btn danger"
                    onClick={() => setEditExtraTelegrams((prev) => prev.filter((_, i) => i !== idx))}
                  >
                    Xóa
                  </button>
                </div>
              ))}
              <button
                type="button"
                className="btn"
                onClick={() => setEditExtraTelegrams((prev) => [...prev, { chat_id: "", username: "" }])}
              >
                + Thêm Telegram
              </button>
            </div>
            <div className="form-grid">
              <label>
                Phí dịch vụ mặc định (%)
                <input required type="number" min="0" max="100" step="0.01" value={editFee} onChange={(e) => setEditFee(e.target.value)} />
              </label>
              <label>
                Phí riêng tháng {selectedMonth} (%)
                <input required type="number" min="0" max="100" step="0.01" value={editMonthlyFee} onChange={(e) => setEditMonthlyFee(e.target.value)} />
              </label>
            </div>
            <label>
              URL Google Sheets
              <input type="url" maxLength={1024} value={editSheetUrl} onChange={(e) => setEditSheetUrl(e.target.value)} />
            </label>
            <div className="form-grid">
              <label>
                Tên tab Sheets
                <input maxLength={255} value={editSheetTab} onChange={(e) => setEditSheetTab(e.target.value)} />
              </label>
              <label>
                Giờ đồng bộ
                <input type="time" step="60" value={editSyncTime} onChange={(e) => setEditSyncTime(e.target.value)} />
              </label>
            </div>
            <label>
              <span className="flex items-center justify-between gap-2">
                <span>Link Sheet Nội bộ (Admin Backup)</span>
                {editInternalSheetUrl && (
                  <a href={editInternalSheetUrl} target="_blank" rel="noopener noreferrer" className="text-xs text-sky-600 hover:underline">
                    Mở ↗
                  </a>
                )}
              </span>
              <input type="url" maxLength={1024} placeholder="https://docs.google.com/spreadsheets/d/...#gid=..." value={editInternalSheetUrl} onChange={(e) => setEditInternalSheetUrl(e.target.value)} />
            </label>
            <label>
              <span className="flex items-center justify-between gap-2">
                <span>Link Sheet Khách hàng (Public/Team)</span>
                {editPublicSheetUrl && (
                  <a href={editPublicSheetUrl} target="_blank" rel="noopener noreferrer" className="text-xs text-emerald-600 hover:underline">
                    Mở ↗
                  </a>
                )}
              </span>
              <input type="url" maxLength={1024} placeholder="https://docs.google.com/spreadsheets/d/...#gid=..." value={editPublicSheetUrl} onChange={(e) => setEditPublicSheetUrl(e.target.value)} />
            </label>
            <ErrorNotice message={modalError} />
            <div className="form-footer">
              <button type="button" className="btn" disabled={saving} onClick={() => setShowEditModal(false)}>
                Hủy
              </button>
              <button type="submit" className="btn primary" disabled={saving}>
                {saving ? "Đang lưu…" : "Lưu thay đổi"}
              </button>
            </div>
          </form>
        </Modal>
      )}

      {/* Modal: Gán / gỡ TKQC */}
      {showAssignModal && (
        <Modal title="Gán / gỡ TKQC cho khách hàng" onClose={() => { if (!saving) setShowAssignModal(false); }}>
          <form className="admin-form" onSubmit={(e) => void saveAssignAccounts(e)}>
            <label>
              Tìm TKQC
              <input
                type="search"
                placeholder="Tìm theo tên hoặc ID TKQC..."
                value={assignSearch}
                onChange={(e) => setAssignSearch(e.target.value)}
              />
            </label>
            <label>
              Danh sách TKQC (giữ Ctrl/Cmd để chọn nhiều)
              <select
                multiple
                size={8}
                value={assignSelection}
                disabled={saving}
                onChange={(e) => {
                  const visibleIds = new Set(visibleAssignModalAccounts.map((a) => a.act_id));
                  const hidden = assignSelection.filter((x) => !visibleIds.has(x));
                  const picked = [...e.currentTarget.selectedOptions].map((o) => o.value);
                  setAssignSelection([...hidden, ...picked]);
                }}
              >
                {visibleAssignModalAccounts.map((acc) => {
                  const cleanId = acc.act_id.replace(/^act_/, "");
                  const isSuggested = suggestedIdSet.has(cleanId);
                  return (
                    <option key={acc.act_id} value={acc.act_id}>
                      {isSuggested ? "✨ Có trên Sheet (C4:C) · " : ""}
                      {acc.name} · {cleanId}{" "}
                      {acc.customer_name ? `· ${acc.customer_name}` : "· Chưa gán"}
                    </option>
                  );
                })}
              </select>
              <small>{assignSelection.length} TKQC đã chọn.</small>
            </label>
            <ErrorNotice message={modalError} />
            <div className="form-footer">
              <button type="button" className="btn" disabled={saving} onClick={() => setShowAssignModal(false)}>
                Hủy
              </button>
              <button type="submit" className="btn primary" disabled={saving}>
                {saving ? "Đang lưu…" : "Lưu phân công"}
              </button>
            </div>
          </form>
        </Modal>
      )}

      {/* Modal: Phân quyền Multi-BM */}
      {showBmModal && id && (
        <ClientBMPreferenceModal
          clientId={Number(id)}
          clientName={profile?.name || c.name}
          isOpen={showBmModal}
          onClose={() => setShowBmModal(false)}
          onSaved={() => void loadAll()}
        />
      )}
    </div>
  );
}
