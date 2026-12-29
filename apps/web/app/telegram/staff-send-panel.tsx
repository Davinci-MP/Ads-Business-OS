"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { CompactMultiSelectList } from "../../components/CompactMultiSelectList";
import { fetchJson, postJson } from "../../lib/api";
import TopupCandidates from "./topup-candidates";

type MessageType = "daily_report" | "topup_reminder" | "custom_text";
type MessageCustomer = { id: number; name: string; connected: boolean; has_public_sheet: boolean };
type Preview = {
  customer_name: string;
  preview_text: string;
  preview_digest: string;
  recipient: { username: string | null; chat_id_masked: string | null };
  connected: boolean;
  warnings: string[];
};
type HistoryItem = { id: number; customer_name: string; type: MessageType; status: string; sent_at: string };

const MAX_TEXT_LENGTH = 3500;
const STATUS_LABELS: Record<string, string> = { SUCCESS: "Đã gửi", FAILED: "Lỗi", UNKNOWN: "Chưa rõ", PENDING: "Đang gửi" };

const TYPES: Array<{ key: MessageType; label: string }> = [
  { key: "daily_report", label: "Báo cáo ngày" },
  { key: "topup_reminder", label: "Nhắc nạp tiền" },
  { key: "custom_text", label: "Tin nhắn văn bản" },
];

/** Nội dung Telegram là HTML; hiển thị dạng chữ thuần để không chèn markup vào trang. */
function telegramText(html: string): string {
  const doc = new DOMParser().parseFromString(html, "text/html");
  doc.querySelectorAll("a").forEach((link) => { link.textContent = `${link.textContent} (${link.getAttribute("href")})`; });
  return doc.body.textContent || "";
}

const message = (error: unknown, fallback: string) => (error instanceof Error ? error.message : fallback);

