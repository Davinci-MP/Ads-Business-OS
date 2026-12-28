"use client";

import { useState } from "react";
import { Badge, Button, DataTable, Modal, Td, Th } from "../../components/ui/index";
import { postJson } from "../../lib/api";
import { filterByName } from "../../lib/compact-selection";
import {
  crossCheckNote, moneyText, rowState, resendSummary, spendText, statusLabel,
  type DailyCheckResult, type DailyResendResult,
} from "../../lib/daily-report";

const clock = (iso: string) => new Date(iso).toLocaleTimeString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh", hour: "2-digit", minute: "2-digit" });

/** D-130: nhân viên nhập số liệu trễ → Admin kiểm tra Sheet khách xem rồi gửi lại cho khách. */
export function DailyReportResendPanel() {
  const [result, setResult] = useState<DailyCheckResult | null>(null);
  const [nameFilter, setNameFilter] = useState("");
  const [busy, setBusy] = useState<"check" | "send" | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [includeSent, setIncludeSent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);

  const check = async () => {
    setBusy("check");
    setError(null);
    setNotice(null);
    try {
      setResult(await postJson<DailyCheckResult>("/telegram/daily-report/check-sheets"));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không kiểm tra được số liệu.");
    } finally { setBusy(null); }
  };

  const openConfirm = () => {
    setIncludeSent(false);
    setError(null);
    setConfirming(true);
    if (!result) void check(); // cần số khách sẽ nhận; đã có kết quả thì không đọc Sheet thêm lần nữa
  };

  const send = async () => {
    if (busy) return;
    setBusy("send");
    setError(null);
    setNotice(null);
    try {
      const res = await postJson<DailyResendResult>("/telegram/daily-report/resend-updated", { include_already_sent: includeSent });
      setResult(res);
      setNotice(resendSummary(res));
      setConfirming(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không gửi được số liệu.");
    } finally { setBusy(null); }
  };

  const counts = result?.counts;
  // Chỉ lọc bảng đang xem; số khách sẽ nhận luôn lấy từ `counts` của server.
  const filtering = nameFilter.trim() !== "";
  const rows = filterByName(result?.customers ?? [], nameFilter);
  const recipients = counts ? (includeSent ? counts.resendable : counts.pending_send) : null;

  return (
    <section className="border-t border-[var(--border)] pt-[14px] mb-[14px]" aria-label="Kiểm tra và gửi lại số liệu hôm qua">
      <div className="flex items-center justify-between gap-[12px] flex-wrap">
        <div className="flex-1 min-w-[220px]">
          <h3 className="m-0 text-[14px] font-bold">Nhân viên cập nhật số liệu trễ?</h3>
          <p className="m-0 text-[12px] text-[var(--text-muted)]">Kiểm tra Sheet khách xem, rồi gửi cho các khách chưa nhận. Bot Admin nhận lại tin tổng kết.</p>
        </div>
        <div className="flex items-center gap-[8px] flex-wrap max-sm:w-full">
          <div className="relative w-[210px] max-sm:w-full">
            <input type="text" inputMode="search" enterKeyHint="search" autoComplete="off" aria-label="Lọc tên khách hàng" placeholder="Lọc tên khách hàng..."
              className="w-full !pr-[44px]" value={nameFilter} onChange={(e) => setNameFilter(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Escape") setNameFilter(""); }} />
            {nameFilter && (
              <button type="button" aria-label="Xóa bộ lọc tên" title="Xóa bộ lọc tên" onClick={() => setNameFilter("")}
                className="absolute inset-y-0 right-0 w-[44px] !min-h-0 !p-0 !border-0 !bg-transparent !shadow-none text-[18px] leading-none !text-[var(--text-muted)] hover:!text-[var(--text)]">×</button>
            )}
          </div>
          <Button disabled={busy !== null} onClick={() => void check()}>{busy === "check" ? "Đang đọc Sheet…" : "Kiểm tra số liệu"}</Button>
          <Button variant="primary" disabled={busy !== null} onClick={openConfirm}>{busy === "send" ? "Đang gửi…" : "Gửi số liệu lại cho khách hàng"}</Button>
        </div>
      </div>

      {error && !confirming && <p role="alert" className="mt-[10px] mb-0 text-[13px] text-[var(--danger)]">{error}</p>}
      {notice && <p role="status" className={`mt-[10px] mb-0 text-[13px] font-semibold ${notice.ok ? "text-[var(--success)]" : "text-[var(--warning)]"}`}>{notice.text}</p>}

      {result && counts && (
        <div className="mt-[12px]">
          <p className="m-0 mb-[8px] text-[12px] text-[var(--text-muted)]">
            Đọc lúc {clock(result.checked_at)} · {counts.total} khách · {counts.with_spend} có chi tiêu · {counts.zero_spend} không chi tiêu · {counts.already_sent} đã gửi · {counts.pending_send} sẽ gửi · {counts.issues} lỗi Sheet
          </p>
          {filtering && (
            <p role="status" className="m-0 mb-[8px] text-[12px] text-[var(--text-muted)]">
              <strong className="text-[var(--text)]">Hiển thị {rows.length}/{result.customers.length} khách</strong> · Bộ lọc chỉ áp dụng cho bảng, không đổi danh sách khách nhận tin.
            </p>
          )}
          {rows.length > 0 && (
            <DataTable className="max-h-[420px] overflow-y-auto">
              <thead><tr><Th>Tên khách</Th><Th>Trạng thái</Th><Th num>Chi tiêu hôm qua</Th><Th num>Số dư</Th><Th>Đã gửi / Sẽ gửi</Th></tr></thead>
              <tbody>
                {rows.map((row) => {
                  const status = statusLabel(row);
                  const state = rowState(row);
                  const note = crossCheckNote(row);
                  return (
                    <tr key={row.customer_id}>
                      <Td><strong>{row.name}</strong></Td>
                      <Td><Badge tone={status.tone}>{status.text}</Badge>{note && <small className="block text-[12px] text-[var(--text-muted)]">{note}</small>}{row.error_detail && row.error_detail !== status.text && <small className="block text-[12px] text-[var(--text-muted)] max-w-[280px] whitespace-normal">{row.error_detail}</small>}</Td>
                      <Td num>{spendText(row)}</Td>
                      <Td num>{moneyText(row.balance, row.balance_currency)}</Td>
                      <Td><Badge tone={state.tone}>{state.text}</Badge></Td>
                    </tr>
                  );
                })}
              </tbody>
            </DataTable>
          )}
        </div>
      )}

      {confirming && (
        <Modal title="Gửi số liệu lại cho khách hàng" onClose={() => { if (busy !== "send") setConfirming(false); }}>
          <div className="panel-body">
            {busy === "check" ? <p role="status">Đang đọc Sheet để đếm số khách sẽ nhận…</p> : recipients !== null && result ? <>
              {filtering && <p className="text-[var(--text-muted)]">Bộ lọc tên không áp dụng khi gửi: tính trên toàn bộ {counts!.total} khách.</p>}
              <p>Sẽ gửi cho <strong>{recipients} khách</strong> (theo số liệu đọc lúc {clock(result.checked_at)}). Hệ thống đọc lại Sheet ngay trước khi gửi nên số khách có thể thay đổi.</p>
              {counts!.issues > 0 && <p className="text-[var(--warning)]">{counts!.issues} khách đang lỗi Sheet sẽ không nhận tin.</p>}
            </> : null}
            <label className="flex items-start gap-[8px] my-[12px] cursor-pointer">
              <input type="checkbox" checked={includeSent} disabled={busy !== null} onChange={(e) => setIncludeSent(e.target.checked)} />
              <span>Gửi lại cả khách đã nhận hôm nay</span>
            </label>
            <p className="text-[12px] text-[var(--text-muted)]">Tin tổng kết theo số mới nhất tự gửi về bot Admin, kể cả khi không có khách nào cần nhận.</p>
            {error && <p role="alert" className="text-[var(--danger)]">{error}</p>}
            <div className="form-footer">
              <Button disabled={busy === "send"} onClick={() => setConfirming(false)}>Hủy</Button>
              <Button variant="primary" disabled={busy !== null || recipients === null} onClick={() => void send()}>
                {busy === "send" ? "Đang gửi…" : recipients === 0 ? "Chỉ gửi tổng kết Admin" : `Gửi cho ${recipients ?? "…"} khách`}
              </Button>
            </div>
          </div>
        </Modal>
      )}
    </section>
  );
}
