"use client";
import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, Pie, PieChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Empty, ErrorNotice, PageHeading } from "../../components/admin-ui";
import { useUiPreferences } from "../../components/ui-preferences";
import { fetchJson } from "../../lib/api";
import { ANALYTICS_RANGES, chartRows, currencyOptions, disableReasonLabel, pickSpendSource } from "../../lib/analytics.mjs";
import { moneyText } from "../../lib/admin-utils.mjs";
import { formatUsd, formatVndAmount } from "../../lib/materials.mjs";

const palette = ["#0070f3", "#818cf8", "#38bdf8", "#fbbf24", "#fb7185", "#a78bfa"];
const tip = { background: "var(--surface)", border: "1px solid var(--line)", borderRadius: 8, color: "var(--ink)", fontSize: 11 };
type Trend = { business_date: string; spend: string; fee: string };
type Overview = {
  window: { from: string; to: string; days: number };
  spend: { preferred: "meta" | "sheets"; sheets: { source: string; has_data: boolean; available_currencies: string[]; read_at: string | null; trend: Trend[]; by_customer: { name: string; spend: string; fee: string }[]; total_spend: string; total_fee: string }; meta: { source: string; trend: Trend[]; by_customer: { name: string; spend: string; fee: string }[]; total_spend: string; total_fee: string } | null };
  smit: { source: string; has_data: boolean; total_accounts: number; status_counts: { LIVE: number; WARNING: number; DIE: number; OTHER: number }; disable_reasons: { reason: string; count: number }[]; die_accounts: { act_id: string; name: string; disable_reason: string }[]; bm_spend: { bm_id: string | null; name: string; spend: string; accounts: number }[] };
  materials: { source: string; has_data: boolean; months: string[]; total_revenue_usd: string; paid_revenue_usd: string; unpaid_debt_usd: string; total_purchase_vnd: string; expected_profit_vnd: string; profit_margin_pct: string | null } | null;
};
const Badge = ({ text }: { text: string }) => <span className="pill" data-testid="source-badge" style={{ marginLeft: 8, fontSize: 11 }}>{text}</span>;