/** `admin` chỉ đổi câu chữ; phạm vi khách luôn do backend quyết định. */
export default function StaffSendPanel({ admin = false }: { admin?: boolean }) {
  const [customers, setCustomers] = useState<MessageCustomer[] | null>(null);
  const [customerId, setCustomerId] = useState<number | null>(null);
  const [type, setType] = useState<MessageType>("daily_report");
  const [reportDate, setReportDate] = useState("");
  const [text, setText] = useState("");
  const [history, setHistory] = useState<HistoryItem[] | null>(null);
  const [preview, setPreview] = useState<{ key: string; data: Preview } | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [sending, setSending] = useState(false);
  const sendInFlight = useRef(false);
  const [feedback, setFeedback] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    fetchJson<MessageCustomer[]>("/telegram/customer-messages/customers")
      .then(setCustomers)
      .catch((error: unknown) => {
        setCustomers([]);
        setFeedback({ ok: false, text: message(error, "Không tải được danh sách khách hàng.") });
      });
  }, []);

  const loadHistory = useCallback(() => {
    fetchJson<HistoryItem[]>("/telegram/customer-messages/history").then(setHistory).catch(() => setHistory(null));
  }, []);
  useEffect(loadHistory, [loadHistory]);

  const body = {
    customer_id: customerId,
    type,
    report_date: type === "daily_report" && reportDate ? reportDate : null,
    text: type === "custom_text" ? text : null,
  };
  const key = JSON.stringify(body);
  // Đổi khách, loại tin, ngày hoặc nội dung thì bản xem trước cũ không còn được phép gửi.
  const current = preview?.key === key ? preview.data : null;
  const selectedCustomer = customers?.find((customer) => customer.id === customerId);
  const textInvalid = type === "custom_text" && (!text.trim() || text.length > MAX_TEXT_LENGTH);
  const canSend = Boolean(selectedCustomer?.connected) && !textInvalid && !previewing && !sending;

  const loadPreview = async () => {
    setPreviewing(true);
    setPreview(null);
    setFeedback(null);
    try {
      setPreview({ key, data: await postJson<Preview>("/telegram/customer-messages/preview", body) });
    } catch (error) {
      setFeedback({ ok: false, text: message(error, "Không tạo được bản xem trước.") });
    } finally {
      setPreviewing(false);
    }
  };

  const send = async (confirmPreview = false) => {
    if (!canSend || sendInFlight.current || (confirmPreview && !current)) return;
    sendInFlight.current = true;
    setSending(true);
    setFeedback(null);
    try {
      await postJson("/telegram/customer-messages/send", {
        ...body,
        ...(confirmPreview && current ? { preview_digest: current.preview_digest } : {}),
      });
      setPreview(null);
      setFeedback({ ok: true, text: `Đã gửi cho ${selectedCustomer?.name}.` });
    } catch (error) {
      setFeedback({ ok: false, text: message(error, "Không gửi được tin nhắn.") });
    } finally {
      sendInFlight.current = false;
      setSending(false);
      loadHistory(); // cả lần lỗi cũng được ghi nhật ký
    }
  };

  const card = "rounded-xl border border-slate-200 bg-white p-4 text-slate-900";

  return (
    <section className="w-full space-y-4">
      <header>
        {admin ? <h2>Gửi tin &amp; Nhắc nạp tiền</h2> : <h1>Gửi tin Telegram cho khách phụ trách</h1>}
        <p className="text-xs text-slate-500">{admin ? "Gồm tất cả khách hàng đang hoạt động." : "Chỉ gồm các khách hàng bạn được phân công phụ trách."}</p>
      </header>

      <div className="grid grid-cols-1 items-start gap-6 lg:grid-cols-12">
        <div className={`${card} min-w-0 space-y-3 lg:col-span-5`}>
          <CompactMultiSelectList
            single
            label="Khách hàng"
            options={(customers || []).map((c) => ({ id: c.id, name: c.name, description: c.connected ? "Đã liên kết Telegram" : "Chưa liên kết Telegram" }))}
            selectedIds={customerId ? [customerId] : []}
            onChange={(ids) => { setCustomerId(ids[0] ?? null); setFeedback(null); }}
            disabled={customers === null || sending}
          />
          {customers === null && <p role="status" className="text-xs text-slate-500">Đang tải khách hàng…</p>}
          {customers?.length === 0 && <p className="text-xs text-slate-500">{admin ? "Chưa có khách hàng nào đang hoạt động." : "Bạn chưa được phân công khách hàng nào."}</p>}

          <fieldset className="flex flex-wrap gap-2" disabled={sending}>
            <legend className="mb-1.5 text-xs font-semibold">Loại tin</legend>
            {TYPES.map((item) => (
              <button key={item.key} type="button" aria-pressed={type === item.key}
                className={`btn ${type === item.key ? "primary" : ""}`}
                onClick={() => { setType(item.key); setFeedback(null); }}>
                {item.label}
              </button>
            ))}
          </fieldset>

          {type === "topup_reminder" && (
            <TopupCandidates admin={admin} selectedId={customerId} disabled={sending}
              onSelect={(id) => { setCustomerId(id); setFeedback(null); }} />
          )}

          {type === "daily_report" && (
            <label className="block text-xs">
              Ngày lập báo cáo (để trống = hôm nay; chi tiêu ngày là của ngày liền trước)
              <input type="date" value={reportDate} disabled={sending} className="mt-1 block"
                onChange={(event) => setReportDate(event.target.value)} />
            </label>
          )}
          {type === "custom_text" && (
            <label className="block text-xs">
              Nội dung tin nhắn
              <textarea value={text} rows={8} maxLength={MAX_TEXT_LENGTH} disabled={sending} className="mt-1 block w-full"
                placeholder="Nhập nội dung gửi cho khách…" onChange={(event) => setText(event.target.value)} />
              <span className="block text-right tabular-nums text-slate-500">{text.length}/{MAX_TEXT_LENGTH}</span>
            </label>
          )}

          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn" disabled={!customerId || textInvalid || previewing || sending} onClick={loadPreview}>
              {previewing ? "Đang tạo bản xem trước…" : "Xem trước"}
            </button>
            <button type="button" className="btn primary" disabled={!canSend} onClick={() => send()}>
              {sending ? "Đang gửi…" : "Gửi ngay"}
            </button>
          </div>
          {feedback && (
            <p role={feedback.ok ? "status" : "alert"} className={`text-xs ${feedback.ok ? "text-emerald-700" : "text-red-700"}`}>
              {feedback.text}
            </p>
          )}
        </div>

        <div className="min-w-0 space-y-6 lg:col-span-7">
          <div className={`${card} space-y-3`}>
            <h2 className="text-sm font-bold">Xem trước tin nhắn</h2>
            {!current && <p className="text-xs text-slate-500">Chọn khách và loại tin rồi bấm Xem trước.</p>}
            {current && (
              <>
                <p className="text-xs">
                  Người nhận: <strong>{current.customer_name}</strong>
                  {current.recipient.username ? ` · @${current.recipient.username}` : ""}
                  {current.recipient.chat_id_masked ? ` · chat ${current.recipient.chat_id_masked}` : ""}
                  {current.connected ? " · Đã liên kết Telegram" : " · Chưa liên kết Telegram"}
                </p>
                <pre className="whitespace-pre-wrap break-words rounded-lg bg-slate-50 p-3 text-xs">{telegramText(current.preview_text)}</pre>
                {current.warnings.map((warning) => <p key={warning} className="text-xs text-amber-700">{warning}</p>)}
                <button type="button" className="btn primary" disabled={!canSend || !current.connected} onClick={() => send(true)}>
                  {sending ? "Đang gửi…" : "Xác nhận gửi"}
                </button>
              </>
            )}
          </div>

          <div className={`${card} space-y-2`}>
            <h2 className="text-sm font-bold">Lịch sử gửi gần đây</h2>
            {!history?.length && <p className="text-xs text-slate-500">{history ? "Chưa gửi tin nào." : "Chưa tải được lịch sử."}</p>}
            {!!history?.length && (
              <div className="table-scroll">
                <table>
                  <thead><tr><th>Thời gian</th><th>Khách hàng</th><th>Loại tin</th><th>Kết quả</th></tr></thead>
                  <tbody>
                    {history.map((item) => (
                      <tr key={item.id}>
                        <td className="tabular-nums">{new Date(item.sent_at).toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh" })}</td>
                        <td>{item.customer_name}</td>
                        <td>{TYPES.find((t) => t.key === item.type)?.label || item.type}</td>
                        <td><span className={`pill ${item.status === "SUCCESS" ? "good" : "warn"}`}>{STATUS_LABELS[item.status] || item.status}</span></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      </div>
    </section>
  );
}
