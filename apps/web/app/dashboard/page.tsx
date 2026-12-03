"use client";
import { MetaBillingLink } from "../../components/MetaBillingLink";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Empty, ErrorNotice, Modal, PageHeading } from "../../components/admin-ui";
import { DateRangePicker, todayInHCM } from "../../components/DateRangePicker";
import { SpendChart } from "../../components/spend-chart";
import { PAGE_CACHE_TTL_MS, useUiPreferences } from "../../components/ui-preferences";
import { fetchJson, postJson } from "../../lib/api";
import { isAdminUser, readStoredAuthUser } from "../../lib/rbac";
import { moneyText } from "../../lib/admin-utils.mjs";
import { convertAmount, formatMoney, plainAccountId, sumConvertedAmounts } from "../../lib/currency";
import type { OperationalDashboard } from "../../types/admin";

type FilterKey =
  | "today"
  | "yesterday"
  | "last7"
  | "last14"
  | "last28"
  | "last30"
  | "thisWeek"
  | "lastWeek"
  | "thisMonth"
  | "lastMonth"
  | "max"
  | "custom";
type DateRange = { date_from?: string; date_to?: string };
type AccountTab = "currency" | "all" | "active_spend";
type CommandTab = "all" | "pending" | "completed";

const FILTERS: Array<{ value: FilterKey; label: string }> = [
  { value: "today", label: "Hôm nay" },
  { value: "yesterday", label: "Hôm qua" },
  { value: "last7", label: "7 ngày qua" },
  { value: "last14", label: "14 ngày qua" },
  { value: "last28", label: "28 ngày qua" },
  { value: "last30", label: "30 ngày qua" },
  { value: "thisWeek", label: "Tuần này" },
  { value: "lastWeek", label: "Tuần trước" },
  { value: "thisMonth", label: "Tháng này" },
  { value: "lastMonth", label: "Tháng trước" },
  { value: "max", label: "Tối đa" },
  { value: "custom", label: "Tùy chỉnh" },
];

function todayInVietnam() {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Ho_Chi_Minh",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(new Date());
}

