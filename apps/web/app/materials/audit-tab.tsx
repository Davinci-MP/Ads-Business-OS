"use client";

import { useCallback, useEffect, useState } from "react";
import { fetchJson } from "../../lib/api";
import { AUDIT_ACTION_LABELS, PAGE_SIZES, auditActionLabel, auditSummary, auditTone, formatVnTime, pageLabel } from "../../lib/materials.mjs";
import { Badge, Notice, errText, inputCls, tableCls, tdCls, thCls } from "./shared";

type AuditItem = { id: number; created_at: string; actor: string; action: string; entity_type: string; entity_id: string; detail: Record<string, unknown> | null };
type AuditPage = { items: AuditItem[]; total: number; page: number; page_size: number; actors: string[]; actions: string[] };

/** Tab 6 — chỉ OWNER/ADMIN. Chỉ đọc; API trả 403 cho Staff. Chi tiết hiển thị dạng tóm tắt + JSON trước/sau (đã che khóa nhạy cảm ở backend). */
export default function AuditTab() {
  const [data, setData] = useState<AuditPage | null>(null);
  const [actor, setActor] = useState("");
  const [action, setAction] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [q, setQ] = useState("");
  const [page, setPage] = useState(1);
  const [size, setSize] = useState(PAGE_SIZES[0]);
  const [open, setOpen] = useState<number | null>(null);
  const [msg, setMsg] = useState({ text: "", error: false });

  const load = useCallback(async () => {
    const p = new URLSearchParams({ page: String(page), page_size: String(size) });
    if (actor) p.set("actor", actor);
    if (action) p.set("action", action);
    if (from) p.set("from_date", from);
    if (to) p.set("to_date", to);
    if (q.trim()) p.set("q", q.trim());
    try { setData(await fetchJson<AuditPage>(`/materials/audit-logs?${p}`)); setMsg({ text: "", error: false }); }
    catch (e) { setMsg({ text: errText(e), error: true }); }
  }, [page, size, actor, action, from, to, q]);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => { setPage(1); }, [actor, action, from, to, q, size]);

  const total = data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / size));
  const fromRow = total === 0 ? 0 : (page - 1) * size + 1;
  const toRow = Math.min(total, page * size);
  const actions = Array.from(new Set([...Object.keys(AUDIT_ACTION_LABELS), ...(data?.actions ?? [])]));

  return <div className="space-y-3 text-xs">
    <div className="flex flex-wrap items-end gap-3">
      <label>Nhân viên<select className={inputCls} value={actor} onChange={(e) => setActor(e.target.value)}><option value="">Tất cả</option>{(data?.actors ?? []).map((a) => <option key={a} value={a}>{a}</option>)}</select></label>
      <label>Hành động<select className={inputCls} value={action} onChange={(e) => setAction(e.target.value)}><option value="">Tất cả</option>{actions.map((a) => <option key={a} value={a}>{auditActionLabel(a)}</option>)}</select></label>
      <label>Từ ngày<input type="date" className={inputCls} value={from} onChange={(e) => setFrom(e.target.value)} /></label>
      <label>Đến ngày<input type="date" className={inputCls} value={to} onChange={(e) => setTo(e.target.value)} /></label>
      <label>Tìm kiếm<input className={inputCls} placeholder="UID, tên, mã đơn…" value={q} onChange={(e) => setQ(e.target.value)} /></label>
    </div>
    <p className="text-[var(--text-muted)]">Nhật ký chỉ đọc, không sửa/xoá được. Mật khẩu, 2FA, cookie, token không bao giờ được ghi vào đây.</p>
    <Notice {...msg} />
    <div className="overflow-x-auto"><table className={tableCls}><thead><tr><th className={thCls}>Thời gian (giờ VN)</th><th className={thCls}>Nhân viên</th><th className={thCls}>Hành động</th><th className={thCls}>Chi tiết</th></tr></thead>
      <tbody>{(data?.items ?? []).map((it) => <tr key={it.id} className="border-t border-[var(--border)] align-top hover:bg-[var(--surface-2)]">
        <td className={`${tdCls} whitespace-nowrap`}>{formatVnTime(it.created_at)}</td>
        <td className={tdCls}>{it.actor}</td>
        <td className={tdCls}><Badge tone={auditTone(it.action)}>{auditActionLabel(it.action)}</Badge></td>
        <td className={tdCls}>{auditSummary(it)}
          <button type="button" className="ml-2 link-action accent" onClick={() => setOpen(open === it.id ? null : it.id)}>{open === it.id ? "Ẩn JSON" : "Xem JSON"}</button>
          {open === it.id && <pre className="mt-1 max-h-48 overflow-auto rounded bg-[var(--surface-2)] p-2 text-xs">{JSON.stringify({ entity_type: it.entity_type, entity_id: it.entity_id, detail: it.detail }, null, 2)}</pre>}</td></tr>)}
        {data && data.items.length === 0 && <tr><td colSpan={4} className="py-3 text-center text-[var(--text-muted)]">Không có nhật ký phù hợp.</td></tr>}</tbody></table></div>
    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border)] pt-2 text-[var(--text-2)]">
      <span>{pageLabel({ from: fromRow, to: toRow, total })}</span>
      <div className="flex items-center gap-2">
        <label className="flex items-center gap-1">Dòng/trang
          <select className="rounded border border-[var(--border)] px-1 py-0.5" value={size} onChange={(e) => setSize(Number(e.target.value))}>{PAGE_SIZES.map((n: number) => <option key={n} value={n}>{n}</option>)}</select></label>
        <button type="button" className="btn" disabled={page <= 1} onClick={() => setPage(page - 1)}>‹ Trước</button>
        <span>{page}/{pages}</span>
        <button type="button" className="btn" disabled={page >= pages} onClick={() => setPage(page + 1)}>Sau ›</button>
      </div>
    </div>
  </div>;
}
