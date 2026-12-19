"use client";

import { useEffect, useState } from "react";
import { fetchJson } from "../../lib/api";
import { Modal } from "../../components/ui/index";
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
  return <p role={error ? "alert" : "status"} className={`text-xs ${error ? "text-[var(--danger)]" : "text-[var(--success)]"}`}>{text}</p>;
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

export const inputCls = "mt-1 block w-full";

const TONE_BADGE: Record<BadgeTone, string> = {
  ok: "success", bad: "danger", warn: "warning", crm: "info", retail: "neutral", muted: "neutral",
};

/** Badge màu theo token: tone suy từ nhãn (LIVE/DONE xanh lá, DIE/CHƯA TT đỏ, CRM xanh dương, Lẻ trung tính…). */
export function Badge({ children, tone, as = "span", onClick, title, disabled }: {
  children: React.ReactNode; tone?: BadgeTone | string; as?: "span" | "button"; onClick?: () => void; title?: string; disabled?: boolean;
}) {
  const resolved = (tone && tone in TONE_BADGE ? tone : badgeTone(tone ?? (typeof children === "string" ? children : ""))) as BadgeTone;
  const cls = `badge ${TONE_BADGE[resolved]}`;
  if (as === "button") return <button type="button" title={title} disabled={disabled} onClick={onClick} className={`${cls} ${disabled ? "cursor-default" : "cursor-pointer hover:brightness-95"}`}>{children}</button>;
  return <span className={cls} title={title}>{children}</span>;
}

/** Badge loại khách: Khách CRM (xanh dương) / Khách lẻ (trung tính). */
export function PartyBadge({ kind }: { kind: "CRM" | "RETAIL" | string }) {
  return kind === "CRM" ? <Badge tone="crm">Khách CRM</Badge> : <Badge tone="retail">Khách lẻ</Badge>;
}

/** Dropdown trạng thái ngay trên dòng: đổi là gọi onChange (PATCH) ngay; xanh = Đã thanh toán/LIVE, đỏ = Chưa thanh toán/DIE (class `.select-tone`, token màu). */
export function StatusSelect({ value, options, onChange, disabled, label }: {
  value: string; options: Array<[string, string]>; onChange: (next: string) => void; disabled?: boolean; label: string;
}) {
  const tone = badgeTone(options.find(([v]) => v === value)?.[1] ?? value);
  return <select aria-label={label} disabled={disabled} value={value} onChange={(e) => onChange(e.target.value)} data-tone={tone}
    className={`select-tone ${tone}${disabled ? " cursor-default" : ""}`}>
    {options.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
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
  return <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border)] pt-2 text-xs text-[var(--text-2)]">
    <span>{pageLabel(pager)}</span>
    <div className="flex items-center gap-2">
      <label className="flex items-center gap-1">Dòng/trang
        <select value={pager.size} onChange={(e) => pager.setSize(Number(e.target.value))}>
          {PAGE_SIZES.map((n: number) => <option key={n} value={n}>{n}</option>)}</select></label>
      <button type="button" className="btn" disabled={pager.page <= 1} onClick={() => pager.setPage(pager.page - 1)}>‹ Trước</button>
      <span>{pager.page}/{pager.pages}</span>
      <button type="button" className="btn" disabled={pager.page >= pager.pages} onClick={() => pager.setPage(pager.page + 1)}>Sau ›</button>
    </div>
  </div>;
}

/** Hộp thoại chứa form thêm mới (Modal chuẩn: Esc/click nền để đóng). */
export function FormModal({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  return <Modal title={title} size="lg" onClose={onClose}><div className="space-y-3 p-4 text-xs">{children}</div></Modal>;
}

export const tableCls = "w-full";
export const thCls = "text-left";
export const tdCls = "";
export const tdMoney = "num";
