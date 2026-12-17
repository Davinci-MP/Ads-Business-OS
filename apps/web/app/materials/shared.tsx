"use client";

import { useEffect, useState } from "react";
import { fetchJson } from "../../lib/api";
import { type BadgeTone, PAGE_SIZES, badgeTone, pageLabel, paginate } from "../../lib/materials.mjs";

export type CustomerRef = { id: number; name: string };
export type BuyerRef = { id: number; name: string; contact: string | null; linked_customer_id: number | null };

export function useParties() {
  const [customers, setCustomers] = useState<CustomerRef[]>([]);
  const [buyers, setBuyers] = useState<BuyerRef[]>([]);
  const reloadBuyers = () => fetchJson<BuyerRef[]>("/materials/buyers").then(setBuyers).catch(() => undefined);
  useEffect(() => {
    fetchJson<CustomerRef[]>("/customers").then(setCustomers).catch(() => undefined);
    void reloadBuyers();
  }, []);
  return { customers, buyers, reloadBuyers };
}

export function Notice({ text, error }: { text: string; error?: boolean }) {
  if (!text) return null;
  return <p role={error ? "alert" : "status"} className={`text-xs ${error ? "text-red-600" : "text-emerald-700"}`}>{text}</p>;
}

export function errText(e: unknown, fallback = "Không xử lý được."): string {
  return e instanceof Error ? e.message : fallback;
}

export async function copyText(text: string): Promise<boolean> {
  try { await navigator.clipboard.writeText(text); return true; } catch { return false; }
}

export function CopyButton({ value, label = "Copy" }: { value: string; label?: string }) {
  const [done, setDone] = useState(false);
  return <button type="button" className="btn" onClick={async () => { setDone(await copyText(value)); setTimeout(() => setDone(false), 1500); }}>{done ? "Đã copy" : label}</button>;
}

export const inputCls = "mt-1 block w-full rounded border border-slate-300 px-2 py-1 text-xs";

const TONE_CLS: Record<BadgeTone, string> = {
  ok: "bg-emerald-100 text-emerald-800",
  bad: "bg-rose-100 text-rose-800",
  warn: "bg-amber-100 text-amber-800",
  crm: "bg-blue-100 text-blue-800",
  retail: "bg-violet-100 text-violet-800",
  muted: "bg-slate-100 text-slate-600",
};

/** Badge màu: tone suy từ nhãn (LIVE/DONE xanh lá, DIE/CHƯA TT đỏ, CRM xanh dương, Lẻ tím…). */
export function Badge({ children, tone, as = "span", onClick, title, disabled }: {
  children: React.ReactNode; tone?: BadgeTone | string; as?: "span" | "button"; onClick?: () => void; title?: string; disabled?: boolean;
}) {
  const resolved = (tone && tone in TONE_CLS ? tone : badgeTone(tone ?? (typeof children === "string" ? children : ""))) as BadgeTone;
  const cls = `inline-flex items-center rounded px-1.5 py-0.5 text-[11px] font-semibold leading-4 ${TONE_CLS[resolved]}`;
  if (as === "button") return <button type="button" title={title} disabled={disabled} onClick={onClick} className={`${cls} ${disabled ? "cursor-default" : "cursor-pointer hover:brightness-95"}`}>{children}</button>;
  return <span className={cls} title={title}>{children}</span>;
}

/** Badge loại khách: Khách CRM (xanh dương) / Khách lẻ (tím). */
export function PartyBadge({ kind }: { kind: "CRM" | "RETAIL" | string }) {
  return kind === "CRM" ? <Badge tone="crm">Khách CRM</Badge> : <Badge tone="retail">Khách lẻ</Badge>;
}

// Màu ép bằng inline style: admin.css có rule `select { background: var(--surface) }` không nằm trong @layer nên thắng class Tailwind.
const SELECT_STYLE: Record<string, { background: string; borderColor: string; color: string }> = {
  ok: { background: "#dcfce7", borderColor: "#86efac", color: "#166534" },
  bad: { background: "#fee2e2", borderColor: "#fca5a5", color: "#991b1b" },
  warn: { background: "#fef3c7", borderColor: "#fcd34d", color: "#92400e" },
  muted: { background: "#f1f5f9", borderColor: "#cbd5e1", color: "#475569" },
};

/** Dropdown trạng thái ngay trên dòng: đổi là gọi onChange (PATCH) ngay; xanh = Đã thanh toán/LIVE, đỏ = Chưa thanh toán/DIE. */
export function StatusSelect({ value, options, onChange, disabled, label }: {
  value: string; options: Array<[string, string]>; onChange: (next: string) => void; disabled?: boolean; label: string;
}) {
  const tone = badgeTone(options.find(([v]) => v === value)?.[1] ?? value);
  const colors = SELECT_STYLE[tone] ?? SELECT_STYLE.muted;
  return <select aria-label={label} disabled={disabled} value={value} onChange={(e) => onChange(e.target.value)} data-tone={tone}
    style={{ ...colors, borderWidth: 1, borderStyle: "solid", borderRadius: 6, fontWeight: 600, fontSize: 11, minHeight: 26, padding: "2px 22px 2px 8px", cursor: disabled ? "default" : "pointer" }}>
    {options.map(([v, l]) => <option key={v} value={v} style={{ background: "#fff", color: "#0f172a" }}>{l}</option>)}
  </select>;
}

export function usePager<T>(rows: T[], resetKey: string = "") {
  const [page, setPage] = useState(1);
  const [size, setSize] = useState(PAGE_SIZES[0]);
  useEffect(() => { setPage(1); }, [resetKey, size, rows.length]);
  return { ...paginate(rows, page, size), size, setSize, setPage };
}

type PagerState = { page: number; pages: number; total: number; from: number; to: number; size: number; setSize: (n: number) => void; setPage: (n: number) => void };

export function Pager({ pager }: { pager: PagerState }) {
  return <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-100 pt-2 text-xs text-slate-600">
    <span>{pageLabel(pager)}</span>
    <div className="flex items-center gap-2">
      <label className="flex items-center gap-1">Dòng/trang
        <select className="rounded border border-slate-300 px-1 py-0.5" value={pager.size} onChange={(e) => pager.setSize(Number(e.target.value))}>
          {PAGE_SIZES.map((n: number) => <option key={n} value={n}>{n}</option>)}</select></label>
      <button type="button" className="btn" disabled={pager.page <= 1} onClick={() => pager.setPage(pager.page - 1)}>‹ Trước</button>
      <span>{pager.page}/{pager.pages}</span>
      <button type="button" className="btn" disabled={pager.page >= pager.pages} onClick={() => pager.setPage(pager.page + 1)}>Sau ›</button>
    </div>
  </div>;
}

/** Hộp thoại gọn để chứa form thêm mới; đóng bằng nút hoặc phím Esc. */
export function FormModal({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return <div role="dialog" aria-modal="true" aria-label={title} className="fixed inset-0 z-50 grid place-items-center bg-black/40 p-4">
    <div className="max-h-[90vh] w-full max-w-2xl space-y-3 overflow-auto rounded-xl bg-white p-4 text-xs text-slate-900 shadow-xl">
      <div className="flex items-center justify-between"><h2 className="text-sm font-bold">{title}</h2><button type="button" className="btn" onClick={onClose}>Đóng</button></div>
      {children}
    </div>
  </div>;
}

export const tableCls = "w-full text-xs";
export const thCls = "px-2 py-2 text-left font-medium text-slate-500";
export const tdCls = "px-2 py-1.5";
export const tdMoney = "px-2 py-1.5 text-right tabular-nums";
