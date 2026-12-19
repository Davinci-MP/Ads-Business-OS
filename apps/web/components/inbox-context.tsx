"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { patchJson } from "../lib/api";
import {
  accountCounts, accountDot, billStatusLabel, botBadges, channelChips, copyText, filterAccounts, formatAmount, metaIsStale, pendingBillCount, sheetAmounts, sheetStatusHint,
  safeExternalUrl, spendCapText, type CtxAccount,
} from "../lib/inbox.mjs";

export type CtxBill = { id: number; status: string; amount: string | null; currency: string | null; note: string | null; created_at: string | null; suggested: boolean };
export type CtxCustomer = {
  id: number; name: string; telegram_username: string | null; team_name: string | null; responsible_staff: string[];
  allow_bot_inbox: boolean; bot_started: boolean | null;
  channels: Array<{ chat_id: string; label: string; type: "private" | "group" }>;
  finance: { month: string; balances: Record<string, string>; fee_percent: string; meta_spend: string | null; report_spend: string | null;
    meta_error: string | null; report_error: string | null;
    monthly_spend: Record<string, string> | null; budget_balance: Record<string, string> | null; sheet_status: string; sheet_source: string; meta_mode: string };
  customer_sheet_url: string | null; internal_sheet_url: string | null;
  recent_bills: CtxBill[]; internal_note: string; ad_accounts: CtxAccount[]; live_accounts: number; die_accounts: number;
};
export type CtxDetail = { kind: string; customers: CtxCustomer[] };

const fmtTime = (iso: string | null) => (iso ? new Date(iso).toLocaleString("vi-VN", { hour: "2-digit", minute: "2-digit", day: "2-digit", month: "2-digit" }) : "");
const toneClass = (tone: "ok" | "off") => `rounded-full border border-[var(--border)] px-2 py-px text-xs font-semibold ${tone === "ok" ? "bg-[var(--success-soft)] text-[var(--success)]" : "bg-[var(--surface-2)]"}`;
const BILL_TONE: Record<string, string> = { PENDING: "text-[var(--warning)]", APPROVED: "text-[var(--success)]", REJECTED: "text-[var(--danger)]" };

function Section({ title, right, children, id }: { title: React.ReactNode; right?: React.ReactNode; children: React.ReactNode; id: string }) {
  return (
    <section data-testid={`inbox-ctx-${id}`} className="flex flex-col gap-2 border-t border-[var(--border)] pt-3">
      <div className="flex items-center gap-2"><h3 className="text-xs font-bold uppercase tracking-wide flex-1 opacity-[0.75]" >{title}</h3>{right}</div>
      {children}
    </section>
  );
}

function AccountRow({ a }: { a: CtxAccount }) {
  const [copied, setCopied] = useState(false);
  const id = a.account_id || a.act_id;
  const copy = async () => { if (await copyText(id)) { setCopied(true); setTimeout(() => setCopied(false), 1500); } };
  return (
    <li className="text-xs flex flex-col gap-0.5 rounded-lg border border-[var(--border)] px-2 py-[6px]">
      <div className="font-semibold truncate" title={a.name}>{accountDot(a.status)} {a.name}</div>
      <div className="flex items-center gap-2">
        <span className="truncate flex-1 opacity-[0.8]" >ID: {id}</span>
        <button type="button" className="btn text-[12px] py-[1px] px-[8px]"  onClick={() => void copy()} aria-label={`Chép ID ${id}`}>{copied ? "Đã chép" : "Copy"}</button>
      </div>
      <div className="opacity-[0.75]" >Chi tiêu / Cap: {spendCapText(a)}{a.spend_today ? ` · Hôm nay ${formatAmountShort(a)}` : ""}</div>
    </li>
  );
}
const formatAmountShort = (a: CtxAccount) => formatAmount(a.spend_today, a.currency);