export default function AnalyticsPage() {
  const { displayCurrency } = useUiPreferences();
  const [days, setDays] = useState(30);
  const [currency, setCurrency] = useState<string>(displayCurrency || "VND");
  useEffect(() => { setCurrency(displayCurrency || "VND"); }, [displayCurrency]);
  const [data, setData] = useState<Overview | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setError(null);
    void fetchJson<Overview>(`/analytics/overview?days=${days}&currency=${currency}`, { signal: controller.signal })
      .then(next => { if (!controller.signal.aborted) setData(next); })
      .catch((err: unknown) => { if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "Không tải được báo cáo."); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [days, currency]);
  const spend = useMemo(() => pickSpendSource(data?.spend), [data]);
  const rows = useMemo(() => chartRows(spend.trend), [spend.trend]);
  const customers = useMemo(() => (spend.byCustomer as { name: string; spend: string }[]).map(c => ({ name: c.name, value: Number(c.spend) })), [spend.byCustomer]);
  const bmRows = useMemo(() => (data?.smit.bm_spend || []).map(b => ({ name: b.name, value: Number(b.spend) })), [data]);
  const smit = data?.smit;
  const materials = data?.materials;
  return <><PageHeading eyebrow="HIỆU SUẤT & DÒNG TIỀN" title="Phân tích & báo cáo" description="Chi tiêu, phí dịch vụ, tài khoản và kinh doanh nguyên liệu từ dữ liệu thật đã lưu. Mỗi khối ghi rõ nguồn; các tiền tệ được giữ riêng." actions={<><Link className="btn" href="/reports">Báo cáo đối soát chi tiết ↗</Link><Link className="btn primary" href="/customers/finance">Tổng tài chính</Link></>}/><ErrorNotice message={error}/>
  <section className="panel"><div className="panel-heading"><div><h2>Xu hướng chi tiêu<Badge text={spend.source}/></h2><p>{spend.source === "Meta API" ? "Meta API đang kết nối trực tiếp" : "Đối soát từ Google Sheets"} · {currency} · Phí đối soát chưa phải tiền thực thu{spend.totalSpend ? ` · Tổng ${moneyText(spend.totalSpend, currency)}` : ""}</p></div><div className="page-actions"><select aria-label="Tiền tệ phân tích" value={currency} onChange={e => setCurrency(e.target.value)}>{currencyOptions(data?.spend).map(c => <option key={c}>{c}</option>)}</select><div className="segmented">{ANALYTICS_RANGES.map(([n, label]) => <button key={n} className={`btn ${days === n ? "active" : ""}`} onClick={() => setDays(Number(n))}>{label}</button>)}</div></div></div>
  {loading ? <div className="empty-state" role="status">Đang tải biểu đồ…</div> : !spend.hasData ? <Empty description="Chưa có dòng chi tiêu từ Sheets đối soát cho tiền tệ và khoảng thời gian đã chọn."/> : <div className="chart-body" role="img" aria-label={`Biểu đồ chi tiêu và phí dịch vụ, đơn vị ${currency}`}><ResponsiveContainer width="100%" height="100%"><AreaChart data={rows} margin={{ top: 18, right: 12, left: 6, bottom: 0 }}><CartesianGrid vertical={false} stroke="var(--line)" strokeDasharray="4 4"/><XAxis dataKey="date" tick={{ fill: "var(--muted)", fontSize: 10 }} tickFormatter={v => String(v).slice(5).split("-").reverse().join("/")} axisLine={false} tickLine={false} minTickGap={24}/><YAxis tick={{ fill: "var(--muted)", fontSize: 10 }} tickFormatter={v => Number(v).toLocaleString("vi-VN", { notation: "compact" })} axisLine={false} tickLine={false} width={65}/><Tooltip contentStyle={tip} formatter={(v, name) => [moneyText(String(v), currency), name === "spend" ? "Chi tiêu" : "Phí dịch vụ"]}/><Area type="monotone" dataKey="spend" stroke="#0070f3" fill="#0070f3" fillOpacity={0.14} strokeWidth={2.4} isAnimationActive={false}/><Area type="monotone" dataKey="fee" stroke="#f59e0b" fill="#f59e0b" fillOpacity={0.1} strokeWidth={2} isAnimationActive={false}/></AreaChart></ResponsiveContainer></div>}
  {spend.alsoSheets ? <p className="muted panel-body">Có thêm số liệu Sheets đối soát cho kỳ này; xem tại Báo cáo đối soát chi tiết.</p> : null}</section>
  <div className="two-columns"><section className="panel"><div className="panel-heading"><div><h2>Cơ cấu chi tiêu theo BM<Badge text={smit?.source || "SMIT / DB"}/></h2><p>Chi tiêu tích lũy theo BM chủ sở hữu · {currency} · không áp bộ lọc ngày</p></div></div>{bmRows.length ? <div className="chart-body"><ResponsiveContainer width="100%" height="100%"><PieChart><Pie data={bmRows} dataKey="value" nameKey="name" innerRadius={65} outerRadius={100} paddingAngle={3} isAnimationActive={false}>{bmRows.map((row, i) => <Cell key={row.name} fill={palette[i % palette.length]}/>)}</Pie><Tooltip formatter={v => moneyText(String(v), currency)} contentStyle={tip}/></PieChart></ResponsiveContainer></div> : <Empty description="Chưa có chi tiêu theo BM trong SMIT / DB cho tiền tệ này."/>}<div className="panel-body chart-legend">{bmRows.slice(0, 8).map((row, i) => <span key={row.name}><i className="legend-dot" style={{ background: palette[i % palette.length] }}/>{row.name}</span>)}</div></section>
  <section className="panel"><div className="panel-heading"><div><h2>Chi tiêu theo nhóm khách hàng<Badge text={spend.source}/></h2><p>Trong {days} ngày · {currency}</p></div></div>{customers.length ? <div className="chart-body"><ResponsiveContainer width="100%" height="100%"><BarChart data={customers} margin={{ left: 0, right: 15, bottom: 10 }}><CartesianGrid stroke="var(--line)" vertical={false}/><XAxis dataKey="name" tick={{ fill: "var(--muted)", fontSize: 9 }} axisLine={false} tickLine={false}/><YAxis tick={{ fill: "var(--muted)", fontSize: 9 }} width={65} tickFormatter={v => Number(v).toLocaleString("vi-VN", { notation: "compact" })} axisLine={false} tickLine={false}/><Tooltip formatter={v => [moneyText(String(v), currency), "Chi tiêu"]} contentStyle={tip}/><Bar dataKey="value" fill="#818cf8" radius={[4, 4, 0, 0]} maxBarSize={34} isAnimationActive={false}/></BarChart></ResponsiveContainer></div> : <Empty description="Chưa có chi tiêu theo khách trong khoảng thời gian đã chọn."/>}</section></div>
  {materials ? <section className="panel" data-testid="materials-pnl"><div className="panel-heading"><div><h2>Kinh doanh nguyên liệu (P&amp;L)<Badge text={materials.source}/></h2><p>Các tháng {materials.months.join(", ")} · doanh thu USD, nhập hàng VNĐ — không quy đổi chéo</p></div><div className="page-actions"><Link className="btn" href="/materials">Mở Kho nguyên liệu →</Link></div></div>{materials.has_data ? <div className="panel-body kpi-grid" style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(170px,1fr))", gap: 12 }}>{[["Tổng doanh thu", formatUsd(materials.total_revenue_usd)], ["Đã thu", formatUsd(materials.paid_revenue_usd)], ["Còn nợ", formatUsd(materials.unpaid_debt_usd)], ["Tổng nhập hàng", formatVndAmount(materials.total_purchase_vnd)], ["Lãi dự kiến", formatVndAmount(materials.expected_profit_vnd)], ["Tỷ suất lợi nhuận", materials.profit_margin_pct == null ? "Chưa có dữ liệu" : `${materials.profit_margin_pct.replace(".", ",")}%`]].map(([label, value]) => <div key={label}><div className="muted">{label}</div><strong>{value}</strong></div>)}</div> : <Empty description="Chưa có đơn bán hoặc nhập hàng nguyên liệu trong kỳ này."/>}</section> : null}
  <section className="panel"><div className="panel-heading"><div><h2>Rủi ro tài khoản & thanh toán<Badge text={smit?.source || "SMIT / DB"}/></h2><p>Trạng thái hiện tại từ SMIT Sync, không suy thành lịch sử sự cố.</p></div><div className="page-actions"><Link className="btn" href="/risk">Rủi ro TKQC →</Link><Link className="btn" href="/vcc-risk">Rủi ro thẻ VCC →</Link></div></div><div className="panel-body">{smit?.has_data ? <><span className="pill good">{smit.status_counts.LIVE} TKQC LIVE</span> <span className="pill warn">{smit.status_counts.WARNING} TKQC cần kiểm tra</span> <span className="pill bad">{smit.status_counts.DIE} TKQC ngừng hoạt động (DIE)</span>{smit.disable_reasons.length ? <p><strong>Lý do khóa:</strong> {smit.disable_reasons.map(r => `${disableReasonLabel(r.reason)} (${r.count})`).join(" · ")}</p> : null}{smit.die_accounts.length ? <p className="muted">{smit.die_accounts.slice(0, 5).map(a => `${a.name || a.act_id}${a.disable_reason !== "NONE" ? ` — ${disableReasonLabel(a.disable_reason)}` : ""}`).join(" · ")}</p> : null}</> : <p className="muted">SMIT / DB chưa có tài khoản nào được đồng bộ.</p>}</div></section></>;
}
