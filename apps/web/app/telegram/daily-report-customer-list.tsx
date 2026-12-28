"use client";

import { useState } from "react";
import { Button } from "../../components/ui/index";
import { patchJson } from "../../lib/api";

export type PausedCustomer = { id: number; name: string };
type EligibleCustomer = PausedCustomer & { telegram_username: string; telegram_chat_id: string };

/** Khách nhận báo cáo ngày; D-131: Admin tạm ngưng/bật lại từng khách. */
export function DailyReportCustomerList({ eligible, paused, onChanged }: {
  eligible: EligibleCustomer[]; paused: PausedCustomer[]; onChanged: () => Promise<void>;
}) {
  const [showPaused, setShowPaused] = useState(false);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  const setPaused = async (id: number, value: boolean) => {
    if (busyId !== null) return;
    setBusyId(id);
    setError(null);
    try {
      await patchJson(`/customers/${id}/daily-report-paused`, { paused: value });
      await onChanged();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Không đổi được trạng thái báo cáo ngày.");
    } finally { setBusyId(null); }
  };

  const rowClass = "flex items-center justify-between gap-[8px] text-[12px] bg-[var(--surface)] py-[4px] px-[8px] rounded-[6px] border border-[var(--border)]";
  return (
    <div className="bg-[var(--surface-2)] border border-[var(--border)] rounded-[8px] p-[12px]">
      <div className="flex items-center justify-between flex-wrap gap-[8px] mb-[8px]">
        <div className="text-[12px] font-bold">Khách hàng đủ điều kiện nhận báo cáo ({eligible.length})</div>
        {paused.length > 0 && (
          <Button aria-pressed={showPaused} onClick={() => setShowPaused((v) => !v)}>
            {showPaused ? "Ẩn khách tạm ngưng" : `Hiện khách tạm ngưng (${paused.length})`}
          </Button>
        )}
      </div>
      {error && <p role="alert" className="m-0 mb-[8px] text-[12px] text-[var(--danger)]">{error}</p>}
      {showPaused && paused.length > 0 && (
        <ul aria-label="Khách tạm ngưng báo cáo ngày" className="list-none m-0 mb-[8px] p-0 max-h-[200px] overflow-y-auto flex flex-col gap-[6px]">
          {paused.map((c) => (
            <li className={rowClass} key={c.id}>
              <span className="min-w-0 break-words"><strong>#{c.id} {c.name}</strong> <span className="text-[var(--warning)]">· Tạm ngưng</span></span>
              <Button aria-label={`Bật lại báo cáo ngày cho ${c.name}`} disabled={busyId !== null} onClick={() => void setPaused(c.id, false)}>Bật lại</Button>
            </li>
          ))}
        </ul>
      )}
      {eligible.length === 0 ? (
        <div className="text-[12px] text-[var(--text-muted)]">Chưa có khách hàng nào có đủ Telegram hợp lệ và liên kết Google Sheet.</div>
      ) : (
        <ul className="list-none m-0 p-0 max-h-[200px] overflow-y-auto flex flex-col gap-[6px]">
          {eligible.map((c) => (
            <li className={rowClass} key={c.id}>
              <span className="min-w-0 break-words">
                <strong>#{c.id} {c.name}</strong>{" "}
                <span className="font-mono text-[var(--text-muted)]">@{c.telegram_username} · {c.telegram_chat_id}</span>
              </span>
              <Button aria-label={`Tạm ngưng báo cáo ngày cho ${c.name}`} disabled={busyId !== null} onClick={() => void setPaused(c.id, true)}>Tạm ngưng</Button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
