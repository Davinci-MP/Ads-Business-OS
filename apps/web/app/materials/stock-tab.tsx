"use client";

import { useCallback, useEffect, useState } from "react";
import { deleteJson, fetchJson, patchJson, postJson } from "../../lib/api";
import { currentMonthKey, formatVndAmount } from "../../lib/materials.mjs";
import { errText, Notice, inputCls } from "./shared";
import ImportModal from "./import-modal";

type Purchase = { id: number; purchase_date: string; item_category: string; unit_price_vnd: string; quantity: number; total_vnd: string; payment_status: "PAID" | "UNPAID" };
type Fund = { id: number; entry_date: string; amount_vnd: string; status: "DONE" | "PENDING"; note: string | null };
const today = () => new Date().toISOString().slice(0, 10);

export default function StockTab() {
  const [month, setMonth] = useState(currentMonthKey());
  const [purchases, setPurchases] = useState<Purchase[]>([]);
  const [funds, setFunds] = useState<Fund[]>([]);
  const [msg, setMsg] = useState({ text: "", error: false });
  const [showImport, setShowImport] = useState(false);
  const [p, setP] = useState({ date: today(), category: "VIA XMDT", price: "", qty: "1", status: "PAID" });
  const [f, setF] = useState({ date: today(), amount: "", status: "DONE", note: "" });

  const load = useCallback(async () => {
    const q = month ? `?month=${month}` : "";
    try {
      const [a, b] = await Promise.all([fetchJson<Purchase[]>(`/materials/purchases${q}`), fetchJson<Fund[]>(`/materials/fund-entries${q}`)]);
      setPurchases(a); setFunds(b); setMsg({ text: "", error: false });
    } catch (e) { setMsg({ text: errText(e), error: true }); }
  }, [month]);
  useEffect(() => { void load(); }, [load]);

  const act = async (fn: () => Promise<unknown>, ok: string) => {
    try { await fn(); setMsg({ text: ok, error: false }); await load(); } catch (e) { setMsg({ text: errText(e), error: true }); }
  };
  const addPurchase = () => act(() => postJson("/materials/purchases", { purchase_date: p.date, item_category: p.category, unit_price_vnd: p.price, quantity: Number(p.qty), payment_status: p.status }, { detailedErrors: true }), "Đã thêm dòng nhập hàng.");
  const addFund = () => act(() => postJson("/materials/fund-entries", { entry_date: f.date, amount_vnd: f.amount, status: f.status, note: f.note || null }, { detailedErrors: true }), "Đã thêm vốn quỹ.");

  return <div className="space-y-4 text-xs">
    <div className="flex flex-wrap items-end gap-3">
      <label>Tháng<input type="month" className={inputCls} value={month} onChange={(e) => setMonth(e.target.value)} /></label>
      <button type="button" className="btn" onClick={() => setMonth("")}>Mọi tháng</button>
      <button type="button" className="btn primary" onClick={() => setShowImport(true)}>Import từ Google Sheet</button>
    </div>
    <Notice {...msg} />
    <div className="grid gap-6 lg:grid-cols-2">
      <section className="space-y-2">
        <h3 className="font-bold">Nhập hàng</h3>
        <div className="grid grid-cols-2 gap-2 rounded-lg border border-slate-200 p-3 sm:grid-cols-5">
          <label>Ngày<input type="date" className={inputCls} value={p.date} onChange={(e) => setP({ ...p, date: e.target.value })} /></label>
          <label>Loại hàng<input className={inputCls} value={p.category} onChange={(e) => setP({ ...p, category: e.target.value })} /></label>
          <label>Đơn giá (VNĐ)<input className={inputCls} inputMode="decimal" value={p.price} onChange={(e) => setP({ ...p, price: e.target.value })} /></label>
          <label>SL<input className={inputCls} inputMode="numeric" value={p.qty} onChange={(e) => setP({ ...p, qty: e.target.value })} /></label>
          <label>TT<select className={inputCls} value={p.status} onChange={(e) => setP({ ...p, status: e.target.value })}><option value="PAID">DONE</option><option value="UNPAID">CHƯA TT</option></select></label>
          <button type="button" className="btn primary col-span-2 sm:col-span-5" onClick={() => void addPurchase()}>Thêm nhập hàng</button>
        </div>
        <table className="w-full"><thead><tr className="text-left text-slate-500"><th>Ngày</th><th>Loại</th><th>Đơn giá</th><th>SL</th><th>Thành tiền</th><th>TT</th><th /></tr></thead>
          <tbody>{purchases.map((r) => <tr key={r.id} className="border-t border-slate-100"><td>{r.purchase_date}</td><td>{r.item_category}</td><td>{formatVndAmount(r.unit_price_vnd)}</td><td>{r.quantity}</td>
            <td className="font-medium">{formatVndAmount(r.total_vnd)}</td>
            <td><button type="button" className="pill" onClick={() => void act(() => patchJson(`/materials/purchases/${r.id}`, { payment_status: r.payment_status === "PAID" ? "UNPAID" : "PAID" }), "Đã cập nhật.")}>{r.payment_status === "PAID" ? "DONE" : "CHƯA TT"}</button></td>
            <td><button type="button" className="btn danger" onClick={() => window.confirm("Xoá dòng nhập hàng? Bản chụp được giữ trong nhật ký.") && void act(() => deleteJson(`/materials/purchases/${r.id}`), "Đã xoá.")}>Xoá</button></td></tr>)}
            {purchases.length === 0 && <tr><td colSpan={7} className="py-3 text-slate-500">Chưa có dòng nhập hàng.</td></tr>}</tbody></table>
      </section>
      <section className="space-y-2">
        <h3 className="font-bold">Ngân sách / Vốn quỹ</h3>
        <div className="grid grid-cols-2 gap-2 rounded-lg border border-slate-200 p-3 sm:grid-cols-4">
          <label>Ngày<input type="date" className={inputCls} value={f.date} onChange={(e) => setF({ ...f, date: e.target.value })} /></label>
          <label>Số tiền (VNĐ)<input className={inputCls} inputMode="numeric" value={f.amount} onChange={(e) => setF({ ...f, amount: e.target.value })} /></label>
          <label>Trạng thái<select className={inputCls} value={f.status} onChange={(e) => setF({ ...f, status: e.target.value })}><option value="DONE">DONE</option><option value="PENDING">CHỜ VỀ</option></select></label>
          <label>Ghi chú<input className={inputCls} value={f.note} onChange={(e) => setF({ ...f, note: e.target.value })} /></label>
          <button type="button" className="btn primary col-span-2 sm:col-span-4" onClick={() => void addFund()}>Thêm vốn quỹ</button>
        </div>
        <table className="w-full"><thead><tr className="text-left text-slate-500"><th>Ngày</th><th>Số tiền</th><th>Trạng thái</th><th>Ghi chú</th><th /></tr></thead>
          <tbody>{funds.map((r) => <tr key={r.id} className="border-t border-slate-100"><td>{r.entry_date}</td><td className="font-medium">{formatVndAmount(r.amount_vnd)}</td>
            <td><button type="button" className="pill" onClick={() => void act(() => patchJson(`/materials/fund-entries/${r.id}`, { status: r.status === "DONE" ? "PENDING" : "DONE" }), "Đã cập nhật.")}>{r.status === "DONE" ? "DONE" : "CHỜ VỀ"}</button></td>
            <td>{r.note ?? ""}</td><td><button type="button" className="btn danger" onClick={() => window.confirm("Xoá dòng vốn quỹ? Bản chụp được giữ trong nhật ký.") && void act(() => deleteJson(`/materials/fund-entries/${r.id}`), "Đã xoá.")}>Xoá</button></td></tr>)}
            {funds.length === 0 && <tr><td colSpan={5} className="py-3 text-slate-500">Chưa có vốn quỹ.</td></tr>}</tbody></table>
      </section>
    </div>
    {showImport && <ImportModal onClose={() => setShowImport(false)} onDone={() => void load()} />}
  </div>;
}
