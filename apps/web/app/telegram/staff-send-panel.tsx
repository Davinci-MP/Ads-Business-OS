"use client";

import { useEffect, useState } from "react";
import { CompactMultiSelectList } from "../../components/CompactMultiSelectList";
import { fetchJson, postJson } from "../../lib/api";

type MessageType = "daily_report" | "topup_reminder";
type MessageCustomer = { id: number; name: string; connected: boolean; has_public_sheet: boolean };
type Preview = {
  customer_name: string;
  preview_text: string;
  preview_digest: string;
  recipient: { username: string | null; chat_id_masked: string | null };
  connected: boolean;
  warnings: string[];
};

const TYPES: Array<{ key: MessageType; label: string }> = [
  { key: "daily_report", label: "Báo cáo ngày" },
  { key: "topup_reminder", label: "Nhắc nạp tiền" },
];

/** Nội dung Telegram là HTML; hiển thị dạng chữ thuần để không chèn markup vào trang. */
function telegramText(html: string): string {
  const doc = new DOMParser().parseFromString(html, "text/html");
  doc.querySelectorAll("a").forEach((link) => { link.textContent = `${link.textContent} (${link.getAttribute("href")})`; });
  return doc.body.textContent || "";
}

const message = (error: unknown, fallback: string) => (error instanceof Error ? error.message : fallback);

export default function StaffSendPanel() {
  const [customers, setCustomers] = useState<MessageCustomer[] | null>(null);
  const [customerId, setCustomerId] = useState<number | null>(null);
  const [type, setType] = useState<MessageType>("daily_report");
  const [reportDate, setReportDate] = useState("");
  const [preview, setPreview] = useState<{ key: string; data: Preview } | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [sending, setSending] = useState(false);
  const [feedback, setFeedback] = useState<{ ok: boolean; text: string } | null>(null);

  useEffect(() => {
    fetchJson<MessageCustomer[]>("/telegram/customer-messages/customers")
      .then(setCustomers)
      .catch((error: unknown) => {
        setCustomers([]);
        setFeedback({ ok: false, text: message(error, "Không tải được danh sách khách hàng.") });
      });
  }, []);

  const body = {
    customer_id: customerId,
    type,
    report_date: type === "daily_report" && reportDate ? reportDate : null,
  };
  const key = JSON.stringify(body);
  // Đổi khách, loại tin hoặc ngày thì bản xem trước cũ không còn được phép gửi.
  const current = preview?.key === key ? preview.data : null;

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

  const send = async () => {
    if (!current) return;
    setSending(true);
    setFeedback(null);
    try {
      await postJson("/telegram/customer-messages/send", { ...body, preview_digest: current.preview_digest });
      setPreview(null);
      setFeedback({ ok: true, text: `Đã gửi cho ${current.customer_name}.` });
    } catch (error) {
      setFeedback({ ok: false, text: message(error, "Không gửi được tin nhắn.") });
    } finally {
      setSending(false);
    }
  };

  return (
    <section className="mx-auto w-full max-w-2xl space-y-4">
      <header>
        <h1>Gửi báo cáo ngày &amp; Nhắc nạp</h1>
        <p className="text-xs text-slate-500">Chỉ gồm các khách hàng bạn được phân công phụ trách.</p>
      </header>

      <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4 text-slate-900">
        <CompactMultiSelectList
          single
          label="Khách hàng"
          options={(customers || []).map((c) => ({ id: c.id, name: c.name, description: c.connected ? "Đã liên kết Telegram" : "Chưa liên kết Telegram" }))}
          selectedIds={customerId ? [customerId] : []}
          onChange={(ids) => { setCustomerId(ids[0] ?? null); setFeedback(null); }}
          disabled={customers === null || sending}
        />
        {customers === null && <p role="status" className="text-xs text-slate-500">Đang tải khách hàng…</p>}
        {customers?.length === 0 && <p className="text-xs text-slate-500">Bạn chưa được phân công khách hàng nào.</p>}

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

        {type === "daily_report" && (
          <label className="block text-xs">
            Ngày lập báo cáo (để trống = hôm nay; chi tiêu ngày là của ngày liền trước)
            <input type="date" value={reportDate} disabled={sending} className="mt-1 block"
              onChange={(event) => setReportDate(event.target.value)} />
          </label>
        )}

        <button type="button" className="btn" disabled={!customerId || previewing || sending} onClick={loadPreview}>
          {previewing ? "Đang tạo bản xem trước…" : "Xem trước"}
        </button>
      </div>

      {current && (
        <div className="space-y-3 rounded-xl border border-slate-200 bg-white p-4 text-slate-900">
          <p className="text-xs">
            Người nhận: <strong>{current.customer_name}</strong>
            {current.recipient.username ? ` · @${current.recipient.username}` : ""}
            {current.recipient.chat_id_masked ? ` · chat ${current.recipient.chat_id_masked}` : ""}
            {current.connected ? " · Đã liên kết Telegram" : " · Chưa liên kết Telegram"}
          </p>
          <pre className="whitespace-pre-wrap break-words rounded-lg bg-slate-50 p-3 text-xs">{telegramText(current.preview_text)}</pre>
          {current.warnings.map((warning) => <p key={warning} className="text-xs text-amber-700">{warning}</p>)}
          <button type="button" className="btn primary" disabled={!current.connected || sending || previewing} onClick={send}>
            {sending ? "Đang gửi…" : "Xác nhận gửi"}
          </button>
        </div>
      )}

      {feedback && (
        <p role={feedback.ok ? "status" : "alert"} className={`text-xs ${feedback.ok ? "text-emerald-700" : "text-red-700"}`}>
          {feedback.text}
        </p>
      )}
    </section>
  );
}
