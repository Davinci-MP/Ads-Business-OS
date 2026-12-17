"use client";

import { useCallback, useEffect, useState } from "react";
import { deleteJson, fetchJson, patchJson, postJson } from "../../lib/api";
import { currentMonthKey, formatVndAmount, paymentLabel, sumDecimals } from "../../lib/materials.mjs";
import { Badge, FormModal, Notice, Pager, errText, inputCls, tableCls, tdCls, tdMoney, thCls, usePager } from "./shared";
import ImportModal from "./import-modal";

type Purchase = { id: number; purchase_date: string; item_category: string; unit_price_vnd: string; quantity: number; total_vnd: string; payment_status: "PAID" | "UNPAID" };
type Fund = { id: number; entry_date: string; amount_vnd: string; status: "DONE" | "PENDING"; note: string | null };
const today = () => new Date().toISOString().slice(0, 10);

export default function StockTab() {
  const [sub, setSub] = useState<"purchases" | "funds">("purchases");
  const [month, setMonth] = useState(currentMonthKey());
  const [purchases, setPurchases] = useState<Purchase[]>([]);
  const [funds, setFunds] = useState<Fund[]>([]);
  const [msg, setMsg] = useState({ text: "", error: false });
  const [showImport, setShowImport] = useState(false);
  const [showForm, setShowForm] = useState(false);
  const [p, setP] = useState({ date: today(), category: "VIA XMDT", price: "", qty: "1", status: "PAID" });
  const [f, setF] = useState({ date: today(), amount: "", status: "DONE", note: "" });
  const pagerP = usePager(purchases, month);
  const pagerF = usePager(funds, month);

  const load = useCallback(async () => {
    const q = month ? `?month=${month}` : "";
    try {
      const [a, b] = await Promise.all([fetchJson<Purchase[]>(`/materials/purchases${q}`), fetchJson<Fund[]>(`/materials/fund-entries${q}`)]);
      setPurchases(a); setFunds(b); setMsg({ text: "", error: false });
    } catch (e) { setMsg({ text: errText(e), error: true }); }
  }, [month]);
  useEffect(() => { void load(); }, [load]);

  const act = async (fn: () => Promise<unknown>, ok: string) => {
    try { await fn(); setMsg({ text: ok, error: false }); setShowForm(false); await load(); } catch (e) { setMsg({ text: errText(e), error: true }); }
  };
  const addPurchase = () => act(() => postJson("/materials/purchases", { purchase_date: p.date, item_category: p.category, unit_price_vnd: p.price, quantity: Number(p.qty), payment_status: p.status }, { detailedErrors: true }), "Đã thêm dòng nhập hàng.");
  const addFund = () => act(() => postJson("/materials/fund-entries", { entry_date: f.date, amount_vnd: f.amount, status: f.status, note: f.note || null }, { detailedErrors: true }), "Đã thêm vốn quỹ.");
  const subCls = (id: string) => `btn ${sub === id ? "primary" : ""}`;
  const totalP = sumDecimals(purchases.map((r) => r.total_vnd));
  const totalF = sumDecimals(funds.filter((r) => r.status === "DONE").map((r) => r.amount_vnd));
  const pendingF = sumDecimals(funds.filter((r) => r.status !== "DONE").map((r) => r.amount_vnd));

  return <div className="space-y-3 text-xs">
    <div className="flex flex-wrap items-end gap-3">
      <div className="flex gap-1" role="tablist" aria-label="Nhập hàng và vốn quỹ">
        <button type="button" role="tab" aria-selected={sub === "purchases"} className={subCls("purchases")} onClick={() => setSub("purchases")}>Nhập hàng ({purchases.length})</button>
        <button type="button" role="tab" aria-selected={sub === "funds"} className={subCls("funds")} onClick={() => setSub("funds")}>Ngân sách / Vốn quỹ ({funds.length})</button>
      </div>
      <label>Tháng<input type="month" className={inputCls} value={month} onChange={(e) => setMonth(e.target.value)} /></label>
      <button type="button" className="btn" onClick={() => setMonth("")}>Mọi tháng</button>
      <div className="ml-auto flex gap-2">
        <button type="button" className="btn" onClick={() => setShowImport(true)}>Import từ Google Sheet</button>
        <button type="button" className="btn primary" onClick={() => setShowForm(true)}>{sub === "purchases" ? "+ Thêm nhập hàng" : "+ Thêm vốn quỹ"}</button>
      </div>
    </div>
    <Notice {...msg} />
    {sub === "purchases" ? <>
      <div className="overflow-x-auto"><table className={tableCls}><thead><tr className="bg-slate-50"><th className={thCls}>Ngày</th><th className={thCls}>Loại</th><th className={`${thCls} text-right`}>Đơn giá</th><th className={`${thCls} text-right`}>SL</th><th className={`${thCls} text-right`}>Thành tiền</th><th className={thCls}>Thanh toán</th><th className={thCls} /></tr></thead>
        <tbody>{pagerP.rows.map((r) => <tr key={r.id} className="border-t border-slate-100 hover:bg-slate-50"><td className={tdCls}>{r.purchase_date}</td><td className={tdCls}>{r.item_category}</td><td className={tdMoney}>{formatVndAmount(r.unit_price_vnd)}</td><td className={tdMoney}>{r.quantity}</td>
          <td className={`${tdMoney} font-semibold`}>{formatVndAmount(r.total_vnd)}</td>
          <td className={tdCls}><Badge as="button" tone={r.payment_status} title="Bấm để đổi trạng thái" onClick={() => void act(() => patchJson(`/materials/purchases/${r.id}`, { payment_status: r.payment_status === "PAID" ? "UNPAID" : "PAID" }), "Đã cập nhật.")}>{paymentLabel(r.payment_status)}</Badge></td>
          <td className={`${tdCls} text-right`}><button type="button" className="text-[11px] text-slate-400 hover:text-rose-600" onClick={() => window.confirm("Xoá dòng nhập hàng? Bản chụp được giữ trong nhật ký.") && void act(() => deleteJson(`/materials/purchases/${r.id}`), "Đã xoá.")}>Xoá</button></td></tr>)}
          {purchases.length === 0 && <tr><td colSpan={7} className="py-3 text-center text-slate-500">Chưa có dòng nhập hàng.</td></tr>}</tbody>
        <tfoot><tr className="border-t-2 border-slate-200 bg-slate-50 font-semibold"><td className={tdCls} colSpan={4}>Tổng cộng ({purchases.length} dòng)</td><td className={tdMoney}>{formatVndAmount(totalP)}</td><td colSpan={2} /></tr></tfoot></table></div>
      <Pager pager={pagerP} />
    </> : <>
      <div className="overflow-x-auto"><table className={tableCls}><thead><tr className="bg-slate-50"><th className={thCls}>Ngày</th><th className={`${thCls} text-right`}>Số tiền</th><th className={thCls}>Trạng thái</th><th className={thCls}>Ghi chú</th><th className={thCls} /></tr></thead>
        <tbody>{pagerF.rows.map((r) => <tr key={r.id} className="border-t border-slate-100 hover:bg-slate-50"><td className={tdCls}>{r.entry_date}</td><td className={`${tdMoney} font-semibold`}>{formatVndAmount(r.amount_vnd)}</td>
          <td className={tdCls}><Badge as="button" tone={r.status} title="Bấm để đổi trạng thái" onClick={() => void act(() => patchJson(`/materials/fund-entries/${r.id}`, { status: r.status === "DONE" ? "PENDING" : "DONE" }), "Đã cập nhật.")}>{r.status === "DONE" ? "Đã về" : "Chờ về"}</Badge></td>
          <td className={tdCls}>{r.note ?? ""}</td><td className={`${tdCls} text-right`}><button type="button" className="text-[11px] text-slate-400 hover:text-rose-600" onClick={() => window.confirm("Xoá dòng vốn quỹ? Bản chụp được giữ trong nhật ký.") && void act(() => deleteJson(`/materials/fund-entries/${r.id}`), "Đã xoá.")}>Xoá</button></td></tr>)}
          {funds.length === 0 && <tr><td colSpan={5} className="py-3 text-center text-slate-500">Chưa có vốn quỹ.</td></tr>}</tbody>
        <tfoot><tr className="border-t-2 border-slate-200 bg-slate-50 font-semibold"><td className={tdCls}>Tổng đã về</td><td className={tdMoney}>{formatVndAmount(totalF)}</td><td className={tdCls} colSpan={3}>Chờ về: {formatVndAmount(pendingF)}</td></tr></tfoot></table></div>
      <Pager pager={pagerF} />
    </>}
    {showForm && <FormModal title={sub === "purchases" ? "Thêm nhập hàng" : "Thêm vốn quỹ"} onClose={() => setShowForm(false)}>
      {sub === "purchases" ? <div className="grid gap-2 sm:grid-cols-2">
        <label>Ngày<input type="date" className={inputCls} value={p.date} onChange={(e) => setP({ ...p, date: e.target.value })} /></label>
        <label>Loại hàng<input className={inputCls} value={p.category} onChange={(e) => setP({ ...p, category: e.target.value })} /></label>
        <label>Đơn giá (VNĐ)<input className={inputCls} inputMode="decimal" value={p.price} onChange={(e) => setP({ ...p, price: e.target.value })} /></label>
        <label>Số lượng<input className={inputCls} inputMode="numeric" value={p.qty} onChange={(e) => setP({ ...p, qty: e.target.value })} /></label>
        <label>Thanh toán<select className={inputCls} value={p.status} onChange={(e) => setP({ ...p, status: e.target.value })}><option value="PAID">Đã thanh toán</option><option value="UNPAID">Chưa thanh toán</option></select></label>
      </div> : <div className="grid gap-2 sm:grid-cols-2">
        <label>Ngày<input type="date" className={inputCls} value={f.date} onChange={(e) => setF({ ...f, date: e.target.value })} /></label>
        <label>Số tiền (VNĐ)<input className={inputCls} inputMode="numeric" value={f.amount} onChange={(e) => setF({ ...f, amount: e.target.value })} /></label>
        <label>Trạng thái<select className={inputCls} value={f.status} onChange={(e) => setF({ ...f, status: e.target.value })}><option value="DONE">Đã về</option><option value="PENDING">Chờ về</option></select></label>
        <label>Ghi chú<input className={inputCls} value={f.note} onChange={(e) => setF({ ...f, note: e.target.value })} /></label>
      </div>}
      <Notice {...msg} />
      <button type="button" className="btn primary" onClick={() => void (sub === "purchases" ? addPurchase() : addFund())}>{sub === "purchases" ? "Thêm nhập hàng" : "Thêm vốn quỹ"}</button>
    </FormModal>}
    {showImport && <ImportModal onClose={() => setShowImport(false)} onDone={() => void load()} />}
  </div>;
}
