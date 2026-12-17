"use client";

import { useCallback, useEffect, useState } from "react";
import { apiFetch, API_BASE, fetchJson, postJson } from "../../lib/api";
import { BILL_CURRENCIES, buildApproveBody, confidenceLabel, formatVnd, initialCustomerId, orderCustomers, previewUsdtVnd, rateReminder, sheetBadge, suggestionBadge } from "../../lib/group-bill.mjs";

type Bill = {
  id: number; status: string; group_chat_id: string | null; group_title: string | null; sender_user_id: string | null;
  sender_username: string | null; caption: string | null; customer_id: number | null; customer_name: string | null;
  amount: string | null; currency: string | null; ai_amount: string | null; ai_currency: string | null;
  bank_or_wallet: string | null; transaction_ref: string | null; transfer_content: string | null;
  ai_confidence: string | null; ai_summary: string | null; duplicate_warning: string | null; has_image: boolean;
  created_at: string | null;
  suggested_customer_id: number | null; suggested_confidence: string | null; match_reason: string | null;
  sender_display_name: string | null; sender_is_leader?: boolean; sender_role?: string | null; sender_bill_count?: number;
  reply_to_text?: string | null; reply_to_sender_name?: string | null; scope_customer_ids?: number[];
  exchange_rate?: string | null; converted_vnd_amount?: string | null; sheet_sync_status?: string | null;
  sheet_tab_name?: string | null; sheet_row?: number | null; sheet_sync_error?: string | null;
};
type CustomerRef = { id: number; name: string };
type Draft = { customerId: string; amount: string; currency: string; confirmDuplicate: boolean; exchangeRate: string };

/** Ảnh bill tải qua backend có xác thực (blob), không bao giờ dùng URL Telegram/BOT_TOKEN. */
function BillImage({ id }: { id: number }) {
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let revoked: string | null = null;
    let cancelled = false;
    apiFetch(`${API_BASE}/api/v1/telegram/topup-submissions/${id}/image`, { cache: "no-store" })
      .then(async (res) => {
        if (!res.ok) throw new Error("image");
        const href = URL.createObjectURL(await res.blob());
        if (cancelled) URL.revokeObjectURL(href); else { revoked = href; setUrl(href); }
      })
      .catch(() => { if (!cancelled) setFailed(true); });
    return () => { cancelled = true; if (revoked) URL.revokeObjectURL(revoked); };
  }, [id]);
  if (failed) return <div className="grid h-40 w-40 place-items-center rounded border border-slate-200 text-xs text-slate-500">Không tải được ảnh</div>;
  if (!url) return <div className="h-40 w-40 animate-pulse rounded bg-slate-100" aria-label="Đang tải ảnh" />;
  return <a href={url} target="_blank" rel="noreferrer"><img src={url} alt={`Bill #${id}`} className="h-40 w-40 rounded border border-slate-200 object-contain" /></a>;
}

