"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { fetchJson, patchJson, postJson, postText } from "../../lib/api";
import { BUYER_KINDS, PAYMENT_OPTIONS, buildSellBody, countViaLines, exportFileName, sellPreview } from "../../lib/materials.mjs";
import { Badge, CopyButton, FormModal, Notice, Pager, errText, inputCls, tableCls, tdCls, thCls, useParties, usePager } from "./shared";

type Via = {
  id: number; fb_uid: string; customer_id?: number | null; status: "LIVE" | "DIE"; buyer_label: string | null; email: string | null; backup_email: string | null; note: string | null;
  has_fb_password: boolean; has_two_fa: boolean; has_email_password: boolean; has_cookie: boolean; has_token: boolean;
};
type Revealed = { id: number; fb_password: string | null; two_fa: string | null; email_password: string | null; cookie: string | null; token: string | null };
const SECRET_LABELS: Array<[keyof Revealed, string]> = [["fb_password", "MK"], ["two_fa", "2FA"], ["email_password", "Hotmail Pass"], ["cookie", "Cookie"], ["token", "Token"]];
const REVEAL_SECONDS = 30;
type ImportResult = { created: number; updated: number; unchanged: number; assignments_created?: number; assignments_updated?: number; errors: Array<{ line: number; reason: string }> };
type CheckResult = { checked: number; live: number; die: number; unknown: number };
const today = () => new Date().toISOString().slice(0, 10);

