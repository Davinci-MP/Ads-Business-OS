"use client";

import { useCallback, useEffect, useState } from "react";
import { fetchJson, putJson } from "../../lib/api";
import { currentMonthKey, formatUsd, formatVndAmount } from "../../lib/materials.mjs";
import { PartyBadge, Notice, errText, inputCls } from "./shared";

type Debt = { label: string; kind: "CRM" | "RETAIL"; orders: number; debt_usd: string; debt_vnd: string };
type Report = Record<string, string | null> & {
  debts: Debt[]; sales_by_item: Record<string, { quantity: number; total_usd: string }>; purchases_by_item: Record<string, { quantity: number; total_vnd: string }>;
};

// [nhãn, khóa USD, khóa VNĐ, class nền/viền, class chữ số]
const KPI: Array<[string, string, string, string, string]> = [
  ["Doanh thu", "total_revenue_usd", "total_revenue_vnd", "border-slate-300 bg-white", "text-slate-900"],
  ["Còn nợ (CHƯA TT)", "unpaid_debt_usd", "unpaid_debt_vnd", "border-rose-300 bg-rose-50", "text-rose-700"],
  ["Lãi dự kiến", "expected_profit_usd", "expected_profit_vnd", "border-emerald-300 bg-emerald-50", "text-emerald-700"],
  ["Vốn còn lại", "fund_balance_usd", "fund_balance_vnd", "border-blue-300 bg-blue-50", "text-blue-700"],
];
const SECONDARY: Array<[string, string, string]> = [
  ["Số vốn", "total_fund_usd", "total_fund_vnd"],
  ["Tổng nhập", "total_purchase_usd", "total_purchase_vnd"],
  ["Đã thu", "paid_revenue_usd", "paid_revenue_vnd"],
  ["Lãi thực thu", "realized_profit_usd", "realized_profit_vnd"],
];
const pct = (v: string | null | undefined) => (v === null || v === undefined ? "—" : `${Number(v).toFixed(1)}%`);

export default function ReportTab() {
  const [month, setMonth] = useState(currentMonthKey());
  const [all, setAll] = useState(false);
  const [rate, setRate] = useState("");
  const [report, setReport] = useState<Report | null>(null);
  const [msg, setMsg] = useState({ text: "", error: false });
  const key = all ? "ALL" : month;

  const load = useCallback(async (explicitRate?: string) => {
    try {
      const q = new URLSearchParams({ month: key });
      if (explicitRate) q.set("exchange_rate", explicitRate);
      const data = await fetchJson<Report>(`/materials/report?${q}`);
      setReport(data);
      setRate((prev) => explicitRate ?? (prev || String(data.exchange_rate)));
      setMsg({ text: "", error: false });
    } catch (e) { setMsg({ text: errText(e), error: true }); }
  }, [key]);
  useEffect(() => { setRate(""); void load(); }, [load]);

  const saveRate = async () => {
    try {
      await putJson("/materials/settings/rate", { rate, month: all ? null : month }, { detailedErrors: true });
      setMsg({ text: "Đã lưu tỷ giá mặc định.", error: false });
      await load(rate);
    } catch (e) { setMsg({ text: errText(e), error: true }); }
  };

  return <div className="space-y-4">
    <div className="flex flex-wrap items-end gap-3 text-xs">
      <label>Tháng<input type="month" className={inputCls} value={month} disabled={all} onChange={(e) => setMonth(e.target.value)} /></label>
      <label className="flex items-center gap-1"><input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} /> Tất cả</label>
      <label>Tỷ giá USD/VNĐ<input className={inputCls} inputMode="decimal" value={rate} onChange={(e) => setRate(e.target.value)} onBlur={() => rate && void load(rate)} /></label>
      <button type="button" className="btn" onClick={() => void saveRate()}>Lưu tỷ giá mặc định</button>
    </div>
    <Notice {...msg} />
    {report && <>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {KPI.map(([label, usd, vnd, box, num]) => <div key={label} className={`rounded-lg border-2 p-3 ${box}`}>
          <div className="text-xs font-medium text-slate-600">{label}</div>
          <div className={`text-xl font-bold tabular-nums ${num}`}>{formatUsd(report[usd])}</div>
          <div className="text-xs text-slate-600 tabular-nums">{formatVndAmount(report[vnd])}</div>
        </div>)}
      </div>
      <dl className="flex flex-wrap divide-x divide-slate-200 rounded-lg border border-slate-200 bg-slate-50 text-xs">
        {SECONDARY.map(([label, usd, vnd]) => <div key={label} className="flex-1 basis-40 px-3 py-2">
          <dt className="text-slate-500">{label}</dt>
          <dd className="font-semibold tabular-nums">{formatUsd(report[usd])} <span className="font-normal text-slate-500">· {formatVndAmount(report[vnd])}</span></dd>
        </div>)}
        <div className="flex-1 basis-40 px-3 py-2"><dt className="text-slate-500">Tỷ suất LN</dt><dd className="font-semibold">{pct(report.profit_margin_pct)}</dd></div>
        <div className="flex-1 basis-40 px-3 py-2"><dt className="text-slate-500">Tỷ lệ thu hồi nợ</dt><dd className="font-semibold">{pct(report.collection_rate_pct)}</dd></div>
        <div className="flex-1 basis-40 px-3 py-2"><dt className="text-slate-500">Vốn chờ về</dt><dd className="font-semibold tabular-nums">{formatVndAmount(report.pending_fund_vnd)}</dd></div>
      </dl>
      <div className="grid gap-4 lg:grid-cols-2">
        <section>
          <h3 className="mb-2 text-xs font-bold">Công nợ theo khách</h3>
          {report.debts.length === 0 ? <p className="text-xs text-slate-500">Không có công nợ.</p> :
            <table className="w-full text-xs"><thead><tr className="bg-slate-50 text-left text-slate-500"><th className="px-2 py-2 font-medium">Khách</th><th className="px-2 py-2 font-medium">Loại</th><th className="px-2 py-2 text-right font-medium">Đơn</th><th className="px-2 py-2 text-right font-medium">Nợ USD</th><th className="px-2 py-2 text-right font-medium">Nợ VNĐ</th></tr></thead>
              <tbody>{report.debts.map((d) => <tr key={`${d.kind}-${d.label}`} className="border-t border-slate-100">
                <td className="px-2 py-1.5">{d.label}</td><td className="px-2 py-1.5"><PartyBadge kind={d.kind} /></td><td className="px-2 py-1.5 text-right tabular-nums">{d.orders}</td>
                <td className="px-2 py-1.5 text-right font-semibold tabular-nums text-rose-700">{formatUsd(d.debt_usd)}</td><td className="px-2 py-1.5 text-right tabular-nums">{formatVndAmount(d.debt_vnd)}</td></tr>)}</tbody></table>}
        </section>
        <section className="text-xs">
          <h3 className="mb-2 font-bold">Số lượng theo loại hàng</h3>
          <p className="text-slate-500">Bán</p>
          <ul>{Object.entries(report.sales_by_item).map(([k, v]) => <li key={k}>{k}: <b>{v.quantity}</b> · {formatUsd(v.total_usd)}</li>)}</ul>
          <p className="mt-2 text-slate-500">Nhập</p>
          <ul>{Object.entries(report.purchases_by_item).map(([k, v]) => <li key={k}>{k}: <b>{v.quantity}</b> · {formatVndAmount(v.total_vnd)}</li>)}</ul>
        </section>
      </div>
    </>}
  </div>;
}