function NoteBox({ customer }: { customer: CtxCustomer }) {
  const [value, setValue] = useState(customer.internal_note);
  const [baseline, setBaseline] = useState(customer.internal_note);
  const [state, setState] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { setValue(customer.internal_note); setBaseline(customer.internal_note); setState("idle"); setErr(null); }, [customer.id, customer.internal_note]);
  const dirty = value !== baseline;
  const save = async () => {
    setState("saving"); setErr(null);
    try {
      const r = await patchJson<{ internal_note: string }>(`/inbox/customers/${customer.id}/note`, { note: value });
      setValue(r.internal_note); setBaseline(r.internal_note); setState("saved");
    } catch (e) { setState("error"); setErr(e instanceof Error ? e.message : "Không lưu được ghi chú."); }
  };
  return (
    <div className="flex flex-col gap-2">
      <textarea value={value} rows={4} maxLength={5000} aria-label={`Ghi chú nội bộ của ${customer.name}`} placeholder="Ghi chú nội bộ (không gửi cho khách)" className="resize-y rounded-lg border border-[var(--border)] bg-[var(--surface-2)] px-[10px] py-2 text-[13px]"
        onChange={(e) => { setValue(e.target.value); if (state !== "idle") setState("idle"); }} />
      <div className="flex items-center gap-2">
        <button type="button" className="btn text-[12px] font-semibold" disabled={!dirty || state === "saving"} onClick={() => void save()} >Lưu ghi chú</button>
        <span className="text-xs opacity-[0.75]" role="status" >{state === "saving" ? "Đang lưu…" : state === "saved" && !dirty ? "Đã lưu" : dirty ? "Chưa lưu" : ""}</span>
      </div>
      {err && <p className="text-xs text-[var(--danger)]" role="alert" >{err}</p>}
    </div>
  );
}

