"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { fetchJson, patchJson, postJson } from "../../lib/api";
import { BUYER_KINDS } from "../../lib/materials.mjs";
import { Badge, CopyButton, Notice, PartyBadge, Pager, errText, inputCls, tableCls, tdCls, thCls, usePager } from "./shared";

type Via = {
  id: number; fb_uid: string; customer_id?: number | null; status: "LIVE" | "DIE"; buyer_label: string | null; email: string | null; backup_email: string | null; note: string | null;
  has_fb_password: boolean; has_two_fa: boolean; has_email_password: boolean; has_cookie: boolean; has_token: boolean;
};
type Revealed = { id: number; fb_password: string | null; two_fa: string | null; email_password: string | null; cookie: string | null; token: string | null };
const SECRET_LABELS: Array<[keyof Revealed, string]> = [["fb_password", "MK"], ["two_fa", "2FA"], ["email_password", "Hotmail Pass"], ["cookie", "Cookie"], ["token", "Token"]];
const REVEAL_SECONDS = 30;

export default function ViasTab({ isAdmin }: { isAdmin: boolean }) {
  const [rows, setRows] = useState<Via[]>([]);
  const [status, setStatus] = useState("");
  const [kind, setKind] = useState("ALL");
  const [q, setQ] = useState("");
  const [revealed, setRevealed] = useState<Revealed | null>(null);
  const [msg, setMsg] = useState({ text: "", error: false });
  const pager = usePager(rows, `${status}|${kind}|${q}`);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const load = useCallback(async () => {
    const p = new URLSearchParams({ kind });
    if (status) p.set("status", status);
    if (q.trim()) p.set("q", q.trim());
    try { setRows(await fetchJson<Via[]>(`/materials/vias?${p}`)); setMsg({ text: "", error: false }); }
    catch (e) { setMsg({ text: errText(e), error: true }); }
  }, [status, kind, q]);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => () => { if (timer.current) clearTimeout(timer.current); }, []);

  const hide = () => { setRevealed(null); if (timer.current) clearTimeout(timer.current); };
  const reveal = async (via: Via) => {
    try {
      setRevealed(await postJson<Revealed>(`/materials/vias/${via.id}/reveal`, {}, { detailedErrors: true }));
      if (timer.current) clearTimeout(timer.current);
      timer.current = setTimeout(() => setRevealed(null), REVEAL_SECONDS * 1000);  // tự ẩn lại
    } catch (e) { setMsg({ text: errText(e), error: true }); }
  };
  const toggle = async (via: Via) => {
    try { await patchJson(`/materials/vias/${via.id}`, { status: via.status === "LIVE" ? "DIE" : "LIVE" }, { detailedErrors: true }); await load(); }
    catch (e) { setMsg({ text: errText(e), error: true }); }
  };

  return <div className="space-y-3 text-xs">
    <div className="flex flex-wrap gap-3">
      <label>Trạng thái<select className={inputCls} value={status} onChange={(e) => setStatus(e.target.value)}><option value="">Tất cả</option><option>LIVE</option><option>DIE</option></select></label>
      <label>Khách<select className={inputCls} value={kind} onChange={(e) => setKind(e.target.value)}>{BUYER_KINDS.map(([v, l]: [string, string]) => <option key={v} value={v}>{l}</option>)}</select></label>
      <label>UID<input className={inputCls} value={q} onChange={(e) => setQ(e.target.value)} /></label>
    </div>
    <p className="text-slate-500">MK, 2FA, Hotmail Pass, Cookie và Token được mã hóa trong DB và mặc định ẩn.{isAdmin ? ` Bấm “Hiện” sẽ ghi nhật ký truy cập; dữ liệu tự ẩn sau ${REVEAL_SECONDS}s.` : " Chỉ OWNER/ADMIN được xem."}</p>
    <Notice {...msg} />
    {revealed && <div className="rounded-lg border border-amber-300 bg-amber-50 p-3">
      <div className="mb-2 flex items-center justify-between"><b>Thông tin nhạy cảm VIA #{revealed.id}</b><button type="button" className="btn" onClick={hide}>Ẩn</button></div>
      {SECRET_LABELS.map(([key, label]) => <div key={key} className="flex items-center gap-2 py-0.5">
        <span className="w-24 text-slate-600">{label}</span><code className="min-w-0 flex-1 truncate">{revealed[key] ?? "—"}</code>{revealed[key] && <CopyButton value={String(revealed[key])} />}</div>)}
    </div>}
    <div className="overflow-x-auto"><table className={tableCls}><thead><tr className="bg-slate-50"><th className={thCls}>UID</th><th className={thCls}>Trạng thái</th><th className={thCls}>Khách</th><th className={thCls}>Email</th><th className={thCls}>Bí mật</th><th className={thCls} /></tr></thead>
      <tbody>{pager.rows.map((v) => <tr key={v.id} className="border-t border-slate-100 hover:bg-slate-50">
        <td className={`${tdCls} font-mono`}>{v.fb_uid} <CopyButton value={v.fb_uid} /></td>
        <td className={tdCls}><Badge as="button" tone={v.status} disabled={!isAdmin} title={isAdmin ? "Bấm để đổi LIVE/DIE" : undefined} onClick={() => void toggle(v)}>{v.status}</Badge></td>
        <td className={tdCls}>{v.buyer_label ? <>{v.buyer_label} <PartyBadge kind={v.customer_id ? "CRM" : "RETAIL"} /></> : <span className="text-slate-400">—</span>}</td>
        <td className={tdCls}>{v.email ?? <span className="text-slate-400">—</span>}</td>
        <td className={tdCls}>{[["MK", v.has_fb_password], ["2FA", v.has_two_fa], ["Mail", v.has_email_password], ["Cookie", v.has_cookie], ["Token", v.has_token]].filter(([, on]) => on).map(([l]) => <span key={String(l)} className="mr-1 rounded bg-slate-100 px-1 py-0.5 text-[11px] text-slate-600">{l} ••••</span>)}</td>
        <td className={`${tdCls} text-right`}>{isAdmin && <button type="button" className="btn" onClick={() => void reveal(v)}>Hiện</button>}</td></tr>)}
        {rows.length === 0 && <tr><td colSpan={6} className="py-3 text-center text-slate-500">Chưa có VIA.</td></tr>}</tbody></table></div>
    <Pager pager={pager} />
  </div>;
}