function shiftDate(value: string, days: number) {
  const date = new Date(`${value}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

function rangeFor(filter: FilterKey, customFrom: string, customTo: string): DateRange {
  const today = todayInVietnam();
  if (filter === "max") return {};
  if (filter === "custom") return { date_from: customFrom || today, date_to: customTo || today };
  if (filter === "today") return { date_from: today, date_to: today };
  if (filter === "yesterday") {
    const day = shiftDate(today, -1);
    return { date_from: day, date_to: day };
  }
  const lengths: Partial<Record<FilterKey, number>> = { last7: 7, last14: 14, last28: 28, last30: 30 };
  if (lengths[filter]) return { date_from: shiftDate(today, -(lengths[filter] as number) + 1), date_to: today };
  const current = new Date(`${today}T00:00:00Z`);
  if (filter === "thisWeek" || filter === "lastWeek") {
    const mondayOffset = (current.getUTCDay() + 6) % 7;
    const thisMonday = shiftDate(today, -mondayOffset);
    return filter === "thisWeek"
      ? { date_from: thisMonday, date_to: today }
      : { date_from: shiftDate(thisMonday, -7), date_to: shiftDate(thisMonday, -1) };
  }
  const monthStart = `${today.slice(0, 7)}-01`;
  if (filter === "thisMonth") return { date_from: monthStart, date_to: today };
  const previousEnd = shiftDate(monthStart, -1);
  return { date_from: `${previousEnd.slice(0, 7)}-01`, date_to: previousEnd };
}

function twoDecimals(value: string, currency: string) {
  const match = /^(-?)(\d+)(?:\.(\d+))?$/.exec(value);
  if (!match) return "Chưa có dữ liệu";
  const fraction = (match[3] || "").padEnd(3, "0");
  let minor = BigInt(match[2] + fraction.slice(0, 2));
  if (fraction[2] >= "5") minor += 1n;
  const digits = minor.toString().padStart(3, "0");
  return `${match[1] && minor ? "-" : ""}${digits.slice(0, -2).replace(/\B(?=(\d{3})+(?!\d))/g, ",")}.${digits.slice(-2)} ${currency}`;
}

function KpiCard({
  label,
  value,
  note,
  tone = "emerald",
}: {
  label: string;
  value: ReactNode;
  note?: ReactNode;
  tone?: "emerald" | "rose" | "amber";
}) {
  const toneClass =
    tone === "rose"
      ? "text-[#ef4444]"
      : tone === "amber"
      ? "text-[#f59e0b]"
      : "text-[#0070f3]";
  const borderClass =
    tone === "rose"
      ? "border-rose-300 dark:border-rose-900/60"
      : tone === "amber"
      ? "border-amber-300 dark:border-amber-900/60"
      : "border-slate-300 dark:border-slate-700";
  return (
    <article
      className={`rounded-xl border ${borderClass} bg-white p-4 text-slate-900 shadow-sm dark:bg-slate-900 dark:text-slate-50`}
    >
      <p className="m-0 text-xs font-bold uppercase tracking-wider text-slate-600 dark:text-slate-300">
        {label}
      </p>
      <div className={`mt-2 text-2xl font-black tracking-tight tabular-nums ${toneClass}`}>
        {value}
      </div>
      {note && (
        <div className="mt-1.5 text-xs font-semibold text-slate-600 dark:text-slate-300 tabular-nums">
          {note}
        </div>
      )}
    </article>
  );
}

export default function DashboardPage() {
  const [authUser] = useState(readStoredAuthUser);
  const isAdmin = isAdminUser(authUser);
  const { prefs, displayCurrency, fxRates, updatePreferences, getPageCache, setPageCache } = useUiPreferences();
  const [dateFrom, setDateFrom] = useState<string>(() => prefs.dashboard_date_from || prefs.dashboard_date || todayInHCM());
  const [dateTo, setDateTo] = useState<string>(() => prefs.dashboard_date_to || prefs.dashboard_date || todayInHCM());
  const [filter, setFilter] = useState<FilterKey>("last30");
  const [customFrom, setCustomFrom] = useState(todayInVietnam());
  const [customTo, setCustomTo] = useState(todayInVietnam());
  const [currency, setCurrency] = useState("USD");

  useEffect(() => {
    const nextFrom = prefs.dashboard_date_from || prefs.dashboard_date;
    const nextTo = prefs.dashboard_date_to || prefs.dashboard_date;
    if (nextFrom && nextFrom !== dateFrom) setDateFrom(nextFrom);
    if (nextTo && nextTo !== dateTo) setDateTo(nextTo);
  }, [prefs.dashboard_date, prefs.dashboard_date_from, prefs.dashboard_date_to]);

  useEffect(() => {
    setCurrency(displayCurrency);
  }, [displayCurrency]);
  const [accountTab, setAccountTab] = useState<AccountTab>("currency");
  const [commandTab, setCommandTab] = useState<CommandTab>("all");
  const [searchQuery, setSearchQuery] = useState("");
  const [debtModalOpen, setDebtModalOpen] = useState(false);
  const [debtSearch, setDebtSearch] = useState("");
  const [spendModalOpen, setSpendModalOpen] = useState(false);
  const [spendGroupMode, setSpendGroupMode] = useState<"account" | "customer">("customer");
  const [spendSearch, setSpendSearch] = useState("");

  useEffect(() => {
    if (!debtModalOpen && !spendModalOpen) return;
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = prevOverflow;
    };
  }, [debtModalOpen, spendModalOpen]);
  const [data, setData] = useState<OperationalDashboard | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [lastUpdatedAt, setLastUpdatedAt] = useState<string | null>(null);
  const [replyDrafts, setReplyDrafts] = useState<Record<string, string>>({});
  const [replyBusyId, setReplyBusyId] = useState<number | null>(null);
  const [openReplyKey, setOpenReplyKey] = useState<string | null>(null);
  const [markingRead, setMarkingRead] = useState(false);
  const [pendingBills, setPendingBills] = useState<
    Array<{
      id: number;
      team_name: string | null;
      customer_name: string | null;
      sender_username: string | null;
      caption: string | null;
      txid: string | null;
      created_at: string | null;
    }>
  >([]);
  const [billBusyId, setBillBusyId] = useState<number | null>(null);
  const activeController = useRef<AbortController | null>(null);

  const range = useMemo(() => rangeFor(filter, customFrom, customTo), [filter, customFrom, customTo]);

  const reload = useCallback((force = false) => {
    const cacheKey = `dashboard:${authUser?.id}:${dateFrom}:${dateTo}`;
    const cached = getPageCache<{ dash: OperationalDashboard; bills: typeof pendingBills }>(cacheKey);
    if (cached && !force) {
      setData(cached.data.dash);
      setPendingBills(cached.data.bills);
      setLoading(false);
      return new AbortController();
    }
    activeController.current?.abort();
    const controller = new AbortController();
    activeController.current = controller;
    const query = new URLSearchParams();
    if (dateFrom) query.set("date_from", dateFrom);
    if (dateTo) query.set("date_to", dateTo);
    if (force) query.set("force_refresh", "true");
    if (!cached) setLoading(true);
    setError(null);
    Promise.all([
      fetchJson<OperationalDashboard>(`/dashboard/operational${query.size ? `?${query}` : ""}`, {
        signal: controller.signal,
      }),
      isAdmin ? fetchJson<typeof pendingBills>("/telegram/topup-submissions?status=PENDING&limit=10", {
        signal: controller.signal,
      }).catch(() => [] as typeof pendingBills) : Promise.resolve([] as typeof pendingBills),
    ])
      .then(([res, bills]) => {
        setData(res);
        const safeBills = bills || [];
        setPendingBills(safeBills);
        setPageCache(cacheKey, { dash: res, bills: safeBills });
        setLastUpdatedAt(
          new Intl.DateTimeFormat("vi-VN", {
            timeZone: "Asia/Ho_Chi_Minh",
            hour: "2-digit",
            minute: "2-digit",
            second: "2-digit",
          }).format(new Date())
        );
      })
      .catch((reason: unknown) => {
        if (controller.signal.aborted) return;
        setError(reason instanceof Error ? reason.message : "Không thể tải dashboard vận hành.");
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return controller;
  }, [dateFrom, dateTo, getPageCache, setPageCache, authUser?.id, isAdmin]);

  useEffect(() => {
    const controller = reload();
    return () => controller.abort();
  }, [reload]);

  const initialLoading = loading && !data;
  const refreshing = loading && !!data;
  const metrics = data?.metrics;
  const hasSyncedSpend = Object.keys(metrics?.today_spend_by_currency || {}).length > 0;
  const verified = data?.meta_mode.toLowerCase() === "live" || hasSyncedSpend;

  const currencies = useMemo(
    () => [
      ...new Set([
        "USD",
        "VND",
        ...Object.keys(metrics?.today_spend_by_currency || {}),
        ...Object.keys(metrics?.debt_threshold_by_currency || {}),
        ...(data?.chart.chart_rows.flatMap((row) => Object.keys(row.meta_by_currency)) || []),
      ]),
    ],
    [data?.chart.chart_rows, metrics?.debt_threshold_by_currency, metrics?.today_spend_by_currency]
  );

  const pendingCommands = useMemo(
    () =>
      (data?.commands || []).filter((c) =>
        ["PENDING", "RUNNING", "PROCESSING"].includes(c.status)
      ),
    [data?.commands]
  );

  const filteredAccounts = useMemo(() => {
    const rows = data?.top_accounts || [];
    const q = searchQuery.trim().toLowerCase();
    return rows
      .filter((account) => {
        if (accountTab === "currency" && account.currency !== currency) return false;
        if (accountTab === "active_spend" && Number(account.spend || 0) <= 0) return false;
        if (q) {
          const plainQ = plainAccountId(q);
          const hay = `${plainAccountId(account.act_id)} act_${plainAccountId(account.act_id)} ${account.account_name} ${account.customer_name}`.toLowerCase();
          if (!hay.includes(q) && !hay.includes(plainQ)) return false;
        }
        return true;
      })
      .slice(0, 15);
  }, [accountTab, currency, data?.top_accounts, searchQuery]);

  const filteredCommands = useMemo(() => {
    const rows = data?.commands || [];
    const q = searchQuery.trim().toLowerCase();
    return rows.filter((cmd) => {
      if (commandTab === "pending" && cmd.status === "COMPLETED") return false;
      if (commandTab === "completed" && cmd.status !== "COMPLETED") return false;
      if (q) {
        const hay = `${cmd.command} ${cmd.target_account || ""} ${cmd.status}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [commandTab, data?.commands, searchQuery]);

  const filterLabel = FILTERS.find((item) => item.value === filter)?.label || "Khoảng đã chọn";
  const statusLabel = (status: string) =>
    ({ PENDING: "Chờ xử lý", RUNNING: "Đang xử lý", PROCESSING: "Đang xử lý", COMPLETED: "Hoàn tất" }[status] || status);

  const disabledCount = metrics?.disabled_today ?? 0;
  const warningCount = metrics?.warning_accounts ?? 0;
  const accountHealthTone: "emerald" | "amber" | "rose" =
    disabledCount > 0 ? "rose" : warningCount > 0 ? "amber" : "emerald";
  const hasActionItems =
    disabledCount > 0 || warningCount > 0 || pendingCommands.length > 0 || (!!data && !verified);

  return (
    <>
      {/* Tầng 1: Thanh tiêu đề + Trạng thái đồng bộ + Nút đi nhanh */}
      <PageHeading
        eyebrow="TỔNG QUAN VẬN HÀNH"
        title="Dashboard Ads Business OS"
        description="Số liệu DB-first theo TKQC đang gán cho khách hàng; giữ riêng từng tiền tệ."
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <DateRangePicker
              dateFrom={dateFrom}
              dateTo={dateTo}
              onApply={(next) => {
                setDateFrom(next.dateFrom);
                setDateTo(next.dateTo);
                void updatePreferences({
                  dashboard_date_from: next.dateFrom,
                  dashboard_date_to: next.dateTo,
                  dashboard_date: next.dateTo,
                });
              }}
            />
            {lastUpdatedAt && (
              <span className="rounded-full border border-slate-300 bg-slate-100 px-3 py-1 text-xs font-semibold text-slate-700 tabular-nums dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200">
                Cập nhật: {lastUpdatedAt}
              </span>
            )}
            {refreshing && (
              <span
                className="rounded-full border border-blue-300 bg-blue-50 px-3 py-1 text-xs font-bold text-blue-700 dark:border-blue-800 dark:bg-blue-950/60 dark:text-blue-300"
                role="status"
              >
                Đang cập nhật…
              </span>
            )}
            {isAdmin && <><Link className="btn" href="/adscheck">
              ADS CHECK ↗
            </Link>
            <Link className="btn" href="/sheets">
              Google Sheets ↗
            </Link>
            <Link className="btn" href="/customers/finance">
              Tổng tài chính ↗
            </Link></>}
            <button
              className="btn primary"
              disabled={loading}
              onClick={() => {
                if (!isAdmin) { reload(true); return; }
                void postJson("/dashboard/refresh-live-spend", {})
                  .catch(() => null)
                  .finally(() => { reload(true); });
              }}
            >
              {refreshing ? "↻ Đang cập nhật…" : "↻ Làm mới"}
            </button>
          </div>
        }
      />

      <ErrorNotice message={error} retry={() => reload()} />

      {/* Tầng 2: Hàng KPI lõi (5 thẻ gọn, tabular-nums) */}
      <div className="mb-5 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-5">
        <div
          role="button"
          tabIndex={0}
          onClick={() => setSpendModalOpen(true)}
          onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setSpendModalOpen(true); } }}
          className="cursor-pointer transition hover:opacity-95"
        >
          <KpiCard
            label={
              dateFrom === dateTo
                ? dateFrom === todayInVietnam()
                  ? "Chi tiêu hôm nay"
                  : `Chi tiêu ngày ${dateFrom}`
                : `Chi tiêu (${dateFrom} → ${dateTo})`
            }
            value={
              initialLoading
                ? "—"
                : verified
                ? formatMoney(sumConvertedAmounts(metrics?.today_spend_by_currency, displayCurrency, fxRates), displayCurrency)
                : "Chưa xác minh"
            }
            note={`${displayCurrency} · ${verified ? "Meta Verified" : "Mock/Chưa live"} · Bấm xem chi tiết →`}
            tone={verified ? "emerald" : "amber"}
          />
        </div>
        <div
          role="button"
          tabIndex={0}
          onClick={() => setSpendModalOpen(true)}
          onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setSpendModalOpen(true); } }}
          className="cursor-pointer transition hover:opacity-95"
        >
          <KpiCard
            label={
              dateFrom === dateTo
                ? dateFrom === todayInVietnam()
                  ? "Phí dịch vụ hôm nay"
                  : `Phí dịch vụ ${dateFrom}`
                : "Phí dịch vụ"
            }
            value={
              initialLoading
                ? "—"
                : verified
                ? formatMoney(sumConvertedAmounts(metrics?.fee_by_currency, displayCurrency, fxRates), displayCurrency)
                : "Chưa xác minh"
            }
            note={`Theo tỷ lệ phí từng khách · ${displayCurrency} · Bấm xem chi tiết →`}
          />
        </div>
        <div
          role="button"
          tabIndex={0}
          onClick={() => setDebtModalOpen(true)}
          onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setDebtModalOpen(true); } }}
          className="cursor-pointer transition hover:opacity-95"
        >
          <KpiCard
            label="Dư nợ / Ngưỡng thanh toán"
            value={
              initialLoading ? (
                "—"
              ) : (() => {
                const totalBal = sumConvertedAmounts(metrics?.total_balance_by_currency ?? metrics?.debt_threshold_by_currency, displayCurrency, fxRates);
                const totalThr = sumConvertedAmounts(metrics?.total_threshold_by_currency ?? metrics?.threshold_limit_by_currency, displayCurrency, fxRates);
                const pct = totalThr > 0 ? Math.round((totalBal / totalThr) * 100) : 0;
                return (
                  <div className="space-y-0.5 leading-tight tabular-nums">
                    <div>{formatMoney(totalBal, displayCurrency)}</div>
                    <div className="text-xs font-bold text-slate-600 dark:text-slate-300">
                      Ngưỡng: {formatMoney(totalThr, displayCurrency)} · {pct}%
                    </div>
                  </div>
                );
              })()
            }
            note={`${metrics?.assigned_accounts || 0} TKQC hoạt động · Bấm để xem chi tiết →`}
            tone="amber"
          />
        </div>
        <KpiCard
          label="Tổng quỹ (Binance · PingPong)"
          value={
            initialLoading ? (
              "—"
            ) : (
              <div className="space-y-0.5 text-lg leading-tight">
                <div>{!isAdmin ? "Binance: Ngoài phạm vi" : metrics?.binance_accounts ? twoDecimals(metrics.binance_usdt, "USDT") : "Binance: Chưa nối"}</div>
                <div className="text-base font-bold text-slate-700 dark:text-slate-200">
                  {!isAdmin ? "PingPong: Ngoài phạm vi" : metrics?.pingpong_accounts ? twoDecimals(metrics.pingpong_usd, "USD") : "PingPong: Chưa nối"}
                </div>
              </div>
            )
          }
          note={
            <Link href="/config/wallets" className="hover:underline">
              Quản lý ví & sàn →
            </Link>
          }
          tone={metrics?.binance_accounts || metrics?.pingpong_accounts ? "emerald" : "amber"}
        />
        <KpiCard
          label="TKQC Active / Die hôm nay"
          value={
            initialLoading ? (
              "—"
            ) : (
              <span>
                {metrics?.active_accounts.toLocaleString("vi-VN")}{" "}
                <span className="text-base font-bold text-slate-500">/ {disabledCount} DIE</span>
              </span>
            )
          }
          note={`${warningCount} cảnh báo · ${metrics?.assigned_accounts || 0} đã gán`}
          tone={accountHealthTone}
        />
      </div>

      {/* Tầng 3: Khối "Cần xử lý ngay" (Action Queue) */}
      <section className="mb-5 rounded-xl border border-slate-300 bg-white p-4 shadow-sm dark:border-slate-700 dark:bg-slate-900">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="m-0 text-base font-extrabold uppercase tracking-wide text-slate-900 dark:text-slate-50">
              Cần xử lý ngay (Action Queue)
            </h2>
            <p className="m-0 text-xs font-medium text-slate-600 dark:text-slate-300">
              Tổng hợp cảnh báo TKQC, lệnh Auto Set Camp đang chờ và trạng thái nguồn dữ liệu.
            </p>
          </div>
          <Link href="/operations" className="text-xs font-bold text-[#0070f3] hover:underline">
            Xem đối soát Sheets & công nợ →
          </Link>
        </div>

        {initialLoading ? (
          <p className="m-0 text-sm text-slate-500">Đang kiểm tra hàng đợi xử lý…</p>
        ) : !hasActionItems ? (
          <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-2.5 text-sm font-semibold text-emerald-800 dark:border-emerald-900/60 dark:bg-emerald-950/40 dark:text-emerald-300">
            Hệ thống ổn định — chưa ghi nhận TKQC Die, cảnh báo mới hoặc lệnh tồn đọng.
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-4">
            {disabledCount > 0 && (
              <Link
                href="/accounts"
                className="flex items-center justify-between rounded-lg border border-rose-300 bg-rose-50 px-3.5 py-2.5 text-rose-900 transition hover:bg-rose-100 dark:border-rose-900/70 dark:bg-rose-950/40 dark:text-rose-200"
              >
                <div>
                  <div className="text-xs font-bold uppercase">TKQC mới DIE hôm nay</div>
                  <div className="text-xs opacity-80">Kiểm tra & thay thế tài khoản</div>
                </div>
                <span className="text-xl font-black tabular-nums">{disabledCount}</span>
              </Link>
            )}
            {warningCount > 0 && (
              <Link
                href="/accounts"
                className="flex items-center justify-between rounded-lg border border-amber-300 bg-amber-50 px-3.5 py-2.5 text-amber-900 transition hover:bg-amber-100 dark:border-amber-900/70 dark:bg-amber-950/40 dark:text-amber-200"
              >
                <div>
                  <div className="text-xs font-bold uppercase">TKQC đang cảnh báo</div>
                  <div className="text-xs opacity-80">Rà soát trạng thái thanh toán/hạn mức</div>
                </div>
                <span className="text-xl font-black tabular-nums">{warningCount}</span>
              </Link>
            )}
            {pendingCommands.length > 0 && (
              <Link
                href="/auto-set-camp"
                className="flex items-center justify-between rounded-lg border border-blue-300 bg-blue-50 px-3.5 py-2.5 text-blue-900 transition hover:bg-blue-100 dark:border-blue-900/70 dark:bg-blue-950/40 dark:text-blue-200"
              >
                <div>
                  <div className="text-xs font-bold uppercase">Lệnh Set Camp đang chờ</div>
                  <div className="text-xs opacity-80">Kiểm tra Extension thực thi</div>
                </div>
                <span className="text-xl font-black tabular-nums">{pendingCommands.length}</span>
              </Link>
            )}
            {data && !verified && (
              <Link
                href="/vias"
                className="flex items-center justify-between rounded-lg border border-amber-300 bg-amber-50 px-3.5 py-2.5 text-amber-900 transition hover:bg-amber-100 dark:border-amber-900/70 dark:bg-amber-950/40 dark:text-amber-200"
              >
                <div>
                  <div className="text-xs font-bold uppercase">Nguồn Meta chưa ở chế độ Live</div>
                  <div className="text-xs opacity-80">Kiểm tra token VIA để xác minh chi tiêu</div>
                </div>
                <span className="text-xs font-black uppercase">Kiểm tra →</span>
              </Link>
            )}
          </div>
        )}
      </section>

      {/* Bill chuyển khoản chờ duyệt từ Leader Group */}
      {pendingBills.length > 0 && (
        <section className="mb-5 rounded-xl border border-amber-300 bg-amber-50/60 p-4 shadow-sm dark:border-amber-800 dark:bg-amber-950/30">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <h2 className="m-0 text-base font-extrabold uppercase tracking-wide text-slate-900 dark:text-slate-50">
                Bill chuyển khoản chờ duyệt
              </h2>
              <span className="rounded-full bg-amber-600 px-2.5 py-0.5 text-xs font-bold text-white tabular-nums">
                {pendingBills.length} chờ duyệt
              </span>
            </div>
            <Link href="/teams" className="text-xs font-bold text-[#0070f3] hover:underline">
              Cấu hình Leader Team →
            </Link>
          </div>
          <div className="space-y-2">
            {pendingBills.map((bill) => (
              <div
                key={bill.id}
                className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-amber-200 bg-white p-3 text-xs dark:border-amber-800 dark:bg-slate-900"
              >
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono font-bold">#{bill.id}</span>
                    <strong>{bill.customer_name || "Chưa nhận diện khách"}</strong>
                    {bill.team_name && <span className="pill">{bill.team_name}</span>}
                    {bill.sender_username && <span className="text-slate-500">Leader: @{bill.sender_username}</span>}
                  </div>
                  {bill.caption && <div className="text-slate-700 dark:text-slate-300">{bill.caption}</div>}
                  {bill.txid && <div className="font-mono text-[11px] text-slate-500 break-all">TXID: {bill.txid}</div>}
                </div>
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    className="btn primary"
                    disabled={billBusyId === bill.id}
                    onClick={async () => {
                      setBillBusyId(bill.id);
                      try {
                        await postJson(`/telegram/topup-submissions/${bill.id}/review`, { approve: true });
                        reload();
                      } finally {
                        setBillBusyId(null);
                      }
                    }}
                  >
                    ✅ Xác nhận đã nhận
                  </button>
                  <button
                    type="button"
                    className="btn danger"
                    disabled={billBusyId === bill.id}
                    onClick={async () => {
                      setBillBusyId(bill.id);
                      try {
                        await postJson(`/telegram/topup-submissions/${bill.id}/review`, { approve: false });
                        reload();
                      } finally {
                        setBillBusyId(null);
                      }
                    }}
                  >
                    ❌ Từ chối
                  </button>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      {/* Hộp thư Task từ Khách hàng được chỉ định (Telegram) */}
      <section className="mb-5 rounded-xl border border-slate-300 bg-white p-4 shadow-sm dark:border-slate-700 dark:bg-slate-900">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <h2 className="m-0 text-base font-extrabold uppercase tracking-wide text-slate-900 dark:text-slate-50">
              Task từ Khách hàng (Telegram)
            </h2>
            {(data?.recent_telegram_messages?.unread_count ?? 0) > 0 && (
              <span className="rounded-full bg-rose-600 px-2.5 py-0.5 text-xs font-bold text-white tabular-nums">
                {data?.recent_telegram_messages?.unread_count} chưa xong
              </span>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {(data?.recent_telegram_messages?.unread_count ?? 0) > 0 && (
              <button
                type="button"
                className="btn"
                disabled={!isAdmin || markingRead}
                onClick={async () => {
                  setMarkingRead(true);
                  try {
                    await postJson("/telegram/messages/mark-read", { mark_all: true });
                    reload();
                  } finally {
                    setMarkingRead(false);
                  }
                }}
              >
                {markingRead ? "Đang xử lý…" : "✓ Đã xong tất cả"}
              </button>
            )}
            {isAdmin && <Link href="/telegram" className="text-xs font-bold text-[#0070f3] hover:underline">
              Quản lý Khách giao việc →
            </Link>}
          </div>
        </div>
        {!data?.recent_telegram_messages?.items?.length ? (
          <p className="m-0 text-sm text-slate-500">Chưa có task nào từ khách hàng được chỉ định.</p>
        ) : (
          <div className="max-h-[260px] space-y-2 overflow-y-auto pr-1">
            {data.recent_telegram_messages.items.map((msg) => {
              const draftKey = String(msg.customer_id ?? msg.id);
              const unreadForCust = msg.unread_count ?? (msg.is_read ? 0 : 1);
              const isOpen = openReplyKey === draftKey;
              return (
                <div
                  key={draftKey}
                  className={`rounded-lg border px-3 py-2 ${
                    unreadForCust === 0
                      ? "border-slate-200 bg-slate-50/50 dark:border-slate-800 dark:bg-slate-950/30"
                      : "border-blue-300 bg-blue-50/50 dark:border-blue-800 dark:bg-blue-950/30"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="flex min-w-0 flex-1 items-center gap-2">
                      <strong className="shrink-0 text-slate-900 dark:text-slate-100">
                        {msg.customer_name || "Khách"}
                      </strong>
                      {msg.username && <span className="shrink-0 text-slate-500">@{msg.username}</span>}
                      <span className="min-w-0 flex-1 truncate text-slate-700 dark:text-slate-300" title={msg.text}>
                        · {msg.text}
                      </span>
                    </div>
                    <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                      <span className="text-[11px] text-slate-500 tabular-nums whitespace-nowrap">
                        {msg.created_at
                          ? (() => {
                              const d = new Date(msg.created_at);
                              const hhmm = new Intl.DateTimeFormat("vi-VN", {
                                timeZone: "Asia/Ho_Chi_Minh",
                                hour: "2-digit",
                                minute: "2-digit",
                                hour12: false,
                              }).format(d);
                              const dmy = new Intl.DateTimeFormat("vi-VN", {
                                timeZone: "Asia/Ho_Chi_Minh",
                                day: "2-digit",
                                month: "2-digit",
                                year: "numeric",
                              }).format(d);
                              return `${hhmm} · ${dmy}`;
                            })()
                          : "—"}
                      </span>
                      {unreadForCust > 0 && (
                        <span className="rounded-full bg-blue-600 px-1.5 py-0.5 text-[10px] font-bold text-white tabular-nums">
                          {unreadForCust} mới
                        </span>
                      )}
                      {unreadForCust > 0 && msg.customer_id != null && (
                        <button
                          type="button"
                          className="btn"
                          style={{ padding: "2px 8px", fontSize: 11 }}
                          disabled={!isAdmin || replyBusyId === msg.id}
                          onClick={async () => {
                            setReplyBusyId(msg.id);
                            try {
                              await postJson("/telegram/messages/mark-read", { customer_id: msg.customer_id });
                              reload();
                            } finally {
                              setReplyBusyId(null);
                            }
                          }}
                        >
                          ✓ Đã xong
                        </button>
                      )}
                      <button
                        type="button"
                        className="btn"
                        style={{ padding: "2px 8px", fontSize: 11 }}
                        onClick={() => setOpenReplyKey(isOpen ? null : draftKey)}
                        disabled={!isAdmin}
                      >
                        {isOpen ? "Đóng" : "Trả lời"}
                      </button>
                    </div>
                  </div>
                  {isOpen && (
                    <div className="mt-2 flex flex-wrap items-center gap-2">
                      <input
                        type="text"
                        placeholder="Nhập nội dung trả lời nhanh…"
                        className="min-w-0 w-full flex-1 rounded-md border border-slate-300 px-2.5 py-1 text-xs sm:w-auto dark:border-slate-700 dark:bg-slate-800"
                        value={replyDrafts[draftKey] || ""}
                        onChange={(e) =>
                          setReplyDrafts((prev) => ({ ...prev, [draftKey]: e.target.value }))
                        }
                      />
                      <button
                        type="button"
                        className="btn primary"
                        disabled={replyBusyId === msg.id || !(replyDrafts[draftKey] || "").trim()}
                        onClick={async () => {
                          const text = (replyDrafts[draftKey] || "").trim();
                          if (!text) return;
                          setReplyBusyId(msg.id);
                          try {
                            await postJson("/telegram/messages/reply", {
                              chat_id: msg.chat_id,
                              customer_id: msg.customer_id,
                              text,
                            });
                            setReplyDrafts((prev) => ({ ...prev, [draftKey]: "" }));
                            setOpenReplyKey(null);
                            reload();
                          } finally {
                            setReplyBusyId(null);
                          }
                        }}
                      >
                        {replyBusyId === msg.id ? "Đang gửi…" : "Gửi"}
                      </button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Tầng 4: Biểu đồ & Bảng theo dõi có bộ lọc nhanh */}
      <section className="panel">
        <div className="panel-heading">
          <div>
            <h2 className="text-xl font-extrabold">Biểu đồ chi tiêu Meta & Phí dịch vụ</h2>
            <p className="text-xs font-semibold text-slate-600 dark:text-slate-300">
              Bộ lọc: {filterLabel} · khoảng trống không được xem là 0
            </p>
            <div className="chart-legend">
              <span>
                <i className="legend-dot" style={{ background: "#0070f3" }} />
                Chi tiêu Meta
              </span>
              <span>
                <i className="legend-dot" style={{ background: "#f59e0b" }} />
                Phí dịch vụ
              </span>
            </div>
          </div>
          <div className="page-actions">
            <select aria-label="Tiền tệ biểu đồ" value={currency} onChange={(e) => setCurrency(e.target.value)}>
              {currencies.map((item) => (
                <option key={item}>{item}</option>
              ))}
            </select>
            <select
              aria-label="Khoảng thời gian"
              value={filter}
              onChange={(e) => setFilter(e.target.value as FilterKey)}
            >
              {FILTERS.map((item) => (
                <option key={item.value} value={item.value}>
                  {item.label}
                </option>
              ))}
            </select>
            {filter === "custom" && (
              <>
                <label>
                  Từ ngày
                  <input
                    type="date"
                    value={customFrom}
                    max={customTo}
                    onChange={(e) => setCustomFrom(e.target.value)}
                  />
                </label>
                <label>
                  Đến ngày
                  <input
                    type="date"
                    value={customTo}
                    min={customFrom}
                    onChange={(e) => setCustomTo(e.target.value)}
                  />
                </label>
              </>
            )}
          </div>
        </div>
        <SpendChart data={data?.chart} currency={currency} loading={initialLoading} />
      </section>

      {/* Thanh tìm kiếm nhanh cho 2 bảng theo dõi */}
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <input
          type="search"
          aria-label="Tìm nhanh theo tên khách, ID TKQC hoặc lệnh"
          placeholder="Tìm nhanh theo tên khách, ID TKQC hoặc lệnh..."
          value={searchQuery}
          onChange={(e) => setSearchQuery(e.target.value)}
          className="w-full max-w-md rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-sm text-slate-900 shadow-sm focus:border-[#0070f3] focus:outline-none dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100"
        />
        {searchQuery && (
          <button type="button" className="btn" onClick={() => setSearchQuery("")}>
            Xóa bộ lọc
          </button>
        )}
      </div>

      <div className="dashboard-columns">
        <section className="panel">
          <div className="panel-heading">
            <div>
              <h2 className="text-xl font-extrabold">TKQC chi tiêu hôm nay</h2>
              <p className="text-xs">Chỉ tài khoản đang gán · lọc nhanh theo tiền tệ hoặc chi tiêu</p>
            </div>
            <Link className="btn" href="/accounts">
              Xem tất cả →
            </Link>
          </div>
          <div className="mb-3 flex flex-wrap gap-2 px-1">
            {(
              [
                { key: "currency", label: `Theo ${currency}` },
                { key: "all", label: "Tất cả tiền tệ" },
                { key: "active_spend", label: "Có chi tiêu (>0)" },
              ] as const
            ).map((tab) => (
              <button
                key={tab.key}
                type="button"
                onClick={() => setAccountTab(tab.key)}
                className={`rounded-full px-3 py-1 text-xs font-bold transition ${
                  accountTab === tab.key
                    ? "bg-[#0070f3] text-white"
                    : "border border-slate-300 bg-slate-100 text-slate-700 hover:bg-slate-200 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
          {filteredAccounts.length ? (
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>ID TKQC</th>
                    <th>Tên TK</th>
                    <th>Khách hàng</th>
                    <th className="text-right">Chi tiêu hôm nay</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredAccounts.map((account) => (
                    <tr key={`${account.act_id}-${account.currency}`}>
                      <td className="mono tabular-nums">{plainAccountId(account.act_id)}</td>
                      <td>
                        <strong>{account.account_name}</strong>
                      </td>
                      <td>{account.customer_name}</td>
                      <td className="mono text-right text-base font-extrabold text-[#0070f3] tabular-nums">
                        {formatMoney(convertAmount(account.spend, account.currency, displayCurrency, fxRates), displayCurrency)}
                        {account.currency && account.currency.toUpperCase() !== displayCurrency ? (
                          <div className="text-[11px] font-medium text-slate-400">
                            ({moneyText(account.spend, account.currency)})
                          </div>
                        ) : null}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty
              description={
                initialLoading
                  ? "Đang đọc chi tiêu tài khoản…"
                  : "Không có TKQC phù hợp bộ lọc hiện tại."
              }
            />
          )}
        </section>

        <section className="panel">
          <div className="panel-heading">
            <div>
              <h2 className="text-xl font-extrabold">Hàng đợi chiến dịch</h2>
              <p className="text-xs">Lệnh Auto Set Camp gần nhất</p>
            </div>
            <Link className="btn" href="/auto-set-camp">
              Mở hàng đợi →
            </Link>
          </div>
          <div className="mb-3 flex flex-wrap gap-2 px-1">
            {(
              [
                { key: "all", label: "Tất cả" },
                { key: "pending", label: `Chờ / Đang chạy (${pendingCommands.length})` },
                { key: "completed", label: "Hoàn tất" },
              ] as const
            ).map((tab) => (
              <button
                key={tab.key}
                type="button"
                onClick={() => setCommandTab(tab.key)}
                className={`rounded-full px-3 py-1 text-xs font-bold transition ${
                  commandTab === tab.key
                    ? "bg-[#0070f3] text-white"
                    : "border border-slate-300 bg-slate-100 text-slate-700 hover:bg-slate-200 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200"
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
          {filteredCommands.length ? (
            <div className="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>Lệnh</th>
                    <th>TK đích</th>
                    <th>Trạng thái</th>
                    <th>Thời gian</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredCommands.map((command) => (
                    <tr key={command.id}>
                      <td>
                        <strong>{command.command}</strong>
                        <small className="table-muted tabular-nums">#{command.id}</small>
                      </td>
                      <td className="mono tabular-nums">{command.target_account || "Chưa có"}</td>
                      <td>
                        <span className={`pill ${command.status === "COMPLETED" ? "good" : "warn"}`}>
                          {statusLabel(command.status)}
                        </span>
                      </td>
                      <td className="tabular-nums">
                        {command.created_at
                          ? new Date(command.created_at).toLocaleString("vi-VN", {
                              timeZone: "Asia/Ho_Chi_Minh",
                            })
                          : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <Empty
              description={
                initialLoading
                  ? "Đang đọc hàng đợi…"
                  : "Không có lệnh phù hợp bộ lọc hiện tại."
              }
            />
          )}
        </section>
      </div>

      <div className="quick-links">
        <Link href="/sheets">↗ Nguồn Google Sheets</Link>
        <Link href="/config/wallets">↗ Ví & tài khoản sàn</Link>
        <Link href="/system">↗ Nhật ký hệ thống</Link>
        <Link href="/operations">↗ Tổng quan đối soát chi tiết</Link>
      </div>
      {debtModalOpen && (
        <Modal
          title={`Chi tiết Dư nợ / Ngưỡng ${data?.debt_threshold_accounts?.length ?? metrics?.assigned_accounts ?? 0} TKQC hoạt động`}
          className="admin-modal-wide"
          onClose={() => setDebtModalOpen(false)}
        >
          <div className="flex flex-1 min-h-0 flex-col gap-3 overflow-hidden">
            <input
              type="search"
              placeholder="Tìm theo tên khách, ID TKQC hoặc tên TKQC..."
              value={debtSearch}
              onChange={(e) => setDebtSearch(e.target.value)}
              className="shrink-0 w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs dark:border-slate-700 dark:bg-slate-900"
            />
            <div className="flex-1 min-h-0 overflow-y-auto overscroll-contain">
              <table className="w-full text-xs">
                <thead>
                  <tr>
                    <th className="text-left">Khách hàng</th>
                    <th className="text-left">ID &amp; Tên TKQC</th>
                    <th className="text-right">Dư nợ ({displayCurrency})</th>
                    <th className="text-right">Ngưỡng ({displayCurrency})</th>
                    <th className="text-right">% Chạm</th>
                    <th className="text-left">Thẻ</th>
                  </tr>
                </thead>
                <tbody>
                  {(data?.debt_threshold_accounts || [])
                    .filter((item) => {
                      const q = debtSearch.trim().toLowerCase();
                      if (!q) return true;
                      const plainQ = plainAccountId(q);
                      const hay = `${item.customer_name} ${plainAccountId(item.meta_ad_account_id)} ${item.name}`.toLowerCase();
                      return hay.includes(q) || hay.includes(plainQ);
                    })
                    .map((item) => {
                      const balDisp = convertAmount(item.balance, item.currency, displayCurrency, fxRates);
                      const thrDisp = convertAmount(item.threshold_amount, item.currency, displayCurrency, fxRates);
                      const pct = thrDisp > 0 ? Math.round((balDisp / thrDisp) * 100) : 0;
                      return (
                        <tr key={`${item.meta_ad_account_id}-${item.customer_id}`}>
                          <td>
                            <Link href={`/customers/${item.customer_id}`} className="font-semibold text-sky-600 hover:underline">
                              {item.customer_name}
                            </Link>
                          </td>
                          <td>
                            <div className="mono font-bold">{plainAccountId(item.meta_ad_account_id)}</div>
                            <div className="text-[11px] text-slate-500 truncate max-w-[180px]">{item.name}</div>
                            <MetaBillingLink accountId={item.meta_ad_account_id} />
                          </td>
                          <td className="mono text-right tabular-nums font-bold">{formatMoney(balDisp, displayCurrency)}</td>
                          <td className="mono text-right tabular-nums">{formatMoney(thrDisp, displayCurrency)}</td>
                          <td className={`mono text-right tabular-nums font-bold ${pct >= 80 ? "text-rose-600" : ""}`}>
                            {thrDisp <= 0 && balDisp > 0 ? (
                              <div>
                                <span>—</span>
                                <div className="text-[10px] font-normal text-slate-400">
                                  {item.is_prepay_account ? "Trả trước" : "Chưa lấy được ngưỡng"}
                                </div>
                              </div>
                            ) : (
                              `${pct}%`
                            )}
                          </td>
                          <td className="truncate max-w-[140px]">{item.funding_source_summary || "—"}</td>
                        </tr>
                      );
                    })}
                </tbody>
              </table>
            </div>
          </div>
        </Modal>
      )}
      {spendModalOpen && (
        <Modal
          title={`Chi tiết Chi tiêu (${dateFrom} → ${dateTo})`}
          className="admin-modal-wide"
          onClose={() => setSpendModalOpen(false)}
        >
          <div className="flex flex-1 min-h-0 flex-col gap-3 overflow-hidden">
            <div className="shrink-0 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-1 rounded-lg border border-slate-300 bg-slate-100 p-0.5 dark:border-slate-700 dark:bg-slate-800">
                <button
                  type="button"
                  onClick={() => setSpendGroupMode("customer")}
                  className={`rounded-md px-3 py-1 text-xs font-bold ${
                    spendGroupMode === "customer"
                      ? "bg-[#2563eb] text-white"
                      : "text-slate-700 dark:text-slate-200"
                  }`}
                >
                  Theo Khách hàng
                </button>
                <button
                  type="button"
                  onClick={() => setSpendGroupMode("account")}
                  className={`rounded-md px-3 py-1 text-xs font-bold ${
                    spendGroupMode === "account"
                      ? "bg-[#2563eb] text-white"
                      : "text-slate-700 dark:text-slate-200"
                  }`}
                >
                  Từng TKQC
                </button>
              </div>
              <input
                type="search"
                placeholder="Tìm theo tên khách, ID TKQC hoặc tên TKQC..."
                value={spendSearch}
                onChange={(e) => setSpendSearch(e.target.value)}
                className="min-w-[240px] flex-1 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs dark:border-slate-700 dark:bg-slate-900"
              />
            </div>

            <div className="flex-1 min-h-0 overflow-y-auto overscroll-contain">
              <table className="w-full text-xs">
                <thead>
                  <tr>
                    <th className="text-left">Khách hàng</th>
                    {spendGroupMode === "account" && <th className="text-left">ID &amp; Tên TKQC</th>}
                    <th className="text-right">Chi tiêu Meta ({displayCurrency})</th>
                    <th className="text-right">Phí dịch vụ ({displayCurrency})</th>
                    <th className="text-right">Chi tiêu Sheet ({displayCurrency})</th>
                    <th className="text-right">Chênh lệch ({displayCurrency})</th>
                  </tr>
                </thead>
                <tbody>
                  {(() => {
                    const q = spendSearch.trim().toLowerCase();
                    const plainQ = plainAccountId(q);
                    const rawRows = (data?.spend_breakdown_accounts || []).filter((item) => {
                      if (!q) return true;
                      const hay = `${item.customer_name} ${plainAccountId(item.meta_ad_account_id)} ${item.account_name}`.toLowerCase();
                      return hay.includes(q) || hay.includes(plainQ);
                    });

                    if (spendGroupMode === "customer") {
                      const grouped = new Map<
                        number,
                        {
                          customer_id: number;
                          customer_name: string;
                          account_count: number;
                          spend_vnd: number;
                          fee_vnd: number;
                          sheet_vnd: number | null;
                        }
                      >();
                      for (const item of rawRows) {
                        const cur = grouped.get(item.customer_id) || {
                          customer_id: item.customer_id,
                          customer_name: item.customer_name,
                          account_count: 0,
                          spend_vnd: 0,
                          fee_vnd: 0,
                          sheet_vnd: null,
                        };
                        cur.account_count += 1;
                        cur.spend_vnd += item.spend_vnd ? Number(item.spend_vnd) : convertAmount(item.spend_native, item.currency, "VND", fxRates);
                        cur.fee_vnd += item.service_fee_vnd ? Number(item.service_fee_vnd) : 0;
                        if (item.sheet_spend_vnd !== null) {
                          cur.sheet_vnd = (cur.sheet_vnd ?? 0) + Number(item.sheet_spend_vnd);
                        }
                        grouped.set(item.customer_id, cur);
                      }
                      const list = [...grouped.values()].sort((a, b) => b.spend_vnd - a.spend_vnd);
                      if (!list.length) {
                        return (
                          <tr>
                            <td colSpan={5} className="py-6 text-center text-slate-500">
                              Chưa có dữ liệu chi tiêu trong khoảng ngày đã chọn.
                            </td>
                          </tr>
                        );
                      }
                      return list.map((row) => {
                        const spendDisp = convertAmount(row.spend_vnd, "VND", displayCurrency, fxRates);
                        const feeDisp = convertAmount(row.fee_vnd, "VND", displayCurrency, fxRates);
                        const sheetDisp = row.sheet_vnd !== null ? convertAmount(row.sheet_vnd, "VND", displayCurrency, fxRates) : null;
                        const diffDisp = sheetDisp !== null ? spendDisp - sheetDisp : null;
                        return (
                          <tr key={row.customer_id}>
                            <td>
                              <Link href={`/customers/${row.customer_id}`} className="font-semibold text-sky-600 hover:underline">
                                {row.customer_name}
                              </Link>
                              <div className="text-[11px] text-slate-500">{row.account_count} TKQC</div>
                            </td>
                            <td className="mono text-right tabular-nums font-bold">{formatMoney(spendDisp, displayCurrency)}</td>
                            <td className="mono text-right tabular-nums">{formatMoney(feeDisp, displayCurrency)}</td>
                            <td className="mono text-right tabular-nums">
                              {sheetDisp !== null ? formatMoney(sheetDisp, displayCurrency) : "—"}
                            </td>
                            <td
                              className={`mono text-right tabular-nums font-bold ${
                                diffDisp !== null && Math.abs(diffDisp) > 0
                                  ? "text-rose-600"
                                  : "text-emerald-600"
                              }`}
                            >
                              {diffDisp !== null ? formatMoney(diffDisp, displayCurrency) : "—"}
                            </td>
                          </tr>
                        );
                      });
                    }

                    if (!rawRows.length) {
                      return (
                        <tr>
                          <td colSpan={6} className="py-6 text-center text-slate-500">
                            Chưa có dữ liệu chi tiêu trong khoảng ngày đã chọn.
                          </td>
                        </tr>
                      );
                    }
                    return rawRows.map((item) => {
                      const spendDisp =
                        item.spend_vnd !== null
                          ? convertAmount(item.spend_vnd, "VND", displayCurrency, fxRates)
                          : convertAmount(item.spend_native, item.currency, displayCurrency, fxRates);
                      const feeDisp =
                        item.service_fee_vnd !== null
                          ? convertAmount(item.service_fee_vnd, "VND", displayCurrency, fxRates)
                          : 0;
                      const sheetDisp =
                        item.sheet_spend_vnd !== null
                          ? convertAmount(item.sheet_spend_vnd, "VND", displayCurrency, fxRates)
                          : null;
                      const diffDisp =
                        item.diff_vnd !== null
                          ? convertAmount(item.diff_vnd, "VND", displayCurrency, fxRates)
                          : null;
                      return (
                        <tr key={`${item.customer_id}-${item.meta_ad_account_id}`}>
                          <td>
                            <Link href={`/customers/${item.customer_id}`} className="font-semibold text-sky-600 hover:underline">
                              {item.customer_name}
                            </Link>
                          </td>
                          <td>
                            <div className="mono font-bold">{plainAccountId(item.meta_ad_account_id)}</div>
                            <div className="text-[11px] text-slate-500 truncate max-w-[180px]">{item.account_name}</div>
                          </td>
                          <td className="mono text-right tabular-nums font-bold">{formatMoney(spendDisp, displayCurrency)}</td>
                          <td className="mono text-right tabular-nums">{formatMoney(feeDisp, displayCurrency)}</td>
                          <td className="mono text-right tabular-nums">
                            {sheetDisp !== null ? formatMoney(sheetDisp, displayCurrency) : "—"}
                          </td>
                          <td
                            className={`mono text-right tabular-nums font-bold ${
                              diffDisp !== null && Math.abs(diffDisp) > 0
                                ? "text-rose-600"
                                : "text-emerald-600"
                            }`}
                          >
                            {diffDisp !== null ? formatMoney(diffDisp, displayCurrency) : "—"}
                          </td>
                        </tr>
                      );
                    });
                  })()}
                </tbody>
              </table>
            </div>
          </div>
        </Modal>
      )}
    </>
  );
}
