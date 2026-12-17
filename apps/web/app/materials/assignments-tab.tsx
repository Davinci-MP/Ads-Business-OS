"use client";

import { useCallback, useEffect, useState } from "react";
import { fetchJson, postJson } from "../../lib/api";
import { BUYER_KINDS } from "../../lib/materials.mjs";
import { Badge, CopyButton, FormModal, Notice, PartyBadge, Pager, errText, inputCls, tableCls, tdCls, thCls, useParties, usePager } from "./shared";

type Assignment = {
  id: number; assigned_date: string | null; via_fb_uid: string | null; ad_account_id: string; account_name: string | null; buyer_label: string | null; customer_id?: number | null;
  status: "LIVE" | "DIE"; flag_note: string | null; crm_live_status: string | null; status_mismatch: boolean;
};

export default function AssignmentsTab() {
  const { customers, buyers, reloadBuyers } = useParties();
  const [rows, setRows] = useState<Assignment[]>([]);
  const [kind, setKind] = useState("ALL");
  const [status, setStatus] = useState("");
  const [q, setQ] = useState("");
  const [showForm, setShowForm] = useState(false);
  const [msg, setMsg] = useState({ text: "", error: false });
  const [form, setForm] = useState({ date: new Date().toISOString().slice(0, 10), via: "", act: "", name: "", mode: "CRM", customerId: "", buyerName: "" });
  const pager = usePager(rows, `${kind}|${status}|${q}`);
  const set = (change: Partial<typeof form>) => setForm((f) => ({ ...f, ...change }));

  const load = useCallback(async () => {
    const p = new URLSearchParams({ kind });
    if (status) p.set("status", status);
    if (q.trim()) p.set("q", q.trim());
    try { setRows(await fetchJson<Assignment[]>(`/materials/assignments?${p}`)); setMsg({ text: "", error: false }); }
    catch (e) { setMsg({ text: errText(e), error: true }); }
  }, [kind, status, q]);
  useEffect(() => { void load(); }, [load]);

  const submit = async () => {
    if (!form.act.trim()) { setMsg({ text: "Nhập ID TKQC.", error: true }); return; }
    const body: Record<string, unknown> = { assigned_date: form.date || null, via_fb_uid: form.via.trim() || null, ad_account_id: form.act.trim(), account_name: form.name.trim() || null };
    if (form.mode === "CRM" && form.customerId) body.customer_id = Number(form.customerId);
    if (form.mode === "RETAIL" && form.buyerName.trim()) body.buyer_name = form.buyerName.trim();
    try {
      await postJson("/materials/assignments", body, { detailedErrors: true });
      set({ act: "", name: "" });
      setShowForm(false);
      setMsg({ text: "Đã ghi cấp phát TKQC.", error: false });
      await Promise.all([load(), reloadBuyers()]);
    } catch (e) { setMsg({ text: errText(e), error: true }); }
  };

  return <div className="space-y-3 text-xs">
    <div className="flex flex-wrap items-end gap-3">
      <label>Khách<select className={inputCls} value={kind} onChange={(e) => setKind(e.target.value)}>{BUYER_KINDS.map(([v, l]: [string, string]) => <option key={v} value={v}>{l}</option>)}</select></label>
      <label>Trạng thái lúc cấp<select className={inputCls} value={status} onChange={(e) => setStatus(e.target.value)}><option value="">Tất cả</option><option>LIVE</option><option>DIE</option></select></label>
      <label>ID TKQC<input className={inputCls} value={q} onChange={(e) => setQ(e.target.value)} /></label>
      <button type="button" className="btn primary ml-auto" onClick={() => setShowForm(true)}>+ Ghi cấp phát</button>
    </div>
    <Notice {...msg} />
    <div className="overflow-x-auto"><table className={tableCls}><thead><tr className="bg-slate-50"><th className={thCls}>Ngày cấp</th><th className={thCls}>ID VIA</th><th className={thCls}>ID TKQC</th><th className={thCls}>Tên TK</th><th className={thCls}>Khách</th><th className={thCls}>Lúc cấp</th><th className={thCls}>SMIT hiện tại</th></tr></thead>
      <tbody>{pager.rows.map((a) => <tr key={a.id} className={`border-t border-slate-100 hover:bg-slate-50 ${a.status_mismatch ? "bg-amber-50" : ""}`}>
        <td className={tdCls}>{a.assigned_date ?? "—"}</td><td className={`${tdCls} font-mono`}>{a.via_fb_uid ?? "—"}</td>
        <td className={`${tdCls} font-mono`}>{a.ad_account_id} <CopyButton value={a.ad_account_id} /></td><td className={tdCls}>{a.account_name ?? "—"}</td>
        <td className={tdCls}>{a.buyer_label ? <>{a.buyer_label} <PartyBadge kind={a.customer_id ? "CRM" : "RETAIL"} /></> : <span className="text-slate-400">—</span>}</td>
        <td className={tdCls}><Badge tone={a.status}>{a.status}</Badge>{a.flag_note ? <span className="ml-1 rounded bg-slate-100 px-1 py-0.5 text-[11px] text-slate-600">{a.flag_note}</span> : null}</td>
        <td className={tdCls}>{a.crm_live_status
          ? (a.status_mismatch ? <span className="inline-flex items-center rounded bg-amber-400 px-1.5 py-0.5 text-[11px] font-bold text-amber-950 ring-2 ring-amber-500">⚠ Lệch: cấp {a.status} → SMIT {a.crm_live_status}</span> : <Badge tone={a.crm_live_status}>{a.crm_live_status}</Badge>)
          : <span className="text-[11px] text-slate-400">Chưa có trên SMIT</span>}</td></tr>)}
        {rows.length === 0 && <tr><td colSpan={7} className="py-3 text-center text-slate-500">Chưa có TKQC được cấp.</td></tr>}</tbody></table></div>
    <Pager pager={pager} />
    {showForm && <FormModal title="Ghi cấp phát TKQC" onClose={() => setShowForm(false)}>
      <div className="grid gap-2 sm:grid-cols-2">
        <label>Ngày cấp<input type="date" className={inputCls} value={form.date} onChange={(e) => set({ date: e.target.value })} /></label>
        <label>ID VIA<input className={inputCls} value={form.via} onChange={(e) => set({ via: e.target.value })} /></label>
        <label>ID TKQC<input className={inputCls} value={form.act} onChange={(e) => set({ act: e.target.value })} /></label>
        <label>Tên TK<input className={inputCls} value={form.name} onChange={(e) => set({ name: e.target.value })} /></label>
        <label>Loại khách<select className={inputCls} value={form.mode} onChange={(e) => set({ mode: e.target.value })}><option value="CRM">Khách CRM</option><option value="RETAIL">Khách lẻ</option></select></label>
        {form.mode === "CRM" ? <label>Khách CRM<select className={inputCls} value={form.customerId} onChange={(e) => set({ customerId: e.target.value })}>
          <option value="">Chưa gán</option>{customers.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label>
          : <label>Khách lẻ<input className={inputCls} list="assign-buyers" value={form.buyerName} onChange={(e) => set({ buyerName: e.target.value })} />
            <datalist id="assign-buyers">{buyers.map((b) => <option key={b.id} value={b.name} />)}</datalist></label>}
      </div>
      <Notice {...msg} />
      <button type="button" className="btn primary" onClick={() => void submit()}>Ghi cấp phát</button>
    </FormModal>}
  </div>;
}