function saveTextFile(text: string, filename: string) {
  const url = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

export default function ViasTab({ isAdmin }: { isAdmin: boolean }) {
  const [rows, setRows] = useState<Via[]>([]);
  const [status, setStatus] = useState("");
  const [kind, setKind] = useState("ALL");
  const [q, setQ] = useState("");
  const [revealed, setRevealed] = useState<Revealed | null>(null);
  const [msg, setMsg] = useState({ text: "", error: false });
  const pager = usePager(rows, `${status}|${kind}|${q}`);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [checking, setChecking] = useState(false);
  const [showImport, setShowImport] = useState(false);
  const [showSell, setShowSell] = useState(false);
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

  const pageIds = pager.rows.map((v) => v.id);
  const allOnPage = pageIds.length > 0 && pageIds.every((id) => selected.has(id));
  const toggleOne = (id: number) => setSelected((prev) => { const next = new Set(prev); if (next.has(id)) next.delete(id); else next.add(id); return next; });
  const togglePage = () => setSelected((prev) => { const next = new Set(prev); pageIds.forEach((id) => (allOnPage ? next.delete(id) : next.add(id))); return next; });
  const exportTxt = async () => {
    try {
      const file = await postText("/materials/vias/export", { via_ids: [...selected], format: "full" }, { detailedErrors: true });
      saveTextFile(file.text, file.filename);
      setMsg({ text: `Đã tải ${file.filename} (${selected.size} VIA, đủ UID|MK|2FA|HOTMAIL|PASS_MAIL|MAIL_BACKUP|COOKIE|TOKEN). Việc xuất được ghi nhật ký.`, error: false });
    } catch (e) { setMsg({ text: errText(e), error: true }); }
  };
  const checkLive = async () => {
    const ids = selected.size > 0 ? [...selected] : pageIds;  // không tick: check trang đang xem
    if (ids.length === 0) return;
    setChecking(true);
    try {
      const r = await postJson<CheckResult>("/materials/vias/check-live", { via_ids: ids.slice(0, 100) }, { detailedErrors: true });
      setMsg({ text: `Đã check ${r.checked} UID: ${r.live} LIVE, ${r.die} DIE, ${r.unknown} không xác định (giữ nguyên trạng thái cũ).`, error: false });
      await load();
    } catch (e) { setMsg({ text: errText(e), error: true }); } finally { setChecking(false); }
  };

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
      <div className="ml-auto flex gap-2">
        {selected.size === 0 && <button type="button" className="btn" disabled={checking} onClick={() => void checkLive()}>{checking ? "Đang check…" : "Check Live"}</button>}
        {isAdmin && <button type="button" className="btn primary" onClick={() => setShowImport(true)}>+ Import VIA</button>}
      </div>
    </div>
    {selected.size > 0 && <div className="flex flex-wrap items-center gap-2 rounded-lg border border-blue-200 bg-blue-50 px-3 py-2">
      <b>Đã chọn {selected.size} VIA</b>
      <button type="button" className="btn" disabled={checking} onClick={() => void checkLive()}>{checking ? "Đang check…" : `Check Live (${selected.size})`}</button>
      <button type="button" className="btn primary" onClick={() => setShowSell(true)}>Xuất hàng ({selected.size})</button>
      <button type="button" className="btn" onClick={() => void exportTxt()}>Xuất file .txt ({selected.size})</button>
      <button type="button" className="btn" onClick={() => setSelected(new Set())}>Bỏ chọn</button>
    </div>}
    <p className="text-slate-500">MK, 2FA, Hotmail Pass, Cookie và Token được mã hóa trong DB và mặc định ẩn.{isAdmin ? ` Bấm “Hiện” sẽ ghi nhật ký truy cập; dữ liệu tự ẩn sau ${REVEAL_SECONDS}s.` : " Chỉ OWNER/ADMIN được xem."}</p>
    <Notice {...msg} />
    {revealed && <div className="rounded-lg border border-amber-300 bg-amber-50 p-3">
      <div className="mb-2 flex items-center justify-between"><b>Thông tin nhạy cảm VIA #{revealed.id}</b><button type="button" className="btn" onClick={hide}>Ẩn</button></div>
      {SECRET_LABELS.map(([key, label]) => <div key={key} className="flex items-center gap-2 py-0.5">
        <span className="w-24 text-slate-600">{label}</span><code className="min-w-0 flex-1 truncate">{revealed[key] ?? "—"}</code>{revealed[key] && <CopyButton value={String(revealed[key])} />}</div>)}
    </div>}
    <div className="overflow-x-auto"><table className={tableCls}><thead><tr className="bg-slate-50"><th className={`${thCls} w-8`}><input type="checkbox" aria-label="Chọn tất cả VIA trong trang" checked={allOnPage} onChange={togglePage} /></th><th className={thCls}>UID</th><th className={thCls}>Trạng thái</th><th className={thCls}>Khách</th><th className={thCls}>Email</th><th className={thCls}>Bí mật</th><th className={thCls} /></tr></thead>
      <tbody>{pager.rows.map((v) => <tr key={v.id} className={`border-t border-slate-100 hover:bg-slate-50 ${selected.has(v.id) ? "bg-blue-50" : ""}`}>
        <td className={tdCls}><input type="checkbox" aria-label={`Chọn VIA ${v.fb_uid}`} checked={selected.has(v.id)} onChange={() => toggleOne(v.id)} /></td>
        <td className={`${tdCls} font-mono`}>{v.fb_uid} <CopyButton value={v.fb_uid} /></td>
        <td className={tdCls}><Badge as="button" tone={v.status} disabled={!isAdmin} title={isAdmin ? "Bấm để đổi LIVE/DIE" : undefined} onClick={() => void toggle(v)}>{v.status}</Badge></td>
        <td className={tdCls}>{v.buyer_label ?? <span className="text-slate-400">—</span>}</td>
        <td className={tdCls}>{v.email ?? <span className="text-slate-400">—</span>}</td>
        <td className={tdCls}>{[["MK", v.has_fb_password], ["2FA", v.has_two_fa], ["Mail", v.has_email_password], ["Cookie", v.has_cookie], ["Token", v.has_token]].filter(([, on]) => on).map(([l]) => <span key={String(l)} className="mr-1 rounded bg-slate-100 px-1 py-0.5 text-[11px] text-slate-600">{l} ••••</span>)}</td>
        <td className={`${tdCls} text-right`}>{isAdmin && <button type="button" className="btn" onClick={() => void reveal(v)}>Hiện</button>}</td></tr>)}
        {rows.length === 0 && <tr><td colSpan={7} className="py-3 text-center text-slate-500">Chưa có VIA.</td></tr>}</tbody></table></div>
    <Pager pager={pager} />
    {showImport && <ImportViasModal onClose={() => setShowImport(false)} onDone={() => void load()} />}
    {showSell && <SellModal ids={[...selected]} onClose={() => setShowSell(false)} onDone={(text) => { setShowSell(false); setSelected(new Set()); setMsg({ text, error: false }); void load(); }} />}
  </div>;
}

function ImportViasModal({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const [text, setText] = useState("");
  const [adText, setAdText] = useState("");
  const [showAd, setShowAd] = useState(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<ImportResult | null>(null);
  const [msg, setMsg] = useState({ text: "", error: false });
  const lines = countViaLines(text);
  const run = async () => {
    setBusy(true);
    try {
      const r = await postJson<ImportResult>("/materials/vias/import-text", showAd && adText.trim() ? { text, ad_accounts_text: adText } : { text }, { detailedErrors: true });
      setResult(r);
      const ads = (r.assignments_created ?? 0) + (r.assignments_updated ?? 0) > 0 ? ` · TKQC đi kèm: mới ${r.assignments_created ?? 0}, cập nhật ${r.assignments_updated ?? 0} (xem Tab 4)` : "";
      setMsg({ text: `Mới ${r.created} · cập nhật ${r.updated} · giữ nguyên ${r.unchanged} · lỗi ${r.errors.length}${ads}.`, error: r.errors.length > 0 && r.created + r.updated + r.unchanged === 0 });
      if (r.created + r.updated > 0) { setText(""); setAdText(""); onDone(); }
    } catch (e) { setMsg({ text: errText(e), error: true }); } finally { setBusy(false); }
  };
  return <FormModal title="Import VIA (dán dàn, phân tách bằng |)" onClose={onClose}>
    <p className="text-slate-500">Mỗi dòng 1 VIA: <code>UID|MK|2FA|HOTMAIL|PASS_MAIL|MAIL_BACKUP|COOKIE|TOKEN</code> (số cột linh hoạt, tối thiểu <code>UID|MK</code>). MK, 2FA, PASS_MAIL, cookie, token được mã hóa khi lưu; cột email chỉ nhận chuỗi có @. Trùng UID thì cập nhật, không tạo trùng. Muốn kèm TKQC: thêm ID cuối dòng <code>...|ID_TKQC</code> (nhiều ID: <code>ID1,ID2</code>) hoặc dùng ô bên dưới; TKQC tự được ghi sang Tab 4 kèm VIA.</p>
    <textarea className={`${inputCls} h-48 font-mono`} spellCheck={false} autoComplete="off" placeholder="61500000001|matkhau|JBSWY3DPEHPK3PXP|a@hotmail.com|passmail|backup@mail.com" value={text} onChange={(e) => setText(e.target.value)} />
    <label className="flex items-center gap-2"><input type="checkbox" checked={showAd} onChange={(e) => setShowAd(e.target.checked)} />TKQC đi kèm (tuỳ chọn)</label>
    {showAd && <label>ID TKQC theo từng dòng VIA (dòng n ứng với dòng n ở trên; nhiều ID cách nhau dấu phẩy)
      <textarea className={`${inputCls} h-24 font-mono`} spellCheck={false} autoComplete="off" aria-label="TKQC đi kèm" placeholder={"2169582450650033\n2169582450650034,2169582450650035"} value={adText} onChange={(e) => setAdText(e.target.value)} /></label>}
    <div className="flex items-center gap-3"><button type="button" className="btn primary" disabled={busy || lines === 0} onClick={() => void run()}>{busy ? "Đang import…" : `Import ${lines} dòng`}</button>
      <Notice {...msg} /></div>
    {result && result.errors.length > 0 && <ul className="max-h-32 overflow-auto text-rose-700">{result.errors.map((er) => <li key={er.line}>Dòng {er.line}: {er.reason}</li>)}</ul>}
  </FormModal>;
}

function SellModal({ ids, onClose, onDone }: { ids: number[]; onClose: () => void; onDone: (text: string) => void }) {
  const { customers, buyers, reloadBuyers } = useParties();
  const [f, setF] = useState({ saleDate: today(), mode: "CRM", customerId: "", buyerId: "", buyerName: "", unitPrice: "", paymentStatus: "UNPAID", note: "" });
  const [autoTxt, setAutoTxt] = useState(true);
  const [exported, setExported] = useState<{ text: string; filename: string; summary: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState({ text: "", error: false });
  const set = (change: Partial<typeof f>) => setF((prev) => ({ ...prev, ...change }));
  const preview = sellPreview(ids.length, f.unitPrice);
  const submit = async () => {
    const built = buildSellBody({ viaIds: ids, saleDate: f.saleDate, unitPrice: f.unitPrice, paymentStatus: f.paymentStatus, note: f.note,
      party: f.mode === "CRM" ? { mode: "CRM", customerId: f.customerId } : { mode: "RETAIL", buyerId: f.buyerId, buyerName: f.buyerName } });
    if (built.error) { setMsg({ text: built.error, error: true }); return; }
    setBusy(true);
    try {
      await postJson("/materials/vias/sell", built.body, { detailedErrors: true });
      void reloadBuyers();
      const summary = `Đã xuất ${ids.length} VIA và tạo 1 đơn bán ${preview ?? ""}.`;
      if (!autoTxt) { onDone(summary); return; }
      const who = f.mode === "CRM" ? customers.find((c) => String(c.id) === f.customerId)?.name : f.buyerName;
      try {
        const file = await postText("/materials/vias/export", { via_ids: ids, format: "full" }, { detailedErrors: true });
        const filename = exportFileName(who, f.saleDate);
        saveTextFile(file.text, filename);
        setExported({ text: file.text, filename, summary });  // đơn đã tạo xong; giữ modal để Copy nội dung nếu cần
      } catch (e) { onDone(`${summary} Nhưng tải file .txt lỗi: ${errText(e)} (dùng nút “Xuất file .txt” ở Tab 3).`); }
      setBusy(false);
    } catch (e) { setMsg({ text: errText(e), error: true }); setBusy(false); }
  };
  if (exported) return <FormModal title="Đã xuất hàng" onClose={() => onDone(exported.summary)}>
    <p className="font-medium text-emerald-700">{exported.summary}</p>
    <p>Đã tải về <b>{exported.filename}</b>. Nội dung chứa mật khẩu/2FA/cookie/token — chỉ gửi cho đúng khách.</p>
    <div className="flex gap-2"><CopyButton value={exported.text} label="Copy nội dung" />
      <button type="button" className="btn" onClick={() => saveTextFile(exported.text, exported.filename)}>Tải lại file</button>
      <button type="button" className="btn primary" onClick={() => onDone(exported.summary)}>Đóng</button></div>
  </FormModal>;
  return <FormModal title={`Xuất hàng (${ids.length} VIA)`} onClose={onClose}>
    <div className="grid gap-2 sm:grid-cols-2">
      <label>Ngày bán<input type="date" className={inputCls} value={f.saleDate} onChange={(e) => set({ saleDate: e.target.value })} /></label>
      <label>Loại khách<select className={inputCls} value={f.mode} onChange={(e) => set({ mode: e.target.value })}><option value="CRM">Khách CRM</option><option value="RETAIL">Khách lẻ</option></select></label>
      {f.mode === "CRM" ? <label>Khách CRM<select className={inputCls} value={f.customerId} onChange={(e) => set({ customerId: e.target.value })}>
        <option value="">Chọn khách…</option>{customers.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select></label>
        : <label>Khách lẻ (chọn hoặc gõ tên mới)<input className={inputCls} list="sell-buyers" value={f.buyerName}
            onChange={(e) => { const hit = buyers.find((b) => b.name.toLowerCase() === e.target.value.trim().toLowerCase()); set({ buyerName: e.target.value, buyerId: hit ? String(hit.id) : "" }); }} />
          <datalist id="sell-buyers">{buyers.map((b) => <option key={b.id} value={b.name} />)}</datalist></label>}
      <label>Đơn giá (USD / VIA)<input className={inputCls} inputMode="decimal" placeholder="7" value={f.unitPrice} onChange={(e) => set({ unitPrice: e.target.value })} /></label>
      <label>Trạng thái thanh toán<select className={inputCls} value={f.paymentStatus} onChange={(e) => set({ paymentStatus: e.target.value })}>{PAYMENT_OPTIONS.map(([v, l]: [string, string]) => <option key={v} value={v}>{l}</option>)}</select></label>
      <label>Ghi chú (tuỳ chọn)<input className={inputCls} value={f.note} onChange={(e) => set({ note: e.target.value })} /></label>
    </div>
    <label className="flex items-center gap-2"><input type="checkbox" checked={autoTxt} onChange={(e) => setAutoTxt(e.target.checked)} />
      Tự động tải file .txt gửi khách (đầy đủ UID|MK|2FA|HOTMAIL|PASS|MAIL_BACKUP|COOKIE|TOKEN)</label>
    <Notice {...msg} />
    <div className="flex items-center gap-3">
      <button type="button" className="btn primary" disabled={busy} onClick={() => void submit()}>{busy ? "Đang xuất…" : "Xác nhận xuất hàng"}</button>
      <span className="font-medium text-emerald-700">{preview ? `THÀNH TIỀN: ${preview}` : "Nhập đơn giá để xem thành tiền"}</span>
    </div>
  </FormModal>;
}
