"use client";

import { useCallback, useEffect, useState } from "react";
import { deleteJson, fetchJson, patchJson, postJson } from "../../lib/api";
import { BUYER_KINDS, ITEM_TYPES, buildSaleBody, currentMonthKey, formatUsd, paymentLabel, salePreview } from "../../lib/materials.mjs";
import { errText, Notice, inputCls, useParties } from "./shared";

type Sale = {
  id: number; sale_date: string; month_key: string; customer_id: number | null; buyer_id: number | null; buyer_label: string | null;
  kind: "CRM" | "RETAIL"; item_type: string; quantity: number; unit_price_usd: string; total_usd: string; payment_status: "PAID" | "UNPAID"; note: string | null;
};

export default function SalesTab({ isAdmin }: { isAdmin: boolean }) {
  const { customers, buyers, reloadBuyers } = useParties();
  const [rows, setRows] = useState<Sale[]>([]);
  const [month, setMonth] = useState(currentMonthKey());
  const [kind, setKind] = useState("ALL");
  const [pay, setPay] = useState("");
  const [msg, setMsg] = useState({ text: "", error: false });
  const [form, setForm] = useState({ saleDate: new Date().toISOString().slice(0, 10), mode: "CRM", customerId: "", buyerId: "", buyerName: "",
    itemType: "VIA", quantity: "1", unitPrice: "", paymentStatus: "UNPAID", note: "" });
  const set = (change: Partial<typeof form>) => setForm((f) => ({ ...f, ...change }));

  const load = useCallback(async () => {
    const q = new URLSearchParams({ kind });
    if (month) q.set("month", month);
    if (pay) q.set("payment_status", pay);
    try { setRows(await fetchJson<Sale[]>(`/materials/sales?${q}`)); setMsg({ text: "", error: false }); }
    catch (e) { setMsg({ text: errText(e), error: true }); }
  }, [month, kind, pay]);
  useEffect(() => { void load(); }, [load]);

  const submit = async () => {
    const built = buildSaleBody({ saleDate: form.saleDate, itemType: form.itemType, quantity: form.quantity, unitPrice: form.unitPrice,
      paymentStatus: form.paymentStatus, note: form.note,
      party: form.mode === "CRM" ? { mode: "CRM", customerId: form.customerId } : { mode: "RETAIL", buyerId: form.buyerId, buyerName: form.buyerName } });
    if (built.error) { setMsg({ text: built.error, error: true }); return; }
    try {
      await postJson("/materials/sales", built.body, { detailedErrors: true });
      set({ quantity: "1", note: "" });
      setMsg({ text: "Đã thêm đơn bán.", error: false });
      await Promise.all([load(), reloadBuyers()]);
    } catch (e) { setMsg({ text: errText(e), error: true }); }
  };
  const togglePay = async (s: Sale) => {
    try { await patchJson(`/materials/sales/${s.id}`, { payment_status: s.payment_status === "PAID" ? "UNPAID" : "PAID" }, { detailedErrors: true }); await load(); }
    catch (e) { setMsg({ text: errText(e), error: true }); }
  };
  const remove = async (s: Sale) => {
    if (!window.confirm(`Xoá đơn #${s.id}? Bản chụp đơn được giữ trong nhật ký.`)) return;
    try { await deleteJson(`/materials/sales/${s.id}`); await load(); } catch (e) { setMsg({ text: errText(e), error: true }); }
  };
  const preview = salePreview(form.quantity, form.unitPrice);

  return <div className="space-y-4 text-xs">
    <div className="grid gap-2 rounded-lg border border-slate-200 p-3 sm:grid-cols-4">
      <label>Ngày<input type="date" className={inputCls} value={form.saleDate} onChange={(e) => set({ saleDate: e.target.value })} /></label>
      <label>Loại khách<select className={inputCls} value={form.mode} onChange={(e) => set({ mode: e.target.value })}><option value="CRM">Khách CRM</option><option value="RETAIL">Khách lẻ</option></select></label>
      {form.mode === "CRM" ? <label>Khách CRM<select className={inputCls} value={form.customerId} onChange={(e) => set({ customerId: e.target.value })}>
        <option value="">Chọn khách…</option>{customers.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label>
        : <label>Khách lẻ (chọn hoặc gõ tên mới)<input className={inputCls} list="material-buyers" value={form.buyerName}
            onChange={(e) => { const hit = buyers.find((b) => b.name.toLowerCase() === e.target.value.trim().toLowerCase()); set({ buyerName: e.target.value, buyerId: hit ? String(hit.id) : "" }); }} />
          <datalist id="material-buyers">{buyers.map((b) => <option key={b.id} value={b.name} />)}</datalist></label>}
      <label>Loại hàng<select className={inputCls} value={form.itemType} onChange={(e) => set({ itemType: e.target.value })}>{ITEM_TYPES.map((t: string) => <option key={t}>{t}</option>)}</select></label>
      <label>Số lượng<input className={inputCls} inputMode="numeric" value={form.quantity} onChange={(e) => set({ quantity: e.target.value })} /></label>
      <label>Đơn giá (USD)<input className={inputCls} inputMode="decimal" placeholder="5" value={form.unitPrice} onChange={(e) => set({ unitPrice: e.target.value })} /></label>
      <label>Thanh toán<select className={inputCls} value={form.paymentStatus} onChange={(e) => set({ paymentStatus: e.target.value })}><option value="UNPAID">CHƯA TT</option><option value="PAID">DONE</option></select></label>
      <label>Ghi chú<input className={inputCls} value={form.note} onChange={(e) => set({ note: e.target.value })} /></label>
      <div className="flex items-end gap-3 sm:col-span-4">
        <button type="button" className="btn primary" onClick={() => void submit()}>Thêm đơn bán</button>
        <span className="font-medium text-emerald-700">{preview ? `THÀNH TIỀN: ${preview}` : "Nhập số lượng và đơn giá để xem thành tiền"}</span>
      </div>
    </div>
    <Notice {...msg} />
    <div className="flex flex-wrap gap-3">
      <label>Tháng<input type="month" className={inputCls} value={month} onChange={(e) => setMonth(e.target.value)} /></label>
      <label>Khách<select className={inputCls} value={kind} onChange={(e) => setKind(e.target.value)}>{BUYER_KINDS.map(([v, l]: [string, string]) => <option key={v} value={v}>{l}</option>)}</select></label>
      <label>Thanh toán<select className={inputCls} value={pay} onChange={(e) => setPay(e.target.value)}><option value="">Tất cả</option><option value="PAID">DONE</option><option value="UNPAID">CHƯA TT</option></select></label>
      <button type="button" className="btn self-end" onClick={() => setMonth("")}>Mọi tháng</button>
    </div>
    <table className="w-full"><thead><tr className="text-left text-slate-500"><th>Ngày</th><th>Khách</th><th>Hàng</th><th>SL</th><th>Đơn giá</th><th>Thành tiền</th><th>TT</th><th /></tr></thead>
      <tbody>{rows.map((s) => <tr key={s.id} className="border-t border-slate-100">
        <td>{s.sale_date}</td><td>{s.buyer_label ?? "—"} <span className="pill">{s.kind === "CRM" ? "CRM" : "Lẻ"}</span></td><td>{s.item_type}</td><td>{s.quantity}</td>
        <td>{formatUsd(s.unit_price_usd)}</td><td className="font-medium">{formatUsd(s.total_usd)}</td>
        <td><button type="button" className={`pill ${s.payment_status === "PAID" ? "text-emerald-700" : "text-red-600"}`} onClick={() => void togglePay(s)}>{paymentLabel(s.payment_status)}</button></td>
        <td>{isAdmin && <button type="button" className="btn danger" onClick={() => void remove(s)}>Xoá</button>}</td></tr>)}
        {rows.length === 0 && <tr><td colSpan={8} className="py-3 text-slate-500">Chưa có đơn bán.</td></tr>}</tbody></table>
  </div>;
}