function CustomerBlocks({ c, selected, onOpen, isAdmin }: { c: CtxCustomer; selected: string | null; onOpen: (chat: string) => void; isAdmin: boolean }) {
  const [onlyLive, setOnlyLive] = useState(false);
  const accounts = filterAccounts(c.ad_accounts, onlyLive);
  const counts = accountCounts(c.ad_accounts);
  const chips = channelChips(c.channels, selected);
  const customerSheet = safeExternalUrl(c.customer_sheet_url);
  const internalSheet = safeExternalUrl(c.internal_sheet_url);
  const pending = pendingBillCount(c.recent_bills);
  const cell = (label: string, value: string, hint?: string | null) => (
    <div className="rounded-lg border border-[var(--border)] px-2 py-[6px]">
      <div className="text-xs opacity-[0.7]" >{label}</div>
      <div className="text-sm font-semibold wrap-anywhere" >{value}</div>
      {hint && <div className="text-xs text-[var(--warning)]" >{hint}</div>}
    </div>
  );
  return (
    <div className="flex flex-col gap-3 text-sm" data-testid={`inbox-ctx-customer-${c.id}`}>
      <Section id="customer" title="Khách hàng">
        <div><strong>{c.name}</strong> <span className="opacity-[0.6]" >#{c.id}</span>{c.telegram_username && <span className="text-xs opacity-[0.7]" > · @{c.telegram_username}</span>}</div>
        <div className="text-xs opacity-[0.8]" >Team: {c.team_name || "—"} · Phụ trách: {c.responsible_staff.length ? c.responsible_staff.join(", ") : "—"}</div>
        <div className="flex flex-wrap gap-1">{botBadges(c).map((b) => <span key={b.key} className={toneClass(b.tone)}>{b.text}</span>)}</div>
        {chips.length > 0 && (
          <div className="flex flex-wrap gap-1" role="group" aria-label="Kênh Telegram của khách">
            {chips.map((ch) => (
              <button key={ch.chat_id} type="button" className={`btn max-w-full px-2 py-0.5 text-xs ${ch.active ? "primary" : ""}`} aria-pressed={ch.active} onClick={() => !ch.active && onOpen(ch.chat_id)} title={ch.chat_id}>
                <span className="truncate block max-w-[220px]" >{ch.text}</span>
              </button>
            ))}
          </div>
        )}
      </Section>

      <Section id="finance" title={`Tài chính · ${c.finance.month}`}>
        <div className="grid grid-cols-2 gap-2">
          {cell("Chi tiêu tháng (Sheet khách)", sheetAmounts(c.finance.monthly_spend), sheetStatusHint(c.finance.sheet_status))}
          {cell("Số dư ngân sách (Sheet khách)", sheetAmounts(c.finance.budget_balance), c.finance.sheet_status === "OK" && !c.finance.budget_balance ? "Sheet chưa có số dư" : null)}
          {cell("Phí dịch vụ", `${c.finance.fee_percent}%`)}
          <div className={metaIsStale(c.finance) ? "opacity-[0.55]" : ""}>
            {cell(metaIsStale(c.finance) ? "Chi tiêu Meta · Nguồn Meta (cũ)" : "Chi tiêu Meta", formatAmount(c.finance.meta_spend, "VND"), c.finance.meta_error)}
          </div>
          {cell("Chi tiêu báo cáo", formatAmount(c.finance.report_spend, "VND"), c.finance.report_error)}
        </div>
        {(customerSheet || internalSheet) && (
          <div className="flex flex-wrap gap-2">
            {customerSheet && <a className="btn text-[12px]"  href={customerSheet} target="_blank" rel="noopener noreferrer">Sheet khách xem ↗</a>}
            {internalSheet && <a className="btn text-[12px]"  href={internalSheet} target="_blank" rel="noopener noreferrer">Sheet nội bộ ↗</a>}
          </div>
        )}
      </Section>

      <Section id="accounts" title={<>TK quảng cáo · <span >{counts.live} LIVE</span> / <span className="text-[var(--danger)]">{counts.die} DIE</span></>}
        right={<div className="flex gap-1 text-[var(--success)]" role="group" aria-label="Lọc tài khoản quảng cáo">
          {([[false, "Tất cả"], [true, "Chỉ LIVE"]] as const).map(([v, label]) => (
            <button key={label} type="button" className={`btn px-2 py-px text-xs ${onlyLive === v ? "primary" : ""}`} aria-pressed={onlyLive === v} onClick={() => setOnlyLive(v)}>{label}</button>))}
        </div>}>
        {accounts.length === 0 ? <p className="text-xs opacity-[0.7]" >{c.ad_accounts.length ? "Không có tài khoản LIVE." : "Chưa gán tài khoản quảng cáo."}</p>
          : <ul className="flex flex-col gap-2">{accounts.map((a) => <AccountRow key={a.act_id} a={a} />)}</ul>}
      </Section>

      <Section id="bills" title="Bill gần đây (AI Vision)"
        right={isAdmin && pending > 0 ? <Link href="/telegram" className="text-xs underline">{pending} chờ duyệt → /telegram</Link> : undefined}>
        {c.recent_bills.length === 0 ? <p className="text-xs opacity-[0.7]" >Chưa có bill.</p> : (
          <ul className="flex flex-col gap-1">
            {c.recent_bills.map((b) => (
              <li key={b.id} className="text-xs flex items-center gap-2 rounded-lg border border-[var(--border)] px-2 py-[5px]">
                <span className="font-semibold flex-1 truncate">{b.amount ? formatAmount(b.amount, b.currency || "VND") : "Chưa rõ số tiền"}{b.suggested ? " (gợi ý)" : ""}</span>
                <span className={`font-semibold ${BILL_TONE[b.status] ?? ""}`}>{billStatusLabel(b.status)}</span>
                <span className="opacity-[0.65]" >{fmtTime(b.created_at)}</span>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section id="note" title="Ghi chú nội bộ"><NoteBox customer={c} /></Section>
    </div>
  );
}

export function InboxContext({ detail, selected, onOpen, isAdmin }: { detail: CtxDetail | null; selected: string | null; onOpen: (chat: string) => void; isAdmin: boolean }) {
  return (
    <div className="flex flex-col gap-4" data-testid="inbox-context">
      {!selected && <p className="text-sm opacity-70">Thông tin khách sẽ hiện ở đây.</p>}
      {selected && !detail && <p className="text-sm opacity-70">Đang tải…</p>}
      {detail && detail.customers.length === 0 && <p className="text-sm opacity-70">Hội thoại chưa gắn khách hàng nào.</p>}
      {detail?.customers.map((c) => <CustomerBlocks key={c.id} c={c} selected={selected} onOpen={onOpen} isAdmin={isAdmin} />)}
      {detail && (
        <div className="flex gap-3 text-xs border-t border-[var(--border)] pt-[10px]">
          <Link href="/customers" className="underline">Khách hàng</Link>
          <Link href="/telegram" className="underline">Bot Telegram</Link>
        </div>
      )}
    </div>
  );
}