export default function GroupBillPanel() {
  const [bills, setBills] = useState<Bill[]>([]);
  const [approved, setApproved] = useState<Bill[]>([]);
  const [customers, setCustomers] = useState<CustomerRef[]>([]);
  const [drafts, setDrafts] = useState<Record<number, Draft>>({});
  const [busyId, setBusyId] = useState<number | null>(null);
  const [feedback, setFeedback] = useState<Record<number, string>>({});
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const [rows, custs, done] = await Promise.all([
        fetchJson<Bill[]>("/telegram/topup-submissions?source=AI_GROUP&status=PENDING&limit=50"),
        fetchJson<CustomerRef[]>("/customers").catch(() => [] as CustomerRef[]),
        fetchJson<Bill[]>("/telegram/topup-submissions?source=AI_GROUP&status=APPROVED&limit=15").catch(() => [] as Bill[]),
      ]);
      setBills(rows);
      setApproved(done);
      setCustomers(custs);
      setDrafts((prev) => Object.fromEntries(rows.map((b) => [b.id, prev[b.id] ?? {
        customerId: initialCustomerId(b), amount: b.amount ? b.amount.replace(/\.?0+$/, "") : "",
        currency: b.currency ?? "VND", confirmDuplicate: false, exchangeRate: "",
      }])));
      setError("");
    } catch (e) { setError(e instanceof Error ? e.message : "Không tải được bill từ nhóm."); }
  }, []);
  useEffect(() => { void load(); }, [load]);

  const badge = (bill: Bill) => suggestionBadge(bill.suggested_customer_id, bill.suggested_confidence);
  const patch = (id: number, change: Partial<Draft>) => setDrafts((d) => ({ ...d, [id]: { ...d[id], ...change } }));
  const act = async (bill: Bill, approve: boolean) => {
    const draft = drafts[bill.id];
    let body: unknown = { approve: false };
    if (approve) {
      const built = buildApproveBody({ ...draft, customerId: draft.customerId, duplicateWarning: bill.duplicate_warning });
      if (built.error) { setFeedback((f) => ({ ...f, [bill.id]: built.error })); return; }
      body = built.body;
    }
    setBusyId(bill.id);
    try {
      await postJson(`/telegram/topup-submissions/${bill.id}/review`, body, { detailedErrors: true });
      await load();
    } catch (e) { setFeedback((f) => ({ ...f, [bill.id]: e instanceof Error ? e.message : "Không xử lý được." })); }
    finally { setBusyId(null); }
  };

  const retrySheet = async (bill: Bill) => {
    setBusyId(bill.id);
    try {
      const res = await postJson<{ sheet_sync?: { status: string; message: string } }>(
        `/telegram/topup-submissions/${bill.id}/retry-sheet`, {}, { detailedErrors: true });
      setFeedback((f) => ({ ...f, [bill.id]: res?.sheet_sync?.message ?? "" }));
      await load();
    } catch (e) { setFeedback((f) => ({ ...f, [bill.id]: e instanceof Error ? e.message : "Không ghi lại được Sheet." })); }
    finally { setBusyId(null); }
  };

  return <section className="space-y-4 rounded-xl border border-slate-200 bg-white p-5 text-slate-900">
    <div>
      <h2 className="text-sm font-bold">Bill chuyển tiền AI bóc từ nhóm Telegram</h2>
      <p className="mt-1 text-xs text-slate-500">AI chỉ đề xuất. Số dư chỉ thay đổi khi bạn bấm “Duyệt”, và bot không trả lời gì vào nhóm. Kiểm tra ảnh, sửa số tiền/khách nếu cần.</p>
    </div>
    {error && <p role="alert" className="text-xs text-red-600">{error}</p>}
    {!error && bills.length === 0 && <p className="text-xs text-slate-500">Chưa có bill nào chờ duyệt.</p>}
    {bills.map((bill) => {
      const draft = drafts[bill.id];
      if (!draft) return null;
      return <article key={bill.id} className="flex flex-wrap gap-4 rounded-lg border border-slate-200 p-4 text-xs">
        {bill.has_image ? <BillImage id={bill.id} /> : <div className="grid h-40 w-40 place-items-center rounded border border-dashed border-slate-300 text-slate-500">Tin chữ, không có ảnh</div>}
        <div className="min-w-[16rem] flex-1 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono font-bold">#{bill.id}</span>
            <strong>{bill.group_title || bill.group_chat_id || "Nhóm không rõ"}</strong>
            <span className="pill">AI: {confidenceLabel(bill.ai_confidence)}</span>
          </div>
          <div className="text-slate-600">
            Người gửi bill: <b>{bill.sender_display_name || (bill.sender_username ? `@${bill.sender_username}` : bill.sender_user_id || "—")}</b>
            {bill.sender_username && bill.sender_display_name ? ` (@${bill.sender_username})` : ""}
            {bill.sender_is_leader && <span className="pill ml-1">Trưởng phòng</span>}
            {bill.sender_bill_count ? <span className="ml-1">· {bill.sender_bill_count} bill AI trong nhóm</span> : null}
            {" · "}{bill.created_at ? new Date(bill.created_at).toLocaleString("vi-VN") : "—"}
          </div>
          {bill.reply_to_text && <blockquote className="border-l-2 border-slate-300 pl-2 text-slate-600">Reply tin của {bill.reply_to_sender_name || "không rõ"}: “{bill.reply_to_text}”</blockquote>}
          <div className={`rounded p-2 ${badge(bill).tone === "unknown" ? "bg-amber-50 text-amber-800" : "bg-emerald-50 text-emerald-800"}`}>
            AI gợi ý khách: <b>{bill.suggested_customer_id ? customers.find((c) => c.id === bill.suggested_customer_id)?.name ?? `#${bill.suggested_customer_id}` : "chưa xác định"}</b>
            <span className="pill ml-1">{badge(bill).label}</span>
            {bill.match_reason && <div>Lý do khớp: {bill.match_reason}</div>}
            {badge(bill).tone === "unknown" && <div>Chưa chắc chắn — kiểm tra ảnh và ngữ cảnh rồi tự chọn khách.</div>}
          </div>
          <div>AI đọc: <b>{bill.ai_amount ? `${bill.ai_amount.replace(/\.?0+$/, "")} ${bill.ai_currency ?? ""}` : "không đọc được số tiền"}</b>{bill.bank_or_wallet ? ` · ${bill.bank_or_wallet}` : ""}</div>
          {bill.transaction_ref && <div className="font-mono break-all">Mã GD: {bill.transaction_ref}</div>}
          {bill.transfer_content && <div>Nội dung CK: {bill.transfer_content}</div>}
          {bill.ai_summary && <div className="text-slate-600">{bill.ai_summary}</div>}
          {bill.caption && <div className="text-slate-600">Caption: {bill.caption}</div>}
          {bill.duplicate_warning && <div role="alert" className="rounded bg-amber-50 p-2 text-amber-800">⚠️ {bill.duplicate_warning}</div>}
        </div>
        <div className="w-full min-w-[16rem] space-y-2 sm:w-64">
          <label className="block">Khách hàng
            <select className="mt-1 block w-full" value={draft.customerId} onChange={(e) => patch(bill.id, { customerId: e.target.value })}>
              <option value="">Chưa xác định khách</option>
              {(() => {
                const { inScope, rest } = orderCustomers(customers, bill.scope_customer_ids);
                return <>
                  {inScope.length > 0 && <optgroup label="Khách của Team/nhóm này">{inScope.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</optgroup>}
                  <optgroup label={inScope.length ? "Khách khác" : "Tất cả khách"}>{rest.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</optgroup>
                </>;
              })()}
            </select>
          </label>
          <div className="flex gap-2">
            <label className="flex-1">Số tiền
              <input className="mt-1 block w-full" inputMode="decimal" value={draft.amount} onChange={(e) => patch(bill.id, { amount: e.target.value })} />
            </label>
            <label>Tiền tệ
              <select className="mt-1 block" value={draft.currency} onChange={(e) => patch(bill.id, { currency: e.target.value })}>
                {BILL_CURRENCIES.map((c: string) => <option key={c}>{c}</option>)}
              </select>
            </label>
          </div>
          {draft.currency === "USDT" && <div>
            <label className="block">Tỉ giá (VNĐ/USDT)
              <input className="mt-1 block w-full" inputMode="decimal" placeholder="26200" value={draft.exchangeRate}
                onChange={(e) => patch(bill.id, { exchangeRate: e.target.value })} />
            </label>
            {previewUsdtVnd(draft.amount, draft.exchangeRate) && <p className="mt-1 font-medium text-emerald-700">{previewUsdtVnd(draft.amount, draft.exchangeRate)}</p>}
            {rateReminder("USDT", draft.exchangeRate) && <p role="status" className="mt-1 text-amber-700">{rateReminder("USDT", draft.exchangeRate)}</p>}
          </div>}
          {bill.duplicate_warning && <label className="flex items-center gap-2"><input type="checkbox" checked={draft.confirmDuplicate} onChange={(e) => patch(bill.id, { confirmDuplicate: e.target.checked })} /> Đây là khoản khác, vẫn duyệt</label>}
          <div className="flex gap-2">
            <button type="button" className="btn primary" disabled={busyId === bill.id} onClick={() => void act(bill, true)}>Sửa số / chọn khách → Duyệt</button>
            <button type="button" className="btn danger" disabled={busyId === bill.id} onClick={() => void act(bill, false)}>Từ chối</button>
          </div>
          {feedback[bill.id] && <p role="status" className="text-red-600">{feedback[bill.id]}</p>}
        </div>
      </article>;
    })}
    {approved.length > 0 && <div className="space-y-2 border-t border-slate-200 pt-4">
      <h3 className="text-xs font-bold">Bill đã duyệt gần đây · trạng thái ghi Sheet khách xem</h3>
      {approved.map((bill) => {
        const badge = sheetBadge(bill);
        return <div key={bill.id} className="flex flex-wrap items-center gap-2 rounded border border-slate-200 p-2 text-xs">
          <span className="font-mono font-bold">#{bill.id}</span>
          <span>{bill.customer_name ?? "—"} · {bill.amount ? bill.amount.replace(/\.?0+$/, "") : "—"} {bill.currency}</span>
          {bill.exchange_rate && bill.converted_vnd_amount && <span className="text-slate-600">× {bill.exchange_rate.replace(/\.?0+$/, "")} = {formatVnd(bill.converted_vnd_amount.replace(/\..*$/, ""))}</span>}
          {badge && <span className={`rounded px-2 py-0.5 ${badge.tone === "ok" ? "bg-emerald-50 text-emerald-700" : "bg-red-50 text-red-700"}`}>{badge.label}</span>}
          {badge?.canRetry && <button type="button" className="btn" disabled={busyId === bill.id} onClick={() => void retrySheet(bill)}>Ghi lại Sheet</button>}
          {feedback[bill.id] && <span role="status" className="text-slate-600">{feedback[bill.id]}</span>}
        </div>;
      })}
    </div>}
  </section>;
}
