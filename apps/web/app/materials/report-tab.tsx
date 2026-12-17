"use client";

import { useCallback, useEffect, useState } from "react";
import { fetchJson, putJson } from "../../lib/api";
import { currentMonthKey, formatUsd, formatVndAmount } from "../../lib/materials.mjs";
import { errText, Notice, inputCls } from "./shared";

type Debt = { label: string; kind: "CRM" | "RETAIL"; orders: number; debt_usd: string; debt_vnd: string };
type Report = Record<string, string | null> & {
  debts: Debt[]; sales_by_item: Record<string, { quantity: number; total_usd: string }>; purchases_by_item: Record<string, { quantity: number; total_vnd: string }>;
};

const CARDS: Array<[string, string, string, string]> = [
  ["Số vốn", "total_fund_usd", "total_fund_vnd", ""],
  ["Tổng nhập hàng", "total_purchase_usd", "total_purchase_vnd", ""],
  ["Tổng doanh thu", "total_revenue_usd", "total_revenue_vnd", ""],
  ["Đã thu (DONE)", "paid_revenue_usd", "paid_revenue_vnd", "text-emerald-700"],
  ["Còn nợ (CHƯA TT)", "unpaid_debt_usd", "unpaid_debt_vnd", "text-red-600"],
  ["Lãi dự kiến", "expected_profit_usd", "expected_profit_vnd", ""],
  ["Lãi thực thu", "realized_profit_usd", "realized_profit_vnd", ""],
  ["Vốn còn lại", "fund_balance_usd", "fund_balance_vnd", ""],
];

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
        {CARDS.map(([label, usd, vnd, tone]) => <div key={label} className="rounded-lg border border-slate-200 p-3">
          <div className="text-xs text-slate-500">{label}</div>
          <div className={`text-lg font-bold ${tone}`}>{formatUsd(report[usd])}</div>
          <div className="text-xs text-slate-600">{formatVndAmount(report[vnd])}</div>
        </div>)}
        <div className="rounded-lg border border-slate-200 p-3">
          <div className="text-xs text-slate-500">Tỷ suất lợi nhuận (lãi dự kiến / tổng nhập)</div>
          <div className="text-lg font-bold">{report.profit_margin_pct === null ? "—" : `${Number(report.profit_margin_pct).toFixed(1)}%`}</div>
          <div className="text-xs text-slate-600">Vốn chờ về: {formatVndAmount(report.pending_fund_vnd)}</div>
        </div>
        <div className="rounded-lg border border-slate-200 p-3">
          <div className="text-xs text-slate-500">Tỷ lệ thu hồi nợ (đã thu / doanh thu)</div>
          <div className="text-lg font-bold">{report.collection_rate_pct == null ? "—" : `${Number(report.collection_rate_pct).toFixed(1)}%`}</div>
        </div>
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <section>
          <h3 className="mb-2 text-xs font-bold">Công nợ theo khách</h3>
          {report.debts.length === 0 ? <p className="text-xs text-slate-500">Không có công nợ.</p> :
            <table className="w-full text-xs"><thead><tr className="text-left text-slate-500"><th>Khách</th><th>Loại</th><th>Đơn</th><th>Nợ USD</th><th>Nợ VNĐ</th></tr></thead>
              <tbody>{report.debts.map((d) => <tr key={`${d.kind}-${d.label}`} className="border-t border-slate-100">
                <td>{d.label}</td><td><span className="pill">{d.kind === "CRM" ? "Khách CRM" : "Khách lẻ"}</span></td><td>{d.orders}</td>
                <td className="text-red-600">{formatUsd(d.debt_usd)}</td><td>{formatVndAmount(d.debt_vnd)}</td></tr>)}</tbody></table>}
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
