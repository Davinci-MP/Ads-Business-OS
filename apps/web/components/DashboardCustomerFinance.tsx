"use client";

import { useEffect, useState } from "react";
import { fetchJson } from "../lib/api";
import { moneyText } from "../lib/admin-utils.mjs";
import type { CustomerFinanceRank, CustomerFinanceSummary } from "../types/admin";
import { DashboardKpiCard } from "./DashboardKpiCard";

export function CustomerFinanceTiles({ data, loading, error, onRetry, month }: {
  data?: CustomerFinanceSummary; loading: boolean; error?: string; onRetry?: () => void; month: string;
}) {
  const [currency, setCurrency] = useState("VND");
  const currencies = [...new Set([...Object.keys(data?.budget_by_currency || {}), ...Object.keys(data?.sheet_spend_by_currency || {}),
    ...Object.keys(data?.top_discrepancy || {})])].sort();
  const selected = currencies.includes(currency) ? currency : (currencies[0] || "VND");
  const coverage = data?.coverage;
  const count = (key: "budget" | "spend" | "reconciliation") => coverage
    ? `${coverage[key]}/${coverage.customers} khách có dữ liệu${coverage[key] < coverage.customers ? " · Chưa đủ" : ""}` : "Chưa có dữ liệu";
  const amount = (value?: string, signed = false) => value === undefined ? (loading ? "Đang tải…" : "Chưa có dữ liệu")
    : `${signed && !value.startsWith("-") ? "+" : ""}${moneyText(value, selected)}`;
  const ranks = (items: CustomerFinanceRank[] | undefined, empty: string, known: number | undefined, signed = false) => (
    <ul className="m-0 list-none space-y-2 p-0 text-xs font-semibold">
      {items?.length ? items.slice(0, 3).map((item) => <li key={item.customer_id} className="flex min-w-0 items-center justify-between gap-2 leading-4">
        <span className="min-w-0 truncate text-slate-700 dark:text-slate-200" title={`#${item.customer_id} ${item.customer_name}`}>#{item.customer_id} {item.customer_name}</span>
        <span className="max-w-[65%] shrink-0 truncate text-right tabular-nums" title={amount(item.amount, signed)}>{amount(item.amount, signed)}</span>
      </li>) : <li className="font-normal text-slate-500">{loading && !data ? "Đang tải…" : known ? empty : coverage?.customers === 0 ? "Chưa có khách hàng." : "Chưa có dữ liệu."}</li>}
    </ul>
  );
  return <section aria-label="Ngân sách và đối soát khách hàng" className="mb-5">
    <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-600 dark:text-slate-300">
      <span>Số dư theo Sheet tháng {data?.budget_month || month} · Chi tiêu/lệch theo khoảng ngày đang chọn · {selected}</span>
      {currencies.length > 1 && <label>Tiền tệ <select aria-label="Tiền tệ ngân sách và đối soát" value={selected} onChange={(e) => setCurrency(e.target.value)}>
        {currencies.map((cur) => <option key={cur}>{cur}</option>)}
      </select></label>}
    </div>
    {error && <p role="alert" className="mb-2 text-xs text-amber-700">{error} {data && "Đang giữ số liệu lần đọc trước, chưa xác minh lại. "}<button type="button" className="underline" onClick={onRetry}>Thử lại</button></p>}
    <div className="grid auto-rows-[208px] grid-cols-1 items-stretch gap-4 sm:grid-cols-2 lg:grid-cols-5">
      <DashboardKpiCard label="Số Dư Ngân Sách" value={amount(data?.budget_by_currency[selected])} note={<>Tháng {data?.budget_month || month} · {count("budget")}</>} />
      <DashboardKpiCard label="Chi tiêu theo bảng đối soát" value={amount(data?.sheet_spend_by_currency[selected])} note={count("spend")} />
      <DashboardKpiCard label="3 Khách hàng nợ nhiều nhất" value={ranks(data?.top_debt[selected], "Chưa có khách nợ ngân sách.", coverage?.budget)} note={count("budget")} tone="rose" />
      <DashboardKpiCard label="3 khách hàng dư ngân sách nhiều nhất" value={ranks(data?.top_surplus[selected], "Chưa có khách dư ngân sách.", coverage?.budget)} note={count("budget")} />
      <DashboardKpiCard label="3 khách hàng lệch đối soát nhiều nhất" value={ranks(data?.top_discrepancy[selected], "Chưa có chênh lệch đối soát.", coverage?.reconciliation, true)} note={<>Meta − báo cáo · {count("reconciliation")}</>} tone="amber" />
    </div>
  </section>;
}

export default function DashboardCustomerFinance({ dateFrom, dateTo, refreshVersion }: {
  dateFrom: string; dateTo: string; refreshVersion: number;
}) {
  const key = `${dateFrom}:${dateTo}`;
  const [snapshot, setSnapshot] = useState<{ key: string; data: CustomerFinanceSummary }>();
  const [failure, setFailure] = useState<{ key: string; message: string }>();
  const [loading, setLoading] = useState(true);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setFailure(undefined);
    const params = new URLSearchParams({ date_from: dateFrom, date_to: dateTo });
    fetchJson<CustomerFinanceSummary>(`/dashboard/customer-finance?${params}`, { signal: controller.signal })
      .then((data) => { if (!controller.signal.aborted) setSnapshot({ key, data }); })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) setFailure({ key, message: error instanceof Error ? error.message : "Không tải được ngân sách và đối soát." });
      }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [key, dateFrom, dateTo, refreshVersion, retry]);
  return <CustomerFinanceTiles data={snapshot?.key === key ? snapshot.data : undefined} loading={loading}
    error={failure?.key === key ? failure.message : undefined} onRetry={() => setRetry((value) => value + 1)} month={dateTo.slice(0, 7)} />;
}
