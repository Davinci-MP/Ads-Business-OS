"use client";

import { useEffect, useRef, useState } from "react";
import { Badge, Button, DataTable, Field, Input, Modal, Td, Th } from "../../components/ui/index";
import { postJson } from "../../lib/api";
import {
  SYNC_FILTERS, SYNC_STATUS, filterSyncItems, initialSelection, isSelectable, syncDateBounds, syncDay, syncDiff, syncItemKey, syncUsd, syncVnd,
  type SyncFilter, type SyncItem, type SyncPreview,
} from "../../lib/customer-sync-preview";

function Money({ vnd, usd }: { vnd: string | null; usd: string | null }) {
  const usdText = syncUsd(usd);
  return <><div className="whitespace-nowrap">{syncVnd(vnd)}</div>{usdText && <div className="whitespace-nowrap text-[12px] text-[var(--text-muted)]">{usdText}</div>}</>;
}

/** D-133 giai đoạn 1: chỉ xem trước đối chiếu Sheet khách → Sheet nội bộ. Lựa chọn chỉ nằm trên màn hình, chưa gửi đi đâu. */
export default function CustomerSyncPreview({ sourceId, period, onClose }: { sourceId: number; period: string; onClose: () => void }) {
  const [bounds] = useState(() => syncDateBounds(period));
  const [from, setFrom] = useState(bounds.initial);
  const [to, setTo] = useState(bounds.initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<SyncPreview | null>(null);
  const [filter, setFilter] = useState<SyncFilter>("ALL");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  const badRange = !from || !to ? "Chọn đủ từ ngày và đến ngày." : from > to ? "Từ ngày phải trước hoặc bằng đến ngày." : null;
  const changeDate = (set: (value: string) => void) => (value: string) => { set(value); setResult(null); setError(null); };

  async function scan() {
    const controller = new AbortController();
    request.current = controller;
    setBusy(true); setError(null); setResult(null);
    try {
      const data = await postJson<SyncPreview>(`/sheet-report-sources/${sourceId}/sync-from-customer-sheets/preview`,
        { date_from: from, date_to: to }, { signal: controller.signal, detailedErrors: true });
      setResult(data); setSelected(initialSelection(data.items)); setFilter("ALL");
    } catch (e) {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "Không quét được dữ liệu so sánh.");
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  function toggle(item: SyncItem) {
    const key = syncItemKey(item);
    setSelected((current) => { const next = new Set(current); if (!next.delete(key)) next.add(key); return next; });
  }

  const items = result?.items ?? [];
  const visible = filterSyncItems(items, filter);
  const kpis = result ? [
    ["Thêm mới", result.summary.add], ["Lệch số tiền", result.summary.conflict], ["Đã khớp", result.summary.matched], ["Lỗi/bỏ qua", result.summary.skipped_error],
  ] as const : [];

  return (
    <Modal title="Xem trước đồng bộ từ Sheet khách → Nội bộ" size="lg" onClose={onClose}>
      <div className="grid min-w-0 gap-[16px]">
        <p className="m-0 rounded-[8px] border border-[var(--border)] bg-[var(--surface-2)] px-[12px] py-[10px] text-[13px]">
          <strong>Giai đoạn 1:</strong> chỉ xem trước đối chiếu — chưa ghi lên Sheet nội bộ.
        </p>
        <div className="grid grid-cols-2 items-start gap-[12px] sm:grid-cols-[1fr_1fr_auto]">
          <Field label="Từ ngày"><Input type="date" value={from} min={bounds.min} max={bounds.max} disabled={busy} onChange={(e) => changeDate(setFrom)(e.target.value)} /></Field>
          <Field label="Đến ngày"><Input type="date" value={to} min={bounds.min} max={bounds.max} disabled={busy} onChange={(e) => changeDate(setTo)(e.target.value)} /></Field>
          <Button variant="primary" className="col-span-2 sm:col-span-1 sm:mt-[24px]" disabled={busy || !!badRange} onClick={() => void scan()}>
            {busy ? "Đang quét…" : "Quét so sánh"}
          </Button>
        </div>
        {badRange && <p className="m-0 text-[13px] text-[var(--danger)]">{badRange}</p>}
        {error && <p role="alert" className="m-0 text-[13px] text-[var(--danger)]">{error}</p>}
        {busy && <p role="status" className="m-0 text-[13px] text-[var(--text-muted)]">Đang đọc Sheet khách và Sheet nội bộ. Có thể mất vài phút nếu nhiều khách.</p>}

        {result && <>
          <dl className="m-0 grid grid-cols-2 gap-[8px] sm:grid-cols-4" aria-label="Tóm tắt so sánh">
            {kpis.map(([label, value]) => (
              <div key={label} className="rounded-[8px] border border-[var(--border)] px-[12px] py-[8px]">
                <dt className="text-[12px] text-[var(--text-muted)]">{label}</dt>
                <dd className="m-0 text-[18px] font-bold tabular-nums">{value}</dd>
              </div>
            ))}
          </dl>
          <p className="m-0 text-[13px] text-[var(--text-muted)]">
            Đã kiểm tra {result.summary.customers_checked} khách.
            {result.summary.internal_only > 0 && ` ${result.summary.internal_only} dòng chỉ có bên Sheet nội bộ, không thuộc phạm vi đồng bộ.`}
          </p>
          <div className="flex flex-wrap gap-[8px]" role="group" aria-label="Lọc theo trạng thái">
            {SYNC_FILTERS.map(([key, label]) => (
              <Button key={key} size="sm" variant={filter === key ? "primary" : "secondary"} aria-pressed={filter === key} onClick={() => setFilter(key)}>
                {label} ({filterSyncItems(items, key).length})
              </Button>
            ))}
          </div>
          {visible.length === 0 ? <p className="m-0 py-[16px] text-center text-[13px] text-[var(--text-muted)]">Không có dòng nào.</p> : (
            <DataTable>
              <thead><tr><Th>Khách / Ngày / TKQC</Th><Th>Trạng thái</Th><Th num>Sheet khách</Th><Th num>Nội bộ</Th><Th num>Lệch</Th></tr></thead>
              <tbody>
                {visible.map((item, index) => {
                  const status = SYNC_STATUS[item.status];
                  const account = item.account_name || item.ad_account_id;
                  return (
                    <tr key={`${syncItemKey(item)}|${index}`} className="align-top">
                      <Td>
                        <label className="flex w-[150px] items-start gap-[8px] sm:w-[190px]">
                          {isSelectable(item) && <input type="checkbox" className="mt-[2px] shrink-0" checked={selected.has(syncItemKey(item))} onChange={() => toggle(item)}
                            aria-label={`Chọn ${item.name} ngày ${syncDay(item.date)} TK ${item.ad_account_id}`} />}
                          <span className="min-w-0 [overflow-wrap:anywhere]">
                            <strong className="block">{item.name}{item.date && <span className="font-normal tabular-nums"> · {syncDay(item.date)}</span>}</strong>
                            {account && <span className="block text-[12px]">{account}</span>}
                            {item.account_name && item.ad_account_id && <span className="block text-[12px] text-[var(--text-muted)]">{item.ad_account_id}</span>}
                          </span>
                        </label>
                      </Td>
                      <Td><Badge tone={status.tone}>{status.text}</Badge>
                        {item.warning && <div className="mt-[4px] min-w-[130px] rounded-[6px] bg-[var(--warning-soft)] px-[8px] py-[4px] text-[12px] text-[var(--warning)] [overflow-wrap:anywhere]">⚠ {item.warning}</div>}
                        {item.message && <div className="mt-[4px] min-w-[130px] text-[12px] text-[var(--text-muted)] [overflow-wrap:anywhere]">{item.message}</div>}</Td>
                      <Td num><Money vnd={item.customer_vnd} usd={item.customer_usd} /></Td>
                      <Td num><Money vnd={item.internal_vnd} usd={item.internal_usd} /></Td>
                      <Td num className="whitespace-nowrap">{syncDiff(item.diff_vnd)}</Td>
                    </tr>
                  );
                })}
              </tbody>
            </DataTable>
          )}
          <p className="m-0 text-[13px]" aria-live="polite">Đang tích {selected.size} dòng. Lựa chọn này chưa được lưu và chưa ghi lên Sheet nội bộ.</p>
        </>}
      </div>
    </Modal>
  );
}
